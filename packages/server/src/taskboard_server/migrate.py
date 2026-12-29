"""Check or apply explicit Taskboard schema revisions on an initialized ledger."""

import argparse
from contextlib import contextmanager, nullcontext
import json
import os
from pathlib import Path
import re
import sqlite3
from threading import Lock
from time import perf_counter_ns

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import BigInteger, Integer, LargeBinary, Text, create_engine, inspect, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from taskboard_client.references import DEFAULT
from taskboard_server.goal_work import RELATIONSHIP_REVISION as GOAL_RELATIONSHIPS
from taskboard_server.migrations import secondary_stores, reminder_layout, admin_grants, owner_grants, assignee_watches, attachment_storage, browser_push, checklist, cue_storage, field_receipts, fyi_history, goal_idle_offers, goal_review_times, goal_wake_receipts, interval_history, notification_preferences, postboard_storage, presence_storage, publishing_instructions, review_receipts, reference_storage, review_clock_handoffs, review_imports, rollout_storage, source_storage, requester_reviews, summary_owner, ticket_receipts, ticket_watches, watcher_health, worker_runs
from taskboard_server.migrations.task_tags import install_tags, require_tags
from taskboard_server.migrations.project_maintenance import install_maintenance, require_maintenance
from taskboard_server.migrations.milestones import install_milestones, require_milestones
from taskboard_server.migrations.ask_rechecks import check_rechecks
from taskboard_server.migrations.decision_reminders import check_reminders
from taskboard_server.migrations.merge_queue import (
    MISSING_TABLE, SQLITE_INDEX, initial_queue, install_merge_queue, require_queue_table, require_queue_uniqueness,
)
from taskboard_server.migrations.settings import bootstrap_settings, require_settings
from tasks_api_usage import TABLE as API_USAGE_TABLE
from tasks_recurring import RETIREMENT_SCHEMA
from tasks_storage import Postgres, PostgresUnavailable, SCHEMA_REVISION_TABLE, open_sqlite, postgres_ddl, postgres_disconnected
from tasks_wake_subscriptions import SCHEMA as WAKE_SUBSCRIPTIONS
from watches import GOAL_WATCH_SCHEMA


PROFILE_BASELINE = "0001_profiles_baseline"
PROFILE_SHORT_ROLE = "0002_profile_short_role"
RECURRING_REVIEW_TICKETS = "0003_recurring_review_tickets"
AGENT_API_USAGE = "0004_agent_api_usage"
WATCHED_FYI = "0005_watched_fyi"
EVENTS_TASK_CURRENT = "0006_events_task_current"
TASKS_DRI = "0007_tasks_dri"
RELATIONSHIP_KINDS = "0008_relationship_kinds"
EVENTS_ACTION = "0009_events_action"
REVIEW_RECIPIENT = "0010_review_recipient"
EVENTS_TASK = "0011_events_task"
REPORT_INDEXES = "0012_report_indexes"
BACKFILL_KEY = "0013_backfill_key"
WORKER_START = "0014_worker_start"
GOAL_EVIDENCE = "0015_goal_evidence"
CORE_INDEXES = "0016_core_indexes"
TASKNOTE_SNAPSHOTS = "0017_tasknote_snapshots"
ATTENTION_INDEXES = "0018_attention_indexes"
ATTENTION_WAIT_LINKS = "0019_attention_wait_links"
RELEASE_WATCHES = "0020_release_watches"
REFERENCE_LOOKUP = "0021_reference_lookup"
WAKE_AUDIT = "0022_wake_audit"
RELEASE_LOOKUP = "0023_release_lookup"
REQUEST_TAGS = "0024_request_tags"
TICKET_CREATES = ticket_receipts.REVISION
SUMMARY_OWNER = summary_owner.REVISION
REQUESTER_REVIEWS = requester_reviews.REVISION
DROP_CREATE_RECEIPTS = "0028_drop_create_receipts"
SECONDARY_STORES = "0029_secondary_stores"
LEGACY_CREATES = ticket_receipts.RESTORED
AUDIT_REVISIONS = (WAKE_AUDIT, RELEASE_LOOKUP, REQUEST_TAGS, TICKET_CREATES, SUMMARY_OWNER, REQUESTER_REVIEWS, DROP_CREATE_RECEIPTS, SECONDARY_STORES, LEGACY_CREATES)
REFERENCE_REVISIONS = (REFERENCE_LOOKUP, *AUDIT_REVISIONS)
WAIT_LINK_REVISIONS = (ATTENTION_WAIT_LINKS, RELEASE_WATCHES, GOAL_RELATIONSHIPS, *REFERENCE_REVISIONS)
# Retirement history, decision reminders and ask rechecks both first shipped during 0005.
THROUGH_WATCHED_FYI = (
    None, PROFILE_BASELINE, PROFILE_SHORT_ROLE, RECURRING_REVIEW_TICKETS, AGENT_API_USAGE, WATCHED_FYI,
)
IMPORT_REVISIONS = (
    *THROUGH_WATCHED_FYI[1:], EVENTS_TASK_CURRENT, TASKS_DRI, RELATIONSHIP_KINDS, EVENTS_ACTION,
    REVIEW_RECIPIENT, EVENTS_TASK, REPORT_INDEXES, BACKFILL_KEY, WORKER_START, GOAL_EVIDENCE,
    CORE_INDEXES, TASKNOTE_SNAPSHOTS, ATTENTION_INDEXES, ATTENTION_WAIT_LINKS, RELEASE_WATCHES,
    GOAL_RELATIONSHIPS, *REFERENCE_REVISIONS,
)
RETIREMENT_EVENT = """SELECT 1 FROM events WHERE context LIKE '%"recurrence_disabled"%' LIMIT 1"""
IDENTITY = ["server_id", "kind", "subject"]
REQUIRED_TEXT = frozenset({*IDENTITY, "ledger_key", "username", "name"})
OPTIONAL_TEXT = frozenset("""
    picture role description avatar_digest provider_description provider_avatar_source provider_avatar_digest
""".split())
BINARY = frozenset({"avatar", "provider_avatar"})
_ALEMBIC_COMMAND_LOCK = Lock()


class SQLiteStartupTiming:
    """Measure the fixed-instance SQLite startup transaction without logging under its lock."""

    def __init__(self):
        self.durations = {}
        self.locked_since = None

    def record(self, name, started):
        self.durations[f"{name}_ms"] = round((perf_counter_ns() - started) / 1_000_000, 3)

    @contextmanager
    def phase(self, name):
        started = perf_counter_ns()
        try:
            yield
        finally:
            self.record(name, started)

    @contextmanager
    def connection(self, engine):
        with self.phase("open"):
            connection = engine.connect()
        closing_since = None
        try:
            with connection:
                try:
                    yield connection
                finally:
                    if self.locked_since is not None:
                        closing_since = perf_counter_ns()
        finally:
            if closing_since is not None:
                # Keep SQLAlchemy's existing implicit rollback and include connection cleanup.
                self.record("rollback_close", closing_since)
                self.finish_write()

    def finish_write(self):
        self.record("locked", self.locked_since)
        self.locked_since = None

    @contextmanager
    def report(self, logger):
        outcome = "failed"
        try:
            yield
            outcome = "committed"
        finally:
            try:
                logger.warning("TASKBOARD_SQLITE_STARTUP %s",
                               json.dumps({"outcome": outcome, **self.durations}, separators=(",", ":")))
            except OSError:
                pass


def startup_phase(timing, name):
    return timing.phase(name) if timing is not None else nullcontext()


def validate_profile_columns(columns, *, postgres):
    expected = REQUIRED_TEXT | OPTIONAL_TEXT | BINARY
    if postgres:
        expected |= {"principal_order"}
    if "short_role" in columns:
        expected |= {"short_role"}
    if columns.keys() != expected:
        raise ValueError("The Taskboard profile table has an unsupported layout.")

    for name, column in columns.items():
        if name == "principal_order":
            valid = (
                isinstance(column["type"], BigInteger) and not column["nullable"]
                and column["default"] is None and column.get("identity") is not None
            )
        else:
            value_type = LargeBinary if name in BINARY else Text
            default = ("''::text" if postgres else "''") if name in {"username", "name"} else None
            valid = (
                isinstance(column["type"], value_type) and column["default"] == default
                and column["nullable"] == (name not in REQUIRED_TEXT)
                and column.get("computed") is None and column.get("identity") is None
            )
        if not valid:
            raise ValueError(f"The Taskboard profile table has an unsupported definition for {name}.")


def require_principal_order(connection):
    # Import supplies SQLite rowids explicitly. Assignee cursors require uniqueness across all rows.
    if not connection.exec_driver_sql("""
        SELECT EXISTS (
            SELECT 1 FROM pg_attribute a
            JOIN pg_index i ON i.indrelid = a.attrelid AND i.indkey[0] = a.attnum
            WHERE a.attrelid = to_regclass('board_principals') AND a.attname = 'principal_order'
              AND a.atttypid = 'bigint'::regtype AND a.attnotnull AND a.attidentity = 'd'
              AND i.indisunique AND i.indisvalid AND i.indisready AND i.indnkeyatts = 1
              AND i.indpred IS NULL AND i.indexprs IS NULL
        )
    """).scalar_one():
        raise ValueError(
            "board_principals.principal_order requires BIGINT NOT NULL GENERATED BY DEFAULT "
            "AS IDENTITY and an unconditional unique key."
        )


def profile_revision(connection):
    catalog = inspect(connection)
    tables = set(catalog.get_table_names())
    if not {"board_principals", "board_settings", "events", "tasks"} <= tables:
        raise ValueError("Initialize a Taskboard ledger before checking its schema.")
    for table, expected in (
        ("tasks", {"id": Integer, "title": Text, "dri": Text}),
        ("events", {"id": Integer, "task_id": Integer, "actor": Text}),
    ):
        columns = {column["name"]: column for column in catalog.get_columns(table)}
        if any(
            name not in columns
            or not isinstance(columns[name]["type"], value_type)
            or columns[name].get("computed") is not None
            for name, value_type in expected.items()
        ):
            raise ValueError(f"The Taskboard {table} table has an unsupported layout.")

    require_settings(connection)
    profiles = {column["name"]: column for column in catalog.get_columns("board_principals")}
    postgres = connection.dialect.name == "postgresql"
    if postgres:
        require_principal_order(connection)
    validate_profile_columns(profiles, postgres=postgres)
    primary_key = catalog.get_pk_constraint("board_principals").get("constrained_columns")
    unique_keys = {tuple(key["column_names"]) for key in catalog.get_unique_constraints("board_principals")}
    unique_keys.update(
        tuple(index["column_names"]) for index in catalog.get_indexes("board_principals") if index["unique"]
    )
    expected_keys = {("ledger_key",), ("principal_order",)} if postgres else {("ledger_key",)}
    if (primary_key != IDENTITY or unique_keys != expected_keys
            or catalog.get_foreign_keys("board_principals") or catalog.get_check_constraints("board_principals")):
        raise ValueError("The Taskboard profile table has unsupported identity constraints.")
    return PROFILE_SHORT_ROLE if "short_role" in profiles else PROFILE_BASELINE


