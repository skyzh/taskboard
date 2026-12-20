"""Keep explicit Pacific review times distinct from an unscheduled goal."""

import re

from sqlalchemy import inspect

from taskboard_server.migrations.checklist import tokens
from tasks_storage import postgres_ddl


SCHEMA = """
CREATE TABLE goal_review_times (
    task_id INTEGER PRIMARY KEY REFERENCES task_goals (task_id),
    review_time TEXT NOT NULL
)
"""
INVALID = "Invalid goal_review_times storage. Restore a verified backup."


def sqlite_present(connection):
    rows = connection.exec_driver_sql("""
        SELECT type, sql FROM main.sqlite_schema WHERE lower(name) = 'goal_review_times'
    """).all()
    if not rows:
        return False
    if len(rows) != 1 or rows[0][0] != "table" or tokens(rows[0][1] or "") != tokens(SCHEMA):
        raise ValueError(INVALID)
    if any(row[2] for row in connection.exec_driver_sql("PRAGMA main.index_list(goal_review_times)")):
        raise ValueError(INVALID)
    return True


def postgres_present(connection):
    kind = connection.exec_driver_sql("""
        SELECT relkind FROM pg_class WHERE relnamespace = current_schema()::regnamespace AND relname = 'goal_review_times'
    """).scalar()
    if kind is None:
        return False
    if kind != "r":
        raise ValueError(INVALID)
    columns = connection.exec_driver_sql("""
        SELECT attname, format_type(atttypid, atttypmod), attnotnull, atthasdef OR attidentity <> ''
        FROM pg_attribute WHERE attrelid = 'goal_review_times'::regclass
          AND attnum > 0 AND NOT attisdropped ORDER BY attnum
    """).all()
    if columns != [("task_id", "bigint", True, False), ("review_time", "text", True, False)]:
        raise ValueError(INVALID)
    constraints = connection.exec_driver_sql("""
        SELECT pg_get_constraintdef(oid) FROM pg_constraint
        WHERE conrelid = 'goal_review_times'::regclass AND contype <> 'n'
    """).scalars()
    if sorted(constraints) != ["FOREIGN KEY (task_id) REFERENCES task_goals(task_id)", "PRIMARY KEY (task_id)"]:
        raise ValueError(INVALID)
    if connection.exec_driver_sql("""
        SELECT 1 FROM pg_index WHERE indrelid = 'goal_review_times'::regclass
          AND (NOT indisvalid OR (indisunique AND NOT indisprimary))
    """).first():
        raise ValueError(INVALID)
    return True


def missing(connection, *, seed=False):
    present = sqlite_present if connection.dialect.name == "sqlite" else postgres_present
    if not present(connection):
        if seed:
            return True
        raise ValueError("Missing goal_review_times. Restore a verified backup before upgrade or import.")
    catalog = inspect(connection)
    if not catalog.has_table("task_goals") or catalog.get_pk_constraint("task_goals")["constrained_columns"] != ["task_id"]:
        raise ValueError(INVALID)
    for parent, value in connection.exec_driver_sql("""
        SELECT g.task_id, r.review_time FROM goal_review_times r
        LEFT JOIN task_goals g ON g.task_id = r.task_id
    """):
        if parent is None or not isinstance(value, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
            raise ValueError(INVALID)
    return False


def install(connection):
    connection.exec_driver_sql(postgres_ddl(SCHEMA) if connection.dialect.name == "postgresql" else SCHEMA)
