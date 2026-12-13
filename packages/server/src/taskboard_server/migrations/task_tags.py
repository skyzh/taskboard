"""Install the tag table before 0016 creates its lookup index."""

from tasks_storage import postgres_ddl


SCHEMA = """
    CREATE TABLE IF NOT EXISTS task_tags (
        task_id INTEGER NOT NULL REFERENCES tasks (id),
        tag TEXT NOT NULL,
        PRIMARY KEY (task_id, tag)
    )
    """
# Revision 0016 validates its own index, including incorrect uniqueness.
LOOKUP = "task_tags_by_tag"
DAMAGED = "Taskboard requires an intact task_tags table. Restore a verified backup before continuing."


def require_sqlite_tags(db):
    # The shipped definition uses binary comparisons for both the tag and its key.
    row = db.execute("SELECT sql FROM sqlite_schema WHERE type = 'table' AND name = 'task_tags'").fetchone()
    expected = SCHEMA.replace(" IF NOT EXISTS", "")
    if (not row or row[0].lower().split() != expected.lower().split()
            or any(r[2] and r[3] != "pk" and r[1] != LOOKUP for r in db.execute("PRAGMA index_list(task_tags)"))):
        raise ValueError(DAMAGED)


def require_tags(connection):
    if connection.dialect.name == "sqlite":
        require_sqlite_tags(connection.connection.driver_connection)
        return
    from sqlalchemy import inspect

    catalog = inspect(connection)
    table = "task_tags"
    if not catalog.has_table(table):
        raise ValueError(DAMAGED)
    columns = [(c["name"], str(c["type"]), c["nullable"], c["default"]) for c in catalog.get_columns(table)]
    keys = catalog.get_foreign_keys(table)
    if (columns != [("task_id", "BIGINT", False, None), ("tag", "TEXT", False, None)]
            or catalog.get_pk_constraint(table)["constrained_columns"] != ["task_id", "tag"]
            or len(keys) != 1 or keys[0]["constrained_columns"] != ["task_id"]
            or keys[0]["referred_schema"] not in (None, catalog.default_schema_name)
            or keys[0]["referred_table"] != "tasks" or keys[0]["referred_columns"] != ["id"]
            or any(keys[0]["options"].get(action, "NO ACTION") != "NO ACTION" for action in ("onupdate", "ondelete"))
            or any(index["unique"] and index["name"] != LOOKUP for index in catalog.get_indexes(table))):
        raise ValueError(DAMAGED)


def install_tags(connection):
    connection.exec_driver_sql(postgres_ddl(SCHEMA) if connection.dialect.name == "postgresql" else SCHEMA)
