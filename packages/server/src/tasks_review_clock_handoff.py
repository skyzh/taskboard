"""Transfer one issued recurring review to a staged native Goal schedule."""

from hashlib import sha256
import json

import tasks_core as ledger
import tasks_goal_intervals as intervals
import tasks_goal_outcomes as outcomes
import tasks_maintenance as maintenance
import tasks_projects as projects
import tasks_recurring as recurring


SCHEMA = """
    CREATE TABLE IF NOT EXISTS review_clock_handoffs (
        definition_id BIGINT PRIMARY KEY REFERENCES recurring_definitions (id),
        due_at TEXT NOT NULL,
        goal_id TEXT NOT NULL REFERENCES goal_outcomes (goal_id),
        schedule_id TEXT NOT NULL UNIQUE REFERENCES goal_outcome_schedules (schedule_id),
        request_digest TEXT NOT NULL,
        event_id BIGINT NOT NULL UNIQUE REFERENCES events (id),
        FOREIGN KEY (definition_id, due_at) REFERENCES recurring_occurrences (definition_id, due_at)
    )
"""


def source_scope(db, principal, goal, definition_id, source_ticket):
    definition = db.execute(
        "SELECT * FROM recurring_definitions WHERE id = ?", (definition_id,),
    ).fetchone()
    source = ledger.find_task(db, source_ticket)
    project = goal["project"]
    if (definition is None or source is None or projects.row_project(source) != project
            or ledger.recurring_project(db, definition, None) != project
            or maintenance.find(db, definition_id=definition_id) is not None):
        raise LookupError("No matching review clock in the Goal's project.")
    if not (definition["owner"] == goal["owner"] == principal or projects.manages(db, project, principal)):
        raise PermissionError("Only the owner of both clocks or their project manager can hand them off.")
    return definition, source


def original_activity(db, definition, source, due):
    row = db.execute(f"""
        SELECT history.*, ready.actor AS original_actor,
               ready.context AS original_context, ready.action AS original_action,
               ready.state AS original_state
        FROM ({recurring.history_sql(db)}) AS history
        LEFT JOIN events AS ready ON ready.id = history.ready_event_id
        WHERE history.definition_id = ? AND history.due_at = ?
    """, (definition["id"], due)).fetchone()
    if row is None or row["task_id"] != source["id"] or row["issued_at"] is None:
        raise ValueError("The selected slot has no exact issued source ticket.")

    marker = f"R-{definition['id']}"
    if row["ready_event_id"] is not None:
        context = json.loads(row["original_context"])
        if (row["original_action"] not in ("add", "unpark") or row["original_state"] != "ready"
                or context.get("recurring") != marker or context.get("due_at") != due):
            raise ValueError("The saved Ready event no longer matches this slot.")
        event_id, actor = row["ready_event_id"], row["original_actor"]
    else:
        candidates = db.execute("""
            SELECT id, actor FROM events WHERE task_id = ? AND action = 'add' AND state = 'ready'
              AND json_extract(context, '$.recurring') = ? AND json_extract(context, '$.due_at') = ?
            ORDER BY id
        """, (source["id"], marker, due)).fetchall()
        if len(candidates) != 1:
            raise ValueError("The original add event is missing or ambiguous.")
        event_id, actor = tuple(candidates[0])

    activity = db.execute("""
        SELECT action FROM events WHERE task_id = ? AND id > ?
          AND id < COALESCE(?, id + 1) AND action IN ('start', 'done')
    """, (source["id"], event_id, row["next_ready_event_id"])).fetchall()
    if row["completed_event_id"] is not None or any(item["action"] == "done" for item in activity):
        raise ValueError("The source slot has performed work.")
    if source["state"] == "in_progress" or any(item["action"] == "start" for item in activity):
        raise ValueError("The source slot has unresolved Start activity.")

    identity = db.execute("SELECT ledger_key FROM board_principals WHERE ledger_key = ?", (actor,)).fetchone()
    return row, event_id, actor, identity["ledger_key"] if identity is not None else None


