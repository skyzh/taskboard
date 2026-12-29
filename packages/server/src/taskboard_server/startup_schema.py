"""Check the configured service schema without taking the migration writer lock."""

from collections import defaultdict
from contextlib import closing
import sqlite3

from sqlalchemy import inspect, text
from sqlalchemy.exc import SQLAlchemyError

from taskboard_client.references import DEFAULT
from taskboard_server.migrate import (
    GOAL_RELATIONSHIPS, SUMMARY_OWNER, postgres_engine, require_ticket_projects, revision_report, sqlite_engine,
)
from taskboard_server.migrations import worker_runs
from tasks_storage import PostgresUnavailable, postgres_disconnected


SQLITE_COLUMNS = """
    SELECT schema.name, columns.name
    FROM sqlite_schema AS schema
    JOIN pragma_table_xinfo(schema.name) AS columns
    WHERE schema.type = 'table' AND schema.name NOT GLOB 'sqlite_*'
"""
POSTGRES_COLUMNS = """
    SELECT columns.table_name, columns.column_name
    FROM information_schema.columns AS columns
    JOIN information_schema.tables AS tables USING (table_catalog, table_schema, table_name)
    WHERE columns.table_schema = current_schema() AND tables.table_type = 'BASE TABLE'
"""
UPGRADE = "Run taskboard-migrate --config with the serving configuration and upgrade the selected ledger."


def startup_policy(settings):
    schema = (settings or {}).get("schema", {})
    if not isinstance(schema, dict) or schema.keys() - {"startup"}:
        raise ValueError("Set [schema] startup to 'auto' or 'validate-only'.")
    policy = schema.get("startup", "auto")
    if policy not in ("auto", "validate-only"):
        raise ValueError("Set [schema] startup to 'auto' or 'validate-only'.")
    return policy


def columns_by_table(rows):
    result = defaultdict(set)
    for table, column in rows:
        result[table].add(column)
    return result


def reference_columns(prepare):
    # Legacy preparation defines tables outside Alembic. Build that contract on
    # a disposable SQLite connection, then check the selected ledger as a subset.
    with closing(sqlite3.connect(":memory:")) as reference:
        reference.row_factory = sqlite3.Row
        reference.execute("PRAGMA foreign_keys = ON")
        prepare(reference)
        return columns_by_table(reference.execute(SQLITE_COLUMNS))


