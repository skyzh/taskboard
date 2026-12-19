"""Install rollout storage on new ledgers and verify it on existing ones."""

from tasks_storage import SCHEMA_REVISION_TABLE, postgres_ddl
from taskboard_server.migrations.checklist import tokens
from tasks_rollouts import ACTION


CREATE = """
    CREATE TABLE ticket_rollouts (
        task_id INTEGER PRIMARY KEY REFERENCES tasks (id),
        event_id INTEGER NOT NULL REFERENCES events (id),
        owner TEXT NOT NULL REFERENCES board_principals (ledger_key),
        status TEXT NOT NULL CHECK (status IN ('active', 'blocked', 'completed', 'rolled_back')),
        current_audience TEXT NOT NULL,
        intended_audience TEXT NOT NULL,
        expansion_criteria TEXT NOT NULL,
        rollback_criteria TEXT NOT NULL,
        next_check_at TEXT,
        blocker TEXT,
        outcome TEXT,
        check_request_id INTEGER REFERENCES attention_requests (id)
    )
"""
INVALID = (
    "Missing or incompatible ticket_rollouts. Restore a verified backup. "
    "For pre-rollout ledgers, verify provenance and absence of rollout evidence before separate legacy adoption."
)


def standalone_cli(connection):
    """Recognize unversioned CLI seeds, including owner binding and early requests."""
    tables = {row[0] for row in connection.exec_driver_sql("SELECT name FROM main.sqlite_schema WHERE type='table'")}
    if not {"board_settings", "tasks", "events", "task_steps", "merge_candidates"} <= tables:
        return False
    if tables.intersection({SCHEMA_REVISION_TABLE, "ticket_rollouts", "agent_api_usage", "watched_fyi_receipts"}):
        return False
    # A partial restore may lose both the revision and the rollout table.
    if connection.exec_driver_sql(
        "SELECT 1 FROM events WHERE json_extract(context, '$.audit.action') = ? LIMIT 1", (ACTION,)
    ).first():
        return False
    if "attention_requests" not in tables:
        return "attention_wait_links" not in tables
    # Only the original request layout predates rollout storage.
    return [row[1] for row in connection.exec_driver_sql("PRAGMA main.table_info(attention_requests)")] == [
        "id", "task_id", "sender", "recipient", "reason", "links", "raised_at", "handled_at",
    ]


def install(connection):
    connection.exec_driver_sql(postgres_ddl(CREATE) if connection.dialect.name == "postgresql" else CREATE)
    require(connection)


def require_sqlite(db):
    row = db.execute("SELECT sql FROM main.sqlite_schema WHERE type='table' AND name='ticket_rollouts'").fetchone()
    if not row or tokens(row[0].replace('"ticket_rollouts"', 'ticket_rollouts', 1)) != tokens(CREATE):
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
    fields = [line.split() for line in CREATE.strip().splitlines()[1:-1]]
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
