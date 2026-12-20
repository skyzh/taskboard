"""Own the Reports Summary tab ledger. The ledger index migration owns its indexes."""

from taskboard_server.migrations.checklist import tokens


TABLE = """CREATE TABLE reports_presence (
        viewer TEXT NOT NULL REFERENCES board_principals (ledger_key),
        view_id TEXT NOT NULL,
        visit BIGINT NOT NULL,
        active BOOLEAN NOT NULL,
        project TEXT NOT NULL,
        expires_at BIGINT NOT NULL,
        PRIMARY KEY (viewer, view_id)
    )"""
INVALID = "Invalid reports_presence. Verify viewer, tab key and visit fields before upgrading."


def sqlite_present(connection):
    rows = connection.exec_driver_sql("""
        SELECT type, sql FROM main.sqlite_schema WHERE lower(name) = 'reports_presence'
    """).all()
    if not rows:
        return False
    if len(rows) != 1 or rows[0][0] != "table" or tokens(rows[0][1] or "") != tokens(TABLE):
        raise ValueError(INVALID)
    if any(row[2] and row[3] != "pk" for row in connection.exec_driver_sql("PRAGMA main.index_list(reports_presence)")):
        raise ValueError(INVALID)
    if connection.exec_driver_sql("PRAGMA main.foreign_key_check(reports_presence)").first():
        raise ValueError(INVALID)
    return True


def postgres_present(connection):
    relation = connection.exec_driver_sql("""
        SELECT oid, relkind, relpersistence FROM pg_class
        WHERE relnamespace = current_schema()::regnamespace AND relname = 'reports_presence'
    """).first()
    if not relation:
        return False
    oid, kind, persistence = relation
    if kind != "r" or persistence != "p":
        raise ValueError(INVALID)
    columns = connection.exec_driver_sql("""
        SELECT attname, format_type(atttypid, atttypmod), attnotnull AND NOT atthasdef AND attidentity = ''
        FROM pg_attribute WHERE attrelid = %s AND attnum > 0 AND NOT attisdropped ORDER BY attnum
    """, (oid,)).all()
    if columns != [
        ("viewer", "text", True), ("view_id", "text", True), ("visit", "bigint", True),
        ("active", "boolean", True), ("project", "text", True), ("expires_at", "bigint", True),
    ]:
        raise ValueError(INVALID)
    keys = connection.exec_driver_sql("""
        SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = %s AND contype <> 'n'
    """, (oid,)).scalars()
    if sorted(keys) != ["FOREIGN KEY (viewer) REFERENCES board_principals(ledger_key)",
                        "PRIMARY KEY (viewer, view_id)"]:
        raise ValueError(INVALID)
    if connection.exec_driver_sql("""
        SELECT 1 FROM pg_index WHERE indrelid = %s AND (NOT indisvalid OR (indisunique AND NOT indisprimary))
    """, (oid,)).first():
        raise ValueError(INVALID)
    return True


def missing(connection, *, seed=False):
    present = sqlite_present if connection.dialect.name == "sqlite" else postgres_present
    if present(connection):
        return False
    # Presence shipped before the first stamp. A lost leave marker can reopen a departed tab.
    if not seed:
        raise ValueError("Missing reports_presence on an existing ledger.")
    return True
