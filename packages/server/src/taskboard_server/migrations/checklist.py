"""Checklist preflight and installation inside the ledger transaction."""

import re

from tasks_storage import postgres_ddl


OUTCOME = "CHECK (outcome IS NULL OR (checked = 0 AND outcome IN ('skipped', 'canceled')))"
BASE = (
    "task_id INTEGER NOT NULL REFERENCES tasks (id)",
    "position INTEGER NOT NULL",
    "label TEXT NOT NULL",
    "checked INTEGER NOT NULL DEFAULT 0",
)
ADDITIONS = (
    "started_at TEXT", "started_by TEXT", "completed_at TEXT", "completed_by TEXT",
    f"outcome TEXT {OUTCOME}", "resolved_at TEXT", "resolved_by TEXT",
    "removed INTEGER NOT NULL DEFAULT 0 CHECK (removed IN (0, 1))",
)


def definition(fields):
    return f"CREATE TABLE IF NOT EXISTS task_steps ({', '.join(fields)}, PRIMARY KEY (task_id, position))"


CREATE = definition(BASE + ADDITIONS)
CORE = definition(BASE)
INVALID = "Missing or incompatible task_steps. Restore a verified checklist before proceeding."
LEGACY = "Legacy task_steps requires explicit upgrade."


# 224ff214 had eight fields. 40ce9e3d added removed before the outcome fields.
EIGHT = BASE + ADDITIONS[:4]
NINE = EIGHT + ADDITIONS[-1:]
LAYOUTS = (BASE, EIGHT, NINE, BASE + ADDITIONS, NINE + ADDITIONS[4:7])


def tokens(sql):
    return re.findall(r"'[^']*'|\w+|[^\s]", sql)


def verified_fields(columns, integer):
    names = [column[0] for column in columns]
    for fields in LAYOUTS:
        if names != [field.split()[0] for field in fields]:
            continue
        expected = [
            (name, integer if " INTEGER" in field else "TEXT", "NOT NULL" in field,
             "0" if "DEFAULT 0" in field else None)
            for name, field in zip(names, fields)
        ]
        if columns == expected:
            return fields
    raise ValueError(INVALID)


def sqlite_layout(db, *, allow_legacy=False):
    rows = list(db.execute("PRAGMA main.table_xinfo(task_steps)"))
    fields = verified_fields([(r[1], r[2], bool(r[3]), r[4]) for r in rows], "INTEGER")
    if [r[5] for r in rows] != [1, 2] + [0] * (len(fields) - 2) or any(r[6] for r in rows):
        raise ValueError(INVALID)
    row = db.execute("SELECT sql FROM main.sqlite_schema WHERE type='table' AND name='task_steps'").fetchone()
    if not row or any(index[2] and index[3] != "pk" for index in db.execute("PRAGMA main.index_list(task_steps)")):
        raise ValueError(INVALID)
    ddl = row[0].replace('"task_steps"', 'task_steps', 1)
    if tokens(ddl) != tokens(definition(fields).replace("IF NOT EXISTS ", "")):
        raise ValueError(INVALID)
    if len(fields) < 12 and not allow_legacy:
        raise ValueError(LEGACY)
    if db.execute("PRAGMA main.foreign_key_check(task_steps)").fetchone():
        raise ValueError(INVALID)
    if len(fields) >= 9 and db.execute("SELECT 1 FROM task_steps WHERE removed NOT IN (0,1) LIMIT 1").fetchone():
        raise ValueError(INVALID)
    if len(fields) == 12 and db.execute(
        """SELECT 1 FROM task_steps WHERE outcome IS NOT NULL
           AND (checked <> 0 OR outcome NOT IN ('skipped','canceled')) LIMIT 1"""
    ).fetchone():
        raise ValueError(INVALID)
    return len(fields)


def layout(connection, *, allow_legacy=False):
    if connection.dialect.name == "sqlite":
        return sqlite_layout(connection.connection.driver_connection, allow_legacy=allow_legacy)
    columns = list(connection.exec_driver_sql("""
        SELECT attname, format_type(atttypid, atttypmod), attnotnull, pg_get_expr(adbin, adrelid)
        FROM pg_attribute LEFT JOIN pg_attrdef ON adrelid=attrelid AND adnum=attnum
        WHERE attrelid=to_regclass('task_steps') AND attnum>0 AND NOT attisdropped ORDER BY attnum
    """))
    verified_fields([(name, kind.upper(), required, default) for name, kind, required, default in columns], "BIGINT")
    constraints = ['PRIMARY KEY (task_id, "position")', 'FOREIGN KEY (task_id) REFERENCES tasks(id)']
    if len(columns) >= 9:
        constraints.append("CHECK ((removed = ANY (ARRAY[(0)::bigint, (1)::bigint])))")
    if len(columns) == 12:
        constraints.append(
            "CHECK (((outcome IS NULL) OR ((checked = 0) AND (outcome = ANY (ARRAY['skipped'::text, 'canceled'::text])))))"
        )
    actual = connection.exec_driver_sql("""
        SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid=to_regclass('task_steps')
    """).scalars().all()
    if sorted(actual) != sorted(constraints):
        raise ValueError(INVALID)
    if connection.exec_driver_sql("""
        SELECT 1 FROM pg_index WHERE indrelid=to_regclass('task_steps') AND indisunique AND NOT indisprimary
    """).first():
        raise ValueError(INVALID)
    if len(columns) < 12 and not allow_legacy:
        raise ValueError(LEGACY)
    return len(columns)


def install(connection, width):
    statements = [CREATE]
    if width:
        missing = {4: ADDITIONS, 8: ADDITIONS[4:], 9: ADDITIONS[4:7]}[width]
        statements = [f"ALTER TABLE task_steps ADD COLUMN {field}" for field in missing]
    for statement in statements:
        connection.exec_driver_sql(postgres_ddl(statement) if connection.dialect.name == "postgresql" else statement)
    layout(connection)


def pre_priority(connection):
    """Recognize only the installed SQLite priority fixture, after settings validation."""
    if connection.dialect.name != "sqlite":
        return False
    from taskboard_server.migrations.settings import CREATE_SETTINGS

    objects = connection.exec_driver_sql("""
        SELECT type, name, sql FROM main.sqlite_schema WHERE name NOT GLOB 'sqlite_*'
    """).all()
    # SQLite allows a trigger and a table to share a name.
    if len(objects) != 3 or any(kind != "table" for kind, _, _ in objects):
        return False
    tables = {name: sql for _, name, sql in objects}
    return (tables.keys() == {"board_settings", "tasks", "events"}
            and tokens(tables["board_settings"]) == tokens(CREATE_SETTINGS)
            and tokens(tables["tasks"]) == tokens("""
                CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT, dri TEXT, brief TEXT)
            """)
            and tokens(tables["events"]) == tokens("""
                CREATE TABLE events (id INTEGER PRIMARY KEY, task_id INTEGER, action TEXT, actor TEXT,
                                     at TEXT, state TEXT, note TEXT, waiting_on TEXT, links TEXT)
            """))
