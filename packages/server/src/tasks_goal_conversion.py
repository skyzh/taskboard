"""Change a ticket's Goal membership without changing its workflow state."""

import tasks_storage
import json

import tasks_core as ledger
import tasks_goal_cadence as cadence
import tasks_goal_intervals as intervals
import tasks_goal_outcomes as outcomes
import tasks_goals as goals
import tasks_projects as projects
from tasks_recurring import utc


def apply(db, task, actor, change, *, deadline=None, completion_check=None):
    number = task["id"]
    project = projects.row_project(task)
    if not task["dri"] or ledger.is_knowledge(task):
        raise ValueError("Choose an assigned work ticket.")
    if actor != task["dri"] and not projects.manages(db, project, actor):
        raise PermissionError("Only the ticket owner or project manager can change its Goal membership.")
    active = ledger.task_goal_kind(db, number)
    goal = outcomes.bound_to_ticket(db, number)
    if goal is not None and goal["project"] != project:
        raise ValueError("The historical Goal belongs to another project.")
    if change == "enable":
        return enable(db, task, actor, active, goal, deadline, completion_check)
    if active is None:
        return (goal["goal_id"] if goal is not None else None), False
    if goal is None:
        outcomes.materialize_created_goal(db, project, number)
        goal = outcomes.bound_to_ticket(db, number)
    disable(db, task, actor, goal)
    return goal["goal_id"], True


def enable(db, task, actor, active, goal, deadline, completion_check):
    number = task["id"]
    if task["state"] in ("done", "closed") or (goal is not None and active and goal["state"] != "open"):
        raise ValueError("Choose an open ticket.")
    if active:
        if deadline not in (None, goal["deadline"] if goal else None) or completion_check not in (
            None, goal["completion_check"] if goal else None,
        ):
            raise ValueError("This ticket is already a Goal with different settings.")
        if goal is None:
            outcomes.materialize_created_goal(db, projects.row_project(task), number)
            return outcomes.bound_to_ticket(db, number)["goal_id"], True
        return goal["goal_id"], False
    if ledger.has_live_ticket_recurrence(db, number):
        raise ValueError("Return the recurring ticket to ordinary work before converting it to a Goal.")
    project = projects.row_project(task)
    if any(row["summary"] == task["title"] for row in goals.goal_rows(db, [task["dri"]], project, "milestone")):
        raise ValueError("The owner already has a Goal with this title.")
    goal_id = goal["goal_id"] if goal is not None else f"G-{number}"
    event = record_conversion(db, task, actor, goal_id, "enable", "Converted this ticket to a Goal.")
    db.execute("""
        INSERT INTO task_goals (task_id, kind, deadline, ticket_ids) VALUES (?, 'milestone', ?, '[]')
        ON CONFLICT (task_id) DO UPDATE SET kind = excluded.kind, deadline = excluded.deadline, retired = 0
    """, (number, deadline))
    db.execute("""
        INSERT INTO goal_outcomes (goal_id, legacy_task_id, project, owner, author, creation_event_id,
                                   title, completion_check, state, deadline)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)
        ON CONFLICT (goal_id) DO UPDATE SET owner = excluded.owner, title = excluded.title,
            completion_check = excluded.completion_check, state = 'open', deadline = excluded.deadline,
            idle_criterion = NULL, legacy_disposition_event_id = NULL
    """, (goal_id, number, project, task["dri"], actor, event, task["title"], completion_check, deadline))
    return goal_id, True


def disable(db, task, actor, goal):
    number, goal_id = task["id"], goal["goal_id"]
    outcomes.retain_legacy_runs(db, goal)
    at = ledger.timestamp()
    if goal["state"] == "open":
        cadence.end_interval_review(db, number, utc(at))
    event = record_conversion(db, task, actor, goal_id, "disable", "Returned this Goal to ordinary work.", at=at)
    db.execute("""
        UPDATE goal_outcome_runs SET missed_at = ?, missed_event_id = ?
        WHERE goal_id = ? AND completed_at IS NULL AND missed_at IS NULL
    """, (at, event, goal_id))
    db.execute("UPDATE goal_outcome_schedules SET state = 'canceled' WHERE goal_id = ?", (goal_id,))
    db.execute("""
        UPDATE goal_outcomes SET state = CASE WHEN state = 'open' THEN 'stopped' ELSE state END,
                                 work_conversion_event_id = ?
        WHERE goal_id = ?
    """, (event, goal_id))
    db.execute("DELETE FROM goal_review_times WHERE task_id = ?", (number,))
    db.execute("DELETE FROM board_settings WHERE key IN (?, ?, ?, ?)", (
        cadence.inactive_key(number), intervals.PREFIX + str(number), goals.EXPLORATION_SETTING + str(number),
        f"goal:{goal_id}:work_setup",
    ))
    db.execute("UPDATE task_goals SET retired = 1 WHERE task_id = ?", (number,))
    retire_goal_reminder(db, task, actor, goal, at)


def retire_goal_reminder(db, task, actor, goal, at):
    context = ledger.event_context(task)
    reminder = {field: context[field] for field in ledger.PARKED_REMINDER_FIELDS if field in context}
    goal_fields = ("goal_criterion_met", "goal_criterion_at", "goal_review_time")
    if task["state"] != "parked" or not (reminder or any(field in context for field in goal_fields)):
        return
    enabled = db.execute(f"""
        SELECT MAX(id) FROM events WHERE task_id = ? AND action = 'log'
            AND {tasks_storage.json_value('context', 'goal_conversion.change')} = 'enable'
    """, (task["id"],)).fetchone()[0] or goal["creation_event_id"]
    predecessor = db.execute(f"""
        SELECT context FROM events WHERE task_id = ? AND id < ? AND {ledger.CURRENT_STATE_EVENT}
        ORDER BY id DESC LIMIT 1
    """, (task["id"], enabled)).fetchone()
    previous = ledger.event_context(predecessor) if predecessor is not None else {}
    explicit = context.pop("goal_reminder_updated", False)
    retired = goal_fields + tuple(field for field, value in reminder.items() if explicit or previous.get(field) != value)
    if not explicit and not any(field in context for field in retired):
        return
    for field in retired:
        context.pop(field, None)
    ledger.record(db, task["id"], "update", actor, task["state"], task["note"], task["waiting_on"],
                  json.loads(task["current_links"]), context, at=at)


def record_conversion(db, task, actor, goal_id, change, note, *, at=None):
    return ledger.record(db, task["id"], "log", actor, task["state"], note, task["waiting_on"], [],
                         {"goal_conversion": {"goal_id": goal_id, "change": change}}, at=at)
