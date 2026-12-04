"""Hide displayed Activity without changing the events that drive workflow."""

import json

import tasks_storage


SCHEMA = """
    CREATE TABLE IF NOT EXISTS activity_deletions (
        event_id BIGINT PRIMARY KEY REFERENCES events (id),
        actor TEXT NOT NULL,
        at TEXT NOT NULL
    )
"""
MESSAGE = "This record was deleted"


def has_schema(db):
    return bool(tasks_storage.table_columns(db, "activity_deletions"))


def visible_sql(db, event_id="events.id"):
    if not has_schema(db):
        return "TRUE"
    return f"NOT EXISTS (SELECT 1 FROM activity_deletions AS deletion WHERE deletion.event_id = {event_id})"


def deleted_ids(db, event_ids):
    identifiers = tuple(set(event_ids))
    if not identifiers or not has_schema(db):
        return set()
    marks = ", ".join("?" for _ in identifiers)
    return {row[0] for row in db.execute(
        f"SELECT event_id FROM activity_deletions WHERE event_id IN ({marks})", identifiers,
    )}


def contains(db, event_id):
    return event_id in deleted_ids(db, (event_id,))


def delete(db, event_id, actor, at):
    return db.execute("""
        INSERT INTO activity_deletions (event_id, actor, at) VALUES (?, ?, ?)
        ON CONFLICT (event_id) DO NOTHING
    """, (event_id, actor, at)).rowcount == 1


def redact_handoff(db, row):
    """Retain structured workflow fields when a transition copies a handoff."""
    if row is None or not contains(db, row["event_id"]):
        return row
    redacted = {**dict(row), "note": ""}
    for key in ("links", "current_links"):
        if key in redacted:
            redacted[key] = "[]"
    if "context" in redacted:
        context = json.loads(redacted["context"])
        for key in ("activity_details", "choice", "selected_choices", "recurring_next_step"):
            context.pop(key, None)
        redacted["context"] = json.dumps(context)
    return redacted


def marker(event):
    return {
        "id": event["id"],
        "task_id": event["task_id"],
        "task_key": event["task_key"],
        "task_title": event["task_title"],
        "at": event["occurred_at"] if event["backfill"] else event["at"],
        "actor": "",
        "action": "deleted",
        "label": "Deleted",
        "note": MESSAGE,
        "context": {},
        "links": [],
        "related_tasks": [],
    }