def validate_connection(connection, required, *, history=None, post=False, public_url, server_id, issuer, upgrade_preflight=False, exhaustive=True):
    postgres = connection.dialect.name == "postgresql"
    if history is not None:
        history.check(connection, "post" if post else "validate")
    from taskboard_server import known_history
    if (expected := known_history.schema()) is not None:
        known_history.require(connection.connection.driver_connection, expected)
    present = columns_by_table(connection.exec_driver_sql(POSTGRES_COLUMNS if postgres else SQLITE_COLUMNS))
    # An older ledger can lack the whole table, not just its lookup index.
    if "goal_watches" in required and "goal_watches" not in present:
        raise ValueError(f"Taskboard schema is missing goal_watches. {UPGRADE}")
    # A lookup can be rebuilt, but installing it cannot recover private receipts.
    history = "inbox_wake_members"
    if history in required:
        if history not in present:
            raise ValueError("Taskboard schema is missing inbox_wake_members. Verify delivery history before continuing.")
        if missing := required[history] - present[history]:
            raise ValueError(f"Taskboard schema is missing {history}.{min(missing)}. Verify delivery history before continuing.")
    _, report = revision_report(connection, upgrade_preflight=upgrade_preflight, exhaustive=exhaustive)
    for table, columns in sorted(required.items()):
        if upgrade_preflight and table in ("browser_push_subscriptions", "browser_push_receipts"):
            # revision_report verified absence or a supported pair. Upgrade can install missing preferences.
            continue
        if table == "task_steps" and upgrade_preflight:
            # revision_report already verified the exact supported layout and rows.
            continue
        if table == "worker_runs" and upgrade_preflight:
            # Only the exact historical layout can lack these columns after revision_report.
            columns = columns - {field.split()[0] for field in worker_runs.METADATA}
        if table == "goal_outcome_work" and report["recognized_revision"] == GOAL_RELATIONSHIPS:
            continue
        if table not in present:
            raise ValueError(f"Taskboard schema is missing {table}. {UPGRADE}")
        if missing := columns - present[table]:
            raise ValueError(f"Taskboard schema is missing {table}.{min(missing)}. {UPGRADE}")
    if "external_agent_enrollments" in required:
        # Enrollment writes use ON CONFLICT (principal).
        catalog = inspect(connection)
        table = "external_agent_enrollments"
        unique = catalog.get_unique_constraints(table)
        full_indexes = (
            index for index in catalog.get_indexes(table)
            if index["unique"] and not any(
                key.endswith("_where") for key in index.get("dialect_options", {})
            )
        )
        if not any(key["column_names"] == ["principal"] for key in (*unique, *full_indexes)):
            raise ValueError("The Taskboard external agent enrollment table requires a unique principal.")
    if postgres:
        if not {"id", "schema_version"} <= present.get("taskboard_writer", set()):
            raise ValueError(f"PostgreSQL Taskboard bootstrap is missing. {UPGRADE}")
        writer = connection.exec_driver_sql("SELECT schema_version FROM taskboard_writer WHERE id = 1").scalar()
        if writer != 1:
            raise ValueError("The PostgreSQL Taskboard bootstrap version is unsupported.")

    if report["recorded_revision"] not in (None, report["recognized_revision"]):
        raise ValueError("The recorded Taskboard revision does not match the recognized schema.")
    required_revision = report["target_revision"]
    if report["recognized_revision"] != required_revision:
        raise ValueError(f"Taskboard schema has pending migrations. {UPGRADE}")
    if report["recorded_revision"] != required_revision:
        raise ValueError(f"Taskboard schema has no current migration receipt. {UPGRADE}")

    settings = dict(connection.exec_driver_sql("SELECT key, value FROM board_settings").all())
    for key, expected in (("live_url", public_url), ("raft_server_id", server_id), ("oidc_issuer", issuer)):
        if expected is not None and settings.get(key) != expected:
            raise ValueError(f"The Taskboard ledger does not match the configured {key}. {UPGRADE}")
    if issuer is not None and settings.get("marketplace_server_id") is not None:
        raise ValueError("Member-based sign-in cannot use a Marketplace ledger.")
    project = settings.get("default_project", DEFAULT)
    if connection.execute(text("SELECT 1 FROM projects WHERE prefix = :project"),
                          {"project": project}).scalar() is None:
        raise ValueError(f"Taskboard has no initialized default project. {UPGRADE}")
    return report


def validate(path, dsn, prepare_reference, *, history=None, public_url, server_id, issuer, upgrade_preflight=False, exhaustive=True,
             retained=None):
    if not dsn and not path.is_file():
        raise ValueError(f"Taskboard ledger is missing. {UPGRADE}")
    required = reference_columns(prepare_reference)
    engine = postgres_engine(dsn) if dsn else sqlite_engine(path, readonly=True)
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY" if dsn else "BEGIN"
            )
            if retained is not None:
                retained(connection.connection.driver_connection)
            report = validate_connection(
                connection, required, history=history, public_url=public_url, server_id=server_id, issuer=issuer,
                upgrade_preflight=upgrade_preflight, exhaustive=exhaustive,
            )
            # Only after revision and default validation. Writers already check before seeding.
            if report["recorded_revision"] in (SUMMARY_OWNER, "0027_requester_reviews", "0028_drop_create_receipts", "0029_secondary_stores", "0030_legacy_create_receipts"):
                require_ticket_projects(connection)
            return report
    except SQLAlchemyError as error:
        underlying = getattr(error, "orig", error)
        if dsn and postgres_disconnected(underlying):
            raise PostgresUnavailable("PostgreSQL disconnected during Taskboard schema validation.") from None
        raise ValueError(f"Taskboard schema validation failed ({type(underlying).__name__}).") from None
    finally:
        engine.dispose()
