"""Read a project-scoped reconciliation preview for Goal and recurrence identities."""

from collections import Counter
from hashlib import sha256
import json

import tasks_core as ledger
import tasks_goal_outcome_inventory as legacy_goals
import tasks_projects as projects
import tasks_recurring as recurring
import tasks_ring1 as ring1
import tasks_storage


def _digest(data):
    return sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _anchor_problem(row, project, owner):
    if row["anchor_id"] is None:
        return "missing_ticket"
    if row["anchor_project"] != project:
        return "ticket_outside_project"
    if row["anchor_kind"] not in (None, "work"):
        return "ticket_is_not_work"
    if row["anchor_owner"] != owner:
        return "ticket_owner_differs"
    return None


def _anchor_reference(row):
    return projects.row_reference({
        "id": row["anchor_id"], "project_prefix": row["anchor_project"], "project_number": row["anchor_number"],
    })


def _native_goals(db, project, source_by_id):
    rows = db.execute("""
        SELECT goal.*, anchor.id AS anchor_id, anchor.project_prefix AS anchor_project,
               anchor.project_number AS anchor_number, anchor.dri AS anchor_owner, anchor.record_kind AS anchor_kind,
               creation.task_id AS creation_task_id
        FROM goal_outcomes AS goal
        LEFT JOIN tasks AS anchor ON anchor.id = goal.legacy_task_id
        LEFT JOIN events AS creation ON creation.id = goal.creation_event_id
        WHERE goal.project = ? ORDER BY goal.goal_id
    """, (project,))
    result = []
    for row in rows:
        goal_id = row["goal_id"]
        task_id = row["legacy_task_id"]
        problem = _anchor_problem(row, project, row["owner"])
        if task_id is None:
            problem = "no_explicit_ticket_binding"
        elif row["creation_task_id"] not in (None, task_id):
            problem = "creation_event_ticket_differs"
        schedules = [dict(record) for record in db.execute(
            "SELECT * FROM goal_outcome_schedules WHERE goal_id = ? ORDER BY schedule_id", (goal_id,),
        )]
        runs = [dict(record) for record in db.execute(
            "SELECT * FROM goal_outcome_runs WHERE goal_id = ? ORDER BY key", (goal_id,),
        )]
        work = [record["task_id"] for record in db.execute(
            "SELECT task_id FROM goal_outcome_work WHERE goal_id = ? ORDER BY task_id", (goal_id,),
        )]
        source = source_by_id.get(task_id)
        result.append({
            "goal_id": goal_id, "ticket_id": task_id, "ticket": _anchor_reference(row) if problem is None else None,
            "binding": "bound" if problem is None else "unresolved", "issue": problem,
            "creation_event_id": row["creation_event_id"], "creation_ticket_id": row["creation_task_id"],
            "disposition_event_id": row["legacy_disposition_event_id"], "owner": row["owner"], "state": row["state"],
            "deadline": row["deadline"], "linked_ticket_ids": work, "runs": runs,
            "schedules": [{key: value for key, value in schedule.items() if key != "prompt"} for schedule in schedules],
            "legacy": _legacy_source(source) if source is not None else None,
            "record_fingerprint": _digest({"record": dict(row), "schedules": schedules, "legacy": source}),
        })
    return result


def _legacy_source(item):
    return {key: item[key] for key in (
        "kind", "legacy_state", "retired", "review_schedule", "legacy_deferral", "history",
    )}


def _goals(db, project):
    source = legacy_goals.inventory(db, project)
    source_by_id = {item["legacy_task_id"]: item for item in source["items"]}
    native = _native_goals(db, project, source_by_id)
    bound_ids = {row["ticket_id"] for row in native}
    evidence_by_ticket = Counter(row["creation_ticket_id"] for row in native if row["creation_ticket_id"] is not None)
    for row in native:
        if row["binding"] == "unresolved" and row["ticket_id"] is None and evidence_by_ticket[row["creation_ticket_id"]] > 1:
            row["issue"] = "ambiguous_creation_event_ticket"
    for item in source["items"]:
        task_id = item["legacy_task_id"]
        if task_id in bound_ids:
            continue
        external = db.execute("SELECT 1 FROM goal_outcomes WHERE legacy_task_id = ?", (task_id,)).fetchone()
        task = db.execute("SELECT record_kind FROM tasks WHERE id = ?", (task_id,)).fetchone()
        problem = None
        if external is not None:
            problem = "outcome_outside_project"
        elif task["record_kind"] not in (None, "work"):
            problem = "ticket_is_not_work"
        elif not item["owner"] or item["state"] is None:
            problem = "unresolved_source_lifecycle"
        native.append({
            "goal_id": None, "ticket_id": task_id, "ticket": item["legacy_ticket"] if problem is None else None,
            "binding": "source_only" if problem is None else "unresolved", "issue": problem,
            "creation_event_id": item["creation_event_id"], "creation_ticket_id": task_id,
            "owner": item["owner"], "state": item["state"], "deadline": item["deadline"],
            "legacy": _legacy_source(item), "record_fingerprint": _digest(item),
        })
    by_generated_id = {item["goal_id"]: item["legacy_ticket"] for item in source["items"]}
    source_notes = [
        {"ticket": by_generated_id[exception["goal_id"]], **{key: value for key, value in exception.items() if key != "goal_id"}}
        for exception in source["exceptions"]
    ]
    return native, source_notes


