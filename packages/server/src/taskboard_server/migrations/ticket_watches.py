"""Adopt personal ticket subscriptions without advancing either delivery cursor."""

from taskboard_server.migrations import checklist
from tasks_storage import postgres_ddl
import watches


MISSING = "Missing task_watches. Stop for operator review and restore verified subscriptions and cutoffs."
INVALID = "Invalid task_watches. Review subscription keys, modes and event cutoffs before upgrading."
BASE = ("task_id", "watcher", "after_event")


def sqlite_fields(connection):
    rows = connection.exec_driver_sql("""
        SELECT type, sql FROM main.sqlite_schema WHERE lower(name) = 'task_watches'
        UNION ALL SELECT type, sql FROM temp.sqlite_schema WHERE lower(name) = 'task_watches'
    """).all()
    if not rows:
        return None
    if len(rows) != 1 or rows[0][0] != "table":
        raise ValueError(INVALID)
    names = [row[1] for row in connection.exec_driver_sql("PRAGMA main.table_xinfo(task_watches)")]
    # SQLite inserts ALTER additions immediately before the table constraint.
    if tuple(names[:3]) != BASE or not set(names[3:]) <= watches.TICKET_ADDITIONS.keys():
        raise ValueError(INVALID)
    fields = ["task_id INTEGER NOT NULL REFERENCES tasks (id)", "watcher TEXT NOT NULL", "after_event INTEGER NOT NULL"]
    fields.extend(watches.TICKET_ADDITIONS[name] for name in names[3:])
    expected = f"CREATE TABLE task_watches ({', '.join(fields)}, PRIMARY KEY (task_id, watcher))"
    if checklist.tokens(rows[0][1] or "") != checklist.tokens(expected):
        raise ValueError(INVALID)
    unique = [r[3] for r in connection.exec_driver_sql("PRAGMA main.index_list(task_watches)") if r[2]]
    if unique != ["pk"] or connection.exec_driver_sql("PRAGMA main.foreign_key_check(task_watches)").first():
        raise ValueError(INVALID)
    return set(names)


def postgres_fields(connection):
    relation = connection.exec_driver_sql("""
        SELECT oid, relkind, relpersistence, relnamespace = current_schema()::regnamespace
               AND oid = to_regclass('task_watches')
        FROM pg_class WHERE relname = 'task_watches'
          AND (relnamespace = current_schema()::regnamespace OR oid = to_regclass('task_watches'))
    """).first()
    if not relation:
        return None
    oid = relation[0]
    if tuple(relation[1:]) != ("r", "p", True):
        raise ValueError(INVALID)
    columns = connection.exec_driver_sql("""
        SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, pg_get_expr(d.adbin, d.adrelid),
               a.attidentity = '' AND a.attgenerated = '' AND a.attcollation = t.typcollation
        FROM pg_attribute a JOIN pg_type t ON t.oid = a.atttypid
        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum
    """, (oid,)).all()
    expected = {
        "task_id": ("bigint", True, None), "watcher": ("text", True, None), "after_event": ("bigint", True, None),
        "watch_mode": ("text", True, "'summary_and_inbox'::text"),
        "inbox_after_event": ("bigint", False, None), "summary_enabled": ("bigint", True, "1"),
    }
    names = [row[0] for row in columns]
    if tuple(names[:3]) != BASE or any(not row[4] or expected.get(row[0]) != row[1:4] for row in columns):
        raise ValueError(INVALID)
    keys = ["PRIMARY KEY (task_id, watcher)", "FOREIGN KEY (task_id) REFERENCES tasks(id)"]
    if "watch_mode" in names:
        keys.append("CHECK ((watch_mode = ANY (ARRAY['summary_only'::text, 'summary_and_inbox'::text])))")
    if "summary_enabled" in names:
        keys.append("CHECK ((summary_enabled = ANY (ARRAY[(0)::bigint, (1)::bigint])))")
    constraints = connection.exec_driver_sql("""
        SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = %s AND contype <> 'n'
    """, (oid,)).scalars()
    if sorted(constraints) != sorted(keys) or connection.exec_driver_sql("""
        SELECT 1 FROM pg_index WHERE indrelid = %s AND (NOT indisvalid OR (indisunique AND NOT indisprimary))
    """, (oid,)).first():
        raise ValueError(INVALID)
    return set(names)


def layout(connection, *, allow_missing=False):
    sqlite = connection.dialect.name == "sqlite"
    fields = sqlite_fields(connection) if sqlite else postgres_fields(connection)
    if fields is None:
        if allow_missing:
            return None
        raise ValueError(MISSING)
    invalid = ["after_event < 0"]
    if "inbox_after_event" in fields:
        invalid.append("inbox_after_event < 0")
    if "watch_mode" in fields:
        invalid.append("watch_mode NOT IN ('summary_only', 'summary_and_inbox')")
    if "summary_enabled" in fields:
        invalid.append("summary_enabled NOT IN (0, 1)")
        if "watch_mode" in fields:
            invalid.append("(summary_enabled = 0 AND watch_mode = 'summary_only')")
    if sqlite:
        for name in fields:
            kind = "text" if name in ("watcher", "watch_mode") else "integer"
            allowed = "'integer','null'" if name == "inbox_after_event" else f"'{kind}'"
            invalid.append(f"typeof({name}) NOT IN ({allowed})")
    if connection.exec_driver_sql("SELECT 1 FROM task_watches WHERE " + " OR ".join(invalid) + " LIMIT 1").first():
        raise ValueError(INVALID)
    return fields


def install(connection, fields):
    ddl = postgres_ddl if connection.dialect.name == "postgresql" else str
    if fields is None:
        connection.exec_driver_sql(ddl(watches.TICKET_TABLE))
        return
    for name, field in watches.TICKET_ADDITIONS.items():
        if name not in fields:
            connection.exec_driver_sql(ddl(f"ALTER TABLE task_watches ADD COLUMN {field}"))
