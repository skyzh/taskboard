"""Link signed legacy Review completions to their original Goal ticket."""

from collections import Counter
from datetime import date, datetime, timedelta
import json

import tasks_goals as goals
import tasks_projects as projects
import tasks_storage


PROGRESS = "goal_review_receipt_upgrade_v1"
SCHEMA = """
    CREATE TABLE IF NOT EXISTS goal_review_receipts (
        event_id BIGINT PRIMARY KEY NOT NULL REFERENCES events (id),
        task_id BIGINT NOT NULL REFERENCES tasks (id),
        goal_id TEXT REFERENCES goal_outcomes (goal_id),
        occurrence_key TEXT NOT NULL,
        UNIQUE (task_id, occurrence_key)
    )
"""


def record(db, task, event_id, occurrence_key):
    db.execute("""
        INSERT INTO goal_review_receipts (event_id, task_id, goal_id, occurrence_key)
        VALUES (?, ?, (SELECT goal_id FROM goal_outcomes WHERE legacy_task_id = ? AND project = ?), ?)
        ON CONFLICT (task_id, occurrence_key) DO NOTHING
    """, (event_id, task["id"], task["id"], task["project_prefix"], occurrence_key))


def exact_key(key, ticket):
    prefix = f"review:{ticket}:"
    if not key.startswith(prefix):
        return False
    slot = key.removeprefix(prefix)
    try:
        if "T" in slot:
            return datetime.fromisoformat(slot).utcoffset() == timedelta(0)
        return date.fromisoformat(slot).isoformat() == slot
    except ValueError:
        return False


def inventory(db, after, through):
    key = "json_extract(event.context, '$.goal_occurrence')"
    ownership = goals.activity_owner(
        "event", "task.dri", "goal.goal_id", index_by_task=not isinstance(db, tasks_storage.Postgres),
    )
    return db.execute(f"""
        SELECT event.id AS event_id, event.actor, event.backfill, {key} AS occurrence_key,
               task.id, task.project_prefix, task.project_number, original.task_id AS original_goal,
               goal.goal_id, goal.project AS goal_project,
               run.key AS run_key, run.action AS run_action, run.completed_at, run.completed_event_id,
               CASE WHEN {ownership} THEN 1 ELSE 0 END AS known_author,
               existing.event_id AS linked_event,
               EXISTS (
                   SELECT 1 FROM events AS other
                   WHERE other.task_id = event.task_id AND other.id <> event.id AND other.action = 'log'
                     AND json_extract(other.context, '$.goal_occurrence') = {key}
               ) AS duplicate
        FROM events AS event
        JOIN tasks AS task ON task.id = event.task_id
        LEFT JOIN task_goals AS original ON original.task_id = task.id
        LEFT JOIN goal_outcomes AS goal ON goal.legacy_task_id = task.id
        LEFT JOIN goal_outcome_runs AS run ON run.goal_id = goal.goal_id AND run.key = {key}
        LEFT JOIN goal_review_receipts AS existing ON existing.task_id = task.id AND existing.occurrence_key = {key}
        WHERE event.id > ? AND event.id <= ? AND event.action = 'log' AND {key} LIKE 'review:%'
        ORDER BY event.id
    """, (after, through))


def disposition(row):
    if row["linked_event"] == row["event_id"]:
        return "already_linked"
    if row["original_goal"] is None and row["goal_id"] is None:
        return "missing_goal"
    if row["goal_id"] is not None and row["goal_project"] != row["project_prefix"]:
        return "different_project"
    if row["backfill"] or not row["actor"] or not exact_key(row["occurrence_key"], projects.row_reference(row)):
        return "invalid_receipt"
    if row["duplicate"] or row["linked_event"] is not None:
        return "ambiguous_occurrence"
    if not row["known_author"]:
        return "unmatched_author"
    if row["run_key"] is not None:
        if (row["run_action"] == "review" and row["completed_at"] is not None
                and row["completed_event_id"] == row["event_id"]):
            return "link_existing_run"
        return "conflicting_run"
    return "link_legacy_receipt"


def upgrade(db):
    """Backfill exact receipt links within the caller's database upgrade transaction."""
    saved = db.execute("SELECT value FROM board_settings WHERE key = ?", (PROGRESS,)).fetchone()
    progress = json.loads(saved["value"]) if saved is not None else {"through_event": 0, "counts": {}}
    through = db.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
    if through <= progress["through_event"]:
        return progress
    counts = Counter(progress["counts"])
    for row in inventory(db, progress["through_event"], through).fetchall():
        status = disposition(row)
        if status in ("link_existing_run", "link_legacy_receipt"):
            record(db, row, row["event_id"], row["occurrence_key"])
        counts[status] += 1
    progress = {"through_event": through, "counts": dict(counts)}
    db.execute("""
        INSERT INTO board_settings (key, value) VALUES (?, ?)
        ON CONFLICT (key) DO UPDATE SET value = excluded.value
    """, (PROGRESS, json.dumps(progress, sort_keys=True)))
    return progress
