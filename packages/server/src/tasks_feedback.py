"""Optional ticket feedback stored in the ordinary Activity ledger."""

import tasks_storage
from hashlib import sha256

import tasks_activity_deletions as activity_deletions
import tasks_core as ledger
import tasks_notification_log as notification_log
import tasks_peer_asks as peer_asks
import tasks_profiles as profiles
import tasks_projects as projects


# Match the latest configuration, independent of later replies and state changes.
PROMPT_CONDITION = f"action = 'log' AND {tasks_storage.json_kind('context', 'feedback_prompt')} = 'object'"
# Build the candidate set once. A correlated lookup can scan the log index
# backwards for every ticket without a prompt. Apply enabled only after MAX.
OPEN_FOR_FEEDBACK = f"""tasks.dri <> '' AND tasks.id IN (
    SELECT task_id FROM events
    WHERE id IN (SELECT MAX(id) FROM events WHERE {PROMPT_CONDITION} GROUP BY task_id)
      AND CAST({tasks_storage.json_value('context', 'feedback_prompt.enabled')} AS TEXT) IN ('1', 'true')
)"""


def prompt(db, number):
    row = db.execute(
        f"SELECT id, context FROM events WHERE task_id = ? AND {PROMPT_CONDITION} ORDER BY id DESC LIMIT 1",
        (number,),
    ).fetchone()
    if not row:
        return {"enabled": False, "question": None}
    settings = ledger.event_context(row)["feedback_prompt"]
    if settings["enabled"]:
        settings["prompt_id"] = row["id"]
    return settings


def waiting_for(task, prompt_id):
    context = ledger.event_context(task)
    return (task["state"] == "waiting" and context.get("wait_kind") == "feedback"
            and context["feedback_prompt_id"] == prompt_id)


def response(row):
    context = ledger.event_context(row)
    return {
        "id": row["id"], "author": row["actor"], "at": row["at"],
        "question": context["ticket_feedback"]["question"],
        **{key: context["ticket_feedback"][key] for key in ("options", "selected_choices", "other")
           if key in context["ticket_feedback"]},
        "answer": context["ticket_feedback"].get("answer", context.get("activity_details", row["note"])),
    }


def detail(db, task, base, *, can_submit):
    settings = prompt(db, task["id"])
    rows = db.execute(
        f"""SELECT id, actor, at, note, context FROM events
           WHERE task_id = ? AND action IN ('log', 'resume')
             AND {tasks_storage.json_kind('context', 'ticket_feedback')} = 'object'
             AND {activity_deletions.visible_sql(db)}
           ORDER BY id DESC""",
        (task["id"],),
    )
    responses = [response(row) for row in rows]
    people = profiles.visible_by_keys(db, [item["author"] for item in responses], base)
    for item in responses:
        item["author_profile"] = people.get(item["author"])
    return {**settings, "can_submit": can_submit and settings["enabled"], "responses": responses}


def configure(db, task, actor, enabled, question, options=()):
    settings = {"enabled": enabled, "question": question}
    if options:
        settings["options"] = options
    current = prompt(db, task["id"])
    prompt_id = current.pop("prompt_id", None)
    if settings != current:
        changed = ledger.record(
            db, task["id"], "log", actor, task["state"],
            "Feedback enabled." if enabled else "Feedback disabled.", None, [], {"feedback_prompt": settings},
        )
        if waiting_for(task, prompt_id):
            at = ledger.timestamp()
            event = ledger.record(
                db, task["id"], "resume", actor, "ready",
                "The Feedback prompt changed. Review the ticket before waiting again.", None, [],
                {"previous_event_id": task["event_id"]}, at=at,
            )
            notification_log.queue_owned_ready(db, task["id"], event, at)
        prompt_id = changed
        ledger.bump_revision(db, projects.row_project(task))
    if enabled:
        settings["prompt_id"] = prompt_id
    return {"receipt": f"{projects.row_reference(task)} · Feedback settings saved", **settings}


def can_return_ready(db, task):
    state = task["state"]
    if state in ("ready", "in_progress", "human_review") or task["display_state"] == "closed":
        return False
    context = ledger.event_context(task)
    if state == "parked" and (context.get("readiness") or context.get("goal_criterion_met")
                              or ledger.parked_for_recurrence(db, task, projects.row_project(task))):
        return False
    if (ask := peer_asks.find(db, task["id"])) and not (state == "done" and ask["review_ack"]):
        return False
    if ledger.has_started_ticket_review(db, task):
        return False
    if state != "waiting":
        return True

    if (ledger.ticket_blocker(task) or context.get("peer_ask_ticket") or context.get("named_peer_wait")
            or context.get("wait_kind") in ("automation", "external", "ticket-change", "resource")):
        return False
    # Old ledgers can bind an Ask to a wait without adding a context marker.
    return db.execute(
        "SELECT 1 FROM attention_wait_links WHERE event_id = ? AND ready_event_id IS NULL",
        (task["event_id"],),
    ).fetchone() is None


