"""Keep schedule edits that distinguish interrupted and expired reviews."""

from sqlalchemy import inspect

from taskboard_server.migrations.checklist import tokens


SCHEMA = """
    CREATE TABLE goal_interval_review_history (
        task_id BIGINT NOT NULL REFERENCES tasks (id),
        recipient TEXT NOT NULL REFERENCES board_principals (ledger_key),
        occurrence_key TEXT NOT NULL,
        disposition TEXT NOT NULL CHECK (disposition IN ('expired', 'interrupted', 'reopened')),
        PRIMARY KEY (task_id, recipient, occurrence_key)
    )
"""
INVALID = "Invalid goal_interval_review_history storage. Restore a verified backup."


def sqlite_present(connection):
    rows = connection.exec_driver_sql("""
        SELECT type, sql FROM main.sqlite_schema WHERE lower(name) = 'goal_interval_review_history'
    """).all()
    if not rows:
        return False
    if len(rows) != 1 or rows[0][0] != "table" or tokens(rows[0][1] or "") != tokens(SCHEMA):
        raise ValueError(INVALID)
    if any(row[2] and row[3] == "c" for row in connection.exec_driver_sql("PRAGMA main.index_list(goal_interval_review_history)")):
        raise ValueError(INVALID)
    return True


def postgres_present(connection):
    kind = connection.exec_driver_sql("""
        SELECT relkind FROM pg_class WHERE relnamespace = current_schema()::regnamespace AND relname = 'goal_interval_review_history'
    """).scalar()
    if kind is None:
        return False
    if kind != "r":
        raise ValueError(INVALID)
    columns = connection.exec_driver_sql("""
        SELECT attname, format_type(atttypid, atttypmod), attnotnull, atthasdef OR attidentity <> ''
        FROM pg_attribute WHERE attrelid = 'goal_interval_review_history'::regclass
          AND attnum > 0 AND NOT attisdropped ORDER BY attnum
    """).all()
    if columns != [
        ("task_id", "bigint", True, False), ("recipient", "text", True, False),
        ("occurrence_key", "text", True, False), ("disposition", "text", True, False),
    ]:
        raise ValueError(INVALID)
    constraints = connection.exec_driver_sql("""
        SELECT pg_get_constraintdef(oid) FROM pg_constraint
        WHERE conrelid = 'goal_interval_review_history'::regclass AND contype <> 'n'
    """).scalars()
    if sorted(constraints) != [
        "CHECK ((disposition = ANY (ARRAY['expired'::text, 'interrupted'::text, 'reopened'::text])))",
        "FOREIGN KEY (recipient) REFERENCES board_principals(ledger_key)",
        "FOREIGN KEY (task_id) REFERENCES tasks(id)",
        "PRIMARY KEY (task_id, recipient, occurrence_key)",
    ]:
        raise ValueError(INVALID)
    if connection.exec_driver_sql("""
        SELECT 1 FROM pg_index WHERE indrelid = 'goal_interval_review_history'::regclass
          AND (NOT indisvalid OR (indisunique AND NOT indisprimary))
    """).first():
        raise ValueError(INVALID)
    return True


def present(connection):
    exists = sqlite_present if connection.dialect.name == "sqlite" else postgres_present
    if not exists(connection):
        return False
    # Schedule edits can precede wake delivery. A receipt is not a parent.
    if connection.exec_driver_sql('''
        SELECT 1 FROM goal_interval_review_history h
        LEFT JOIN tasks t ON t.id = h.task_id
        LEFT JOIN board_principals p ON p.ledger_key = h.recipient
        WHERE t.id IS NULL OR p.ledger_key IS NULL
           OR h.disposition NOT IN ('expired', 'interrupted', 'reopened')
        LIMIT 1
    ''').first():
        raise ValueError(INVALID)
    return True


def install(connection):
    # SQLite accepts references to missing tables at CREATE time.
    catalog = inspect(connection)
    if not catalog.has_table("tasks") or not catalog.has_table("board_principals"):
        raise ValueError(INVALID)
    connection.exec_driver_sql(SCHEMA)
