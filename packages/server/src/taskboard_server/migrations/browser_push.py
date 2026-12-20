"""Validate session-bound browser storage before changing an existing ledger."""

import sqlite3

from taskboard_server.migrations.checklist import tokens


SUBSCRIPTIONS = "browser_push_subscriptions"
RECEIPTS = "browser_push_receipts"
INDEX = "browser_push_recipient"
INVALID = "Incomplete or incompatible browser push storage. Restore a verified backup."
BASE = (
    "endpoint TEXT PRIMARY KEY", "recipient TEXT NOT NULL", "session TEXT NOT NULL UNIQUE",
    "p256dh TEXT NOT NULL", "auth TEXT NOT NULL", "expires_at BIGINT", "enrollment TEXT NOT NULL UNIQUE",
)
PREFERENCES = ("detailed_enrollment TEXT", "category_preferences TEXT")
RECEIPT_FIELDS = (
    "endpoint TEXT NOT NULL REFERENCES browser_push_subscriptions(endpoint) ON DELETE CASCADE",
    "kind TEXT NOT NULL", "ask_id BIGINT NOT NULL",
)
CREATE_RECEIPTS = f"CREATE TABLE {RECEIPTS} ({', '.join(RECEIPT_FIELDS)}, PRIMARY KEY (endpoint, kind, ask_id))"
CREATE_INDEX = f"CREATE INDEX {INDEX} ON {SUBSCRIPTIONS} (recipient)"


def subscriptions(width):
    return f"CREATE TABLE {SUBSCRIPTIONS} ({', '.join(BASE + PREFERENCES[:width])})"


def sqlite_layout(db):
    definitions = dict(db.execute("""
        SELECT name, sql FROM main.sqlite_schema WHERE lower(name) IN (?, ?, ?)
    """, (SUBSCRIPTIONS, RECEIPTS, INDEX)))
    if not definitions:
        return None
    if set(definitions) != {SUBSCRIPTIONS, RECEIPTS, INDEX}:
        raise ValueError(INVALID)
    for name, expected in ((INDEX, CREATE_INDEX), (RECEIPTS, CREATE_RECEIPTS)):
        if tokens(definitions[name]) != tokens(expected):
            raise ValueError(INVALID)
    for table in (SUBSCRIPTIONS, RECEIPTS):
        if any(row[2] and row[3] == "c" for row in db.execute(f"PRAGMA main.index_list({table})")):
            raise ValueError(INVALID)
    for width in range(len(PREFERENCES) + 1):
        if tokens(definitions[SUBSCRIPTIONS]) == tokens(subscriptions(width)):
            if db.execute("PRAGMA main.foreign_key_check(browser_push_receipts)").fetchone():
                raise ValueError(INVALID)
            return width
    raise ValueError(INVALID)


def postgres_layout(db):
    names = {row[0] for row in db.execute("""
        SELECT relname FROM pg_class WHERE relnamespace=current_schema()::regnamespace
        AND relname IN ('browser_push_subscriptions', 'browser_push_receipts', 'browser_push_recipient')
    """)}
    if not names:
        return None
    if names != {SUBSCRIPTIONS, RECEIPTS, INDEX}:
        raise ValueError(INVALID)
    for table, fields in ((RECEIPTS, RECEIPT_FIELDS), (SUBSCRIPTIONS, BASE + PREFERENCES)):
        columns = db.execute("""
            SELECT attname, format_type(atttypid, atttypmod), attnotnull, atthasdef, attidentity
            FROM pg_attribute WHERE attrelid=to_regclass(%s) AND attnum>0 AND NOT attisdropped
            ORDER BY attnum
        """, (table,)).fetchall()
        expected = [(name, kind.lower(), "PRIMARY" in rest or "NOT" in rest, False, "")
                    for name, kind, *rest in map(str.split, fields)]
        if table == SUBSCRIPTIONS:
            width = len(columns) - len(BASE)
            if width < 0:
                raise ValueError(INVALID)
            expected = expected[:len(columns)]
        if columns != expected:
            raise ValueError(INVALID)
    constraints = db.execute("""
        SELECT conrelid::regclass::text, pg_get_constraintdef(oid) FROM pg_constraint
        WHERE conrelid IN ('browser_push_subscriptions'::regclass, 'browser_push_receipts'::regclass)
        AND contype <> 'n'
    """).fetchall()
    if sorted(constraints) != [
        (RECEIPTS, "FOREIGN KEY (endpoint) REFERENCES browser_push_subscriptions(endpoint) ON DELETE CASCADE"),
        (RECEIPTS, "PRIMARY KEY (endpoint, kind, ask_id)"),
        (SUBSCRIPTIONS, "PRIMARY KEY (endpoint)"),
        (SUBSCRIPTIONS, "UNIQUE (enrollment)"),
        (SUBSCRIPTIONS, "UNIQUE (session)"),
    ]:
        raise ValueError(INVALID)
    indexes = db.execute("""
        SELECT indrelid::regclass::text, indexrelid::regclass::text, indisunique, indisvalid,
               pg_get_indexdef(indexrelid, 1, false), indnatts, indpred IS NULL
        FROM pg_index WHERE indrelid IN ('browser_push_subscriptions'::regclass, 'browser_push_receipts'::regclass)
        AND (indisunique OR indexrelid='browser_push_recipient'::regclass)
    """).fetchall()
    if (SUBSCRIPTIONS, INDEX, False, True, "recipient", 1, True) not in indexes:
        raise ValueError(INVALID)
    if len(indexes) != 5 or not all(row[3] for row in indexes):
        raise ValueError(INVALID)
    return width


def layout(db):
    """Return the number of optional columns, or None for an absent feature."""
    return sqlite_layout(db) if isinstance(db, sqlite3.Connection) else postgres_layout(db)


def install(db, width):
    if width is None:
        db.execute(subscriptions(len(PREFERENCES)))
        db.execute(CREATE_INDEX)
        db.execute(CREATE_RECEIPTS)
    else:
        for field in PREFERENCES[width:]:
            db.execute(f"ALTER TABLE {SUBSCRIPTIONS} ADD COLUMN {field}")
