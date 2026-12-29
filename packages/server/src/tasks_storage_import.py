"""Copy a closed SQLite board snapshot into an empty PostgreSQL board."""

from itertools import zip_longest
import sqlite3

from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from taskboard_server import external_agents, github_wait_watcher, goal_work, personal_agents, storage_schema, wake_reports
from taskboard_server.migrate import (
    check_project_number, check_relationship_pair, REFERENCE_REVISIONS, AUDIT_REVISIONS, RELEASE_LOOKUP, REQUEST_TAGS, TICKET_CREATES, SUMMARY_OWNER, REQUESTER_REVIEWS, DROP_CREATE_RECEIPTS, SECONDARY_STORES, LEGACY_CREATES, SQLITE_RELEASE_LOOKUP,
    SQLITE_WAKE_AUDIT, SQLITE_REFERENCE_CONFLICT, SQLITE_REFERENCE_LOOKUP,
    missing_wake_subscriptions, require_goal_watch_columns, watch_index_missing, goal_receipt_layout, missing_ledger_indexes, missing_cues, missing_handoffs, missing_interval_history, missing_postboards, missing_review_imports, IMPORT_REVISIONS, SOURCE_AND_LINK_REVISIONS, RELEASE_WATCHES, RETIREMENT_EVENT, THROUGH_WATCHED_FYI, require_source_and_link_tables,
)
from taskboard_server.migrations import secondary_stores, reminder_layout, assignee_watches, attachment_storage, checklist, decision_reminders, field_receipts, fyi_history, goal_idle_offers, goal_review_times, notification_preferences, owner_grants, presence_storage, reference_storage, rollout_storage, source_storage, requester_reviews, summary_owner, ticket_receipts, ticket_watches, worker_runs
from taskboard_server.migrations.task_tags import require_sqlite_tags
from taskboard_server.migrations.project_maintenance import require_sqlite_maintenance
from taskboard_server.migrations.milestones import require_sqlite_milestones
from taskboard_server.migrations.ask_rechecks import require_sqlite_rechecks
from taskboard_server.migrations.merge_queue import require_snapshot_queue
from taskboard_server.migrations.settings import require_sqlite_settings
from tasks_goal_review_receipts import upgrade as upgrade_goal_review_receipts
from tasks_goals import migrate_goal_tickets
from tasks_knowledge import migrate_records
from tasks_oidc_members import bind_issuer
import tasks_projects as projects
from tasks_service import prepare_postgres
from tasks_storage import Postgres, SCHEMA_REVISION_TABLE


