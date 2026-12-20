"""Plan a project goal migration from a read snapshot of the legacy ledger."""

from collections import Counter
from datetime import date, datetime, timedelta
import json

import tasks_goal_cadence as cadence
import tasks_goal_intervals as intervals
import tasks_goals as goals
import tasks_projects as projects
import tasks_storage
from tasks_recurring import checked_slot, utc


def _read_interval(raw):
    schedule = json.loads(raw)
    if not isinstance(schedule, dict) or set(schedule) - {"cadence_hours", "anchor_at", "paused", "resumed_at"}:
        raise ValueError("Invalid interval fields.")
    hours = schedule["cadence_hours"]
    if type(hours) is not int or hours <= 0 or type(schedule["paused"]) is not bool:
        raise ValueError("Invalid interval settings.")
    checked_slot(utc(schedule["anchor_at"]), hours)
    if "resumed_at" in schedule:
        resume = datetime.fromisoformat(schedule["resumed_at"])
        if resume.utcoffset() != timedelta(0):
            raise ValueError("Invalid interval resume time.")
    return schedule


def _review_schedule(row, flag):
    active, inactive, interval = row["review_time"], row["inactive_time"], row["interval"]
    try:
        if interval is not None:
            if active is not None or inactive not in (None, ""):
                raise ValueError("Conflicting daily and interval settings.")
            setting = _read_interval(interval)
            return {"action": "review", "cadence": "interval", "time_zone": "UTC",
                    "state": "paused" if setting["paused"] else "active", **setting}
        if active is not None or inactive:
            value = active if active is not None else inactive
            if (active is not None and inactive is not None) or not cadence.REVIEW_TIME.fullmatch(value):
                raise ValueError("Invalid daily settings.")
            return {"action": "review", "cadence": "daily", "time_zone": goals.PACIFIC.key,
                    "state": "active" if active is not None else "paused", "review_time": value}
        if inactive == "":
            return {"action": "review", "cadence": None, "state": "canceled"}
    except (KeyError, TypeError, ValueError):
        flag("invalid_review_schedule")
        return {"action": "review", "cadence": None, "state": "invalid",
                "source": {"review_time": active, "inactive_time": inactive, "interval": interval}}
    return None


def legacy_work_ids(raw):
    try:
        ids = json.loads(raw)
        if not isinstance(ids, list) or any(type(ticket_id) is not int or ticket_id <= 0 for ticket_id in ids):
            raise ValueError("Invalid linked work IDs.")
    except (TypeError, ValueError):
        return None
    return ids


def _linked_work(db, row, flag):
    ids = legacy_work_ids(row["ticket_ids"])
    if ids is None:
        flag("invalid_linked_work")
        return []
    if not ids:
        return []
    placeholders = ", ".join("?" for _ in ids)
    current = {ticket["id"]: ticket for ticket in db.execute(
        f"""SELECT id, project_prefix, project_number, dri, record_kind
            FROM tasks WHERE id IN ({placeholders})""", ids,
    )}
    links = []
    seen = set()
    for task_id in ids:
        if task_id in seen:
            flag("duplicate_linked_ticket", task_id=task_id)
            continue
        seen.add(task_id)
        ticket = current.get(task_id)
        relation = {"task_id": task_id, "ticket": None, "owner": None}
        if ticket is None:
            flag("missing_linked_ticket", task_id=task_id)
        elif task_id == row["id"] or ticket["record_kind"] not in (None, "work"):
            flag("invalid_linked_ticket", task_id=task_id)
            continue
        elif ticket["project_prefix"] != row["project_prefix"]:
            # The stable ID preserves the relationship without exposing another project's reference.
            flag("linked_ticket_outside_project", task_id=task_id)
        else:
            relation.update(ticket=projects.row_reference(ticket), owner=ticket["dri"])
        links.append(relation)
    return links


def legacy_context(event, flag=None):
    if event is None:
        return {}
    try:
        data = json.loads(event["context"])
        if isinstance(data, dict):
            return data
    except (TypeError, ValueError):
        pass
    if flag is not None:
        flag("invalid_event_context", event_id=event["id"])
    return {}


def _history(db, task_id, flag, *, include_wakes):
    authored = current = None
    current_context = {}
    event_ids, occurrences = [], []
    for event in db.execute(
        """SELECT id, action, actor, state, at, context FROM events
           WHERE task_id = ? ORDER BY id""", (task_id,),
    ):
        event_ids.append(event["id"])
        context = legacy_context(event, flag)
        if event["action"] == "add" and authored is None:
            authored = event
        if event["action"] not in ("source-event", "log"):
            current, current_context = event, context
        if "goal_occurrence" in context:
            key = context["goal_occurrence"]
            if not isinstance(key, str) or not key:
                flag("invalid_occurrence_key", event_id=event["id"])
            else:
                occurrences.append({"key": key, "event_id": event["id"], "author": event["actor"], "at": event["at"]})
    if authored is None:
        flag("missing_creation_event")
    if current is None:
        flag("missing_lifecycle_event")
    wakes = [dict(receipt) for receipt in db.execute(
        """SELECT recipient, occurrence_key AS key, acceptance, observed_at
           FROM goal_wake_receipts WHERE task_id = ?
           ORDER BY recipient, occurrence_key""", (task_id,),
    )] if include_wakes else []
    history = {"event_ids": event_ids, "latest_event_id": current["id"] if current else None,
               "occurrences": occurrences, "wake_receipts": wakes}
    return authored, current, current_context, history


