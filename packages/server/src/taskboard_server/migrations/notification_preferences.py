"""Validate existing preference storage before startup or snapshot import."""

from taskboard_server.migrations.checklist import tokens


CREATE = """
    CREATE TABLE IF NOT EXISTS notification_preferences (
        principal TEXT PRIMARY KEY REFERENCES board_principals (ledger_key),
        task_creations INTEGER NOT NULL CHECK (task_creations IN (0, 1))
    )
"""
INVALID = "Incompatible notification_preferences. Restore verified notification preferences."
INVALID_ROWS = """
    SELECT 1 FROM notification_preferences p
    LEFT JOIN board_principals b ON b.ledger_key = p.principal
    WHERE b.ledger_key IS NULL OR p.task_creations IS NULL OR p.task_creations NOT IN (0, 1)
    LIMIT 1
"""


def require_recorded_preferences(execute, *, present):
    # The API upserts and audits in one transaction, including a return to the default.
    # Without a surviving principal the event alone cannot prove a current choice.
    query = """
        SELECT 1 FROM audit_events a
        JOIN board_principals b ON b.ledger_key = a.record_id
        WHERE a.scope = 'private' AND a.operation = 'set-notification-preferences'
          AND a.record_type = 'notification_preferences' AND a.actor = a.record_id
    """
    if present:
        query += " AND NOT EXISTS (SELECT 1 FROM notification_preferences p WHERE p.principal = a.record_id)"
    if execute(query + " LIMIT 1").fetchone():
        raise ValueError(INVALID)


def require_sqlite(db):
    tables = dict(db.execute("""
        SELECT lower(name), sql FROM main.sqlite_schema WHERE type='table'
          AND name COLLATE NOCASE IN ('notification_preferences', 'board_principals', 'audit_events')
    """))
    present = "notification_preferences" in tables
    if not present:
        if "audit_events" in tables and "board_principals" in tables:
            require_recorded_preferences(db.execute, present=False)
        return
    sql = tables["notification_preferences"].replace('"notification_preferences"', "notification_preferences", 1)
    if tokens(sql) != tokens(CREATE.replace("IF NOT EXISTS ", "")):
        raise ValueError(INVALID)
    indexes = db.execute("PRAGMA main.index_list(notification_preferences)")
    if any(index[2] and index[3] != "pk" for index in indexes):
        raise ValueError(INVALID)
    # SQLite permits NULL in a TEXT PRIMARY KEY. The join also catches those rows.
    if "board_principals" not in tables:
        raise ValueError(INVALID)
    if db.execute(INVALID_ROWS).fetchone():
        raise ValueError(INVALID)
    if "audit_events" in tables:
        require_recorded_preferences(db.execute, present=True)


def require(connection):
    if connection.dialect.name == "sqlite":
        return require_sqlite(connection.connection.driver_connection)
    present, audit, principals = connection.exec_driver_sql("""
        SELECT to_regclass('notification_preferences'), to_regclass('audit_events'), to_regclass('board_principals')
    """).one()
    if not present:
        if audit and principals:
            require_recorded_preferences(connection.exec_driver_sql, present=False)
        return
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
    if audit:
        require_recorded_preferences(connection.exec_driver_sql, present=True)
