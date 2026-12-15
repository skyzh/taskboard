"""Worker ledger layouts before and after runtime metadata was introduced."""

from taskboard_server.migrations.checklist import tokens
from tasks_storage import postgres_ddl


BASE = (
    "id INTEGER PRIMARY KEY", "task_id INTEGER NOT NULL REFERENCES tasks (id)",
    "worker TEXT NOT NULL", "role TEXT NOT NULL", "brief TEXT NOT NULL",
    "effort TEXT NOT NULL", "status TEXT NOT NULL", "handle TEXT",
    "result TEXT", "report TEXT", "disposition TEXT",
)
METADATA = (
    "planned_model TEXT", "planned_runtime TEXT", "model TEXT",
    "runtime TEXT", "session_id TEXT", "session_url TEXT",
)
TIMES = ("assigned_at TEXT NOT NULL", "started_at TEXT", "reported_at TEXT", "finalized_at TEXT")
LEGACY = BASE + TIMES
CURRENT = BASE + METADATA + TIMES
# Existing installations appended metadata after the timestamps.
LAYOUTS = (CURRENT, LEGACY + METADATA, LEGACY)
INVALID = "Missing or incompatible worker_runs. Restore a verified worker ledger before proceeding."


def definition(fields):
    # postgres_ddl recognizes an identity primary key at the start of a line.
    columns = ",\n    ".join(fields)
    return f"CREATE TABLE IF NOT EXISTS worker_runs (\n    {columns}\n)"


CREATE = definition(CURRENT)


def accepted(fields, allow_legacy):
    if fields == LEGACY and not allow_legacy:
        raise ValueError("Legacy worker_runs requires explicit upgrade.")
    return len(fields)


def sqlite_layout(db, *, allow_legacy=False):
    row = db.execute("SELECT sql FROM main.sqlite_schema WHERE type='table' AND name='worker_runs'").fetchone()
    # Revision 0016 checks the named index, including uniqueness.
    if not row or any(i[2] and i[1] != "worker_runs_task" for i in db.execute("PRAGMA main.index_list(worker_runs)")):
        raise ValueError(INVALID)
    ddl = tokens(row[0].replace('"worker_runs"', 'worker_runs', 1))
    for fields in LAYOUTS:
        if ddl == tokens(definition(fields).replace("IF NOT EXISTS ", "")):
            if db.execute("PRAGMA main.foreign_key_check(worker_runs)").fetchone():
                raise ValueError(INVALID)
            return accepted(fields, allow_legacy)
    raise ValueError(INVALID)


def layout(connection, *, allow_legacy=False):
    if connection.dialect.name == "sqlite":
        return sqlite_layout(connection.connection.driver_connection, allow_legacy=allow_legacy)
    columns = connection.exec_driver_sql("""
        SELECT attname, format_type(atttypid, atttypmod), attnotnull, attidentity, atthasdef
        FROM pg_attribute WHERE attrelid=to_regclass('worker_runs') AND attnum>0 AND NOT attisdropped
        ORDER BY attnum
    """).all()
    for fields in LAYOUTS:
        expected = [
            (field.split()[0], "bigint" if " INTEGER" in field else "text",
             i == 0 or "NOT NULL" in field, "d" if i == 0 else "", False)
            for i, field in enumerate(fields)
        ]
        if columns == expected:
            break
    else:
        raise ValueError(INVALID)
    constraints = connection.exec_driver_sql("""
        SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid=to_regclass('worker_runs')
    """).scalars().all()
    if sorted(constraints) != ["FOREIGN KEY (task_id) REFERENCES tasks(id)", "PRIMARY KEY (id)"]:
        raise ValueError(INVALID)
    if connection.exec_driver_sql("""
        SELECT 1 FROM pg_index WHERE indrelid=to_regclass('worker_runs') AND indisunique AND NOT indisprimary
          AND indexrelid <> COALESCE(to_regclass('worker_runs_task'), 0)
    """).first():
        raise ValueError(INVALID)
    return accepted(fields, allow_legacy)


def install(connection, width):
    if width == 0:
        # The parent must exist before this table, and peer_asks needs this table in turn.
        from tasks_core import CREATE_TASKS

        for sql in (CREATE_TASKS, CREATE):
            connection.exec_driver_sql(postgres_ddl(sql) if connection.dialect.name == "postgresql" else sql)
    elif width == len(LEGACY):
        for field in METADATA:
            connection.exec_driver_sql(f"ALTER TABLE worker_runs ADD COLUMN {field}")
    layout(connection)
