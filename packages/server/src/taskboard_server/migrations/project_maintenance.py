"""Install project schedule bindings only when bootstrapping a fresh ledger."""

from tasks_storage import postgres_ddl


SCHEMA = """
    CREATE TABLE IF NOT EXISTS project_maintenance (
        project TEXT PRIMARY KEY REFERENCES projects (prefix),
        definition_id INTEGER NOT NULL UNIQUE REFERENCES recurring_definitions (id),
        members TEXT NOT NULL DEFAULT '[]'
    )
"""
DAMAGED = "Taskboard requires an intact project_maintenance table. Restore a verified backup before continuing."


def require_sqlite_maintenance(db):
    row = db.execute("SELECT sql FROM sqlite_schema WHERE type = 'table' AND name = 'project_maintenance'").fetchone()
    expected = SCHEMA.replace(" IF NOT EXISTS", "")
    if (not row or row[0].lower().split() != expected.lower().split()
            or any(r[2] and r[3] == "c" for r in db.execute("PRAGMA index_list(project_maintenance)"))):
        raise ValueError(DAMAGED)


def require_maintenance(connection):
    if connection.dialect.name == "sqlite":
        require_sqlite_maintenance(connection.connection.driver_connection)
        return
    from sqlalchemy import inspect

    catalog = inspect(connection)
    table = "project_maintenance"
    if not catalog.has_table(table):
        raise ValueError(DAMAGED)
    columns = [(c["name"], str(c["type"]), c["nullable"], c["default"]) for c in catalog.get_columns(table)]
    keys = catalog.get_foreign_keys(table)
    references = {(tuple(k["constrained_columns"]), k["referred_table"], tuple(k["referred_columns"])) for k in keys}
    unique = [index for index in catalog.get_indexes(table) if index["unique"]]
    if (columns != [("project", "TEXT", False, None), ("definition_id", "BIGINT", False, None),
                    ("members", "TEXT", False, "'[]'::text")]
            or catalog.get_pk_constraint(table)["constrained_columns"] != ["project"]
            or len(unique) != 1 or unique[0]["column_names"] != ["definition_id"]
            or "postgresql_where" in unique[0].get("dialect_options", {})
            or references != {(("project",), "projects", ("prefix",)), (("definition_id",), "recurring_definitions", ("id",))}
            or any(key["referred_schema"] not in (None, catalog.default_schema_name) for key in keys)
            or any(key["options"].get(action, "NO ACTION") != "NO ACTION"
                   for key in keys for action in ("onupdate", "ondelete"))):
        raise ValueError(DAMAGED)


def install_maintenance(connection):
    connection.exec_driver_sql(postgres_ddl(SCHEMA) if connection.dialect.name == "postgresql" else SCHEMA)