# Parents precede their dependents. Operator and ledger settings are data too.
TABLES = (
    *secondary_stores.TABLES,
    "projects", "project_ring1", "project_ring1_members", "project_dri_removals", "board_settings", "tasks",
    ticket_receipts.TABLE, "task_project_aliases", "events", "activity_deletions", "ticket_field_receipts", "task_steps", "milestones",
    "decision_answer_tracking", "decision_answer_corrections",
    "task_tags", "tasknote_snapshots", "sources", "source_deliveries", "task_sources", "github_release_watches",
    "task_references", "task_relationships", "task_link_exclusions", "task_watches", "goal_watches", "assignee_watches",
    "worker_runs", "peer_asks", "recurring_definitions",
    "recurring_occurrences", "recurring_review_tickets", "recurring_review_runs", "recurring_review_retirements",
    "project_maintenance", "release_batches", "release_events",
    "release_tasks", "release_changelogs", "merge_candidates", "board_principals", "project_admin_grants", "project_owner_grants", "personal_agent_instructions", "local_dris", "external_agent_enrollments",
    "board_assignee_imports", "board_project_goals", "board_standing_goals", "board_goal_milestones", "task_goals",
    "github_wait_watcher_scopes", "github_wait_watcher_receipts",
    "goal_review_times", "cue_pauses", "stalled_cue_acknowledgments",
    "goal_outcomes", "goal_outcome_work", "goal_outcome_schedules", "goal_outcome_runs", "goal_review_receipts",
    "goal_recurring_review_imports", "review_clock_handoffs",
    "oidc_members", "audit_events",
    "github_source_status", "github_pull_conflicts", "github_ci_evidence", "extension_deliveries", "extension_notifications",
    "github_pending_merge_notifications",
    "stamp_review_health", "extension_health",
    "provider_collection_cursors", "provider_collection_attempts",
    "github_webhook_deliveries", "github_webhook_refresh",
    "intake_errors", "attention_requests", "attention_fyi_revisions", "attention_wait_links", "ticket_rollouts",
    "decision_reminders", "requester_reviews",
    "ask_recheck_acknowledgments", "ask_recheck_deferrals", "notification_preferences", "notification_log",
    "watched_fyi_preferences", "watched_fyi_receipts", "watched_notification_deferrals",
    "wake_subscriptions", "agent_delivery_enrollments", "wake_log", "goal_idle_offers", "goal_wake_receipts",
    "goal_interval_review_history", "external_wake_reports",
    "inbox_wake_members", "inbox_wake_delivery", "inbox_wake_stalled_dispositions", "inbox_wake_ready_offers",
    "wake_receipt_plans", "wake_receipt_attempts",
    "knowledge_areas", "knowledge_entries", "knowledge_stages", "knowledge_maintenance_assignments", "knowledge_recurring_stages",
    "knowledge_archive_state",
    "agent_api_usage", "ticket_attachments", "ticket_attachment_bytes",
    "dri_postboards", "dri_postboard_revisions", "knowledge_publications", "knowledge_publication_files",
    "project_resources", "project_resource_events", "project_resource_queue", "project_resource_reservations",
)
# Ephemeral deployment records and migration history belong to the source database.
NON_PORTABLE_TABLES = {
    "personal_agent_connections", "personal_agent_cli_approvals", "local_dri_watchers", "reports_presence",
    "watcher_health", "runtime_observations", "agent_delivery_runtime", SCHEMA_REVISION_TABLE,
}
IDENTITIES = {
    "tasks": "id", "events": "id", "task_relationships": "id", "sources": "id", "worker_runs": "id",
    "recurring_definitions": "id", "release_batches": "id", "board_principals": "principal_order",
    "audit_events": "id", "attention_requests": "id", "project_resource_queue": "id",
}


def source_snapshot(path):
    if not path.is_file() or any(path.with_name(path.name + suffix).exists() for suffix in ("-wal", "-journal")):
        raise ValueError("Choose a closed SQLite backup snapshot with no pending journal.")
    db = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    db.row_factory = sqlite3.Row
    return db


def identifier(name):
    return '"' + name.replace('"', '""') + '"'


def reset_identity(destination, table, column):
    sql = f"SELECT MAX({identifier(column)}) FROM {identifier(table)}"
    maximum = destination.execute(sql).fetchone()[0]
    destination.execute("SELECT setval(pg_get_serial_sequence(?, ?), ?, ?)",
                        (table, column, maximum or 1, maximum is not None))


def require_notification_source(connection):
    def require(condition, reason="unsupported layout"):
        if not condition:
            raise ValueError(f"Cannot import extension_notifications ({reason}). Verify the source snapshot.")

    storage_schema.notification_layout(connection, "main", phase="import", require=require)
    # SQLite TEXT affinity still permits blobs and embedded NULs.
    require(not connection.exec_driver_sql("""
        SELECT 1 FROM extension_notifications
        WHERE typeof(recipient) <> 'text' OR instr(recipient, char(0)) > 0 LIMIT 1
    """).first(), "invalid recipient")
    # The existing whole-snapshot foreign_key_check below checks both validated references.


def verify_notifications(source, connection):
    query = "SELECT event_id, recipient FROM extension_notifications ORDER BY event_id"
    expected = source.execute(query)
    destination = Postgres(connection=connection.connection.driver_connection)
    count = 0
    with destination.search_cursor(query, ()) as copied:
        for left, right in zip_longest(expected, copied):
            if left is None or right is None or tuple(left) != tuple(right):
                raise ValueError("Imported extension_notifications differ from the source snapshot.")
            count += 1
    return count


