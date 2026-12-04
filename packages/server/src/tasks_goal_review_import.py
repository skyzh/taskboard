"""Import exact recurring Review receipts into an existing Goal."""

from datetime import datetime
from hashlib import sha256
import json

import tasks_core as ledger
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage
from tasks_recurring import utc


SCHEMA = """
    CREATE TABLE IF NOT EXISTS goal_recurring_review_imports (
        definition_id BIGINT PRIMARY KEY NOT NULL REFERENCES recurring_definitions (id),
        goal_id TEXT NOT NULL REFERENCES goal_outcomes (goal_id)
    )
"""


def review_key(definition, due):
    return f"recurring-review:R-{definition}:{due}"


def completion_matches(event, definition, due):
    if (event is None or event["action"] != "park" or event["state"] != "parked"
            or event["backfill"] or not event["actor"]):
        return False
    context = ledger.event_context(event)
    return (context.get("recurring_review_completed") is True and context.get("recurring") == f"R-{definition}"
            and context.get("due_at") == due)


def source_events(db, definition, task_id):
    rows = db.execute("""
        SELECT event.* FROM events AS event WHERE event.task_id = ?
          AND event.action = 'park' AND event.state = 'parked' AND NOT event.backfill
          AND json_extract(event.context, '$.recurring') = ?
          AND CAST(json_extract(event.context, '$.recurring_review_completed') AS TEXT) IN ('1', 'true')
        ORDER BY event.id
    """, (task_id, f"R-{definition}"))
    by_due = {}
    for event in rows:
        due = ledger.event_context(event).get("due_at")
        if isinstance(due, str) and completion_matches(event, definition, due):
            by_due.setdefault((event["task_id"], due), []).append(event)
    return by_due


