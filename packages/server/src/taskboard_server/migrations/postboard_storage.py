"""Install the project/DRI key and its revision history as one unit."""

from sqlalchemy import inspect

from taskboard_server.migrations.checklist import tokens
from tasks_storage import postgres_ddl


SCHEMA = (
    """CREATE TABLE dri_postboards (
        project TEXT NOT NULL REFERENCES projects (prefix),
        dri TEXT NOT NULL REFERENCES board_principals (ledger_key),
        autonomous_enabled INTEGER NOT NULL CHECK (autonomous_enabled IN (0, 1)),
        PRIMARY KEY (project, dri)
    )""",
    """CREATE TABLE dri_postboard_revisions (
        project TEXT NOT NULL,
        dri TEXT NOT NULL,
        revision_id BIGINT NOT NULL,
        content TEXT NOT NULL,
        source_ids TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        updated_by TEXT NOT NULL REFERENCES board_principals (ledger_key),
        PRIMARY KEY (project, dri, revision_id),
        FOREIGN KEY (project, dri) REFERENCES dri_postboards (project, dri)
    )""",
)


TABLES = ("dri_postboards", "dri_postboard_revisions")
INVALID = "Invalid dri_postboards or dri_postboard_revisions. Verify the pair before upgrading."


def sqlite_table(connection, name, ddl):
    rows = connection.exec_driver_sql(
        "SELECT type, sql FROM main.sqlite_schema WHERE lower(name) = ?", (name,)
    ).all()
    if not rows:
        return False
    if len(rows) != 1 or rows[0][0] != "table" or tokens(rows[0][1] or "") != tokens(ddl):
        raise ValueError(INVALID)
    if any(row[2] and row[3] != "pk" for row in connection.exec_driver_sql(f"PRAGMA main.index_list({name})")):
        raise ValueError(INVALID)
    return True


def postgres_table(connection, name):
    relation = connection.exec_driver_sql("""
        SELECT oid, relkind, relpersistence FROM pg_class
        WHERE relnamespace = current_schema()::regnamespace AND relname = %s
    """, (name,)).first()
    if not relation:
        return False
    oid, kind, persistence = relation
    # UNLOGGED tables have the same columns and keys but lose rows after a crash.
    if kind != "r" or persistence != "p":
        raise ValueError(INVALID)
    columns = connection.exec_driver_sql("""
        SELECT attname, format_type(atttypid, atttypmod), attnotnull AND NOT atthasdef AND attidentity = ''
        FROM pg_attribute WHERE attrelid = %s AND attnum > 0 AND NOT attisdropped ORDER BY attnum
    """, (oid,)).all()
    expected = [("project", "text", True), ("dri", "text", True)]
    if name == "dri_postboards":
        expected.append(("autonomous_enabled", "bigint", True))
        keys = [
            "CHECK ((autonomous_enabled = ANY (ARRAY[(0)::bigint, (1)::bigint])))",
            "FOREIGN KEY (dri) REFERENCES board_principals(ledger_key)",
            "FOREIGN KEY (project) REFERENCES projects(prefix)",
            "PRIMARY KEY (project, dri)",
        ]
    else:
        expected += [("revision_id", "bigint", True), ("content", "text", True),
                     ("source_ids", "text", True), ("updated_at", "text", True), ("updated_by", "text", True)]
        keys = [
            "FOREIGN KEY (project, dri) REFERENCES dri_postboards(project, dri)",
            "FOREIGN KEY (updated_by) REFERENCES board_principals(ledger_key)",
            "PRIMARY KEY (project, dri, revision_id)",
        ]
    constraints = connection.exec_driver_sql("""
        SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = %s AND contype <> 'n'
    """, (oid,)).scalars()
    if columns != expected or sorted(constraints) != keys:
        raise ValueError(INVALID)
    if connection.exec_driver_sql("""
        SELECT 1 FROM pg_index WHERE indrelid = %s AND (NOT indisvalid OR (indisunique AND NOT indisprimary))
    """, (oid,)).first():
        raise ValueError(INVALID)
    return True


def present(connection):
    sqlite = connection.dialect.name == "sqlite"
    pair = [sqlite_table(connection, name, ddl) if sqlite else postgres_table(connection, name)
            for name, ddl in zip(TABLES, SCHEMA)]
    if not any(pair):
        return False
    if not all(pair):
        raise ValueError(INVALID)
    if sqlite:
        for name in TABLES:
            if connection.exec_driver_sql(f"PRAGMA main.foreign_key_check({name})").first():
                raise ValueError(INVALID)
        if connection.exec_driver_sql(
            "SELECT 1 FROM dri_postboards WHERE autonomous_enabled NOT IN (0, 1) LIMIT 1"
        ).first():
            raise ValueError(INVALID)
    return True


def install(connection):
    catalog = inspect(connection)
    if not all(catalog.has_table(name) for name in ("projects", "board_principals")):
        raise ValueError(INVALID)
    for statement in SCHEMA:
        connection.exec_driver_sql(postgres_ddl(statement) if connection.dialect.name == "postgresql" else statement)
    present(connection)