def sqlite_engine(path, *, initialize=False, readonly=False):
    def connect():
        if not initialize:
            return open_sqlite(path, write_existing=not readonly)
        db = sqlite3.connect(path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db

    return create_engine("sqlite+pysqlite://", creator=connect, poolclass=NullPool)


def postgres_engine(dsn):
    return create_engine("postgresql+psycopg://", creator=lambda: Postgres.connect(dsn), poolclass=NullPool)


def missing_wake_subscriptions(connection):
    catalog = inspect(connection)
    table = "wake_subscriptions"
    if not catalog.has_table(table):
        # Either marker proves prior changes, but neither can restore a cutoff or
        # distinguish opt-in from opt-out. With neither, loss looks like first use.
        if catalog.has_table("audit_events") and connection.exec_driver_sql(
            "SELECT 1 FROM audit_events WHERE operation = 'set-wake-subscription' "
            "OR record_type = 'wake_subscription' LIMIT 1"
        ).first():
            raise ValueError("Missing wake_subscriptions with recorded changes. Restore verified preferences.")
        return True
    fields = ["project", "owner", "event_type"]
    columns = catalog.get_columns(table)
    references = {
        (tuple(key["constrained_columns"]), key["referred_table"], tuple(key["referred_columns"]))
        for key in catalog.get_foreign_keys(table)
    }
    # ON CONFLICT DO NOTHING would silently drop a second opt-in under extra uniqueness.
    if connection.dialect.name == "sqlite":
        # SQLAlchemy skips SQLite indexes on expressions such as lower(owner).
        indexes = connection.exec_driver_sql("PRAGMA main.index_list(wake_subscriptions)")
        extra_unique = any(row[2] and row[3] != "pk" for row in indexes)
    else:
        extra_unique = catalog.get_unique_constraints(table) or any(
            index["unique"] for index in catalog.get_indexes(table)
        )
    if ([column["name"] for column in columns] != fields
            or any(column["nullable"] or not isinstance(column["type"], Text) for column in columns)
            or catalog.get_pk_constraint(table)["constrained_columns"] != fields
            or extra_unique
            or references != {(("project",), "projects", ("prefix",)),
                              (("owner",), "board_principals", ("ledger_key",))}):
        raise ValueError("Incompatible wake_subscriptions. Verify the original preferences and conflict cutoffs.")
    return False


def require_goal_watch_columns(connection):
    # Goal watches shipped with both destinations and cutoffs. Only a wholly
    # absent table can be initialized without guessing a stored preference.
    catalog = inspect(connection)
    if not catalog.has_table("goal_watches"):
        return
    required = {"task_id", "watcher", "after_event", "watch_mode", "inbox_after_event", "summary_enabled"}
    missing = required - {column["name"] for column in catalog.get_columns("goal_watches")}
    if missing:
        raise ValueError(f"Incomplete goal_watches. Missing {', '.join(sorted(missing))}. "
                         "Verify original watch preferences and cutoffs before continuing.")


def require_startup_registry(connection):
    """Check original rows before either legacy T seeding or configured bootstrap."""
    saved = connection.exec_driver_sql("SELECT value FROM board_settings WHERE key = 'default_project'").first()
    if (saved is None and connection.exec_driver_sql("SELECT 1 FROM projects LIMIT 1").first() is None
            and connection.exec_driver_sql("SELECT 1 FROM tasks LIMIT 1").first() is None):
        return  # An unbound prepared ledger can legitimately be empty.
    columns = set(connection.exec_driver_sql("SELECT * FROM projects LIMIT 0").keys())
    if not {"prefix", "title", "dri"} <= columns:
        raise ValueError("Missing projects columns. Restore a verified backup before startup.")
    project = DEFAULT if saved is None else saved[0]
    if connection.execute(text("SELECT 1 FROM projects WHERE prefix = :project"), {"project": project}).first() is None:
        raise ValueError("Unknown default project. Restore a verified backup before startup.")
    require_ticket_projects(connection)


def require_ticket_projects(connection):
    if connection.exec_driver_sql("""
        SELECT 1 FROM (SELECT DISTINCT project_prefix FROM tasks) AS used
        WHERE NOT EXISTS (SELECT 1 FROM projects WHERE projects.prefix = used.project_prefix)
        LIMIT 1
    """).first():
        raise ValueError("Unknown ticket project. Restore a verified backup before startup.")


def enable_sqlite_wal(connection, *, explicit_upgrade):
    # WAL persists outside the transaction. Inspect local history before
    # changing a closed ledger, then validate again under BEGIN IMMEDIATE.
    if connection.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal":
        return
    reminder_layout.require(connection)
    require_goal_watch_columns(connection)
    existing = ticket_watches.layout(connection, allow_missing=True)
    if watch_index_missing(connection, allow_missing=True) and existing is not None and not explicit_upgrade:
        watch_index_missing(connection, allow_missing=migration_receipt(connection)[1] is None)
    tables = set(inspect(connection).get_table_names())
    seed = not tables or checklist.pre_priority(connection)
    missing_ledger_indexes(connection, allow_missing=True, goal_work=seed or "goal_outcome_work" in tables)
    if "goal_outcomes" in tables and "goal_outcome_work" not in tables:
        if migration_receipt(connection)[1] != GOAL_RELATIONSHIPS:
            return  # Leave journal mode unchanged until the locked check diagnoses missing work.
    if seed:
        source_storage.require(connection, fresh=True)
        source_storage.missing_intake(connection, seed=True)
        field_receipts.missing(connection, seed=True, exhaustive=explicit_upgrade)
    else:
        # Leave journal mode unchanged until locked validation diagnoses missing history.
        seed = "task_goals" not in tables and rollout_storage.standalone_cli(connection)
        if "project_owner_grants" not in tables and not (seed and owner_grants.pre_registry_seed(connection, tables)):
            return
        if not seed and not {"goal_idle_offers", "task_watches"} <= tables:
            # Keep the original journal and let the locked checks diagnose the
            # first missing prerequisite, including incomplete legacy seeds.
            return
        goal_idle_offers.layout(connection, upgrade=True, seed=seed)
        if "watcher_health" in tables and set(cue_storage.TABLES) <= tables:
            cue_storage.validate(connection)
            watcher_health.present(connection)
        else:
            # A supported predecessor needs WAL on its first successful start.
            # Establish absence before the persistent change, then recheck under lock.
            if not seed:
                rollout_storage.require(connection)
            _, recorded = migration_receipt(connection)
            missing_cues(connection, recorded, upgrade=True, seed=seed)
            missing_watcher_health(connection, recorded, upgrade=True, seed=seed)
        goal_review_times.missing(connection, seed=seed)
        recorded = None if {"review_clock_handoffs", "goal_interval_review_history", "goal_recurring_review_imports"} <= tables or seed else migration_receipt(connection)[1]
        missing_handoffs(connection, recorded, upgrade=True, seed=seed)
        missing_interval_history(connection, recorded, upgrade=True, seed=seed)
        missing_review_imports(connection, recorded, upgrade=True, seed=seed)
        presence_storage.missing(connection, seed=seed)
        if not reference_storage.TABLES.keys() <= tables:
            # Keep the journal unchanged. Diagnose incomplete predecessors under lock.
            return
        source_storage.require(connection)
        source_storage.missing_intake(connection, seed=seed)
        field_receipts.missing(connection, seed=seed, exhaustive=explicit_upgrade)
        reference_storage.layout(connection)
        if migration_receipt(connection)[1] not in SOURCE_AND_LINK_REVISIONS:
            check_reference_uniqueness(connection)
    recorded = migration_receipt(connection)[1]
    check_relationship_pair(connection, recorded, upgrade=True)
    check_project_number(connection, preparing=True, legacy=recorded is None)
    if recorded == TASKNOTE_SNAPSHOTS and recognize_through_snapshots(connection, recorded) != recorded:
        raise ValueError("Cannot verify the pre-0018 schema.")
    fyi_history.missing(connection, seed=seed, upgrading_requests=recorded == TASKNOTE_SNAPSHOTS,
                        tagged_required=recorded in (REQUEST_TAGS, TICKET_CREATES, SUMMARY_OWNER, REQUESTER_REVIEWS, DROP_CREATE_RECEIPTS, SECONDARY_STORES, LEGACY_CREATES),
                        exhaustive=explicit_upgrade)
    if recorded in (SUMMARY_OWNER, REQUESTER_REVIEWS, DROP_CREATE_RECEIPTS, SECONDARY_STORES, LEGACY_CREATES):
        require_settings(connection)
        require_startup_registry(connection)
    connection.exec_driver_sql("PRAGMA journal_mode = WAL").close()


def prepare_connection(connection, *, timing=None):
    if connection.dialect.name == "sqlite":
        with startup_phase(timing, "begin_wait"):
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            if timing is not None:
                timing.locked_since = perf_counter_ns()
    else:
        connection.exec_driver_sql(
            "SELECT pg_advisory_xact_lock(hashtext(current_database()), hashtext(current_schema()))"
        )


def bootstrap_writer(connection, *, initialize):
    if connection.dialect.name == "sqlite":
        return
    lock = "SELECT schema_version FROM taskboard_writer WHERE id = 1 FOR UPDATE"
    writer = None
    if inspect(connection).has_table("taskboard_writer"):
        writer = connection.exec_driver_sql(lock).scalar()
    elif not initialize:
        raise ValueError("Initialize the PostgreSQL Taskboard ledger before checking its schema.")
    if writer is None and initialize:
        connection.exec_driver_sql("""
            CREATE TABLE IF NOT EXISTS taskboard_writer (
                id SMALLINT PRIMARY KEY CHECK (id = 1),
                schema_version INTEGER NOT NULL
            )
        """)
        connection.exec_driver_sql("INSERT INTO taskboard_writer VALUES (1, 0) ON CONFLICT (id) DO NOTHING")
        writer = connection.exec_driver_sql(lock).scalar()
    if writer == 1:
        require_principal_order(connection)
    elif not (initialize and writer == 0):
        raise ValueError("The PostgreSQL Taskboard bootstrap version is unsupported.")


def recognized_revision(connection):
    profiles = profile_revision(connection)
    catalog = inspect(connection)
    tables = {
        "recurring_review_tickets": {"definition_id", "task_id"},
        "recurring_review_runs": {"definition_id", "due_at", "ready_event_id", "completed_event_id"},
    }
    present = set(tables) & set(catalog.get_table_names())
    if present and (present != tables.keys() or any(
        {column["name"] for column in catalog.get_columns(table)} != columns for table, columns in tables.items()
    )):
        raise ValueError("The Taskboard recurring review tables have an unsupported layout.")
    fyi_present = catalog.has_table("watched_fyi_preferences") or catalog.has_table("watched_fyi_receipts")
    if fyi_present and (not catalog.has_table(API_USAGE_TABLE) or not matches_watched_fyi_schema(catalog)):
        raise ValueError("The Taskboard watched FYI tables have an unsupported layout.")
    if catalog.has_table(API_USAGE_TABLE):
        if profiles != PROFILE_SHORT_ROLE or not present or not matches_agent_api_usage_schema(catalog):
            raise ValueError("The Taskboard request usage table has an unsupported layout.")
        return WATCHED_FYI if fyi_present else AGENT_API_USAGE
    if profiles == PROFILE_SHORT_ROLE and present:
        return RECURRING_REVIEW_TICKETS
    return profiles


def matches_agent_api_usage_schema(catalog):
    """Validate the diagnostics table before accepting its recorded revision."""
    table = API_USAGE_TABLE
    expected = {"day": Text, "actor": Text, "category": Text, "project": Text,
                "ticket": BigInteger, "calls": BigInteger}
    columns = catalog.get_columns(table)
    return (
        {column["name"] for column in columns} == expected.keys()
        and all(
            isinstance(column["type"], expected[column["name"]]) and not column["nullable"]
            and all(column.get(attribute) is None for attribute in ("computed", "identity", "default"))
            for column in columns
        )
        and catalog.get_pk_constraint(table)["constrained_columns"] == ["day", "actor", "category", "project", "ticket"]
        and not catalog.get_foreign_keys(table)
        and not catalog.get_check_constraints(table)
        and not catalog.get_unique_constraints(table)
        and not any(index["unique"] for index in catalog.get_indexes(table))
    )


def matches_watched_fyi_schema(catalog):
    """Recognize only the next release's additive acknowledgment tables."""
    layouts = (
        ("watched_fyi_preferences", {"principal": Text}, ["principal"],
         {("principal", "board_principals", "ledger_key")}),
        ("watched_fyi_receipts", {"recipient": Text, "event_id": BigInteger, "acknowledged_at": Text},
         ["recipient", "event_id"], {("recipient", "board_principals", "ledger_key"), ("event_id", "events", "id")}),
    )
    for table, expected, key, references in layouts:
        if not catalog.has_table(table):
            return False
        columns = catalog.get_columns(table)
        foreign_keys = catalog.get_foreign_keys(table)
        if (
            {column["name"] for column in columns} != expected.keys()
            or any(
                not isinstance(column["type"], expected[column["name"]]) or column["nullable"]
                or any(column.get(attribute) is not None for attribute in ("computed", "identity", "default"))
                for column in columns
            )
            or catalog.get_pk_constraint(table)["constrained_columns"] != key
            or len(foreign_keys) != len(references)
            or {(tuple(fk["constrained_columns"]), fk["referred_table"], tuple(fk["referred_columns"]))
                for fk in foreign_keys} != {((column,), target, (target_column,))
                                           for column, target, target_column in references}
            or catalog.get_check_constraints(table)
            or catalog.get_unique_constraints(table)
            or any(index["unique"] for index in catalog.get_indexes(table))
        ):
            return False
    return True


def migration_config(connection, scripts, version_table):
    config = Config()
    config.set_main_option("script_location", str(scripts).replace("%", "%%"))
    config.attributes.update(connection=connection, version_table=version_table)
    return config


SOURCE_AND_LINK_REVISIONS = (ATTENTION_WAIT_LINKS, RELEASE_WATCHES, *REFERENCE_REVISIONS)


def require_source_and_link_tables(tables):
    for table in ("intake_errors", "source_deliveries", "task_link_exclusions", "task_references"):
        if table not in tables:
            raise ValueError(f"Missing {table}. Restore a verified backup before startup, upgrade or import.")


SQLITE_REFERENCE_CONFLICT = """
SELECT 1
FROM pragma_index_list('task_references') AS idx
JOIN pragma_index_info(idx.name) AS col
WHERE idx."unique" AND NOT idx.partial
GROUP BY idx.name
HAVING count(*) = 2 AND min(col.name) = 'label' AND max(col.name) = 'url'
"""


def check_reference_uniqueness(connection):
    """Tickets may share a URL and label. Check unique keys, including table constraints."""
    if connection.dialect.name == "sqlite":
        conflict = connection.exec_driver_sql(SQLITE_REFERENCE_CONFLICT).first()
    else:
        # indkey also lists INCLUDE columns after the key attributes.
        conflict = connection.exec_driver_sql("""
            SELECT 1
            FROM pg_index AS idx
            JOIN pg_attribute AS col ON col.attrelid = idx.indrelid
              AND col.attnum IN (idx.indkey[0], idx.indkey[1])
            WHERE idx.indrelid = to_regclass('task_references')
              AND idx.indisunique AND idx.indnkeyatts = 2
              AND idx.indpred IS NULL AND idx.indexprs IS NULL
              AND col.attname IN ('url', 'label')
            GROUP BY idx.indexrelid
            HAVING count(*) = 2
        """).first()
    if conflict:
        raise ValueError(
            "A unique key on task_references (url, label) prevents tickets from sharing a link. "
            "Review the conflicting index or constraint before retrying."
        )


SQLITE_REFERENCE_LOOKUP = """
SELECT 1 FROM pragma_index_list('task_references') AS idx
JOIN pragma_index_xinfo(idx.name) AS col
WHERE NOT idx."unique" AND NOT idx.partial AND col."key"
GROUP BY idx.name
HAVING count(*) = 2 AND sum(col."desc") = 0
  AND min(col.coll = 'BINARY' COLLATE NOCASE) = 1
  AND max(CASE WHEN col.seqno = 0 THEN col.name END) = 'url'
  AND max(CASE WHEN col.seqno = 1 THEN col.name END) = 'task_id'
"""


def has_reference_lookup(connection):
    """An equivalent index may have a different name on an adopted ledger."""
    if connection.dialect.name == "sqlite":
        match = connection.exec_driver_sql(SQLITE_REFERENCE_LOOKUP).first()
    else:
        match = connection.exec_driver_sql("""
            SELECT 1 FROM pg_index AS idx
            JOIN pg_class AS relation ON relation.oid = idx.indexrelid
            JOIN pg_am AS method ON method.oid = relation.relam
            CROSS JOIN (VALUES (0, 'url'), (1, 'task_id')) AS expected(pos, column_name)
            JOIN pg_attribute AS col ON col.attrelid = idx.indrelid
              AND col.attnum = idx.indkey[expected.pos] AND col.attname = expected.column_name
            JOIN pg_opclass AS op ON op.oid = idx.indclass[expected.pos]
            WHERE idx.indrelid = to_regclass('task_references')
              AND idx.indisvalid AND idx.indisready AND NOT idx.indisunique
              AND idx.indpred IS NULL AND idx.indexprs IS NULL
              AND method.amname = 'btree' AND idx.indnkeyatts = 2
              AND op.opcdefault AND idx.indoption[expected.pos] = 0
              AND idx.indcollation[expected.pos] = col.attcollation
            GROUP BY idx.indexrelid HAVING count(*) = 2
        """).first()
    return match is not None


def require_reference_lookup(connection):
    if not has_reference_lookup(connection):
        raise ValueError("0021_reference_lookup requires a full nonunique task_references (url, task_id) index.")


def application_head():
    config = migration_config(None, Path(__file__).with_name("migrations"), SCHEMA_REVISION_TABLE)
    head = ScriptDirectory.from_config(config).get_current_head()
    if not head:
        raise ValueError("The application has no core migration head.")
    return head


def migration_receipt(connection):
    config = migration_config(connection, Path(__file__).with_name("migrations"), SCHEMA_REVISION_TABLE)
    recorded = MigrationContext.configure(connection, opts={"version_table": SCHEMA_REVISION_TABLE}).get_current_revision()
    if recorded is not None:
        if recorded in SOURCE_AND_LINK_REVISIONS:
            require_source_and_link_tables(inspect(connection).get_table_names())
            check_reference_uniqueness(connection)
            if recorded in REFERENCE_REVISIONS:
                require_reference_lookup(connection)
        require_milestones(connection)
        require_tags(connection)
        require_maintenance(connection)
    # Validate before startup can silently recreate an empty merge queue.
    if recorded in WAIT_LINK_REVISIONS:
        require_merge_queue_index(connection)
        require_queue_uniqueness(connection)
    if recorded in AUDIT_REVISIONS:
        require_wake_audit(connection)
    if recorded in (SECONDARY_STORES, LEGACY_CREATES):
        secondary_stores.require(connection)
    if recorded in (REQUESTER_REVIEWS, DROP_CREATE_RECEIPTS, SECONDARY_STORES, LEGACY_CREATES):
        requester_reviews.require(connection)
    if recorded in (SUMMARY_OWNER, REQUESTER_REVIEWS, DROP_CREATE_RECEIPTS, SECONDARY_STORES, LEGACY_CREATES):
        summary_owner.require(connection)
    if recorded in (TICKET_CREATES, SUMMARY_OWNER, REQUESTER_REVIEWS, LEGACY_CREATES):
        ticket_receipts.require(connection)
    if recorded in (DROP_CREATE_RECEIPTS, SECONDARY_STORES) and inspect(connection).has_table(ticket_receipts.TABLE):
        raise ValueError("Unexpected ticket_create_receipts after revision 0028.")
    if recorded in (REQUEST_TAGS, TICKET_CREATES, SUMMARY_OWNER, REQUESTER_REVIEWS, DROP_CREATE_RECEIPTS, SECONDARY_STORES, LEGACY_CREATES):
        require_request_tags(connection)
    if recorded in (RELEASE_LOOKUP, REQUEST_TAGS, TICKET_CREATES, SUMMARY_OWNER, REQUESTER_REVIEWS, DROP_CREATE_RECEIPTS, SECONDARY_STORES, LEGACY_CREATES):
        require_release_lookup(connection)
    if recorded not in THROUGH_WATCHED_FYI:
        require_retirements(connection)
        check_reminders(connection)
        check_rechecks(connection)
    return config, recorded


def index_definition(connection, table, name, *, unique=False):
    parameters = {"table": table, "name": name}
    if connection.dialect.name == "sqlite":
        return connection.execute(text("""
            SELECT sql FROM sqlite_schema
            WHERE type = 'index' AND name = :name AND tbl_name = :table
        """), parameters).scalar()
    parameters["unique_index"] = unique
    definition = connection.execute(text("""
        SELECT pg_get_indexdef(indexes.indexrelid)
        FROM pg_index AS indexes
        JOIN pg_class AS index_class ON index_class.oid = indexes.indexrelid
        WHERE indexes.indrelid = to_regclass(:table) AND index_class.relname = :name
          AND indexes.indisvalid AND indexes.indisready AND indexes.indisunique = :unique_index
    """), parameters).scalar()
    return definition.partition(" USING ")[2] if definition else None


WAKE_AUDIT_COLUMNS = "(operation, actor, id, record_type)"
SQLITE_WAKE_AUDIT = f"CREATE INDEX audit_events_wake ON audit_events {WAKE_AUDIT_COLUMNS}"


SQLITE_RELEASE_LOOKUP = "CREATE INDEX release_tasks_by_task ON release_tasks (task_id, batch_id)"


def require_request_tags(connection):
    catalog = inspect(connection)
    for table in ("attention_requests", "attention_fyi_revisions"):
        columns = catalog.get_columns(table) if catalog.has_table(table) else []
        tags = next((column for column in columns if column["name"] == "tags"), None)
        if (not tags or tags["nullable"] or str(tags["type"]) != "TEXT"
                or tags["default"] not in ("'[]'", "'[]'::text")):
            raise ValueError(f"Taskboard revision 0024 requires {table}.tags with the empty array default.")


def require_release_lookup(connection):
    expected = SQLITE_RELEASE_LOOKUP if connection.dialect.name == "sqlite" else "btree (task_id, batch_id)"
    definition = index_definition(connection, "release_tasks", "release_tasks_by_task")
    if " ".join((definition or "").split()) != expected:
        raise ValueError("Expected a nonunique release_tasks_by_task on (task_id, batch_id).")


def require_wake_audit(connection):
    name = "audit_events_wake"
    expected = SQLITE_WAKE_AUDIT if connection.dialect.name == "sqlite" else f"btree {WAKE_AUDIT_COLUMNS}"
    definition = index_definition(connection, "audit_events", name)
    if " ".join((definition or "").split()) != expected:
        raise ValueError("Taskboard revision 0022 requires the exact audit_events_wake index.")


def require_retirements(connection):
    table = "recurring_review_retirements"
    catalog = inspect(connection)
    if not catalog.has_table(table):
        raise ValueError(f"Missing {table}. Restore a verified backup before startup.")
    name = "recurring_review_retirements_task"
    expected = (RETIREMENT_SCHEMA[1].replace(" IF NOT EXISTS", "") if connection.dialect.name == "sqlite"
                else "btree (task_id, event_id DESC)")
    if index_definition(connection, table, name) != expected:
        raise ValueError(f"Taskboard requires the exact {name} index.")
    columns = {c["name"]: (str(c["type"]), c["nullable"]) for c in catalog.get_columns(table)}
    expected_columns = {
        "definition_id": ("BIGINT", False), "task_id": ("BIGINT", False),
        "event_id": ("BIGINT", False), "due_at": ("TEXT", True),
    }
    keys = catalog.get_foreign_keys(table)
    if connection.dialect.name == "sqlite":
        # Reflection can omit the actions of inline SQLite references.
        rows = connection.exec_driver_sql("PRAGMA foreign_key_list(recurring_review_retirements)").mappings()
        actions = [(row["on_update"], row["on_delete"]) for row in rows]
    else:
        actions = [(key["options"].get("onupdate", "NO ACTION"), key["options"].get("ondelete", "NO ACTION"))
                   for key in keys]
    targets = {(tuple(key["constrained_columns"]), key["referred_table"], tuple(key["referred_columns"]))
               for key in keys if key["referred_schema"] in (None, catalog.default_schema_name)}
    expected_targets = {
        (("definition_id",), "recurring_definitions", ("id",)),
        (("task_id",), "tasks", ("id",)),
        (("event_id",), "events", ("id",)),
        (("definition_id", "due_at"), "recurring_occurrences", ("definition_id", "due_at")),
    }
    if (columns != expected_columns or len(keys) != len(expected_targets) or targets != expected_targets
            or any(pair != ("NO ACTION", "NO ACTION") for pair in actions)
            or catalog.get_pk_constraint(table)["constrained_columns"] != ["definition_id"]
            or [key["column_names"] for key in catalog.get_unique_constraints(table)] != [["event_id"]]
            or any(index["unique"] for index in catalog.get_indexes(table) if not index.get("duplicates_constraint"))):
        raise ValueError(f"Taskboard requires an intact {table} table.")


def install_retirements(connection):
    # 0005 spans both sides of the retirement feature. A disable event
    # on a ledger without the table means an empty replacement would lose history.
    if not inspect(connection).has_table("recurring_review_retirements"):
        columns = {c["name"] for c in inspect(connection).get_columns("events")}
        if "context" in columns and connection.execute(text(RETIREMENT_EVENT)).first():
            raise ValueError("Missing recurring_review_retirements. Restore a verified backup before upgrade.")
        connection.exec_driver_sql(RETIREMENT_SCHEMA[0])
    connection.exec_driver_sql(RETIREMENT_SCHEMA[1])
    require_retirements(connection)


LEDGER_INDEXES = (
    ("task_relationships_source", "task_relationships", "(source)", ""),
    ("task_relationships_target", "task_relationships", "(target)", ""),
    ("extension_notifications_recipient", "extension_notifications", "(recipient, event_id)", ""),
    ("goal_outcomes_project", "goal_outcomes", "(project, goal_id)", ""),
    ("goal_outcome_runs_completion", "goal_outcome_runs", "(completed_event_id)", "completed_event_id IS NOT NULL"),
    ("notification_log_recipient", "notification_log", "(recipient, source_event_id DESC)", ""),
    ("inbox_wake_members_receipt", "inbox_wake_members", "(receipt_ref, recipient, source_event_id)", ""),
    ("inbox_wake_members_recipient_history", "inbox_wake_members", "(recipient, project, observed_at, id)", ""),
    ("inbox_wake_members_ready_match", "inbox_wake_members", "(recipient, source_event_id, cue_kind)", ""),
    ("inbox_wake_members_goal_match", "inbox_wake_members", "(recipient, task_id, cue_key)", ""),
    ("wake_log_recipient", "wake_log", "(recipient, source_event_id DESC)", ""),
    ("knowledge_stage_source", "knowledge_stages", "(source_id)", ""),
    ("knowledge_recurring_stage_source", "knowledge_recurring_stages", "(source_id)", ""),
    ("knowledge_publication_order", "knowledge_publications", "(active, published_at, public_id)", ""),
    ("knowledge_maintenance_dri", "knowledge_maintenance_assignments", "(dri, task_id)", ""),
    ("task_project_aliases_task", "task_project_aliases", "(task_id)", ""),
    ("goal_watches_watcher", "goal_watches", "(watcher, task_id)", ""),
    ("reports_presence_expiry", "reports_presence", "(expires_at)", ""),
    ("reports_presence_project", "reports_presence", "(project, expires_at, viewer)", ""),
    ("provider_collection_active", "provider_collection_attempts", "(project, provider, state, deadline)", ""),
    ("project_resource_queue_fifo", "project_resource_queue", "(project, resource_key, state, id)", ""),
)


GOAL_WORK_LOOKUP = ("goal_outcome_work_ticket", "goal_outcome_work", "(task_id, goal_id)", "")


def needs_goal_work_lookup(connection, recorded, *, seed=False):
    if recorded == GOAL_RELATIONSHIPS:
        return False  # schema_report verifies the converted store and rejects mixed layouts.
    if not seed and not inspect(connection).has_table("goal_outcome_work"):
        raise ValueError("Missing goal_outcome_work. Verify Goal work history before upgrading.")
    return True


def missing_ledger_indexes(connection, *, allow_missing=False, standalone_upgrade=False, goal_work=True):
    """Only an unused name is repairable. Never replace a conflicting object."""
    sqlite = connection.dialect.name == "sqlite"
    missing = []
    indexes = (*LEDGER_INDEXES, GOAL_WORK_LOOKUP) if goal_work else LEDGER_INDEXES
    for name, table, keys, predicate in indexes:
        statement = f"CREATE INDEX {name} ON {table} {keys}"
        if predicate:
            statement += f" WHERE {predicate}"
        actual = index_definition(connection, table, name)
        if actual is None:
            lookup = ("SELECT name FROM main.sqlite_schema WHERE name = :name COLLATE NOCASE"
                      if sqlite else "SELECT to_regclass(:name)")
            if connection.execute(text(lookup), {"name": name}).scalar() is None:
                # Without service preparation, 0008 creates an absent relationship table and its indexes.
                if standalone_upgrade and table == "task_relationships" and not inspect(connection).has_table(table):
                    continue
                if not allow_missing:
                    if table == "inbox_wake_members":
                        if not inspect(connection).has_table(table):
                            raise ValueError("Taskboard schema is missing inbox_wake_members. Verify delivery history before continuing.")
                        raise ValueError(f"Missing {name}. Verify the member table and delivery history before rebuilding the index.")
                    raise ValueError(f"Missing {name}. Run a schema upgrade.")
                missing.append(statement)
                continue
        elif sqlite:
            # Released definitions may wrap before ON or WHERE.
            if checklist.tokens(actual.lower()) == checklist.tokens(statement.lower()):
                continue
        elif actual == f"btree {keys}" + (f" WHERE ({predicate})" if predicate else ""):
            continue
        raise ValueError(f"Conflicting {name}. Check its definition before upgrading.")
    return missing


def install_ledger_indexes(connection, statements):
    for statement in statements:
        connection.exec_driver_sql(statement)


WATCH_INDEX = "CREATE INDEX task_watches_watcher ON task_watches (watcher, task_id)"


def watch_index_missing(connection, *, allow_missing=False):
    expected = WATCH_INDEX if connection.dialect.name == "sqlite" else "btree (watcher, task_id)"
    actual = index_definition(connection, "task_watches", "task_watches_watcher")
    if actual == expected:
        return False
    if actual is None and allow_missing:
        # Index names are shared across tables in the same schema.
        lookup = ("SELECT name FROM sqlite_schema WHERE name = 'task_watches_watcher' COLLATE NOCASE"
                  if connection.dialect.name == "sqlite" else "SELECT to_regclass('task_watches_watcher')")
        if connection.exec_driver_sql(lookup).scalar() is None:
            return True
    raise ValueError("Expected task_watches_watcher on (watcher, task_id). Check the definition before upgrading.")


def require_merge_queue_index(connection):
    expected = (
        SQLITE_INDEX if connection.dialect.name == "sqlite" else "btree (task_id, submission_event_id DESC)"
    )
    if index_definition(connection, "merge_candidates", "merge_candidates_latest") != expected:
        if not inspect(connection).has_table("merge_candidates"):
            raise ValueError(MISSING_TABLE)
        raise ValueError("Taskboard requires the exact merge_candidates_latest index.")


def require_current_events_index(connection):
    """Validate the exact index installed by revision 0006."""
    expected = (
        "CREATE INDEX events_task_current ON events (task_id, id) WHERE action NOT IN ('source-event', 'log')"
        if connection.dialect.name == "sqlite"
        else "btree (task_id, id) WHERE (action <> ALL (ARRAY['source-event'::text, 'log'::text]))"
    )
    if index_definition(connection, "events", "events_task_current") != expected:
        raise ValueError("Taskboard revision 0006 requires the exact events_task_current index.")


def require_tasks_dri_index(connection):
    """Validate the exact index recorded by the successor revision."""
    expected = (
        "CREATE INDEX tasks_dri ON tasks (dri, id)"
        if connection.dialect.name == "sqlite" else "btree (dri, id)"
    )
    if index_definition(connection, "tasks", "tasks_dri") != expected:
        raise ValueError("Taskboard revision 0007 requires the exact tasks_dri index.")


def require_relationship_kinds(connection, *, contributions=False):
    """Recognize only the expanded kind constraint from the next release."""
    kinds = ("related_to", "supported_by", "originated_from", "part_of", "depends_on")
    if contributions:
        kinds = (*kinds, "contributes_to")
    if connection.dialect.name == "sqlite":
        definition = connection.exec_driver_sql(
            "SELECT sql FROM sqlite_schema WHERE type = 'table' AND name = 'task_relationships'"
        ).scalar()
        valid = definition and f"CHECK (kind IN {kinds})" in definition
    else:
        definition = connection.exec_driver_sql("""
            SELECT pg_get_constraintdef(oid) FROM pg_constraint
            WHERE conrelid = to_regclass('task_relationships') AND conname = 'task_relationships_kind_check'
              AND contype = 'c' AND convalidated
        """).scalar()
        values = ", ".join(f"'{kind}'::text" for kind in kinds)
        valid = definition == f"CHECK ((kind = ANY (ARRAY[{values}])))"
    if not valid:
        raise ValueError("Taskboard revision 0008 requires the expanded relationship kinds.")


def require_goal_relationships(connection):
    expected = (
        "CREATE UNIQUE INDEX goal_contributions ON task_relationships (source, target) WHERE kind = 'contributes_to'"
        if connection.dialect.name == "sqlite"
        else "btree (source, target) WHERE (kind = 'contributes_to'::text)"
    )
    if index_definition(connection, "task_relationships", "goal_contributions", unique=True) != expected:
        raise ValueError("Taskboard revision 0020 requires the exact goal_contributions index.")
    if inspect(connection).has_table("goal_outcome_work"):
        raise ValueError("Taskboard revision 0020 cannot retain a separate Goal work table.")


PAIR_KEYS = (
    "CASE WHEN source < target THEN source ELSE target END",
    "CASE WHEN source < target THEN target ELSE source END",
)
PAIR_INDEX = "CREATE UNIQUE INDEX task_relationships_pair ON task_relationships"


def check_project_number(connection, *, preparing=False, legacy=False):
    """Only project setup can supply an absent key, before aliases and Goal writes."""
    sqlite = connection.dialect.name == "sqlite"
    actual = index_definition(connection, "tasks", "task_project_number", unique=True)
    if actual:
        expected = ("CREATE UNIQUE INDEX task_project_number ON tasks (project_prefix, project_number)"
                    if sqlite else "btree (project_prefix, project_number)")
        if checklist.tokens(actual) != checklist.tokens(expected):
            raise ValueError("Conflicting task_project_number definition.")
        return

    lookup = ("SELECT name FROM main.sqlite_schema WHERE name = 'task_project_number' COLLATE NOCASE"
              if sqlite else "SELECT to_regclass('task_project_number')")
    if connection.exec_driver_sql(lookup).scalar() is not None:
        raise ValueError("Conflicting task_project_number object.")
    if not preparing:
        raise ValueError("Missing task_project_number. Verify project numbering before continuing.")

    catalog = inspect(connection)
    if not sqlite and catalog.has_table("taskboard_writer") and connection.exec_driver_sql(
        "SELECT schema_version FROM taskboard_writer WHERE id = 1"
    ).scalar() == 1:
        raise ValueError("Missing task_project_number. PostgreSQL writer 1 skips project setup.")
    columns = {c["name"] for c in catalog.get_columns("tasks")} if catalog.has_table("tasks") else set()
    if not {"project_prefix", "project_number"} <= columns:
        if legacy and "project_number" not in columns:
            return  # Fresh or pre-project ledger. All added numbers start NULL.
        # A number column alone rules out the original pre-registry seed.
        # Diagnose missing owner history before reporting the incomplete key.
        if sqlite and legacy and rollout_storage.standalone_cli(connection):
            owner_grants.require_history(catalog.get_table_names())
        raise ValueError("Missing task_project_number columns.")
    # Default-project tickets use the task ID and may share NULL numbers.
    if connection.exec_driver_sql("""
        SELECT 1 FROM tasks WHERE project_number IS NOT NULL
        GROUP BY project_prefix, project_number HAVING count(*) > 1 LIMIT 1
    """).first():
        raise ValueError("Duplicate project numbers. Resolve before rebuilding task_project_number.")


def check_relationship_pair(connection, recorded, *, upgrade=False):
    """Return DDL only for a missing, rebuildable legacy key. Never repair a converted store."""
    converted = recorded == GOAL_RELATIONSHIPS
    sqlite = connection.dialect.name == "sqlite"
    name = "task_relationships_pair"
    actual = index_definition(connection, "task_relationships", name, unique=True)
    present = bool(actual) or inspect(connection).has_table("task_relationships")
    if present:
        # NULL endpoints bypass pair uniqueness. A NULL kind escapes both converted predicates.
        columns = connection.exec_driver_sql(
            "SELECT name FROM pragma_table_info('task_relationships') WHERE [notnull] = 1"
            if sqlite else
            "SELECT attname FROM pg_attribute WHERE attrelid = to_regclass('task_relationships') "
            "AND attnum > 0 AND NOT attisdropped AND attnotnull"
        ).scalars()
        if not {"source", "target", "kind"}.issubset(columns):
            raise ValueError("task_relationships requires NOT NULL source, target and kind.")
    if converted:
        require_goal_relationships(connection)
    before_kinds = recorded in (*THROUGH_WATCHED_FYI, EVENTS_TASK_CURRENT, TASKS_DRI)
    if present and not before_kinds and recorded in IMPORT_REVISIONS:
        require_relationship_kinds(connection, contributions=converted)
    if actual:
        if sqlite:
            expected = f"{PAIR_INDEX} (({PAIR_KEYS[0]}), ({PAIR_KEYS[1]}))"
            if converted:
                expected += " WHERE kind <> 'contributes_to'"
        else:
            # pg_get_indexdef parenthesizes the comparison in each CASE.
            low, high = (key.replace("source < target", "(source < target)") for key in PAIR_KEYS)
            expected = f"btree (({low}), ({high}))"
            if converted:
                expected += " WHERE (kind <> 'contributes_to'::text)"
        if checklist.tokens(actual) != checklist.tokens(expected):
            raise ValueError("Conflicting task_relationships_pair definition.")
        return None

    lookup = ("SELECT name FROM main.sqlite_schema WHERE name = :name COLLATE NOCASE"
              if sqlite else "SELECT to_regclass(:name)")
    if connection.execute(text(lookup), {"name": name}).scalar() is not None:
        raise ValueError("Conflicting task_relationships_pair object.")
    if not present:
        # Bootstrap and standalone 0008 can create the table, never replace later history.
        if before_kinds:
            return None
        raise ValueError("Missing task_relationships. Verify relationship history before upgrading.")
    if converted or not upgrade:
        raise ValueError("Missing task_relationships_pair. Verify relationship history.")
    duplicate = connection.exec_driver_sql(
        f"SELECT 1 FROM task_relationships GROUP BY {PAIR_KEYS[0]}, {PAIR_KEYS[1]} HAVING count(*) > 1 LIMIT 1"
    ).first()
    if duplicate:
        raise ValueError("Duplicate manual relationships. Resolve before rebuilding task_relationships_pair.")
    return f"{PAIR_INDEX} (({PAIR_KEYS[0]}), ({PAIR_KEYS[1]}))"


def require_events_action_index(connection):
    expected = (
        "CREATE INDEX events_action ON events (action, id)"
        if connection.dialect.name == "sqlite" else "btree (action, id)"
    )
    if index_definition(connection, "events", "events_action") != expected:
        raise ValueError("Taskboard revision 0009 requires the exact events_action index.")


def require_review_recipient_index(connection):
    expected = (
        "CREATE INDEX events_review_recipient ON events (waiting_on, task_id) WHERE state = 'human_review'"
        if connection.dialect.name == "sqlite"
        else "btree (waiting_on, task_id) WHERE (state = 'human_review'::text)"
    )
    if index_definition(connection, "events", "events_review_recipient") != expected:
        raise ValueError("Taskboard revision 0010 requires the exact events_review_recipient index.")


def require_events_task_index(connection):
    expected = (
        "CREATE INDEX events_task ON events (task_id, id)"
        if connection.dialect.name == "sqlite" else "btree (task_id, id)"
    )
    if index_definition(connection, "events", "events_task") != expected:
        raise ValueError("Taskboard revision 0011 requires the exact events_task index.")


def require_report_indexes(connection):
    sqlite = connection.dialect.name == "sqlite"
    presence = "CREATE INDEX events_presence_time ON events (at)" if sqlite else "btree (at)"
    if index_definition(connection, "events", "events_presence_time") != presence:
        raise ValueError("Taskboard revision 0012 requires the exact events_presence_time index.")
    outcome = "CREATE INDEX events_task_report_outcome ON events (task_id, id) WHERE action IN ('done', 'decide')"
    if sqlite and index_definition(connection, "events", "events_task_report_outcome") != outcome:
        raise ValueError("Taskboard revision 0012 requires the exact events_task_report_outcome index.")


def require_backfill_index(connection):
    definition = index_definition(connection, "events", "events_backfill_key", unique=True)
    if connection.dialect.name == "sqlite":
        # The original installer used a multi-line statement.
        definition = " ".join((definition or "").split())
        expected = "CREATE UNIQUE INDEX events_backfill_key ON events (task_id, actor, backfill_key) WHERE backfill"
    else:
        expected = "btree (task_id, actor, backfill_key) WHERE backfill"
    if definition != expected:
        raise ValueError("Taskboard revision 0013 requires the exact events_backfill_key index.")


def require_worker_start_index(connection):
    definition = index_definition(connection, "events", "events_task_worker_start")
    if connection.dialect.name == "sqlite":
        expected = (
            "CREATE INDEX events_task_worker_start ON events (task_id, id) WHERE "
            "CASE WHEN action = 'log' THEN json_extract(context, '$.audit.action') = 'worker-start' ELSE FALSE END"
        )
    else:
        expected = (
            "btree (task_id, id) WHERE CASE WHEN (action = 'log'::text) THEN "
            "(((context)::jsonb #>> '{audit,action}'::text[]) = 'worker-start'::text) ELSE false END"
        )
    if " ".join((definition or "").split()) != expected:
        raise ValueError("Taskboard revision 0014 requires the exact events_task_worker_start index.")


def require_goal_evidence_indexes(connection):
    if connection.dialect.name == "sqlite":
        occurrence = (
            "CREATE INDEX events_goal_occurrence ON events "
            "(task_id, actor, json_extract(context, '$.goal_occurrence'), id) "
            "WHERE action = 'log' AND json_extract(context, '$.goal_occurrence') IS NOT NULL"
        )
        assessment = (
            "CREATE INDEX events_goal_assessment ON events "
            "(task_id, actor, RTRIM(REPLACE(at, '+00:00', ''), 'Z') DESC, id DESC) "
            "WHERE action = 'log' AND json_type(context, '$.goal_assessment') = 'object'"
        )
    else:
        occurrence = (
            "btree (task_id, actor, (((context)::jsonb #>> '{goal_occurrence}'::text[])), id) "
            "WHERE ((action = 'log'::text) AND (((context)::jsonb #>> '{goal_occurrence}'::text[]) IS NOT NULL))"
        )
        assessment = (
            "btree (task_id, actor, rtrim(replace(at, '+00:00'::text, ''::text), 'Z'::text) DESC, id DESC) "
            "WHERE ((action = 'log'::text) AND ( CASE jsonb_typeof(((context)::jsonb #> '{goal_assessment}'::text[])) "
            "WHEN 'string'::text THEN 'text'::text ELSE jsonb_typeof(((context)::jsonb #> '{goal_assessment}'::text[])) "
            "END = 'object'::text))"
        )
    for name, expected in (("events_goal_occurrence", occurrence), ("events_goal_assessment", assessment)):
        definition = index_definition(connection, "events", name)
        if " ".join((definition or "").split()) != expected:
            raise ValueError(f"Taskboard revision 0015 requires the exact {name} index.")


def require_core_indexes(connection):
    for table, name, columns in (
        ("task_tags", "task_tags_by_tag", "tag, task_id"),
        ("worker_runs", "worker_runs_task", "task_id, id"),
        ("peer_asks", "peer_asks_source", "source_task_id, task_id"),
    ):
        prefix = f"CREATE INDEX {name} ON {table}" if connection.dialect.name == "sqlite" else "btree"
        definition = index_definition(connection, table, name)
        if " ".join((definition or "").split()) != f"{prefix} ({columns})":
            raise ValueError(f"Taskboard revision 0016 requires the exact {name} index.")


def require_tasknote_snapshots(connection):
    catalog = inspect(connection)
    table = "tasknote_snapshots"
    if catalog.has_table(table):
        columns = catalog.get_columns(table)
        keys = catalog.get_foreign_keys(table)
        id_type = "BIGINT" if connection.dialect.name == "postgresql" else "INTEGER"
        if ([(c["name"], str(c["type"])) for c in columns] == [("task_id", id_type), ("digest", "TEXT")]
                and not columns[1]["nullable"]
                and catalog.get_pk_constraint(table)["constrained_columns"] == ["task_id"]
                and len(keys) == 1 and keys[0]["constrained_columns"] == ["task_id"]
                and keys[0]["referred_table"] == "tasks" and keys[0]["referred_columns"] == ["id"]):
            # Different PostgreSQL schemas can each have a table named tasks.
            if connection.dialect.name != "postgresql" or connection.exec_driver_sql(
                "SELECT confrelid = 'tasks'::regclass FROM pg_catalog.pg_constraint "
                "WHERE conrelid = 'tasknote_snapshots'::regclass AND contype = 'f'"
            ).scalar_one():
                return
    raise ValueError("Taskboard revision 0017 requires the tasknote_snapshots table, digest and task reference.")


def require_attention_indexes(connection):
    for name, columns, unique in (
        ("attention_recipient", "recipient, id", False),
        ("attention_request_key", "task_id, sender, request_key", True),
    ):
        prefix = "btree"
        if connection.dialect.name == "sqlite":
            kind = "UNIQUE INDEX" if unique else "INDEX"
            prefix = f"CREATE {kind} {name} ON attention_requests"
        definition = index_definition(connection, "attention_requests", name, unique=unique)
        if " ".join((definition or "").split()) != f"{prefix} ({columns})":
            raise ValueError(f"Taskboard revision 0018 requires the exact {name} index.")
    columns = inspect(connection).get_columns("attention_requests")
    if not any(c["name"] == "request_key" and c["nullable"] and str(c["type"]) == "TEXT" for c in columns):
        raise ValueError("Taskboard revision 0018 requires a nullable text request_key.")
    required = {"id", "task_id", "sender", "recipient", "reason", "links", "raised_at", "handled_at",
                "answer", "question", "canceled_at", "remind_on", "unblocks_task_id", "intent", "resolved_by"}
    if missing := required - {column["name"] for column in columns}:
        raise ValueError(f"Taskboard revision 0018 requires attention_requests.{min(missing)}.")


def require_wait_index(connection):
    definition = index_definition(connection, "attention_wait_links", "attention_wait_event")
    expected = ("CREATE INDEX attention_wait_event ON attention_wait_links (event_id)"
                if connection.dialect.name == "sqlite" else "btree (event_id)")
    if " ".join((definition or "").split()) != expected:
        raise ValueError("Taskboard requires the exact attention_wait_event index.")


def require_wait_links(connection):
    table = "attention_wait_links"
    catalog = inspect(connection)
    if catalog.has_table(table):
        columns = catalog.get_columns(table)
        names = ["request_id", "event_id", "ready_event_id", "started_event_id"]
        id_type = "BIGINT" if connection.dialect.name == "postgresql" else "INTEGER"
        keys = catalog.get_foreign_keys(table)
        references = {(tuple(k["constrained_columns"]), k["referred_table"], tuple(k["referred_columns"]))
                      for k in keys if k["referred_schema"] in (None, catalog.default_schema_name)}
        if ([c["name"] for c in columns] == names and all(str(c["type"]) == id_type for c in columns)
                and [c["nullable"] for c in columns[1:]] == [False, True, True]
                and catalog.get_pk_constraint(table)["constrained_columns"] == ["request_id"]
                and len(keys) == 4 and references == {
                    ((name,), "attention_requests" if name == "request_id" else "events", ("id",))
                    for name in names
                }):
            if columns[2]["default"] is not None:
                raise ValueError("Taskboard revision 0019 requires ready_event_id without a default.")
            require_wait_index(connection)
            return
    raise ValueError("Taskboard revision 0019 requires attention_wait_links with request and event references.")


def require_release_watches(connection):
    catalog = inspect(connection)
    table = "github_release_watches"
    pair = ["task_id", "source_id"]
    required = {*pair, "condition", "action", "generation", "last_event_id", "contains_change", "created_at"}
    if catalog.has_table(table):
        columns = catalog.get_columns(table)
        if ({column["name"] for column in columns} == required
                and {column["name"] for column in columns if column["nullable"]} == {"last_event_id"}
                and catalog.get_pk_constraint(table)["constrained_columns"] == [*pair, "condition"]
                and not catalog.get_unique_constraints(table)
                and not any(index["unique"] for index in catalog.get_indexes(table))
                and any(key["constrained_columns"] == pair and key["referred_table"] == "task_sources"
                        and key["referred_columns"] == pair and key["options"].get("ondelete") == "CASCADE"
                        for key in catalog.get_foreign_keys(table))):
            return
    raise ValueError("Taskboard revision 0020_release_watches requires github_release_watches linked to task_sources.")


def recognize_through_snapshots(connection, recorded, *, contributions=False):
    recognized = recognized_revision(connection)
    if recorded in (EVENTS_TASK_CURRENT, TASKS_DRI, RELATIONSHIP_KINDS, EVENTS_ACTION, REVIEW_RECIPIENT, EVENTS_TASK, REPORT_INDEXES, BACKFILL_KEY, WORKER_START, GOAL_EVIDENCE, CORE_INDEXES, TASKNOTE_SNAPSHOTS) and recognized == WATCHED_FYI:
        require_current_events_index(connection)
        recognized = EVENTS_TASK_CURRENT
    if recorded in (TASKS_DRI, RELATIONSHIP_KINDS, EVENTS_ACTION, REVIEW_RECIPIENT, EVENTS_TASK, REPORT_INDEXES, BACKFILL_KEY, WORKER_START, GOAL_EVIDENCE, CORE_INDEXES, TASKNOTE_SNAPSHOTS) and recognized == EVENTS_TASK_CURRENT:
        require_tasks_dri_index(connection)
        recognized = TASKS_DRI
    if recorded in (RELATIONSHIP_KINDS, EVENTS_ACTION, REVIEW_RECIPIENT, EVENTS_TASK, REPORT_INDEXES, BACKFILL_KEY, WORKER_START, GOAL_EVIDENCE, CORE_INDEXES, TASKNOTE_SNAPSHOTS) and recognized == TASKS_DRI:
        require_relationship_kinds(connection, contributions=contributions)
        recognized = RELATIONSHIP_KINDS
    if recorded in (EVENTS_ACTION, REVIEW_RECIPIENT, EVENTS_TASK, REPORT_INDEXES, BACKFILL_KEY, WORKER_START, GOAL_EVIDENCE, CORE_INDEXES, TASKNOTE_SNAPSHOTS) and recognized == RELATIONSHIP_KINDS:
        require_events_action_index(connection)
        recognized = EVENTS_ACTION
    if recorded in (REVIEW_RECIPIENT, EVENTS_TASK, REPORT_INDEXES, BACKFILL_KEY, WORKER_START, GOAL_EVIDENCE, CORE_INDEXES, TASKNOTE_SNAPSHOTS) and recognized == EVENTS_ACTION:
        require_review_recipient_index(connection)
        recognized = REVIEW_RECIPIENT
    if recorded in (EVENTS_TASK, REPORT_INDEXES, BACKFILL_KEY, WORKER_START, GOAL_EVIDENCE, CORE_INDEXES, TASKNOTE_SNAPSHOTS) and recognized == REVIEW_RECIPIENT:
        require_events_task_index(connection)
        recognized = EVENTS_TASK
    if recorded in (REPORT_INDEXES, BACKFILL_KEY, WORKER_START, GOAL_EVIDENCE, CORE_INDEXES, TASKNOTE_SNAPSHOTS) and recognized == EVENTS_TASK:
        require_report_indexes(connection)
        recognized = REPORT_INDEXES
    if recorded in (BACKFILL_KEY, WORKER_START, GOAL_EVIDENCE, CORE_INDEXES, TASKNOTE_SNAPSHOTS) and recognized == REPORT_INDEXES:
        require_backfill_index(connection)
        recognized = BACKFILL_KEY
    if recorded in (WORKER_START, GOAL_EVIDENCE, CORE_INDEXES, TASKNOTE_SNAPSHOTS) and recognized == BACKFILL_KEY:
        require_worker_start_index(connection)
        recognized = WORKER_START
    if recorded in (GOAL_EVIDENCE, CORE_INDEXES, TASKNOTE_SNAPSHOTS) and recognized == WORKER_START:
        require_goal_evidence_indexes(connection)
        recognized = GOAL_EVIDENCE
    if recorded in (CORE_INDEXES, TASKNOTE_SNAPSHOTS) and recognized == GOAL_EVIDENCE:
        require_core_indexes(connection)
        recognized = CORE_INDEXES
    if recorded == TASKNOTE_SNAPSHOTS and recognized == CORE_INDEXES:
        require_tasknote_snapshots(connection)
        recognized = TASKNOTE_SNAPSHOTS
    return recognized


def schema_report(connection, config, recorded):
    has_attention = recorded in (ATTENTION_INDEXES, *WAIT_LINK_REVISIONS)
    predecessor = TASKNOTE_SNAPSHOTS if has_attention else recorded
    recognized = recognize_through_snapshots(connection, predecessor, contributions=recorded == GOAL_RELATIONSHIPS)
    if has_attention and recognized == TASKNOTE_SNAPSHOTS:
        require_attention_indexes(connection)
        recognized = ATTENTION_INDEXES
        if recorded in WAIT_LINK_REVISIONS:
            require_wait_links(connection)
            recognized = ATTENTION_WAIT_LINKS
        if recorded in (RELEASE_WATCHES, *REFERENCE_REVISIONS):
            require_release_watches(connection)
            recognized = recorded
        if recorded == GOAL_RELATIONSHIPS:
            require_goal_relationships(connection)
            recognized = GOAL_RELATIONSHIPS
    return {
        "recorded_revision": recorded,
        "recognized_revision": recognized,
        # Retain serving revisions until an explicit upgrade.
        "target_revision": (recorded if recorded in WAIT_LINK_REVISIONS
                            else ScriptDirectory.from_config(config).get_current_head()),
    }


def goal_receipt_layout(connection, recorded, *, upgrade, seed=False):
    storage = goal_wake_receipts
    width = (storage.sqlite_layout(connection) if connection.dialect.name == "sqlite"
             else storage.postgres_layout(connection))
    if width == 0 and not seed:
        # Both sides of the first receipt release used 0005 with otherwise identical catalogs.
        earlier = THROUGH_WATCHED_FYI[1:-1]
        if (recorded not in (None, *earlier) or recognized_revision(connection) not in earlier
                or inspect(connection).has_index("events", "events_task_current")):
            raise ValueError("Missing goal_wake_receipts. Cannot establish pre-receipt provenance. "
                             "Restore a verified backup before migration or import.")
    if width < 2 and not upgrade:
        raise ValueError("Incomplete goal_wake_receipts storage. Run a schema upgrade.")
    return width


def missing_cues(connection, recorded, *, upgrade, seed=False):
    missing = cue_storage.validate(connection)
    if not missing:
        return missing
    if not seed or len(missing) != len(cue_storage.TABLES):
        # Pauses first shipped within 0004, acknowledgments within 0005.
        # Neither an ambiguous stamp nor the other table proves safe absence.
        observed = recognized_revision(connection)
        for name in missing:
            earlier = THROUGH_WATCHED_FYI[1:-2] if name == "cue_pauses" else THROUGH_WATCHED_FYI[1:-1]
            if (recorded not in (None, *earlier) or observed not in earlier
                    or inspect(connection).has_index("events", "events_task_current")):
                raise ValueError(f"Missing {name}. Cannot establish pre-cue provenance. Restore a verified backup.")
    if not upgrade:
        raise ValueError(f"Incomplete {missing[0]} storage. Run a schema upgrade.")
    return missing


def missing_watcher_health(connection, recorded, *, upgrade, seed=False):
    if watcher_health.present(connection):
        return False
    if not seed:
        # Both the last pre-health release and the first writer recorded 0004.
        earlier = (PROFILE_BASELINE, PROFILE_SHORT_ROLE, RECURRING_REVIEW_TICKETS)
        if (recorded not in (None, *earlier) or recognized_revision(connection) not in earlier
                or inspect(connection).has_index("events", "events_task_current")
                or inspect(connection).has_table("cue_pauses")):
            raise ValueError("Missing watcher_health. Cannot prove pre-0004 history. Restore a verified backup.")
    if not upgrade:
        raise ValueError("Missing watcher_health. Run a schema upgrade.")
    return True


def missing_handoffs(connection, recorded, *, upgrade, seed=False):
    if review_clock_handoffs.present(connection, seed=seed):
        return False
    if not seed:
        # The last release without handoffs and the first writer both stamped
        # 0005 and had identical catalogs apart from the handoff table.
        earlier = THROUGH_WATCHED_FYI[1:-1]
        if (recorded not in (None, *earlier) or recognized_revision(connection) not in earlier
                or inspect(connection).has_index("events", "events_task_current")):
            raise ValueError("Missing review_clock_handoffs. Cannot prove pre-handoff history. Restore a verified backup.")
    if not upgrade:
        raise ValueError("Missing review_clock_handoffs. Run a schema upgrade.")
    return True


def compatible_revision(recorded, recognized):
    # Legacy startup installed recurring review tables before advancing 0002.
    return (recorded is None or recorded == recognized
            or (recorded == PROFILE_SHORT_ROLE and recognized == RECURRING_REVIEW_TICKETS))


def missing_postboards(connection, recorded, *, upgrade, seed=False):
    if postboard_storage.present(connection):
        return False
    # The first postboard writer and its predecessor both recorded 0005.
    if not seed:
        observed = recognized_revision(connection)
        if (observed not in THROUGH_WATCHED_FYI[1:-1] or not compatible_revision(recorded, observed)
                or inspect(connection).has_index("events", "events_task_current")):
            raise ValueError("Missing dri_postboards history. Cannot prove a pre-postboard ledger.")
    if not upgrade:
        raise ValueError("Missing dri_postboards. Run a schema upgrade.")
    return True


def missing_review_imports(connection, recorded, *, upgrade, seed=False):
    if review_imports.present(connection):
        return False
    if not seed:
        # Both sides of the first mapping writer recorded 0005.
        observed = recognized_revision(connection)
        if (observed not in THROUGH_WATCHED_FYI[1:-1] or not compatible_revision(recorded, observed)
                or inspect(connection).has_index("events", "events_task_current")):
            raise ValueError("Missing goal_recurring_review_imports. Restore a verified backup.")
    if not upgrade:
        raise ValueError("Missing goal_recurring_review_imports. Run a schema upgrade.")
    return True


def missing_interval_history(connection, recorded, *, upgrade, seed=False):
    if interval_history.present(connection):
        return False
    if not seed:
        # Both sides of the first interval history writer recorded 0005.
        # A cutoff also proves the writer has already edited a clock.
        earlier = THROUGH_WATCHED_FYI[1:-1]
        observed = recognized_revision(connection)
        if (observed not in earlier or not compatible_revision(recorded, observed)
                or inspect(connection).has_index("events", "events_task_current")
                or connection.execute(text(
                    "SELECT 1 FROM board_settings WHERE key LIKE 'goal-review-interval-cutoff:%' LIMIT 1"
                )).first()):
            raise ValueError("Missing goal_interval_review_history. Cannot prove pre-history layout. Restore a verified backup.")
    if not upgrade:
        raise ValueError("Missing goal_interval_review_history. Run a schema upgrade.")
    return True


def revision_report(connection, *, upgrade_preflight=False, exhaustive=True):
    reminder_layout.require(connection)
    browser_push.layout(connection.connection.driver_connection)
    attachment_storage.check(connection.connection.driver_connection)
    ticket_watches.layout(connection)
    watch_index_missing(connection, allow_missing=upgrade_preflight)
    checklist.layout(connection, allow_legacy=upgrade_preflight)
    worker_runs.layout(connection, allow_legacy=upgrade_preflight)
    notification_preferences.require(connection)
    missing_wake_subscriptions(connection)
    rollout_storage.require(connection)
    config, recorded = migration_receipt(connection)
    check_relationship_pair(connection, recorded, upgrade=upgrade_preflight)
    check_project_number(connection, preparing=upgrade_preflight, legacy=recorded is None)
    source_storage.require(connection)
    source_storage.missing_intake(connection)
    field_receipts.missing(connection, exhaustive=exhaustive)
    fyi_history.missing(connection, tagged_required=recorded in (REQUEST_TAGS, TICKET_CREATES, SUMMARY_OWNER, REQUESTER_REVIEWS, DROP_CREATE_RECEIPTS, SECONDARY_STORES, LEGACY_CREATES),
                        exhaustive=exhaustive)
    reference_storage.layout(connection)
    goal_receipt_layout(connection, recorded, upgrade=upgrade_preflight)
    goal_idle_offers.layout(connection, upgrade=upgrade_preflight)
    missing_ledger_indexes(
        connection, goal_work=needs_goal_work_lookup(connection, recorded), allow_missing=upgrade_preflight,
    )
    missing_cues(connection, recorded, upgrade=upgrade_preflight)
    missing_watcher_health(connection, recorded, upgrade=upgrade_preflight)
    goal_review_times.missing(connection)
    missing_handoffs(connection, recorded, upgrade=upgrade_preflight)
    missing_interval_history(connection, recorded, upgrade=upgrade_preflight)
    missing_review_imports(connection, recorded, upgrade=upgrade_preflight)
    missing_postboards(connection, recorded, upgrade=upgrade_preflight)
    presence_storage.missing(connection)
    if not assignee_watches.present(connection):
        raise ValueError(assignee_watches.MISSING)
    return config, schema_report(connection, config, recorded)


@contextmanager
def migration(engine, *, history=None, member_schema=None, apply=False, prepare=None, timing=None, snapshot_import=False, explicit_upgrade=False, app_from=None, automatic=False,
              attachments=False, push_enabled=False):
    with timing.connection(engine) if timing is not None else engine.connect() as connection:
        if member_schema is not None:
            from taskboard_server import known_history
            driver = connection.connection.driver_connection
            original_members = known_history.require(driver, member_schema)
        if history is not None:
            history.check(connection, "before")
        # Check before persistent WAL changes and re-read after acquiring the ledger lock.
        assignee_watches.present(connection)
        if prepare is not None and connection.dialect.name == "sqlite":
            enable_sqlite_wal(connection, explicit_upgrade=explicit_upgrade)
        prepare_connection(connection, timing=timing)
        if history is not None:
            history.check(connection, "locked")
        if member_schema is not None:
            known_history.need(known_history.require(driver, member_schema, locked=True) == original_members)
        reminder_layout.require(connection)
        require_goal_watch_columns(connection)
        install_subscriptions = missing_wake_subscriptions(connection)
        ticket_fields = ticket_watches.layout(connection, allow_missing=True)
        install_assignees = not assignee_watches.present(connection)
        push_width = browser_push.layout(connection.connection.driver_connection)
        has_attachments = attachment_storage.check(connection.connection.driver_connection)
        config, current = migration_receipt(connection)
        if app_from is not None:
            if not (apply and explicit_upgrade and prepare is not None):
                raise ValueError("Application upgrades require service preparation.")
            if current != app_from and not (current is None and app_from == "fresh"
                                            and not inspect(connection).get_table_names()):
                raise ValueError("The application upgrade source changed under the writer lock.")
        pair = check_relationship_pair(connection, current, upgrade=apply)
        check_project_number(connection, preparing=prepare is not None, legacy=current is None)
        if ticket_fields is None and (current is not None or prepare is None):
            raise ValueError(ticket_watches.MISSING)
        install_watch_index = watch_index_missing(connection, allow_missing=explicit_upgrade or current is None)
        initialized = prepare is not None and bootstrap_settings(connection, snapshot_import=snapshot_import)
        new = current is None and prepare is not None and (initialized or checklist.pre_priority(connection))
        width = 0 if new else checklist.layout(connection, allow_legacy=explicit_upgrade and apply)
        runs = 0 if new else worker_runs.layout(connection, allow_legacy=explicit_upgrade and apply)
        notification_preferences.require(connection)
        standalone = (current is None and connection.dialect.name == "sqlite"
                      and rollout_storage.standalone_cli(connection))
        if not new and not standalone:
            rollout_storage.require(connection)
        legacy = current not in WAIT_LINK_REVISIONS
        fresh = current is None and prepare is not None and initial_queue(connection)
        if legacy and not fresh and (current or apply):
            require_queue_table(connection)
            if current is None:
                require_milestones(connection)
                require_tags(connection)
                require_maintenance(connection)
            # Only explicit upgrades may supply an absent predecessor index.
            # A dry run reports the older revision without installing anything.
            has_index = inspect(connection).has_index("merge_candidates", "merge_candidates_latest")
            if has_index:
                require_merge_queue_index(connection)
            require_queue_uniqueness(connection)
            if not has_index and apply and not explicit_upgrade:
                require_merge_queue_index(connection)
        if prepare is not None and not new:
            tables = inspect(connection).get_table_names()
            if not (standalone and owner_grants.pre_registry_seed(connection, tables)):
                owner_grants.require_history(tables)
        wake_width = goal_receipt_layout(connection, current, upgrade=apply,
                                         seed=new or (standalone and prepare is not None))
        cli_seed = (standalone and prepare is not None and not inspect(connection).has_table("task_goals"))
        # Offers predate all revision stamps. An unversioned server may have lost history.
        if ticket_fields is None and not (new or cli_seed):
            raise ValueError(ticket_watches.MISSING)
        offer_width = goal_idle_offers.layout(connection, upgrade=apply, seed=new or cli_seed)
        legacy_work = needs_goal_work_lookup(connection, current, seed=new or cli_seed)
        ledger_indexes = missing_ledger_indexes(
            connection, goal_work=legacy_work, allow_missing=apply, standalone_upgrade=prepare is None,
        )
        cues = missing_cues(connection, current, upgrade=apply, seed=new or cli_seed)
        install_health = missing_watcher_health(connection, current, upgrade=apply, seed=new or cli_seed)
        install_times = goal_review_times.missing(connection, seed=new or cli_seed)
        install_handoffs = missing_handoffs(connection, current, upgrade=apply, seed=new or cli_seed)
        install_interval_history = missing_interval_history(connection, current, upgrade=apply, seed=new or cli_seed)
        install_review_imports = missing_review_imports(connection, current, upgrade=apply, seed=new or cli_seed)
        install_postboards = missing_postboards(connection, current, upgrade=apply, seed=new or cli_seed)
        install_presence = presence_storage.missing(connection, seed=new or cli_seed)
        source_storage.require(connection, fresh=new)
        install_intake = source_storage.missing_intake(connection, seed=new or cli_seed)
        install_fields = field_receipts.missing(
            connection, seed=new or cli_seed, exhaustive=explicit_upgrade or prepare is None or snapshot_import,
        )
        upgrading_requests = apply and current == TASKNOTE_SNAPSHOTS and not snapshot_import
        install_fyi = fyi_history.missing(
            connection, upgrading_requests=upgrading_requests, seed=new or cli_seed, tagged_required=current in (REQUEST_TAGS, TICKET_CREATES, SUMMARY_OWNER, REQUESTER_REVIEWS, DROP_CREATE_RECEIPTS, SECONDARY_STORES, LEGACY_CREATES),
            exhaustive=explicit_upgrade or prepare is None or snapshot_import,
        )
        add_icon = reference_storage.layout(connection, fresh=new)
        if not new and current not in SOURCE_AND_LINK_REVISIONS:
            check_reference_uniqueness(connection)
        bootstrap_writer(connection, initialize=prepare is not None)
        if prepare is not None and current in (SUMMARY_OWNER, REQUESTER_REVIEWS, DROP_CREATE_RECEIPTS, SECONDARY_STORES, LEGACY_CREATES) and not snapshot_import:
            require_startup_registry(connection)
        # Service preparation already installs the key before Goal writes. Standalone
        # PostgreSQL 0008 only alters the existing table and cannot supply a missing key.
        if pair and connection.dialect.name == "postgresql":
            pair = check_relationship_pair(connection, current, upgrade=apply)  # writer row now locked
        if apply and prepare is None and pair:
            connection.exec_driver_sql(pair)
        if apply and runs != len(worker_runs.CURRENT):
            worker_runs.install(connection, runs)
        if prepare is not None:
            # Reject a damaged snapshot table or foreign task reference before preparing the ledger.
            if current in (TASKNOTE_SNAPSHOTS, ATTENTION_INDEXES, *WAIT_LINK_REVISIONS):
                require_tasknote_snapshots(connection)
            if new:
                source_storage.install(connection)
            if install_intake:
                source_storage.install_intake(connection)
            with startup_phase(timing, "prepare"):
                prepare(connection.connection.driver_connection)
                owner_grants.install(connection.connection.driver_connection)
                admin_grants.install(connection.connection.driver_connection)
                publishing_instructions.install(connection.connection.driver_connection)
                review_receipts.install(connection.connection.driver_connection)
            if install_subscriptions:
                connection.exec_driver_sql(WAKE_SUBSCRIPTIONS)
            # Goal subscriptions first shipped independently of revision stamps.
            # Keep service bootstrap empty on first use, before the watcher index.
            connection.exec_driver_sql(postgres_ddl(GOAL_WATCH_SCHEMA) if connection.dialect.name == "postgresql"
                                       else GOAL_WATCH_SCHEMA)
            if install_fields:
                field_receipts.install(connection)
            reference_storage.install(connection, fresh=new, add_icon=add_icon)
            if install_times:
                goal_review_times.install(connection)
        if apply and install_handoffs:
            review_clock_handoffs.install(connection)
        if apply and install_interval_history:
            interval_history.install(connection)
        if apply and install_review_imports:
            review_imports.install(connection)
        if apply and install_postboards:
            postboard_storage.install(connection)
        if apply:
            ticket_watches.install(connection, ticket_fields)
        if apply and install_assignees:
            if not (new or cli_seed):
                assignee_watches.warn_missing()
            connection.exec_driver_sql(assignee_watches.TABLE)
        if apply and install_presence:
            connection.exec_driver_sql(presence_storage.TABLE)
        if apply and ledger_indexes:
            install_ledger_indexes(connection, ledger_indexes)
        if apply and install_watch_index:
            connection.exec_driver_sql(WATCH_INDEX)
        if apply and width != 12:
            checklist.install(connection, width)
        with startup_phase(timing, "revision"):
            report = schema_report(connection, config, current)
            # The historical relationship store is a separate lineage without
            # an Alembic path into the release-watch chain.
            if app_from is not None or (automatic and current != GOAL_RELATIONSHIPS):
                report["target_revision"] = application_head()
            elif apply and explicit_upgrade and current in (ATTENTION_WAIT_LINKS, RELEASE_WATCHES):
                report["target_revision"] = REFERENCE_LOOKUP
            elif apply and explicit_upgrade and current == REFERENCE_LOOKUP:
                # Keep a separate operator step between the two retained revisions.
                report["target_revision"] = WAKE_AUDIT
            elif apply and explicit_upgrade and current == WAKE_AUDIT:
                report["target_revision"] = RELEASE_LOOKUP
            elif apply and explicit_upgrade and current == RELEASE_LOOKUP:
                report["target_revision"] = REQUEST_TAGS
            elif apply and explicit_upgrade and current == REQUEST_TAGS:
                report["target_revision"] = TICKET_CREATES
            elif apply and explicit_upgrade and current == TICKET_CREATES:
                report["target_revision"] = SUMMARY_OWNER
            elif apply and explicit_upgrade and current == SUMMARY_OWNER:
                report["target_revision"] = REQUESTER_REVIEWS
            elif apply and explicit_upgrade and current in (REQUESTER_REVIEWS, DROP_CREATE_RECEIPTS, SECONDARY_STORES):
                # Never stop between the historical drop and receipt restoration.
                report["target_revision"] = LEGACY_CREATES
            baseline = report["recognized_revision"]
            target = report["target_revision"]
            if not compatible_revision(current, baseline):
                raise ValueError("The recorded Taskboard revision does not match the recognized schema.")
        if not apply:
            yield connection, report
            return

        # Alembic's context and op proxies are shared by concurrent tenant initializations.
        with startup_phase(timing, "alembic"), _ALEMBIC_COMMAND_LOCK:
            if fresh:
                install_milestones(connection)
                install_tags(connection)
                install_maintenance(connection)
            if legacy:
                install_merge_queue(connection, fresh=fresh)
            if current in THROUGH_WATCHED_FYI:
                install_retirements(connection)
                check_reminders(connection, install=True)
                check_rechecks(connection, install=True)
            if current is None:
                command.stamp(config, baseline)
            if install_fyi:
                # Fresh or verified first service only. The parent must exist
                # before the private history and before 0024 adds paired tags.
                command.upgrade(config, ATTENTION_INDEXES)
                fyi_history.install(connection)
            if upgrading_requests:
                command.upgrade(config, ATTENTION_INDEXES)
                fyi_history.missing(connection, exhaustive=True)
            if (current or baseline) != target:
                # 0028 is published and drops the table. Carry its rows across
                # that step inside this same transaction, including app-upgrade.
                preserve = (target == LEGACY_CREATES and current not in (DROP_CREATE_RECEIPTS, SECONDARY_STORES)
                            and inspect(connection).has_table(ticket_receipts.TABLE))
                if preserve:
                    ticket_receipts.require(connection)
                    columns = "actor, key_digest, payload_digest, task_id, ticket_key, receipt"
                    connection.exec_driver_sql(f"CREATE TEMP TABLE upgrade_creates AS SELECT {columns} FROM ticket_create_receipts")
                command.upgrade(config, target)
                if preserve:
                    connection.exec_driver_sql(f"INSERT INTO ticket_create_receipts ({columns}) SELECT {columns} FROM upgrade_creates")
                    connection.exec_driver_sql("DROP TABLE upgrade_creates")
            if legacy:
                require_merge_queue_index(connection)
        if (app_from is not None or (automatic and current != target)) and migration_receipt(connection)[1] != target:
            raise ValueError("The application upgrade did not reach the core migration head.")
        # Rollout checks reference attention_requests from revision 0018.
        if new or standalone:
            rollout_storage.install(connection)
        goal_wake_receipts.install(connection, wake_width)
        goal_idle_offers.install(connection, offer_width)
        cue_storage.install(connection, cues)
        if install_health:
            watcher_health.install(connection)
        if push_enabled:
            browser_push.install(connection.connection.driver_connection, push_width)
        if attachments and not has_attachments:
            attachment_storage.install(connection.connection.driver_connection)
        # SQLite 0008 replaces the table. Check the final key before finish or snapshot copy.
        check_relationship_pair(connection, target)
        check_project_number(connection)
        yield connection, {**report, "applied_revision": target}
        with startup_phase(timing, "commit"):
            connection.commit()
        if timing is not None:
            timing.finish_write()


def migrate(engine, *, apply=False):
    with migration(engine, apply=apply, explicit_upgrade=apply) as (_, report):
        return report


def migrate_extension(engine, name, scripts, *, apply=False):
    """Check or apply one trusted extension revision chain under the ledger lock."""
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", name):
        raise ValueError("Use a lowercase extension name of up to 32 letters, digits and underscores.")
    scripts = scripts.resolve()
    if scripts == Path(__file__).with_name("migrations").resolve() or not (scripts / "env.py").is_file():
        raise ValueError("Select an extension Alembic directory with its own env.py.")
    version_table = f"taskboard_ext_{name}_rev"
    with migration(engine) as (connection, core):
        if core["recorded_revision"] != core["target_revision"]:
            raise ValueError("Upgrade the Taskboard core ledger before migrating an extension.")
        config = migration_config(connection, scripts, version_table)
        directory = ScriptDirectory.from_config(config)
        target = directory.get_current_head()
        if target is None:
            raise ValueError("The extension has no schema revisions.")
        current = MigrationContext.configure(connection, opts={"version_table": version_table}).get_current_revision()
        if current is not None:
            directory.get_revision(current)
        report = {"extension": name, "recorded_revision": current, "target_revision": target}
        if not apply:
            return report

        if current != target:
            with _ALEMBIC_COMMAND_LOCK:
                command.upgrade(config, target)
            saved = MigrationContext.configure(connection, opts={"version_table": version_table}).get_current_revision()
            if saved != target:
                raise ValueError("The extension migration did not record its target revision.")
        connection.commit()
        return {**report, "applied_revision": target}


def prepare_and_upgrade(engine, prepare, *, history=None, member_schema=None, finish=None, verify=None, timing=None, snapshot_import=False,
                        fixed_server_import=False,
                        explicit_upgrade=False, app_from=None, automatic=False, attachments=False, push_enabled=False):
    try:
        with migration(engine, apply=True, prepare=prepare, timing=timing, member_schema=member_schema, history=history,
                       snapshot_import=snapshot_import, explicit_upgrade=explicit_upgrade, app_from=app_from, automatic=automatic,
                       attachments=attachments, push_enabled=push_enabled) as (connection, report):
            if snapshot_import and fixed_server_import:
                from taskboard_server.migrations import personal_import

                personal_import.prepare(connection)
            result = finish(connection.connection.driver_connection) if finish is not None else None
            if snapshot_import and fixed_server_import:
                personal_import.require_empty(connection)
            return verify(connection) if verify is not None else result
    except SQLAlchemyError as error:
        underlying = getattr(error, "orig", error)
        if engine.dialect.name == "postgresql" and postgres_disconnected(underlying):
            raise PostgresUnavailable("PostgreSQL disconnected during Taskboard schema preparation.") from None
        raise ValueError(f"Taskboard schema migration failed ({type(underlying).__name__}).") from None
    finally:
        engine.dispose()


def require_sender_schema(ledger):
    """Check the enrolled SQLite ledger before starting ticks or delivery."""
    engine = sqlite_engine(ledger, readonly=True)
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("BEGIN")
            _, report = revision_report(connection, exhaustive=False)
            if report["recorded_revision"] != application_head():
                raise ValueError("Complete the application upgrade before starting the sender.")
    except SQLAlchemyError as error:
        raise ValueError("Cannot verify the sender ledger.") from error
    finally:
        engine.dispose()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    ledger = parser.add_mutually_exclusive_group(required=True)
    ledger.add_argument("--db", type=Path, help="Path to an existing SQLite ledger.")
    ledger.add_argument("--postgres", action="store_true", help="Use TASKS_POSTGRES_DSN.")
    parser.add_argument("--config", type=Path, help="Use the shared server TOML and serving environment.")
    parser.add_argument("--portal-reader", action="store_true",
                        help="Match a portal reader. Without --config, require SQLite and the WebSocket extra.")
    parser.add_argument("--extension", help="Name of a single schema extension.")
    parser.add_argument("--extension-scripts", type=Path, help="Path to the extension's Alembic directory.")
    parser.add_argument("--app-from", help="Apply all pending service revisions from this locked revision or fresh.")
    parser.add_argument("operation", choices=("check", "upgrade", "app-upgrade"))
    args = parser.parse_args(argv)
    if args.operation == "app-upgrade" and not (args.config or args.portal_reader):
        parser.error("Use the staged service configuration for app-upgrade.")
    if args.app_from is not None and (not args.app_from or args.operation != "app-upgrade"):
        parser.error("--app-from requires app-upgrade.")
    if (args.extension is None) != (args.extension_scripts is None):
        parser.error("--extension and --extension-scripts must be supplied together.")
    portal_without_toml = args.portal_reader and args.config is None
    if (args.config is not None or args.portal_reader) and args.extension is not None:
        parser.error("Apply configured service preparation separately from extension migrations.")
    if portal_without_toml and args.postgres:
        parser.error("--portal-reader requires --config for PostgreSQL.")
    if portal_without_toml and os.environ.get("TASKS_SERVER_CONFIG"):
        parser.error("Pass the serving TOML with --config when TASKS_SERVER_CONFIG is set.")
    try:
        dsn = None
        path = None
        if args.postgres:
            dsn = os.environ.get("TASKS_POSTGRES_DSN")
            if not dsn:
                raise ValueError("Set TASKS_POSTGRES_DSN in the operator environment.")
        else:
            path = args.db.expanduser().resolve()

        from taskboard_server.scheduled_work import ownership

        # Exclude planned SQLite servers across preflight, DDL and final validation.
        # The host still has to drain older processes without this lock.
        guard = ownership(path, "process") if path and args.operation != "check" else nullcontext()
        with guard:
            if args.config is not None or portal_without_toml:
                from tasks_service import serve

                def service_schema(operation, **options):
                    return serve(path, "127.0.0.1", 0, local_readonly=False, portal_reader=args.portal_reader,
                                 websocket_revisions=portal_without_toml, postgres_dsn=dsn,
                                 server_config=args.config, schema_operation=operation,
                                 **options)

                # SQLite service preparation can initialize a ledger. Verify the existing
                # portal and its board bindings read-only before opening a writer.
                if args.operation == "app-upgrade":
                    if args.app_from == "fresh" and not portal_without_toml:
                        report = service_schema("upgrade", app_from="fresh")
                    else:
                        before = service_schema("check-upgrade")["recorded_revision"]
                        if not before or args.app_from not in (None, before):
                            raise ValueError("Verify the application upgrade source revision.")
                        if before == application_head():
                            report = {**service_schema("check"), "applied_revision": before}
                        else:
                            report = service_schema("upgrade", app_from=before)
                else:
                    if portal_without_toml and args.operation == "upgrade":
                        service_schema("check-upgrade")
                    report = service_schema(args.operation)
            else:
                engine = postgres_engine(dsn) if dsn else sqlite_engine(path)
                try:
                    apply = args.operation == "upgrade"
                    report = (migrate_extension(engine, args.extension, args.extension_scripts, apply=apply)
                              if args.extension is not None else migrate(engine, apply=apply))
                finally:
                    engine.dispose()
    except SQLAlchemyError as error:
        underlying = getattr(error, "orig", error)
        parser.exit(1, f"Taskboard schema migration failed ({type(underlying).__name__}).\n")
    except ModuleNotFoundError:
        parser.exit(1, "Install the Taskboard PostgreSQL extra.\n")
    except (CommandError, OSError, RuntimeError, ValueError) as error:
        message = str(error)
        if portal_without_toml:
            from taskboard_server import startup_schema

            message = message.replace(startup_schema.UPGRADE, "Stop and verify the SQLite path and serving environment.")
        parser.exit(1, f"Taskboard schema migration: {message}\n")

    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