def plan(db, project, definition, goal_id):
    project = projects.prefix(project)
    source = db.execute("""
        SELECT d.project_prefix, COALESCE(series.task_id, retired.task_id) AS task_id
        FROM recurring_definitions AS d
        LEFT JOIN recurring_review_tickets AS series ON series.definition_id = d.id
        LEFT JOIN recurring_review_retirements AS retired ON retired.definition_id = d.id
        WHERE d.id = ?
    """, (definition,)).fetchone()
    goal = db.execute("""
        SELECT goal.goal_id, task.project_prefix FROM goal_outcomes AS goal
        JOIN tasks AS task ON task.id = goal.legacy_task_id AND task.project_prefix = goal.project
        WHERE goal.goal_id = ? AND goal.project = ?
    """, (goal_id, project)).fetchone()
    if source is None or source["project_prefix"] != project or goal is None:
        raise ValueError("Select a recurring definition and an existing Goal in the same explicitly named project.")
    mapped = db.execute("SELECT goal_id FROM goal_recurring_review_imports WHERE definition_id = ?", (definition,)).fetchone()
    if mapped is not None and mapped["goal_id"] != goal_id:
        raise ValueError("This recurring Review definition is already mapped to a different Goal.")
    occurrences = db.execute("""
        SELECT occurrence.due_at, run.completed_event_id, ready.id AS ready_id,
               ready.task_id, ready.action, ready.state, ready.context, ready.backfill, ready.at,
               source.id, source.project_prefix, source.project_number
        FROM recurring_occurrences AS occurrence
        LEFT JOIN recurring_review_runs AS run
          ON run.definition_id = occurrence.definition_id AND run.due_at = occurrence.due_at
        LEFT JOIN events AS ready ON ready.id = run.ready_event_id
        LEFT JOIN tasks AS source ON source.id = ready.task_id
        WHERE occurrence.definition_id = ?
        ORDER BY occurrence.due_at
    """, (definition,))
    completions = source_events(db, definition, source["task_id"])
    candidates, exceptions = [], []
    marker = f"R-{definition}"
    for occurrence in occurrences:
        due = occurrence["due_at"]
        receipt = occurrence["completed_event_id"]
        if receipt is None:
            exceptions.append({"due_at": due, "event_id": None, "code": "missing_completion"})
            continue
        matches = completions.get((occurrence["task_id"], due), ())
        if len(matches) != 1 or matches[0]["id"] != receipt:
            code = "ambiguous_completion" if len(matches) > 1 else "unverified_completion"
            exceptions.append({"due_at": due, "event_id": receipt, "code": code})
            continue
        completed = matches[0]
        try:
            ready_context = ledger.event_context(occurrence)
            verified = (
                occurrence["task_id"] == source["task_id"] and occurrence["project_prefix"] == project
                and occurrence["action"] in ("add", "unpark") and occurrence["state"] == "ready"
                and not occurrence["backfill"] and ready_context.get("recurring") == marker
                and ready_context.get("due_at") == due
                and occurrence["ready_id"] < receipt
                and utc(due) <= datetime.fromisoformat(occurrence["at"]) <= datetime.fromisoformat(completed["at"])
            )
        except (TypeError, ValueError):
            verified = False
        if not verified:
            exceptions.append({"due_at": due, "event_id": receipt, "code": "unverified_issuance"})
            continue
        candidates.append({
            "key": review_key(definition, due), "due_at": due, "ready_event_id": occurrence["ready_id"],
            "source_ticket": projects.row_reference(occurrence),
            "completed_event_id": receipt, "completed_at": completed["at"], "actor": completed["actor"],
            "note": completed["note"], "details": ledger.event_context(completed).get("activity_details"),
            "links": json.loads(completed["links"]),
        })
    document = {
        "project": project, "definition": marker, "goal_id": goal_id,
        "items": candidates, "exceptions": exceptions,
        "counts": {"reviews": len(candidates), "exceptions": len(exceptions)},
    }
    digest = sha256(json.dumps(document, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    return {**document, "digest": digest}


def apply(db, plan, definition):
    if not plan["items"]:
        return False
    goal_id = plan["goal_id"]
    inserted = db.execute("""
        INSERT INTO goal_recurring_review_imports (definition_id, goal_id) VALUES (?, ?)
        ON CONFLICT (definition_id) DO NOTHING
    """, (definition, goal_id))
    changed = bool(inserted.rowcount)
    for receipt in plan["items"]:
        key, due, at, event_id = (receipt[field] for field in ("key", "due_at", "completed_at", "completed_event_id"))
        existing = db.execute("""
            SELECT * FROM goal_outcome_runs
            WHERE (goal_id = ? AND key = ?) OR completed_event_id = ?
        """, (goal_id, key, event_id)).fetchall()
        if existing:
            if len(existing) != 1 or not exact_run(existing[0], goal_id, key, due, at, event_id):
                raise ValueError(f"The stored Goal Review conflicts with the recurring completion for {key}.")
            continue
        db.execute("""
            INSERT INTO goal_outcome_runs (goal_id, key, action, due_at, completed_at, completed_event_id)
            VALUES (?, ?, 'review', ?, ?, ?)
        """, (goal_id, key, due, at, event_id))
        changed = True
    return changed


def exact_run(row, goal_id, key, due, at, event_id):
    fields = ("goal_id", "key", "action", "due_at", "completed_at", "completed_event_id", "includes_advance")
    if tuple(row[field] for field in fields) != (goal_id, key, "review", due, at, event_id, 0):
        return False
    return all(row[field] is None for field in row.keys() if field not in fields)


def visible_history(db, principal, project_sql, project_args=()):
    if not tasks_storage.has_table(db, "goal_recurring_review_imports"):
        return "TRUE", ()
    visible, bindings = ring1.visibility(db, "source.project_prefix", principal)
    return f"""(native.key NOT LIKE 'recurring-review:R-%' OR EXISTS (
        SELECT 1 FROM goal_recurring_review_imports AS mapping
        JOIN recurring_review_runs AS recurring ON recurring.definition_id = mapping.definition_id
        JOIN events AS event ON event.id = recurring.completed_event_id
        JOIN tasks AS source ON source.id = event.task_id
        WHERE mapping.goal_id = native.goal_id AND recurring.completed_event_id = native.completed_event_id
          AND native.key = 'recurring-review:R-' || mapping.definition_id || ':' || recurring.due_at
          AND source.project_prefix = {project_sql} AND {visible}
    ))""", (*project_args, *bindings)


def review_events(db, goal, principal, event_ids):
    """Resolve only the stored import's exact receipt in the visible source project."""
    if not event_ids or not tasks_storage.has_table(db, "goal_recurring_review_imports"):
        return {}
    visible, bindings = ring1.visibility(db, "source.project_prefix", principal)
    marks = ", ".join("?" for _ in event_ids)
    rows = db.execute(f"""
        SELECT event.*, native.key AS imported_key, run.definition_id AS recurring_definition,
               run.due_at AS recurring_due
        FROM goal_recurring_review_imports AS mapping
        JOIN goal_outcome_runs AS native ON native.goal_id = mapping.goal_id
        JOIN recurring_review_runs AS run ON run.definition_id = mapping.definition_id
          AND run.due_at = native.due_at AND run.completed_event_id = native.completed_event_id
        JOIN events AS event ON event.id = run.completed_event_id AND event.at = native.completed_at
        JOIN events AS ready ON ready.id = run.ready_event_id AND ready.task_id = event.task_id
        JOIN tasks AS source ON source.id = event.task_id
        WHERE mapping.goal_id = ? AND source.project_prefix = ? AND {visible}
          AND native.key = 'recurring-review:R-' || mapping.definition_id || ':' || run.due_at
          AND native.action = 'review' AND native.schedule_id IS NULL AND event.id IN ({marks})
    """, (goal["goal_id"], goal["project"], *bindings, *event_ids))
    return {event["imported_key"]: event for event in rows
            if completion_matches(event, event["recurring_definition"], event["recurring_due"])}