def _recurring_occurrences(db, number):
    return [dict(row) for row in db.execute("""
        SELECT occurrence.due_at, occurrence.deadline_at, occurrence.task_id, occurrence.issued_at,
               run.ready_event_id, run.completed_event_id,
               CASE WHEN run.ready_event_id IS NULL THEN (
                   SELECT event.id FROM events AS event
                   WHERE event.task_id = occurrence.task_id AND event.action = 'done' AND event.at >= occurrence.issued_at
                   ORDER BY event.at, event.id LIMIT 1
               ) END AS task_done_event_id
        FROM recurring_occurrences AS occurrence
        LEFT JOIN recurring_review_runs AS run ON run.definition_id = occurrence.definition_id
            AND run.due_at = occurrence.due_at
        WHERE occurrence.definition_id = ? ORDER BY occurrence.due_at
    """, (number,))]


def _recurring(db, project):
    rows = db.execute("""
        SELECT definition.*, series.definition_id AS reusable, series.task_id AS bound_task_id,
               anchor.id AS anchor_id, anchor.project_prefix AS anchor_project,
               anchor.project_number AS anchor_number, anchor.dri AS anchor_owner, anchor.record_kind AS anchor_kind,
               managed.project AS maintenance_project, managed.members AS maintenance_roster,
               COALESCE(managed.project, definition.project_prefix) AS project_tick_scope
        FROM recurring_definitions AS definition
        LEFT JOIN recurring_review_tickets AS series ON series.definition_id = definition.id
        LEFT JOIN tasks AS anchor ON anchor.id = series.task_id
        LEFT JOIN project_maintenance AS managed ON managed.definition_id = definition.id
        LEFT JOIN local_dris AS local ON local.actor = definition.owner
        WHERE COALESCE(managed.project, definition.project_prefix, local.project, ?) = ?
        ORDER BY definition.id
    """, (projects.default_project(db), project))
    has_bindings = tasks_storage.has_table(db, "recurring_series_tickets")
    items = []
    for row in rows:
        number = row["id"]
        canonical = db.execute("""
            SELECT series.task_id AS bound_task_id, anchor.id AS anchor_id, anchor.project_prefix AS anchor_project,
                   anchor.project_number AS anchor_number, anchor.dri AS anchor_owner, anchor.record_kind AS anchor_kind
            FROM recurring_series_tickets AS series JOIN tasks AS anchor ON anchor.id = series.task_id
            WHERE series.definition_id = ?
        """, (number,)).fetchone() if has_bindings else None
        anchor = row if canonical is None else canonical
        task_id = anchor["bound_task_id"]
        problem = _anchor_problem(anchor, project, row["owner"]) if task_id is not None else None
        if row["maintenance_project"] is not None and row["reusable"] is not None:
            problem = "maintenance_has_reusable_issuance"
        binding = "unresolved" if problem else "bound" if task_id is not None else "needs_ticket"
        item = {
            "schedule_id": f"R-{number}", "definition_id": number, "ticket_id": task_id,
            "ticket": _anchor_reference(anchor) if binding == "bound" else None, "binding": binding, "issue": problem,
            "issuance": "reusable_review" if row["reusable"] is not None else "occurrence_ticket",
            "maintenance": row["maintenance_project"] is not None, "project_tick_scope": row["project_tick_scope"],
            "owner": row["owner"], "state": row["state"], "cadence_hours": row["cadence_hours"],
            "first_at": row["first_at"], "next_at": row["next_at"],
            "occurrences": _recurring_occurrences(db, number),
        }
        fingerprint = dict(row)
        if canonical is not None:
            fingerprint["series_ticket"] = dict(canonical)
        if row["reusable"] is not None:
            # The tick checks the current state and last completed Review time.
            # A completion ID alone cannot distinguish either side of a due slot.
            reusable_id = row["bound_task_id"]
            task = ledger.find_task(db, reusable_id) if reusable_id is not None and row["anchor_project"] == project else None
            review = {
                "ticket_state": task["state"] if task is not None else None,
                "ticket_event_id": task["event_id"] if task is not None else None,
                "last_reviewed_at": recurring.last_review_at(db, number),
            }
            item["reusable_review"] = review
            fingerprint["reusable_review"] = review
        item["record_fingerprint"] = _digest(fingerprint)
        items.append(item)
    return items


