"""Install audit storage for first writes and PostgreSQL writer promotion."""

SCHEMA = """
    CREATE TABLE IF NOT EXISTS audit_events (
        id INTEGER PRIMARY KEY,
        scope TEXT NOT NULL CHECK (scope IN ('private', 'operator')),
        actor TEXT,
        operation TEXT NOT NULL,
        record_type TEXT NOT NULL,
        record_id TEXT NOT NULL,
        at TEXT NOT NULL
    )
"""


def install(db):
    db.execute(SCHEMA)
