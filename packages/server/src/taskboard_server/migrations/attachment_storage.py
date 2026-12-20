"""Keep optional ticket attachment metadata and contents together."""

import sqlite3

from taskboard_server.migrations.checklist import tokens


METADATA_SCHEMA = """CREATE TABLE ticket_attachments (
    id TEXT PRIMARY KEY,
    task_id BIGINT NOT NULL REFERENCES tasks (id),
    upload_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    content_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
    sha256 TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    backend TEXT NOT NULL,
    UNIQUE (task_id, upload_id)
)"""

BYTE_SCHEMA = """CREATE TABLE ticket_attachment_bytes (
    attachment_id TEXT PRIMARY KEY REFERENCES ticket_attachments (id) ON DELETE CASCADE,
    contents BYTEA NOT NULL
)"""


TABLES = {"ticket_attachments": METADATA_SCHEMA, "ticket_attachment_bytes": BYTE_SCHEMA}
INVALID = "Incomplete or incompatible attachment storage. Restore a verified backup."


def install(db):
    for statement in TABLES.values():
        db.execute(statement)


def sqlite_layout(db):
    rows = db.execute("""
        SELECT name, sql FROM main.sqlite_schema
        WHERE type IN ('table', 'view') AND name IN ('ticket_attachments', 'ticket_attachment_bytes')
    """)
    layouts = dict(rows)
    if not layouts:
        return False
    for name, expected in TABLES.items():
        actual = layouts.get(name, "").replace(f'"{name}"', name, 1)
        if tokens(actual) != tokens(expected):
            raise ValueError(INVALID)
        if any(i[2] and i[3] == "c" for i in db.execute(f"PRAGMA main.index_list({name})")):
            raise ValueError(INVALID)
        if db.execute(f"PRAGMA main.foreign_key_check({name})").fetchone():
            raise ValueError(INVALID)
    return True


def postgres_layout(db):
    names = {row[0] for row in db.execute("""
        SELECT relname FROM pg_class WHERE relnamespace=current_schema()::regnamespace
        AND relname IN ('ticket_attachments', 'ticket_attachment_bytes')
    """)}
    if not names:
        return False
    if names != TABLES.keys():
        raise ValueError(INVALID)
    for name, ddl in TABLES.items():
        columns = db.execute("""
            SELECT attname, format_type(atttypid, atttypmod), attnotnull, atthasdef, attidentity
            FROM pg_attribute WHERE attrelid=to_regclass(%s) AND attnum>0 AND NOT attisdropped
            ORDER BY attnum
        """, (name,)).fetchall()
        fields = [line.split() for line in ddl.splitlines()[1:-1] if not line.strip().startswith("UNIQUE")]
        if columns != [(field, kind.lower(), True, False, "") for field, kind, *_ in fields]:
            raise ValueError(INVALID)
        if db.execute("""
            SELECT 1 FROM pg_index WHERE indrelid=to_regclass(%s) AND indisunique
            AND (NOT indisvalid OR NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conindid=indexrelid
                AND conrelid=indrelid AND contype IN ('p','u')))
        """, (name,)).fetchone():
            raise ValueError(INVALID)
    constraints = db.execute("""
        SELECT conrelid::regclass::text, pg_get_constraintdef(oid) FROM pg_constraint
        WHERE conrelid IN ('ticket_attachments'::regclass, 'ticket_attachment_bytes'::regclass)
        AND contype <> 'n'
    """).fetchall()
    if sorted(constraints) != [
        ("ticket_attachment_bytes", "FOREIGN KEY (attachment_id) REFERENCES ticket_attachments(id) ON DELETE CASCADE"),
        ("ticket_attachment_bytes", "PRIMARY KEY (attachment_id)"),
        ("ticket_attachments", "CHECK ((size_bytes >= 0))"),
        ("ticket_attachments", "FOREIGN KEY (task_id) REFERENCES tasks(id)"),
        ("ticket_attachments", "PRIMARY KEY (id)"),
        ("ticket_attachments", "UNIQUE (task_id, upload_id)"),
    ]:
        raise ValueError(INVALID)
    return True


def check(db):
    """Check retained storage even when the current server disables uploads."""
    sqlite = isinstance(db, sqlite3.Connection)
    present = sqlite_layout(db) if sqlite else postgres_layout(db)
    if present and db.execute("""
        SELECT 1 FROM ticket_attachments AS a
        LEFT JOIN ticket_attachment_bytes AS b ON b.attachment_id = a.id
        WHERE a.backend = 'postgres' AND b.attachment_id IS NULL LIMIT 1
    """).fetchone():
        raise ValueError(INVALID)
    return present