def submit(db, task, actor, answer, request_key, base, *, human=False, choice=None, other=False):
    number = task["id"]
    digest = sha256(request_key.encode()).hexdigest()
    prior = db.execute(
        f"""SELECT id, actor, at, note, action, context FROM events
           WHERE task_id = ? AND actor = ? AND action IN ('log', 'resume')
             AND {tasks_storage.json_value('context', 'ticket_feedback.request_digest')} = ?
           ORDER BY id DESC LIMIT 1""",
        (number, actor, digest),
    ).fetchone()
    selection = [choice] if choice else []
    if prior is not None:
        saved = response(prior)
        if (saved["answer"] != answer or saved.get("selected_choices", []) != selection
                or saved.get("other", False) != other):
            raise ValueError("This feedback key was used for a different response.")
        return receipt(db, task, prior, base)

    settings = prompt(db, number)
    if not settings["enabled"]:
        raise ValueError("Feedback is disabled for this record.")
    options = settings.get("options", [])
    if options and not other and choice not in options:
        raise ValueError("Choose a listed Feedback option or write an Other answer.")
    if not options and (choice or other):
        raise ValueError("This Feedback prompt accepts a written answer only.")
    # The serialized write and current wait event form the response boundary.
    # Retries returned above cannot release even a later wait on this same prompt.
    if ledger.event_context(task).get("wait_kind") == "feedback":
        becomes_ready = waiting_for(task, settings["prompt_id"])
    else:
        becomes_ready = can_return_ready(db, task)
    context = {"ticket_feedback": {"question": settings["question"], "request_digest": digest}}
    if options:
        context["ticket_feedback"].update(options=options, selected_choices=selection, other=other)
    if human:
        context["ticket_feedback"]["owner_recheck"] = True
    note = answer
    if choice and choice != answer:
        context["ticket_feedback"]["answer"] = answer
        note = f"{choice}\n\n{answer}"
    links = []
    if becomes_ready:
        context["activity_details"] = note
        prior = activity_deletions.redact_handoff(db, task)
        note = f"Review the new feedback. The previous status was {ledger.STATES[task['state']]}."
        if task["state"] == "parked" and prior["note"]:
            note += f"\n\nPrevious Park reason\n\n{prior['note']}"
        context["ticket_feedback"]["previous_state"] = task["state"]
        context["ticket_feedback"]["previous_event_id"] = task["event_id"]
        links.append(("Previous handoff", f"{base.rstrip('/')}/#event-{task['event_id']}-log"))
    event = ledger.record(
        db, number, "resume" if becomes_ready else "log", actor,
        "ready" if becomes_ready else task["state"], note, None, links, context,
    )
    saved = db.execute(
        "SELECT id, actor, at, note, action, context FROM events WHERE id = ?", (event,),
    ).fetchone()
    if becomes_ready:
        notification_log.queue_owned_ready(db, number, event, saved["at"])
    ledger.bump_revision(db, projects.row_project(task))
    return receipt(db, task, saved, base)


def ready_cue(db, task, feedback):
    # Only a Feedback resume can make a ticket Ready. Logs leave the handoff unchanged.
    action = task["current_action"] if "current_action" in task.keys() else task["action"]
    if action != "resume" or not isinstance(feedback, dict) or "question" not in feedback:
        return {}
    if feedback["question"] is not None and not isinstance(feedback["question"], str):
        return {}
    if feedback.get("previous_state") == "parked":
        prior_id = feedback.get("previous_event_id")
        if type(prior_id) is not int or not 0 < prior_id < task["event_id"]:
            return {}
    if activity_deletions.contains(db, task["event_id"]):
        return {}
    result = {"feedback_event": task["event_id"]}
    if feedback.get("previous_state") == "parked":
        prior = db.execute(
            f"""SELECT note FROM events WHERE id = ? AND task_id = ?
                AND {activity_deletions.visible_sql(db)}""",
            (feedback.get("previous_event_id"), task["id"]),
        ).fetchone()
        if prior and prior["note"]:
            result["feedback_previous_park_reason"] = prior["note"]
    return result


def receipt(db, task, row, base):
    item = response(row)
    item["author_profile"] = profiles.visible_by_keys(db, [item["author"]], base).get(item["author"])
    return {
        "receipt": f"{projects.row_reference(task)} · Feedback saved",
        "feedback": item,
        "ready_event_id": row["id"] if row["action"] == "resume" else None,
    }
