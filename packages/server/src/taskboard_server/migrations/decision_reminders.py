"""Adopt decision reminders without changing their event keys or dates."""

from sqlalchemy import inspect

from tasks_storage import postgres_ddl


DECISION_REMINDER_SCHEMA = """
    CREATE TABLE IF NOT EXISTS decision_reminders (
        request_event_id INTEGER PRIMARY KEY REFERENCES events (id),
        remind_on TEXT NOT NULL
    )
"""

PRIOR_USE = "SELECT 1 FROM audit_events WHERE operation = 'set-decision-reminder' LIMIT 1"
MISSING = "Missing decision_reminders. Restore a verified backup before continuing."
DAMAGED = "Taskboard requires an intact decision_reminders table."


def require_sqlite_reminders(db):
    columns = [(row[1], row[2], row[3], row[5]) for row in db.execute("PRAGMA table_info(decision_reminders)")]
    references = [tuple(row)[2:7] for row in db.execute("PRAGMA foreign_key_list(decision_reminders)")]
    if (columns != [("request_event_id", "INTEGER", 0, 1), ("remind_on", "TEXT", 1, 0)]
            or references != [("events", "request_event_id", "id", "NO ACTION", "NO ACTION")]
            or any(row[2] for row in db.execute("PRAGMA index_list(decision_reminders)"))):
        raise ValueError(DAMAGED)


def check_reminders(connection, *, install=False):
    catalog = inspect(connection)
    table = "decision_reminders"
    sqlite = connection.dialect.name == "sqlite"
    if not catalog.has_table(table):
        if not install or (catalog.has_table("audit_events") and connection.exec_driver_sql(PRIOR_USE).first()):
            raise ValueError(MISSING)
        connection.exec_driver_sql(DECISION_REMINDER_SCHEMA if sqlite else postgres_ddl(DECISION_REMINDER_SCHEMA))
        return
    if sqlite:
        require_sqlite_reminders(connection.connection.driver_connection)
        return
    columns = [(c["name"], str(c["type"]), c["nullable"]) for c in catalog.get_columns(table)]
    keys = catalog.get_foreign_keys(table)
    if (columns != [("request_event_id", "BIGINT", False), ("remind_on", "TEXT", False)]
            or catalog.get_pk_constraint(table)["constrained_columns"] != ["request_event_id"]
            or len(keys) != 1 or keys[0]["constrained_columns"] != ["request_event_id"]
            or keys[0]["referred_schema"] not in (None, catalog.default_schema_name)
            or keys[0]["referred_table"] != "events" or keys[0]["referred_columns"] != ["id"]
            or any(keys[0]["options"].get(action, "NO ACTION") != "NO ACTION" for action in ("onupdate", "ondelete"))
            or any(index["unique"] for index in catalog.get_indexes(table))):
        raise ValueError(DAMAGED)
