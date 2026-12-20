"""Validate durable goal delivery state before preparing or copying a ledger."""

from tasks_storage import postgres_ddl
from taskboard_server.migrations.checklist import tokens


SCHEMA = """
    CREATE TABLE goal_wake_receipts (
        recipient TEXT NOT NULL REFERENCES board_principals (ledger_key),
        occurrence_key TEXT NOT NULL,
        task_id BIGINT NOT NULL REFERENCES tasks (id),
        acceptance TEXT NOT NULL CHECK (acceptance IN ('pending', 'accepted', 'unknown', 'unsendable')),
        attempts INTEGER NOT NULL,
        first_attempt DOUBLE PRECISION NOT NULL,
        retry_at DOUBLE PRECISION NOT NULL,
        renewed INTEGER NOT NULL CHECK (renewed IN (0, 1)),
        observed_at TEXT NOT NULL,
        PRIMARY KEY (recipient, occurrence_key)
    )
"""


INDEX = "goal_wake_receipts_task_occurrence"
CREATE_INDEX = f"CREATE INDEX {INDEX} ON goal_wake_receipts (task_id, occurrence_key)"
INVALID = "Invalid goal_wake_receipts storage. Restore a verified backup."
BAD_INDEX = f"Invalid {INDEX}. Restore the ordered task and occurrence index."


def sqlite_tokens(sql):
    return [part if part.startswith("'") else part.lower() for part in tokens(sql)]


def sqlite_layout(connection):
    rows = connection.exec_driver_sql("""
        SELECT lower(name), sql FROM main.sqlite_schema
        WHERE lower(name) IN ('goal_wake_receipts', 'goal_wake_receipts_task_occurrence')
    """).all()
    objects = dict(rows)
    if len(objects) != len(rows):
        raise ValueError(INVALID)
    if not objects:
        return 0
    if sqlite_tokens(objects.get("goal_wake_receipts") or "") != sqlite_tokens(SCHEMA):
        raise ValueError(INVALID)
    if INDEX in objects and sqlite_tokens(objects[INDEX] or "") != sqlite_tokens(CREATE_INDEX):
        raise ValueError(BAD_INDEX)
    if any(row[2] and row[3] != "pk" for row in connection.exec_driver_sql("PRAGMA main.index_list(goal_wake_receipts)")):
        raise ValueError(INVALID)
    if connection.exec_driver_sql("PRAGMA main.foreign_key_check(goal_wake_receipts)").first():
        raise ValueError(INVALID)
    if connection.exec_driver_sql("""
        SELECT 1 FROM goal_wake_receipts
        WHERE typeof(recipient) <> 'text' OR typeof(occurrence_key) <> 'text'
           OR typeof(task_id) <> 'integer' OR typeof(attempts) <> 'integer' OR attempts < 0
           OR typeof(first_attempt) NOT IN ('real', 'integer') OR typeof(retry_at) NOT IN ('real', 'integer')
           OR typeof(observed_at) <> 'text' OR typeof(renewed) <> 'integer' OR renewed NOT IN (0, 1)
           OR typeof(acceptance) <> 'text' OR acceptance NOT IN ('pending', 'accepted', 'unknown', 'unsendable')
        LIMIT 1
    """).first():
        raise ValueError(INVALID)
    return 2 if INDEX in objects else 1


def postgres_layout(connection):
    objects = dict(connection.exec_driver_sql("""
        SELECT relname, relkind FROM pg_class WHERE relnamespace = current_schema()::regnamespace
          AND relname IN ('goal_wake_receipts', 'goal_wake_receipts_task_occurrence')
    """).all())
    if not objects:
        return 0
    if objects.get("goal_wake_receipts") != "r":
        raise ValueError(INVALID)
    columns = connection.exec_driver_sql("""
        SELECT attname, format_type(atttypid, atttypmod), attnotnull AND NOT atthasdef AND attidentity = ''
        FROM pg_attribute WHERE attrelid = 'goal_wake_receipts'::regclass
          AND attnum > 0 AND NOT attisdropped ORDER BY attnum
    """).all()
    if columns != [
        ("recipient", "text", True), ("occurrence_key", "text", True), ("task_id", "bigint", True),
        ("acceptance", "text", True), ("attempts", "bigint", True), ("first_attempt", "double precision", True),
        ("retry_at", "double precision", True), ("renewed", "bigint", True), ("observed_at", "text", True),
    ]:
        raise ValueError(INVALID)
    constraints = connection.exec_driver_sql("""
        SELECT pg_get_constraintdef(oid) FROM pg_constraint
        WHERE conrelid = 'goal_wake_receipts'::regclass AND contype <> 'n'
    """).scalars().all()
    if len(constraints) != 5 or set(constraints) != {
        "PRIMARY KEY (recipient, occurrence_key)",
        "FOREIGN KEY (recipient) REFERENCES board_principals(ledger_key)",
        "FOREIGN KEY (task_id) REFERENCES tasks(id)",
        "CHECK ((acceptance = ANY (ARRAY['pending'::text, 'accepted'::text, 'unknown'::text, 'unsendable'::text])))",
        "CHECK ((renewed = ANY (ARRAY[(0)::bigint, (1)::bigint])))",
    }:
        raise ValueError(INVALID)
    if connection.exec_driver_sql("""
        SELECT 1 FROM pg_index WHERE indrelid = 'goal_wake_receipts'::regclass
          AND (NOT indisvalid OR (indisunique AND NOT indisprimary))
    """).first():
        raise ValueError(INVALID)
    if connection.exec_driver_sql("""
        SELECT 1 FROM goal_wake_receipts AS r
        LEFT JOIN board_principals AS p ON p.ledger_key = r.recipient
        LEFT JOIN tasks AS t ON t.id = r.task_id
        WHERE p.ledger_key IS NULL OR t.id IS NULL OR r.attempts < 0 LIMIT 1
    """).first():
        raise ValueError(INVALID)
    if INDEX not in objects:
        return 1
    if objects[INDEX] != "i" or not connection.exec_driver_sql("""
        SELECT pg_get_indexdef('goal_wake_receipts_task_occurrence'::regclass) =
            'CREATE INDEX goal_wake_receipts_task_occurrence ON ' || quote_ident(current_schema()) ||
            '.goal_wake_receipts USING btree (task_id, occurrence_key)'
    """).scalar():
        raise ValueError(BAD_INDEX)
    return 2


def install(connection, width):
    if width == 0:
        connection.exec_driver_sql(postgres_ddl(SCHEMA) if connection.dialect.name == "postgresql" else SCHEMA)
    if width < 2:
        connection.exec_driver_sql(CREATE_INDEX)
