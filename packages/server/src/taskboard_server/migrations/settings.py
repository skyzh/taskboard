"""Install settings before the first project lookup, under the migration write lock."""

from sqlalchemy import Text, inspect


CREATE_SETTINGS = """
    CREATE TABLE board_settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
"""
INVALID = (
    "The Taskboard board_settings table is missing or has an unsupported layout. "
    "Restore a verified backup or review explicit legacy adoption."
)


def require_settings(connection):
    if connection.dialect.name == "sqlite":
        return require_sqlite_settings(connection.connection.driver_connection)
    catalog = inspect(connection)
    if not catalog.has_table("board_settings"):
        raise ValueError(INVALID)
    columns = {col["name"]: col for col in catalog.get_columns("board_settings")}
    if (columns.keys() != {"key", "value"}
            or any(not isinstance(col["type"], Text) or col.get("computed") for col in columns.values())
            or columns["value"]["nullable"]
            or catalog.get_pk_constraint("board_settings")["constrained_columns"] != ["key"]):
        raise ValueError(INVALID)


def require_sqlite_settings(db):
    """Validate an operator connection without opening another writer."""
    columns = {row[1]: row for row in db.execute("PRAGMA table_xinfo(board_settings)")}
    if (columns.keys() != {"key", "value"}
            or any(row[2].upper() != "TEXT" or row[6] for row in columns.values())
            or columns["key"][5] != 1 or columns["value"][5] or not columns["value"][3]):
        raise ValueError(INVALID)


def bootstrap_settings(connection, *, snapshot_import=False):
    """Never replace a missing settings table on a populated ledger."""
    catalog = inspect(connection)
    tables = set(catalog.get_table_names())
    # Only explicit snapshot import may adopt the predecessor's projects-only target.
    # copy_snapshot checks the placeholder row before replacing it in this transaction.
    if (not tables or (snapshot_import and tables == {"projects"})) and not catalog.get_view_names():
        connection.exec_driver_sql(CREATE_SETTINGS)
        return True
    require_settings(connection)
    if not {"tasks", "events"} <= tables:
        raise ValueError("Unrecognized Taskboard ledger. Review legacy provenance before adoption.")
    if connection.dialect.name == "postgresql" and "taskboard_writer" not in tables:
        raise ValueError("The PostgreSQL Taskboard writer is missing. Restore a verified backup.")
    return False
