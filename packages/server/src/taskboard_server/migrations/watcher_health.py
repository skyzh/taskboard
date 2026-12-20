"""Preserve local watcher reports on upgrade. Snapshot sources exclude them."""

import re

from taskboard_server.migrations.checklist import tokens
from taskboard_server.migrations.cue_storage import valid_time
from tasks_storage import postgres_ddl


SCHEMA = """
CREATE TABLE watcher_health (
    project TEXT NOT NULL REFERENCES projects (prefix),
    owner TEXT NOT NULL REFERENCES board_principals (ledger_key),
    revision TEXT,
    state TEXT NOT NULL CHECK (state IN ('running', 'exited')),
    stalled INTEGER NOT NULL CHECK (stalled IN (0, 1)),
    goals INTEGER NOT NULL CHECK (goals IN (0, 1)),
    reported_at TEXT NOT NULL,
    PRIMARY KEY (project, owner)
)
"""

INVALID = "Invalid watcher_health storage. Restore a verified backup."


def sqlite_present(connection):
    rows = connection.exec_driver_sql("""
        SELECT type, sql FROM main.sqlite_schema WHERE lower(name) = 'watcher_health'
    """).all()
    if not rows:
        return False
    if len(rows) != 1 or rows[0][0] != "table" or tokens(rows[0][1] or "") != tokens(SCHEMA):
        raise ValueError(INVALID)
    if any(row[2] and row[3] != "pk" for row in connection.exec_driver_sql("PRAGMA main.index_list(watcher_health)")):
        raise ValueError(INVALID)
    return True


def postgres_present(connection):
    kind = connection.exec_driver_sql("""
        SELECT relkind FROM pg_class WHERE relnamespace = current_schema()::regnamespace AND relname = 'watcher_health'
    """).scalar()
    if kind is None:
        return False
    if kind != "r":
        raise ValueError(INVALID)
    columns = connection.exec_driver_sql("""
        SELECT attname, format_type(atttypid, atttypmod), attnotnull, atthasdef OR attidentity <> ''
        FROM pg_attribute WHERE attrelid = 'watcher_health'::regclass
          AND attnum > 0 AND NOT attisdropped ORDER BY attnum
    """).all()
    if columns != [
        ("project", "text", True, False), ("owner", "text", True, False), ("revision", "text", False, False),
        ("state", "text", True, False), ("stalled", "bigint", True, False), ("goals", "bigint", True, False),
        ("reported_at", "text", True, False),
    ]:
        raise ValueError(INVALID)
    constraints = connection.exec_driver_sql("""
        SELECT pg_get_constraintdef(oid) FROM pg_constraint
        WHERE conrelid = 'watcher_health'::regclass AND contype <> 'n'
    """).scalars()
    if sorted(constraints) != [
        "CHECK ((goals = ANY (ARRAY[(0)::bigint, (1)::bigint])))",
        "CHECK ((stalled = ANY (ARRAY[(0)::bigint, (1)::bigint])))",
        "CHECK ((state = ANY (ARRAY['running'::text, 'exited'::text])))",
        "FOREIGN KEY (owner) REFERENCES board_principals(ledger_key)",
        "FOREIGN KEY (project) REFERENCES projects(prefix)",
        "PRIMARY KEY (project, owner)",
    ]:
        raise ValueError(INVALID)
    if connection.exec_driver_sql("""
        SELECT 1 FROM pg_index WHERE indrelid = 'watcher_health'::regclass
          AND (NOT indisvalid OR (indisunique AND NOT indisprimary))
    """).first():
        raise ValueError(INVALID)
    return True


def present(connection):
    exists = sqlite_present if connection.dialect.name == "sqlite" else postgres_present
    if not exists(connection):
        return False
    # Project membership can change after a report. Validate its original references only.
    for project, owner, revision, state, stalled, goals, stamp in connection.exec_driver_sql("""
        SELECT p.prefix, b.ledger_key, h.revision, h.state, h.stalled, h.goals, h.reported_at
        FROM watcher_health h LEFT JOIN projects p ON p.prefix = h.project
        LEFT JOIN board_principals b ON b.ledger_key = h.owner
    """):
        if (project is None or owner is None or state not in ("running", "exited")
                or stalled not in (0, 1) or goals not in (0, 1) or not valid_time(stamp)):
            raise ValueError(INVALID)
        if revision is not None and (not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{40}", revision)):
            raise ValueError(INVALID)
    return True


def install(connection):
    connection.exec_driver_sql(postgres_ddl(SCHEMA) if connection.dialect.name == "postgresql" else SCHEMA)
