"""Preserve each owner's original idle handoff, including offers before transfer."""

from datetime import datetime
from uuid import UUID

from tasks_storage import postgres_ddl
from taskboard_server.migrations.checklist import tokens


SCHEMA = """
    CREATE TABLE goal_idle_offers (
        owner TEXT NOT NULL REFERENCES board_principals (ledger_key),
        handoff_id TEXT NOT NULL,
        task_id INTEGER NOT NULL REFERENCES task_goals (task_id),
        offered_at TEXT NOT NULL,
        PRIMARY KEY (owner, handoff_id)
    )
"""
INDEX = "CREATE INDEX goal_idle_offers_task ON goal_idle_offers (task_id, owner)"


INVALID = "Invalid goal_idle_offers storage. Restore a verified backup."
MISSING = "Missing goal_idle_offers. Idle offers predate versioning. Restore a verified backup before proceeding."
BAD_INDEX = "Invalid goal_idle_offers_task index. Restore the task_id, owner index."


def sqlite_layout(connection):
    rows = connection.exec_driver_sql("""
        SELECT lower(name), sql FROM main.sqlite_schema
        WHERE lower(name) IN ('goal_idle_offers', 'goal_idle_offers_task')
    """).all()
    if not rows:
        return 0
    objects = dict(rows)
    if len(objects) != len(rows) or tokens((objects.get("goal_idle_offers") or "").lower()) != tokens(SCHEMA.lower()):
        raise ValueError(INVALID)
    if any(row[2] and row[3] != "pk" for row in connection.exec_driver_sql("PRAGMA main.index_list(goal_idle_offers)")):
        raise ValueError(INVALID)
    if "goal_idle_offers_task" not in objects:
        return 1
    if tokens((objects["goal_idle_offers_task"] or "").lower()) != tokens(INDEX.lower()):
        raise ValueError(BAD_INDEX)
    return 2


def postgres_layout(connection):
    objects = dict(connection.exec_driver_sql("""
        SELECT relname, relkind FROM pg_class WHERE relnamespace = current_schema()::regnamespace
          AND relname IN ('goal_idle_offers', 'goal_idle_offers_task')
    """).all())
    if not objects:
        return 0
    if objects.get("goal_idle_offers") != "r":
        raise ValueError(INVALID)
    columns = connection.exec_driver_sql("""
        SELECT attname, format_type(atttypid, atttypmod), attnotnull AND NOT atthasdef AND attidentity = ''
        FROM pg_attribute WHERE attrelid = 'goal_idle_offers'::regclass
          AND attnum > 0 AND NOT attisdropped ORDER BY attnum
    """).all()
    if columns != [("owner", "text", True), ("handoff_id", "text", True),
                   ("task_id", "bigint", True), ("offered_at", "text", True)]:
        raise ValueError(INVALID)
    constraints = connection.exec_driver_sql("""
        SELECT pg_get_constraintdef(oid) FROM pg_constraint
        WHERE conrelid = 'goal_idle_offers'::regclass AND contype <> 'n'
    """).scalars()
    if sorted(constraints) != [
        "FOREIGN KEY (owner) REFERENCES board_principals(ledger_key)",
        "FOREIGN KEY (task_id) REFERENCES task_goals(task_id)",
        "PRIMARY KEY (owner, handoff_id)",
    ]:
        raise ValueError(INVALID)
    if connection.exec_driver_sql("""
        SELECT 1 FROM pg_index WHERE indrelid = 'goal_idle_offers'::regclass
          AND (NOT indisvalid OR (indisunique AND NOT indisprimary))
    """).first():
        raise ValueError(INVALID)
    if "goal_idle_offers_task" not in objects:
        return 1
    if objects["goal_idle_offers_task"] != "i" or not connection.exec_driver_sql("""
        SELECT pg_get_indexdef('goal_idle_offers_task'::regclass) =
            'CREATE INDEX goal_idle_offers_task ON ' || quote_ident(current_schema()) ||
            '.goal_idle_offers USING btree (task_id, owner)'
    """).scalar():
        raise ValueError(BAD_INDEX)
    return 2


def validate_rows(connection):
    # A historical offer belongs to the original principal even after the goal changes hands.
    for owner, handoff, task, offered in connection.exec_driver_sql("""
        SELECT p.ledger_key, o.handoff_id, g.task_id, o.offered_at
        FROM goal_idle_offers o LEFT JOIN board_principals p ON p.ledger_key = o.owner
        LEFT JOIN task_goals g ON g.task_id = o.task_id
    """):
        if not owner or task is None or not isinstance(handoff, str) or not isinstance(offered, str):
            raise ValueError(INVALID)
        try:
            canonical = str(UUID(handoff))
            timestamp = datetime.fromisoformat(offered)
        except ValueError as error:
            raise ValueError(INVALID) from error
        if canonical != handoff or timestamp.isoformat(timespec="seconds").replace("+00:00", "Z") != offered:
            raise ValueError(INVALID)
        if not offered.endswith("Z"):
            raise ValueError(INVALID)


def layout(connection, *, upgrade, seed=False):
    width = sqlite_layout(connection) if connection.dialect.name == "sqlite" else postgres_layout(connection)
    if not width:
        if not seed:
            raise ValueError(MISSING)
    else:
        validate_rows(connection)
    if width < 2 and not upgrade:
        raise ValueError("Incomplete goal_idle_offers storage. Run a schema upgrade.")
    return width


def install(connection, width):
    if not width:
        connection.exec_driver_sql(postgres_ddl(SCHEMA) if connection.dialect.name == "postgresql" else SCHEMA)
    if width < 2:
        connection.exec_driver_sql(INDEX)
