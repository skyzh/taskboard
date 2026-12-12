"""Append signed historical narrative without running live Activity hooks."""

from datetime import datetime, timezone
import json
import re

import tasks_storage


COLUMNS = {
    "backfill": "BOOLEAN NOT NULL DEFAULT FALSE",
    "occurred_at": "TEXT",
    "backfill_source": "TEXT",
    "backfill_key": "TEXT",
}
INSTANT = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?"
    r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


def ensure_schema(db, *, versioned=False):
    columns = tasks_storage.table_columns(db, "events")
    for name, definition in COLUMNS.items():
        if name not in columns:
            db.execute(f"ALTER TABLE events ADD COLUMN {name} {definition}")
    if versioned:
        return  # Revision 0013 owns the index on the shared ledger.
    db.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS events_backfill_key
        ON events (task_id, actor, backfill_key) WHERE backfill
    """)


def parse_occurrence(value):
    if not INSTANT.fullmatch(value):
        raise ValueError("Provide the historical time with seconds and a UTC offset.")
    try:
        return datetime.fromisoformat(value).astimezone(timezone.utc)
    except (ValueError, OverflowError) as error:
        raise ValueError("Provide a valid historical time with a UTC offset.") from error


def append(db, task, actor, *, kind, occurred_at, written_at, state, note, details, links, source, key, guard=None):
    context = {"checkpoint": True} if kind == "checkpoint" else {}
    if details is not None:
        context["activity_details"] = details
    payload = {
        "occurred_at": occurred_at.isoformat().replace("+00:00", "Z"),
        "note": note,
        "links": json.dumps(links),
        "context": json.dumps(context),
        "backfill_source": json.dumps(source, sort_keys=True),
    }
    previous = db.execute("""
        SELECT id, at, occurred_at, note, links, context, backfill_source
        FROM events WHERE task_id = ? AND actor = ? AND backfill AND backfill_key = ?
    """, (task["id"], actor, key)).fetchone()
    if previous is not None:
        if any(previous[field] != value for field, value in payload.items()):
            raise ValueError("This backfill key already refers to different historical Activity.")
        return previous["id"], previous["at"], payload["occurred_at"], False
    if guard is not None:
        guard()
    event = tasks_storage.insert_id(db, """
        INSERT INTO events (task_id, action, actor, at, state, note, links, context,
                            backfill, occurred_at, backfill_source, backfill_key)
        VALUES (?, 'log', ?, ?, ?, ?, ?, ?, TRUE, ?, ?, ?)
    """, (task["id"], actor, written_at, state, note, payload["links"], payload["context"],
          payload["occurred_at"], payload["backfill_source"], key))
    return event, written_at, payload["occurred_at"], True
