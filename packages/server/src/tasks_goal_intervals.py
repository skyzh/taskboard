"""Anchored interval schedules for goal Review occurrences."""

from datetime import datetime, timedelta, timezone
import json

from tasks_recurring import utc_text


PREFIX = "goal-review-interval:"
HISTORY_CUTOFF_PREFIX = "goal-review-interval-cutoff:"

HISTORY_SCHEMA = """
    CREATE TABLE IF NOT EXISTS goal_interval_review_history (
        task_id BIGINT NOT NULL REFERENCES tasks (id),
        recipient TEXT NOT NULL REFERENCES board_principals (ledger_key),
        occurrence_key TEXT NOT NULL,
        disposition TEXT NOT NULL CHECK (disposition IN ('expired', 'interrupted', 'reopened')),
        PRIMARY KEY (task_id, recipient, occurrence_key)
    )
"""


def read(db, number):
    row = db.execute("SELECT value FROM board_settings WHERE key = ?", (PREFIX + str(number),)).fetchone()
    return json.loads(row["value"]) if row else None


def write(db, number, schedule):
    key = PREFIX + str(number)
    if schedule is None:
        db.execute("DELETE FROM board_settings WHERE key = ?", (key,))
    else:
        db.execute(
            """INSERT INTO board_settings (key, value) VALUES (?, ?)
               ON CONFLICT (key) DO UPDATE SET value = excluded.value""",
            (key, json.dumps(schedule, separators=(",", ":"), sort_keys=True)),
        )


def period(schedule):
    return timedelta(hours=schedule["cadence_hours"])


def anchor(schedule):
    return datetime.fromisoformat(schedule["anchor_at"])


def next_after(schedule, at):
    """Return the first anchor-aligned slot strictly after at."""
    first = anchor(schedule)
    if at < first:
        return first
    step = period(schedule)
    return first + ((at - first) // step + 1) * step


def current_slot(schedule, now):
    """Coalesce missed intervals to the latest slot at or before now."""
    if schedule["paused"]:
        return None
    first = anchor(schedule)
    current = now.astimezone(timezone.utc)
    if current < first:
        return None
    step = period(schedule)
    slot = first + ((current - first) // step) * step
    resumed = schedule.get("resumed_at")
    return None if resumed and slot < datetime.fromisoformat(resumed) else slot


def occurrence_key(ticket, slot):
    return f"review:{ticket}:{utc_text(slot)}"


def occurrence_pattern(ticket):
    return f"review:{ticket}:____-__-__T__:__:__Z"


def history_cutoff_key(task_id, owner):
    return f"{HISTORY_CUTOFF_PREFIX}{task_id}:{owner}"


def set_disposition(db, task_id, owner, key, disposition):
    db.execute("""
        INSERT INTO goal_interval_review_history (task_id, recipient, occurrence_key, disposition)
        VALUES (?, ?, ?, ?)
        ON CONFLICT (task_id, recipient, occurrence_key) DO UPDATE SET disposition = excluded.disposition
    """, (task_id, owner, key, disposition))


def preserve_history(db, owner, task_id, ticket, previous, replacement, now):
    current = current_slot(previous, now) if previous is not None else None
    next_current = current_slot(replacement, now) if replacement is not None else None
    if current is not None:
        key = occurrence_key(ticket, current)
        # Save the elapsed boundary even if the batch receipt arrives later.
        db.execute("""
            INSERT INTO board_settings (key, value) VALUES (?, ?)
            ON CONFLICT (key) DO UPDATE SET value = excluded.value
            WHERE board_settings.value < excluded.value
        """, (history_cutoff_key(task_id, owner), key))
        db.execute("""
            UPDATE goal_interval_review_history SET disposition = 'expired'
            WHERE task_id = ? AND recipient = ? AND disposition = 'reopened' AND occurrence_key < ?
        """, (task_id, owner, key))
        if current != next_current:
            set_disposition(db, task_id, owner, key, "interrupted")
    if next_current is not None and current != next_current:
        # A reopened due key uses its new clock instead of an older cutoff.
        set_disposition(db, task_id, owner, occurrence_key(ticket, next_current), "reopened")
