"""Verify existing rollout storage before preparation can recreate a lost table."""

from sqlalchemy import inspect

from tasks_storage import SCHEMA_REVISION_TABLE
from taskboard_server.migrations.checklist import tokens
from tasks_rollouts import SCHEMA


INVALID = (
    "Missing or incompatible ticket_rollouts. Restore a verified backup. "
    "For pre-rollout ledgers, verify provenance and absence of rollout evidence before separate legacy adoption."
)


def standalone_cli(connection):
    """Standalone CLI seeds lack service storage until their first service preparation."""
    if connection.dialect.name != "sqlite":
        return False
    tables = set(inspect(connection).get_table_names())
    return {"board_settings", "tasks", "events", "task_steps", "merge_candidates"} <= tables and tables.isdisjoint({
        SCHEMA_REVISION_TABLE, "attention_requests", "ticket_rollouts", "agent_api_usage", "board_principals",
    })


def require_sqlite(db):
    row = db.execute("SELECT sql FROM main.sqlite_schema WHERE type='table' AND name='ticket_rollouts'").fetchone()
    if not row or tokens(row[0].replace('"ticket_rollouts"', 'ticket_rollouts', 1)) != tokens(
            SCHEMA.replace("IF NOT EXISTS ", "")):
        raise ValueError(INVALID)
    if any(index[2] for index in db.execute("PRAGMA main.index_list(ticket_rollouts)")):
        raise ValueError(INVALID)
    if db.execute("PRAGMA main.foreign_key_check(ticket_rollouts)").fetchone():
        raise ValueError(INVALID)


def require(connection):
    if connection.dialect.name == "sqlite":
        return require_sqlite(connection.connection.driver_connection)
    columns = connection.exec_driver_sql("""
        SELECT attname, format_type(atttypid, atttypmod), attnotnull, attidentity, atthasdef
        FROM pg_attribute WHERE attrelid=to_regclass('ticket_rollouts')
          AND attnum>0 AND NOT attisdropped ORDER BY attnum
    """).all()
    fields = [line.split() for line in SCHEMA.strip().splitlines()[1:-1]]
    expected = [(name, "bigint" if kind == "INTEGER" else "text",
                 "PRIMARY" in rest or "NOT" in rest, "", False) for name, kind, *rest in fields]
    if columns != expected:
        raise ValueError(INVALID)
    constraints = connection.exec_driver_sql("""
        SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid=to_regclass('ticket_rollouts') AND contype <> 'n'
    """).scalars().all()
    if sorted(constraints) != [
        "CHECK ((status = ANY (ARRAY['active'::text, 'blocked'::text, 'completed'::text, 'rolled_back'::text])))",
        "FOREIGN KEY (check_request_id) REFERENCES attention_requests(id)",
        "FOREIGN KEY (event_id) REFERENCES events(id)",
        "FOREIGN KEY (owner) REFERENCES board_principals(ledger_key)",
        "FOREIGN KEY (task_id) REFERENCES tasks(id)",
        "PRIMARY KEY (task_id)",
    ]:
        raise ValueError(INVALID)
    if connection.exec_driver_sql("""
        SELECT 1 FROM pg_index WHERE indrelid=to_regclass('ticket_rollouts')
          AND indisunique AND NOT indisprimary
    """).first():
        raise ValueError(INVALID)
