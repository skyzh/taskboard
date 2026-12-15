"""Install new preference storage and reject damage before restoring defaults."""

from taskboard_server.migrations.checklist import tokens
from tasks_storage import postgres_ddl


CREATE = """
    CREATE TABLE IF NOT EXISTS notification_preferences (
        principal TEXT PRIMARY KEY REFERENCES board_principals (ledger_key),
        task_creations INTEGER NOT NULL CHECK (task_creations IN (0, 1))
    )
"""
INVALID = "Missing or incompatible notification_preferences. Restore verified notification preferences."
INVALID_ROWS = """
    SELECT 1 FROM notification_preferences p
    LEFT JOIN board_principals b ON b.ledger_key = p.principal
    WHERE b.ledger_key IS NULL OR p.task_creations IS NULL OR p.task_creations NOT IN (0, 1)
    LIMIT 1
"""


def require_recorded_preferences(execute):
    # The API only upserts. Audit events identify the principal but cannot restore the value.
    if execute("""
        SELECT 1 FROM audit_events a
        WHERE a.operation = 'set-notification-preferences'
          AND NOT EXISTS (SELECT 1 FROM notification_preferences p WHERE p.principal = a.record_id)
        LIMIT 1
    """).fetchone():
        raise ValueError(INVALID)


def require_sqlite(db):
    row = db.execute("""
        SELECT sql FROM main.sqlite_schema WHERE type='table' AND name='notification_preferences'
    """).fetchone()
    if not row or tokens(row[0].replace('"notification_preferences"', 'notification_preferences', 1)) != tokens(
        CREATE.replace("IF NOT EXISTS ", "")
    ):
        raise ValueError(INVALID)
    indexes = db.execute("PRAGMA main.index_list(notification_preferences)")
    if any(index[2] and index[3] != "pk" for index in indexes):
        raise ValueError(INVALID)
    # SQLite permits NULL in a TEXT PRIMARY KEY. The join also catches those rows.
    if not db.execute("SELECT 1 FROM main.sqlite_schema WHERE type='table' AND name='board_principals'").fetchone():
        raise ValueError(INVALID)
    if db.execute(INVALID_ROWS).fetchone():
        raise ValueError(INVALID)
    if db.execute("SELECT 1 FROM main.sqlite_schema WHERE type='table' AND name='audit_events' COLLATE NOCASE").fetchone():
        require_recorded_preferences(db.execute)


def require(connection):
    if connection.dialect.name == "sqlite":
        return require_sqlite(connection.connection.driver_connection)
    columns = connection.exec_driver_sql("""
        SELECT attname, format_type(atttypid, atttypmod), attnotnull, attidentity, atthasdef
        FROM pg_attribute WHERE attrelid=to_regclass('notification_preferences')
          AND attnum>0 AND NOT attisdropped ORDER BY attnum
    """).all()
    if columns != [("principal", "text", True, "", False), ("task_creations", "bigint", True, "", False)]:
        raise ValueError(INVALID)
    constraints = connection.exec_driver_sql("""
        SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid=to_regclass('notification_preferences')
    """).scalars().all()
    if sorted(constraints) != [
        "CHECK ((task_creations = ANY (ARRAY[(0)::bigint, (1)::bigint])))",
        "FOREIGN KEY (principal) REFERENCES board_principals(ledger_key)",
        "PRIMARY KEY (principal)",
    ]:
        raise ValueError(INVALID)
    if connection.exec_driver_sql("""
        SELECT 1 FROM pg_index WHERE indrelid=to_regclass('notification_preferences')
          AND indisunique AND NOT indisprimary
    """).first() or connection.exec_driver_sql(INVALID_ROWS).first():
        raise ValueError(INVALID)
    if connection.exec_driver_sql("SELECT to_regclass('audit_events')").scalar():
        require_recorded_preferences(connection.exec_driver_sql)


def install(connection):
    # Ledger preparation has installed board_principals in this transaction.
    connection.exec_driver_sql(postgres_ddl(CREATE) if connection.dialect.name == "postgresql" else CREATE)
    require(connection)
