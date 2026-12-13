"""Install milestones on first adoption. Keep standalone ledger imports lightweight."""

from tasks_storage import postgres_ddl


SCHEMA = """
    CREATE TABLE IF NOT EXISTS milestones (
        task_id INTEGER PRIMARY KEY REFERENCES tasks (id),
        workstream TEXT NOT NULL,
        prerequisites TEXT NOT NULL
    )
"""
DAMAGED = "Taskboard requires an intact milestones table. Restore a verified backup before continuing."


def require_sqlite_milestones(db):
    columns = [tuple(row)[1:] for row in db.execute("PRAGMA table_info(milestones)")]
    references = [tuple(row)[2:7] for row in db.execute("PRAGMA foreign_key_list(milestones)")]
    if (columns != [("task_id", "INTEGER", 0, None, 1), ("workstream", "TEXT", 1, None, 0),
                    ("prerequisites", "TEXT", 1, None, 0)]
            or references != [("tasks", "task_id", "id", "NO ACTION", "NO ACTION")]
            or any(row[2] for row in db.execute("PRAGMA index_list(milestones)"))):
        raise ValueError(DAMAGED)


def require_milestones(connection):
    if connection.dialect.name == "sqlite":
        require_sqlite_milestones(connection.connection.driver_connection)
        return
    from sqlalchemy import inspect

    catalog = inspect(connection)
    table = "milestones"
    if not catalog.has_table(table):
        raise ValueError(DAMAGED)
    columns = [(c["name"], str(c["type"]), c["nullable"], c["default"]) for c in catalog.get_columns(table)]
    keys = catalog.get_foreign_keys(table)
    if (columns != [("task_id", "BIGINT", False, None), ("workstream", "TEXT", False, None),
                    ("prerequisites", "TEXT", False, None)]
            or catalog.get_pk_constraint(table)["constrained_columns"] != ["task_id"]
            or len(keys) != 1 or keys[0]["constrained_columns"] != ["task_id"]
            or keys[0]["referred_schema"] not in (None, catalog.default_schema_name)
            or keys[0]["referred_table"] != "tasks" or keys[0]["referred_columns"] != ["id"]
            or any(keys[0]["options"].get(action, "NO ACTION") != "NO ACTION" for action in ("onupdate", "ondelete"))
            or any(index["unique"] for index in catalog.get_indexes(table))):
        raise ValueError(DAMAGED)


def install_milestones(connection):
    connection.exec_driver_sql(postgres_ddl(SCHEMA) if connection.dialect.name == "postgresql" else SCHEMA)
