"""Validate ticket creation receipts before adoption, reopen or snapshot copy."""

from sqlalchemy import inspect


TABLE = "ticket_create_receipts"
REVISION = "0025_ticket_creates"
RESTORED = "0030_legacy_create_receipts"
COLUMNS = {"actor": "TEXT", "key_digest": "TEXT", "payload_digest": "TEXT",
           "task_id": "BIGINT", "ticket_key": "TEXT", "receipt": "TEXT"}
PRIMARY = ["actor", "key_digest"]
DAMAGED = "Invalid ticket_create_receipts. Restore a verified backup before continuing."


def require_sqlite(db):
    columns = db.execute("PRAGMA table_info(ticket_create_receipts)").fetchall()
    primary = [row[1] for row in sorted(columns, key=lambda row: row[5]) if row[5]]
    references = [tuple(row)[2:7] for row in db.execute("PRAGMA foreign_key_list(ticket_create_receipts)")]
    if ({row[1]: row[2] for row in columns} != COLUMNS or not all(row[3] for row in columns)
            or primary != PRIMARY or references != [("tasks", "task_id", "id", "NO ACTION", "NO ACTION")]
            or any(row[2] and row[3] != "pk" for row in db.execute("PRAGMA index_list(ticket_create_receipts)"))):
        raise ValueError(DAMAGED)


def require(connection):
    if connection.dialect.name == "sqlite":
        return require_sqlite(connection.connection.driver_connection)
    catalog = inspect(connection)
    if not catalog.has_table(TABLE):
        raise ValueError(DAMAGED)
    columns = catalog.get_columns(TABLE)
    refs = catalog.get_foreign_keys(TABLE)
    if ({col["name"]: str(col["type"]) for col in columns} != COLUMNS or any(col["nullable"] for col in columns)
            or catalog.get_pk_constraint(TABLE)["constrained_columns"] != PRIMARY
            or len(refs) != 1 or refs[0]["constrained_columns"] != ["task_id"]
            or refs[0]["referred_schema"] not in (None, catalog.default_schema_name)
            or refs[0]["referred_table"] != "tasks" or refs[0]["referred_columns"] != ["id"]
            or any(refs[0]["options"].get(action, "NO ACTION") != "NO ACTION" for action in ("onupdate", "ondelete"))
            or any(index["unique"] for index in catalog.get_indexes(TABLE))):
        raise ValueError(DAMAGED)