def plan(db, principal, goal, definition, source, due, schedule_id, now):
    if source["state"] not in ("ready", "parked"):
        raise ValueError("The source review must be Ready or Parked with no unresolved work.")
    occurrence, original_id, original_actor, original_principal = original_activity(db, definition, source, due)
    next_due = definition["next_at"]
    if (goal["state"] != "open" or definition["state"] != "active" or definition["cadence_hours"] != 4
            or next_due != occurrence["deadline_at"] or not recurring.utc(due) <= now < recurring.utc(next_due)):
        raise ValueError("The selected slot is no longer the current four-hour review window.")
    schedule = db.execute("""
        SELECT * FROM goal_outcome_schedules WHERE goal_id = ? AND schedule_id = ?
    """, (goal["goal_id"], schedule_id)).fetchone()
    if (schedule is None or schedule["legacy"] or schedule["state"] != "paused" or schedule["action"] != "review"
            or schedule["cadence"] != "interval" or schedule["cadence_hours"] != definition["cadence_hours"]):
        raise ValueError("Stage a paused native Review with the same interval first.")
    if db.execute("""
        SELECT 1 FROM goal_outcome_runs WHERE schedule_id = ?
    """, (schedule_id,)).fetchone() is not None:
        raise ValueError("Use a native schedule that has issued no runs.")
    native = {**dict(schedule), "state": "active"}
    if (outcomes.next_at(native, now) != next_due
            or (schedule["stop_after"] is not None and recurring.utc(schedule["stop_after"]) <= recurring.utc(next_due))):
        raise ValueError("The staged native schedule does not preserve the next recurring slot.")
    if db.execute("""
        SELECT 1 FROM goal_outcome_schedules WHERE goal_id = ? AND action = 'review' AND state = 'active'
    """, (goal["goal_id"],)).fetchone() is not None:
        raise ValueError("The destination Goal already has an active review clock.")
    if goal["legacy_task_id"] is not None:
        anchor = goal["legacy_task_id"]
        legacy = intervals.read(db, anchor)
        daily = db.execute("SELECT 1 FROM goal_review_times WHERE task_id = ?", (anchor,)).fetchone()
        if (legacy is not None and not legacy["paused"]) or daily is not None:
            raise ValueError("The destination Goal has a separate active legacy review clock.")
    return {
        "disposition": "superseded", "definition_id": definition["id"], "project": goal["project"], "due_at": due,
        "deadline_at": occurrence["deadline_at"], "next_at": next_due, "source_ticket": projects.row_reference(source),
        "original_event_id": original_id, "original_actor": original_actor, "original_principal": original_principal,
        "goal_id": goal["goal_id"], "schedule_id": schedule_id, "anchor_at": schedule["anchor_at"],
        "stop_after": schedule["stop_after"], "time_zone": schedule["time_zone"], "prompt": schedule["prompt"],
        "source_event_id": source["event_id"], "source_owner": source["dri"],
        "correction_action": "park" if source["state"] == "ready" else "log",
        "correction_actor": principal, "legacy_owner": definition["owner"], "goal_owner": goal["owner"],
    }


def digest(plan):
    return sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def handoff(db, principal, goal, definition, source, due, schedule_id, expected, now):
    saved = db.execute("""
        SELECT handoff.*, event.context FROM review_clock_handoffs AS handoff
        JOIN events AS event ON event.id = handoff.event_id
        WHERE handoff.definition_id = ?
    """, (definition["id"],)).fetchone()
    if saved is not None:
        receipt = json.loads(saved["context"])["review_clock_handoff"]
        if (expected != saved["request_digest"] or goal["goal_id"] != saved["goal_id"]
                or due != saved["due_at"] or schedule_id != saved["schedule_id"]
                or principal != receipt["correction_actor"]
                or projects.row_reference(source) != receipt["source_ticket"]):
            raise ValueError("A different handoff is already recorded for this recurring clock.")
        return {**receipt, "digest": expected, "event_id": saved["event_id"]}, False

    review = plan(db, principal, goal, definition, source, due, schedule_id, now)
    actual = digest(review)
    if expected is None:
        return {**review, "digest": actual}, False
    if expected != actual:
        raise ValueError("The handoff plan changed. Read and review the current plan.")
    db.execute("UPDATE recurring_definitions SET state = 'paused' WHERE id = ?", (definition["id"],))
    db.execute("""
        UPDATE goal_outcome_schedules SET state = 'active', resumed_at = ? WHERE schedule_id = ?
    """, (recurring.utc_text(now), schedule_id))
    event_id = ledger.record(
        db, source["id"], review["correction_action"], principal, "parked", "Review clock handed off.", None,
        [], {"review_clock_handoff": review}, at=recurring.utc_text(now),
    )
    db.execute("""
        INSERT INTO review_clock_handoffs (definition_id, due_at, goal_id, schedule_id, request_digest, event_id)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (definition["id"], due, goal["goal_id"], schedule_id, actual, event_id))
    return {**review, "digest": actual, "event_id": event_id}, True