def _plan(db, project):
    required = ("projects", "goal_outcomes", "recurring_review_tickets", "project_maintenance", "local_dris")
    if not all(tasks_storage.has_table(db, name) for name in required):
        raise ValueError("Use an existing ledger on the compatible Taskboard schema for this preview.")
    project = projects.require(db, project)
    goals, source_notes = _goals(db, project)
    recurring_rows = _recurring(db, project)
    contents = {
        "version": 1, "project": project, "goals": goals, "recurring": recurring_rows, "source_notes": source_notes,
        "counts": {"goals": dict(Counter(row["binding"] for row in goals)),
                   "recurring": dict(Counter(row["binding"] for row in recurring_rows))},
    }
    return {**contents, "digest": _digest(contents)}


def preview(db, project):
    """Inspect a stable read snapshot. This operation has no apply mode."""
    with tasks_storage.read(db):
        return {**_plan(db, project), "mode": "dry-run", "changed": False}


def _binding_targets(db, plan, bindings):
    schedules = {row["definition_id"]: row for row in plan["recurring"]}
    project = plan["project"]
    for number, key in sorted(bindings.items()):
        row = schedules.get(number)
        if row is None or row["binding"] == "unresolved" or row["ticket"] not in (None, key):
            raise ValueError(f"R-{number} has no eligible binding in {project} for {key}.")
        try:
            task = ledger.find_task(db, projects.resolve(db, key))
        except LookupError as error:
            raise ValueError(f"Choose a current ticket key in {project}.") from error
        if (task is None or projects.row_reference(task) != key or projects.row_project(task) != project
                or task["dri"] != row["owner"] or ledger.is_knowledge(task)
                or not ring1.visible(db, project, row["owner"])):
            raise ValueError(f"Choose a current work ticket in {project} owned by the schedule's owner.")
        yield row, task["id"], key


def rehearse_recurrence_bindings(db, project, reviewed_digest, bindings):
    """Exercise a reviewed mapping on a disposable ledger. No live carrier calls this routine."""
    if (not isinstance(reviewed_digest, str) or not isinstance(bindings, dict) or not bindings
            or any(type(number) is not int or number <= 0 or not isinstance(key, str)
                   for number, key in bindings.items())
            or len(set(bindings.values())) != len(bindings)):
        raise ValueError("Provide a reviewed digest and distinct current ticket keys by definition ID.")
    with tasks_storage.write(db):
        plan = _plan(db, project)
        has_bindings = tasks_storage.has_table(db, "recurring_series_tickets")
        targets = []
        pending = []
        recorded = []
        for row, task_id, key in _binding_targets(db, plan, bindings):
            number = row["definition_id"]
            targets.append({"definition_id": number, "ticket_id": task_id, "ticket": key})
            existing = db.execute(
                "SELECT definition_id, task_id, request_digest FROM recurring_series_tickets "
                "WHERE definition_id = ? OR task_id = ?", (number, task_id),
            ).fetchall() if has_bindings else ()
            if existing and (len(existing) != 1
                             or (existing[0]["definition_id"], existing[0]["task_id"]) != (number, task_id)):
                raise ValueError(f"{key} is already used by another recurring series.")
            if not existing and row["issuance"] == "reusable_review":
                if row["ticket"] != key:
                    raise ValueError(f"R-{number} must retain its existing reusable ticket.")
                continue
            if db.execute("""
                SELECT 1 FROM recurring_review_tickets WHERE task_id = ?
                UNION ALL SELECT 1 FROM recurring_occurrences WHERE task_id = ?
                UNION ALL SELECT 1 FROM peer_asks WHERE task_id = ?
                UNION ALL SELECT 1 FROM task_goals WHERE task_id = ?
                UNION ALL SELECT 1 FROM goal_outcomes WHERE legacy_task_id = ?
            """, (task_id,) * 5).fetchone() is not None:
                raise ValueError(f"{key} is already used by another Goal, recurrence, or peer request.")
            if existing:
                recorded.append(existing[0]["request_digest"])
            else:
                pending.append((number, task_id))
        request = {"project": plan["project"], "reviewed_digest": reviewed_digest, "bindings": targets}
        request_digest = _digest(request)
        if recorded:
            if pending or any(digest != request_digest for digest in recorded):
                raise ValueError("Only the exact recorded binding request can be retried.")
        elif reviewed_digest != plan["digest"]:
            raise ValueError("The reconciliation digest changed. Review a fresh preview before rehearsing.")
        if pending:
            db.execute(recurring.SERIES_TICKET_SCHEMA)
            for number, task_id in pending:
                db.execute("INSERT INTO recurring_series_tickets (definition_id, task_id, request_digest) VALUES (?, ?, ?)",
                           (number, task_id, request_digest))
        return {**request, "request_digest": request_digest, "mode": "rehearsal", "changed": bool(pending)}
