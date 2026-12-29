"""Record private and operator mutations without storing their values."""

from taskboard_server.migrations import audit_storage

SCHEMA = audit_storage.SCHEMA


def record(db, *, scope, actor, operation, record_type, record_id, at):
    """Append an event in the caller's transaction without committing it."""
    if not db.in_transaction:
        db.execute("BEGIN")
    audit_storage.install(db)
    db.execute(
        """
        INSERT INTO audit_events (scope, actor, operation, record_type, record_id, at)
        VALUES (?, ?, ?, ?, ?, ?)
        """, (scope, actor, operation, record_type, record_id, at),
    )
