"""Ensure audit storage before PostgreSQL writer promotion, including unbound imports."""

import tasks_audit


def install(db):
    db.execute(tasks_audit.SCHEMA)