def legacy_goal_state(state, context, *, retired=False, has_event=True):
    if state == "done":
        return "stopped" if isinstance(context.get("closure"), dict) else "completed"
    if state == "closed" or retired:
        return "stopped"
    return "open" if has_event else None


def _item(db, row, exceptions, *, include_wakes):
    goal_id = f"G-{row['id']}"

    def flag(code, **fields):
        exceptions.append({"goal_id": goal_id, "code": code, **fields})

    authored, current, context, history = _history(db, row["id"], flag, include_wakes=include_wakes)
    legacy_state = current["state"] if current else None
    if not row["dri"]:
        flag("missing_owner")
    if authored is not None and not authored["actor"]:
        flag("missing_author")
    state = legacy_goal_state(legacy_state, context, retired=row["retired"], has_event=current is not None)
    if state == "open":
        flag("completion_check_unspecified")
    criterion = row["exploration_criterion"]
    if criterion == "":
        flag("idle_advance_bound_unspecified")
    deadline = row["deadline"]
    if deadline is not None:
        try:
            if date.fromisoformat(deadline).isoformat() != deadline:
                raise ValueError("Invalid deadline.")
        except (TypeError, ValueError):
            flag("invalid_deadline")
    linked_work = _linked_work(db, row, flag)
    review_schedule = _review_schedule(row, flag)
    return {
        "goal_id": goal_id, "legacy_task_id": row["id"], "legacy_ticket": projects.row_reference(row),
        "project": row["project_prefix"], "owner": row["dri"],
        "author": authored["actor"] if authored else None, "creation_event_id": authored["id"] if authored else None,
        "created_at": authored["at"] if authored else None,
        "title": row["title"], "kind": row["kind"], "state": state, "legacy_state": legacy_state,
        "retired": bool(row["retired"]), "deadline": deadline, "completion_check": None,
        "idle_advance": {"mode": "one_pass" if criterion is None else "keep_exploring", "criterion": criterion},
        "linked_work": linked_work, "review_schedule": review_schedule,
        "legacy_deferral": {key: context[key] for key in (
            "defer_until", "review_after", "goal_criterion_at", "goal_criterion_met", "goal_review_time",
        ) if key in context},
        "history": history,
    }


def _source_rows(db, project, task_id=None):
    exact = "AND t.id = ?" if task_id is not None else ""
    return db.execute(
        f"""SELECT t.id, t.project_prefix, t.project_number, t.dri, t.title,
                  g.kind, g.deadline, g.ticket_ids, g.retired,
                  review.review_time, inactive.value AS inactive_time, interval_setting.value AS interval,
                  exploration.value AS exploration_criterion
           FROM task_goals AS g JOIN tasks AS t ON t.id = g.task_id
           LEFT JOIN goal_review_times AS review ON review.task_id = t.id
           LEFT JOIN board_settings AS inactive ON inactive.key = ? || CAST(t.id AS TEXT)
           LEFT JOIN board_settings AS interval_setting ON interval_setting.key = ? || CAST(t.id AS TEXT)
           LEFT JOIN board_settings AS exploration ON exploration.key = ? || CAST(t.id AS TEXT)
           WHERE t.project_prefix = ? {exact}
           ORDER BY t.id""",
        (cadence.INACTIVE_REVIEW, intervals.PREFIX, goals.EXPLORATION_SETTING, project,
         *((task_id,) if task_id is not None else ())),
    ).fetchall()


def created_item(db, project, task_id):
    """Map a just-created legacy ticket before committing its creation."""
    row, = _source_rows(db, project, task_id)
    return _item(db, row, [], include_wakes=False)


def inventory(db, project, *, ticket=None):
    """Return an operator plan. The caller controls the read snapshot and authorization."""
    project = projects.require(db, project)
    task_id = None
    if ticket is not None:
        ticket_project, number = projects.identifier(ticket)
        if ticket_project != project:
            raise ValueError("Choose a goal ticket in the selected project.")
        ticket = f"{ticket_project}-{number}"
        try:
            task_id = projects.resolve(db, ticket)
        except LookupError as error:
            raise ValueError(str(error)) from error
    rows = _source_rows(db, project, task_id)
    if ticket is not None and (not rows or projects.row_reference(rows[0]) != ticket):
        raise ValueError("Choose the current reference of a legacy goal ticket in the selected project.")
    exceptions = []
    include_wakes = tasks_storage.has_table(db, "goal_wake_receipts")
    items = [_item(db, row, exceptions, include_wakes=include_wakes) for row in rows]
    counts = {
        "goals": len(items),
        "by_kind": dict(sorted(Counter(item["kind"] for item in items).items())),
        "by_owner": dict(sorted(Counter(item["owner"] or "unassigned" for item in items).items())),
        "by_state": dict(sorted(Counter(item["state"] or "unknown" for item in items).items())),
        "by_review_state": dict(sorted(Counter(
            item["review_schedule"]["state"] if item["review_schedule"] is not None else "unscheduled"
            for item in items
        ).items())),
        "linked_work": sum(len(item["linked_work"]) for item in items),
        "occurrences": sum(len(item["history"]["occurrences"]) for item in items),
        "exceptions": len(exceptions),
    }
    plan = {"project": project, "items": items, "counts": counts, "exceptions": exceptions}
    if ticket is not None:
        plan["ticket"] = ticket
    return plan
