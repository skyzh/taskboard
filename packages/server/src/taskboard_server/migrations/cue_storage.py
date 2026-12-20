"""Validate watcher history before either table is installed."""

from datetime import datetime

from tasks_storage import postgres_ddl
from taskboard_server.migrations.checklist import tokens

SCHEMA = """
    CREATE TABLE cue_pauses (
        task_id INTEGER NOT NULL REFERENCES tasks (id),
        owner TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('stalled', 'goal')),
        reason TEXT NOT NULL,
        until_at TEXT NOT NULL,
        PRIMARY KEY (task_id, owner, kind)
    )
"""


ACKNOWLEDGMENTS_SCHEMA = """
    CREATE TABLE stalled_cue_acknowledgments (
        task_id INTEGER NOT NULL REFERENCES tasks (id),
        owner TEXT NOT NULL,
        source_event_id INTEGER NOT NULL REFERENCES events (id),
        acknowledged_at TEXT NOT NULL,
        PRIMARY KEY (task_id, owner)
    )
"""


TABLES = {"cue_pauses": SCHEMA, "stalled_cue_acknowledgments": ACKNOWLEDGMENTS_SCHEMA}


def sqlite_valid(connection, name, sql):
    # Keep literal case significant in the kind constraint.
    if tokens(sql or "") != tokens(TABLES[name]):
        return False
    return not any(row[2] and row[3] != "pk"
                   for row in connection.exec_driver_sql(f"PRAGMA main.index_list({name})"))


def postgres_valid(connection, name):
    columns = connection.exec_driver_sql(f"""
        SELECT attname, format_type(atttypid, atttypmod), attnotnull AND NOT atthasdef AND attidentity = ''
        FROM pg_attribute WHERE attrelid = '{name}'::regclass AND attnum > 0 AND NOT attisdropped ORDER BY attnum
    """).all()
    fields = [("task_id", "bigint", True), ("owner", "text", True)]
    expected = ["FOREIGN KEY (task_id) REFERENCES tasks(id)"]
    if name == "cue_pauses":
        fields.extend([("kind", "text", True), ("reason", "text", True), ("until_at", "text", True)])
        expected.extend(["PRIMARY KEY (task_id, owner, kind)",
                         "CHECK ((kind = ANY (ARRAY['stalled'::text, 'goal'::text])))"])
    else:
        fields.extend([("source_event_id", "bigint", True), ("acknowledged_at", "text", True)])
        expected.extend(["PRIMARY KEY (task_id, owner)", "FOREIGN KEY (source_event_id) REFERENCES events(id)"])
    constraints = connection.exec_driver_sql(f"""
        SELECT pg_get_constraintdef(oid) FROM pg_constraint
        WHERE conrelid = '{name}'::regclass AND contype <> 'n'
    """).scalars()
    return (columns == fields and sorted(constraints) == sorted(expected)
            and not connection.exec_driver_sql(f"""
                SELECT 1 FROM pg_index WHERE indrelid = '{name}'::regclass
                  AND (NOT indisvalid OR (indisunique AND NOT indisprimary))
            """).first())


def valid_time(value):
    if not isinstance(value, str) or not value.endswith("Z"):
        return False
    try:
        return datetime.fromisoformat(value).isoformat(timespec="seconds").replace("+00:00", "Z") == value
    except ValueError:
        return False


def validate(connection):
    sqlite = connection.dialect.name == "sqlite"
    objects = connection.exec_driver_sql("""
        SELECT name, type, sql FROM main.sqlite_schema
        WHERE lower(name) IN ('cue_pauses', 'stalled_cue_acknowledgments')
    """ if sqlite else """
        SELECT relname, relkind, NULL FROM pg_class WHERE relnamespace = current_schema()::regnamespace
          AND relname IN ('cue_pauses', 'stalled_cue_acknowledgments')
    """)
    missing = list(TABLES)
    for name, kind, sql in objects:
        if (name not in missing or (sqlite and (kind != "table" or not sqlite_valid(connection, name, sql)))
                or (not sqlite and (kind != "r" or not postgres_valid(connection, name)))):
            raise ValueError(f"Invalid {name} storage. Restore a verified backup.")
        missing.remove(name)
    if missing == ["cue_pauses"]:
        raise ValueError("Missing cue_pauses alongside existing acknowledgments. Restore a verified backup.")
    # Historical owners and older events remain valid after a handoff.
    if "cue_pauses" not in missing:
        for task, owner, kind, reason, until in connection.exec_driver_sql("""
            SELECT t.id, p.owner, p.kind, p.reason, p.until_at
            FROM cue_pauses p LEFT JOIN tasks t ON t.id = p.task_id
        """):
            if (task is None or not isinstance(owner, str) or not owner.strip() or kind not in ("stalled", "goal")
                    or not isinstance(reason, str) or not reason.strip() or not valid_time(until)):
                raise ValueError("Invalid cue_pauses row. Restore a verified backup.")
    if "stalled_cue_acknowledgments" not in missing:
        for event, owner, stamp in connection.exec_driver_sql("""
            SELECT e.id, a.owner, a.acknowledged_at FROM stalled_cue_acknowledgments a
            LEFT JOIN tasks t ON t.id = a.task_id
            LEFT JOIN events e ON e.id = a.source_event_id AND e.task_id = t.id
        """):
            if event is None or not isinstance(owner, str) or not owner.strip() or not valid_time(stamp):
                raise ValueError("Invalid stalled_cue_acknowledgments row. Restore a verified backup.")
    return missing


def install(connection, missing):
    for name in missing:
        sql = TABLES[name]
        connection.exec_driver_sql(postgres_ddl(sql) if connection.dialect.name == "postgresql" else sql)