def require_project_registry(source, settings):
    if ("default_project" not in settings
            and not source.execute("SELECT 1 FROM tasks LIMIT 1").fetchone()
            and not source.execute("SELECT 1 FROM projects LIMIT 1").fetchone()):
        return
    columns = {row["name"] for row in source.execute("PRAGMA table_info(projects)")}
    if not {"prefix", "title", "dri"} <= columns:
        raise ValueError("Missing projects columns. Restore a verified backup before import.")
    if not source.execute(
        "SELECT 1 FROM projects WHERE prefix = ?", (settings.get("default_project", projects.DEFAULT),)
    ).fetchone():
        raise ValueError("Unknown default project. Restore a verified backup before import.")
    if source.execute("""
        SELECT 1 FROM tasks
        WHERE NOT EXISTS (SELECT 1 FROM projects WHERE projects.prefix = tasks.project_prefix)
        LIMIT 1
    """).fetchone():
        raise ValueError("Unknown ticket project. Restore a verified backup before import.")


def import_snapshot(path, dsn):
    engine = create_engine("sqlite+pysqlite://", creator=lambda: source_snapshot(path), poolclass=NullPool)
    with engine.connect() as connection:
        connection.exec_driver_sql("BEGIN")
        source = connection.connection.driver_connection
        tables = {row[0] for row in source.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )}
        if {"browser_push_subscriptions", "browser_push_receipts"} & tables:
            raise ValueError("Snapshot import does not support private browser push storage, even when empty.")
        if not {"tasks", "events"} <= tables or tables - set(TABLES) - NON_PORTABLE_TABLES:
            raise ValueError("This snapshot does not have a supported Taskboard schema.")
        require_notification_source(connection)
        reminder_layout.require_sqlite(source)
        require_goal_watch_columns(connection)
        missing_wake_subscriptions(connection)
        ticket_watches.layout(connection)
        watch_index_missing(connection, allow_missing=True)
        missing_ledger_indexes(connection, allow_missing=True, goal_work="goal_outcome_work" in tables)
        presence_storage.missing(connection)
        if not assignee_watches.present(connection):
            assignee_watches.warn_missing()
        attachments = attachment_storage.check(source)
        worker_runs.sqlite_layout(source, allow_legacy=True)
        notification_preferences.require_sqlite(source)
        source_storage.require(connection)
        source_storage.missing_intake(connection)
        field_receipts.missing(connection, exhaustive=True)
        if source.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("The source snapshot contains a broken reference.")
        checklist.sqlite_layout(source, allow_legacy=True)
        require_sqlite_settings(source)
        owner_grants.require_history(tables)
        rollout_storage.require_sqlite(source)
        require_snapshot_queue(source, tables)
        require_sqlite_milestones(source)
        require_sqlite_tags(source)
        require_sqlite_maintenance(source)
        receipts = (source.execute(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").fetchall()
                    if SCHEMA_REVISION_TABLE in tables else [])
        if len(receipts) > 1 or (receipts and receipts[0][0] not in IMPORT_REVISIONS):
            raise ValueError("Unsupported or conflicting Taskboard snapshot revision. Use a matching importer.")
        receipt = receipts[0] if receipts else None
        if receipt and receipt[0] == goal_work.RELATIONSHIP_REVISION:
            if "goal_outcome_work" in tables:
                raise ValueError("Taskboard revision 0020 cannot retain a separate Goal work table.")
        elif "goal_outcomes" in tables and "goal_outcome_work" not in tables:
            raise ValueError("Missing goal_outcome_work. Verify Goal work history before importing.")
        check_project_number(connection)
        check_relationship_pair(connection, receipt[0] if receipt else None)
        goal_receipt_layout(connection, receipt[0] if receipt else None, upgrade=True)
        goal_idle_offers.layout(connection, upgrade=True)
        missing_cues(connection, receipt[0] if receipt else None, upgrade=True)
        goal_review_times.missing(connection)
        missing_handoffs(connection, receipt[0] if receipt else None, upgrade=True)
        missing_interval_history(connection, receipt[0] if receipt else None, upgrade=True)
        missing_review_imports(connection, receipt[0] if receipt else None, upgrade=True)
        missing_postboards(connection, receipt[0] if receipt else None, upgrade=True)
        if receipt and receipt[0] in (RELEASE_WATCHES, *REFERENCE_REVISIONS) and "github_release_watches" not in tables:
            raise ValueError("Missing github_release_watches. Restore a verified backup before import.")
        if receipt and receipt[0] in SOURCE_AND_LINK_REVISIONS:
            require_source_and_link_tables(tables)
        reference_storage.layout(connection)
        lookup = bool(receipt and receipt[0] in REFERENCE_REVISIONS)
        wake_audit = bool(receipt and receipt[0] in AUDIT_REVISIONS)
        release_index = source.execute(
            "SELECT sql FROM sqlite_schema WHERE type='index' AND name='release_tasks_by_task' COLLATE NOCASE"
        ).fetchone()
        if receipt and receipt[0] in (SECONDARY_STORES, LEGACY_CREATES):
            secondary_stores.require(connection)
        if release_index or (receipt and receipt[0] in (RELEASE_LOOKUP, REQUEST_TAGS, TICKET_CREATES, SUMMARY_OWNER, REQUESTER_REVIEWS, DROP_CREATE_RECEIPTS, SECONDARY_STORES, LEGACY_CREATES)):
            if not release_index or " ".join(release_index[0].split()) != SQLITE_RELEASE_LOOKUP:
                raise ValueError("Missing or invalid release_tasks_by_task index in snapshot.")
        if receipt and receipt[0] in (SUMMARY_OWNER, REQUESTER_REVIEWS, DROP_CREATE_RECEIPTS, SECONDARY_STORES, LEGACY_CREATES):
            summary_owner.require(connection)
        if (receipt and receipt[0] in (REQUESTER_REVIEWS, DROP_CREATE_RECEIPTS, SECONDARY_STORES, LEGACY_CREATES)) or requester_reviews.TABLE in tables:
            requester_reviews.require(connection)
        if receipt and receipt[0] in (TICKET_CREATES, SUMMARY_OWNER, REQUESTER_REVIEWS, LEGACY_CREATES) and "ticket_create_receipts" not in tables:
            raise ValueError("Missing ticket_create_receipts. Restore a verified backup before import.")
        if "ticket_create_receipts" in tables:
            if receipt and receipt[0] in (DROP_CREATE_RECEIPTS, SECONDARY_STORES):
                raise ValueError("Unexpected ticket_create_receipts after revision 0028.")
            ticket_receipts.require_sqlite(source)
        if receipt and receipt[0] in (REQUEST_TAGS, TICKET_CREATES, SUMMARY_OWNER, REQUESTER_REVIEWS, DROP_CREATE_RECEIPTS, SECONDARY_STORES, LEGACY_CREATES):
            for table in ("attention_requests", "attention_fyi_revisions"):
                columns = source.execute(f"PRAGMA table_info({table})")
                if not any(row[1:5] == ("tags", "TEXT", 1, "'[]'") for row in columns):
                    raise ValueError(f"Invalid {table}.tags in snapshot.")
        fyi_history.missing(connection, tagged_required=bool(receipt and receipt[0] in (REQUEST_TAGS, TICKET_CREATES, SUMMARY_OWNER, REQUESTER_REVIEWS, DROP_CREATE_RECEIPTS, SECONDARY_STORES, LEGACY_CREATES)),
                            exhaustive=True)
        if wake_audit:
            index = source.execute(
                "SELECT sql FROM sqlite_schema WHERE type='index' AND tbl_name='audit_events' AND name='audit_events_wake'"
            ).fetchone()
            if not index or " ".join(index[0].split()) != SQLITE_WAKE_AUDIT:
                raise ValueError("Missing or invalid audit_events_wake index in snapshot.")
        if source.execute(SQLITE_REFERENCE_CONFLICT).fetchone():
            raise ValueError("Conflicting unique reference key in snapshot. Restore a verified backup before import.")
        if lookup and not source.execute(SQLITE_REFERENCE_LOOKUP).fetchone():
            raise ValueError("Missing reference lookup in snapshot. Restore a verified backup before import.")
        modern = receipt and receipt[0] not in THROUGH_WATCHED_FYI
        require_sqlite_rechecks(source, tables, legacy=not modern)
        if "decision_reminders" in tables:
            decision_reminders.require_sqlite_reminders(source)
        elif modern or ("audit_events" in tables and source.execute(decision_reminders.PRIOR_USE).fetchone()):
            raise ValueError(decision_reminders.MISSING)
        if "recurring_review_retirements" not in tables:
            columns = {row["name"] for row in source.execute("PRAGMA table_info(events)")}
            if (modern
                    or ("context" in columns and source.execute(RETIREMENT_EVENT).fetchone())):
                raise ValueError("Missing recurring_review_retirements. Restore a verified backup before import.")
        settings = dict(source.execute("SELECT key, value FROM board_settings"))
        if settings.get("marketplace_server_id"):
            raise ValueError("Marketplace ledgers are outside this PostgreSQL import.")
        if receipt and receipt[0] in (SUMMARY_OWNER, REQUESTER_REVIEWS, DROP_CREATE_RECEIPTS, SECONDARY_STORES, LEGACY_CREATES):
            require_project_registry(source, settings)
        revisions = AUDIT_REVISIONS if wake_audit else REFERENCE_REVISIONS if lookup else ()
        counts = None

        def finish(driver):
            nonlocal counts
            counts = copy_snapshot(source, tables, settings, revisions, receipt[0] if receipt else None, driver)

        def verify(destination):
            reported = counts.get("extension_notifications") if isinstance(counts, dict) else None
            if type(reported) is not int or reported != verify_notifications(source, destination):
                raise ValueError("Missing or inconsistent extension_notifications count.")
            return counts

        return prepare_postgres(dsn, None, None, snapshot_import=True, explicit_upgrade=lookup,
                                attachments=attachments, fixed_server_import=bool(settings.get("raft_server_id")),
                                finish=finish, verify=verify)


def copy_snapshot(source, tables, settings, revisions, source_revision, connection):
    destination = Postgres(connection=connection)
    if revisions:
        revision = destination.execute(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").fetchone()[0]
        if revision not in revisions:
            raise ValueError("Import requires the snapshot’s reference and audit indexes on the destination.")
    if goal_work.uses_relationships(source) != goal_work.uses_relationships(destination):
        raise ValueError("Import requires matching Goal contribution stores.")
    if destination.execute("SELECT COUNT(*) FROM board_settings").fetchone()[0]:
        raise ValueError("Use an empty PostgreSQL Taskboard schema.")
    for table in TABLES:
        if table not in ("projects", "board_settings") and destination.has_table(table):
            if destination.execute(f"SELECT 1 FROM {identifier(table)} LIMIT 1").fetchone():
                raise ValueError("Use an empty PostgreSQL Taskboard schema.")
    existing = destination.execute("SELECT prefix, title, dri FROM projects").fetchall()
    empty_projects = [
        [(projects.DEFAULT, title, None)] for title in (projects.DEFAULT_TITLE, projects.LEGACY_TITLE)
    ]
    if existing and [tuple(row) for row in existing] not in empty_projects:
        raise ValueError("Use an empty PostgreSQL Taskboard schema.")
    if "projects" in tables:
        destination.execute("DELETE FROM projects")
    if issuer := settings.get("oidc_issuer"):
        bind_issuer(destination, issuer)
        destination.execute("DELETE FROM board_settings WHERE key = 'oidc_issuer'")
    if "external_agent_enrollments" in tables:
        destination.execute(external_agents.SCHEMA)
    if "github_wait_watcher_scopes" in tables:
        for statement in github_wait_watcher.SCHEMA:
            destination.execute(statement)
    if "external_wake_reports" in tables:
        destination.execute(wake_reports.SCHEMA)
    counts = {}
    for table in TABLES:
        if table in tables:
            counts[table] = copy_table(source, destination, table)
    # A legacy snapshot can already contain some reviews. Match the upgrade's
    # insert-only backfill without synthesizing missing history for current ledgers.
    if source_revision not in (REQUESTER_REVIEWS, DROP_CREATE_RECEIPTS, SECONDARY_STORES, LEGACY_CREATES) and destination.has_table(requester_reviews.TABLE):
        requester_reviews.backfill(connection, postgres=True)
    projects.ensure_schema(destination, seed_legacy=False, versioned=True)
    for table, column in IDENTITIES.items():
        reset_identity(destination, table, column)
    migrate_goal_tickets(destination)
    migrate_records(destination)
    upgrade_goal_review_receipts(destination)
    field_receipts.verify_copy(source, destination)
    fyi_history.verify_copy(source, destination)
    return counts


def copy_table(source, destination, table):
    target_columns = destination.columns(table)
    if not target_columns:
        raise ValueError(f"This snapshot has an unsupported {table} table.")
    table_sql = identifier(table)
    cursor_sql = f"SELECT * FROM {table_sql}"
    if table == "board_principals":
        cursor_sql = f"SELECT *, rowid AS principal_order FROM {table_sql}"
    elif table == "external_agent_enrollments":
        # A different deployment can reissue claims for the same ledger principals.
        cursor_sql = f"SELECT id, principal, project, actions FROM {table_sql}"
    rows = source.execute(cursor_sql)
    columns = [field[0] for field in rows.description]
    if set(columns) - target_columns:
        raise ValueError(f"This snapshot has unsupported fields in {table}.")
    fields_sql = ", ".join(map(identifier, columns))
    markers = ", ".join("?" for _ in columns)
    write_sql = f"INSERT INTO {table_sql} ({fields_sql}) VALUES ({markers})"
    boolean = {"events": "backfill", "github_release_watches": "contains_change"}.get(table)
    boolean_index = columns.index(boolean) if boolean in columns else None
    count = 0
    for row in rows:
        if table == "personal_agent_instructions":
            personal_agents.save_publishing_instructions(destination, row["owner"], row["instructions"])
        elif boolean_index is not None:
            values = list(row)
            values[boolean_index] = bool(values[boolean_index])
            destination.execute(write_sql, tuple(values))
        else:
            destination.execute(write_sql, tuple(row))
        count += 1
    actual = destination.execute(f"SELECT COUNT(*) FROM {table_sql}").fetchone()[0]
    if count != actual:
        raise ValueError(f"The row count changed while importing {table}.")
    ordering = {
        "tasks": "id", "events": "id", "task_relationships": "id", "ticket_attachments": "id", "ticket_attachment_bytes": "attachment_id",
        "decision_answer_tracking": "answer_event_id", "decision_answer_corrections": "answer_event_id, generation",
        "goal_watches": "task_id, watcher",
        "github_release_watches": "task_id, source_id, condition",
        "dri_postboards": "project, dri", "dri_postboard_revisions": "project, dri, revision_id",
        "inbox_wake_members": "id", "inbox_wake_stalled_dispositions": "recipient, task_id, source_event_id",
        "inbox_wake_ready_offers": "member_id",
        "inbox_wake_delivery": "recipient, receipt_ref",
        "agent_delivery_enrollments": "owner",
        "extension_health": "project, extension_id",
        "knowledge_archive_state": "task_id",
        "ticket_rollouts": "task_id",
        "provider_collection_cursors": "project, provider",
        "provider_collection_attempts": "project, provider, operation",
    }
    if order := ordering.get(table):
        expected = source.execute(f"SELECT {fields_sql} FROM {table_sql} ORDER BY {order}")
        copied = destination.execute(f"SELECT {fields_sql} FROM {table_sql} ORDER BY {order}")
        if any(tuple(old) != tuple(new) for old, new in zip(expected, copied, strict=True)):
            raise ValueError(f"The copied records did not match in {table}.")
    return count
