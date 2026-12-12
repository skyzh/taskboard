"""Optional ticket feedback stored in the ordinary Activity ledger."""

from hashlib import sha256

import tasks_activity_deletions as activity_deletions
import tasks_core as ledger
import tasks_notification_log as notification_log
import tasks_peer_asks as peer_asks
import tasks_profiles as profiles
import tasks_projects as projects


def prompt(db, number):
    row = db.execute(
        """SELECT context FROM events
           WHERE task_id = ? AND action = 'log'
             AND json_type(context, '$.feedback_prompt') = 'object'
           ORDER BY id DESC LIMIT 1""",
        (number,),
    ).fetchone()
    return ledger.event_context(row)["feedback_prompt"] if row else {"enabled": False, "question": None}


def response(row):
    data = ledger.event_context(row)["ticket_feedback"]
    return {
        "id": row["id"], "author": row["actor"], "at": row["at"],
        "question": data["question"], "answer": row["note"],
    }


def detail(db, task, base, *, can_submit):
    settings = prompt(db, task["id"])
    rows = db.execute(
        f"""SELECT id, actor, at, note, context FROM events
           WHERE task_id = ? AND action IN ('log', 'resume')
             AND json_type(context, '$.ticket_feedback') = 'object'
             AND {activity_deletions.visible_sql(db)}
           ORDER BY id DESC""",
        (task["id"],),
    )
    responses = [response(row) for row in rows]
    people = profiles.visible_by_keys(db, [item["author"] for item in responses], base)
    for item in responses:
        item["author_profile"] = people.get(item["author"])
    return {**settings, "can_submit": can_submit and settings["enabled"], "responses": responses}


def configure(db, task, actor, enabled, question):
    settings = {"enabled": enabled, "question": question}
    if settings != prompt(db, task["id"]):
        ledger.record(
            db, task["id"], "log", actor, task["state"],
            "Feedback enabled." if enabled else "Feedback disabled.", None, [], {"feedback_prompt": settings},
        )
        ledger.bump_revision(db, projects.row_project(task))
    return {"receipt": f"{projects.row_reference(task)} · Feedback settings saved", **settings}


def can_return_ready(db, task):
    state = task["state"]
    if state in ("ready", "human_review") or task["display_state"] == "closed":
        return False
    context = ledger.event_context(task)
    if state == "parked" and (context.get("readiness") or context.get("goal_criterion_met")
                              or ledger.parked_for_recurrence(db, task, projects.row_project(task))):
        return False
    if peer_asks.find(db, task["id"]):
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


def submit(db, task, actor, answer, request_key, base):
    number = task["id"]
    digest = sha256(request_key.encode()).hexdigest()
    prior = db.execute(
        """SELECT id, actor, at, note, action, context FROM events
           WHERE task_id = ? AND actor = ? AND action IN ('log', 'resume')
             AND json_extract(context, '$.ticket_feedback.request_digest') = ?
           ORDER BY id DESC LIMIT 1""",
        (number, actor, digest),
    ).fetchone()
    if prior is not None:
        if prior["note"] != answer:
            raise ValueError("This feedback key was used for a different response.")
        return receipt(db, task, prior, base)

    settings = prompt(db, number)
    if not settings["enabled"]:
        raise ValueError("Feedback is disabled for this record.")
    # Feedback is a record, not evidence that a saved prerequisite was met.
    becomes_ready = can_return_ready(db, task)
    event = ledger.record(
        db, number, "resume" if becomes_ready else "log", actor,
        "ready" if becomes_ready else task["state"], answer, None, [],
        {"ticket_feedback": {"question": settings["question"], "request_digest": digest}},
    )
    saved = db.execute(
        "SELECT id, actor, at, note, action, context FROM events WHERE id = ?", (event,),
    ).fetchone()
    if becomes_ready:
        notification_log.queue_owned_ready(db, number, event, saved["at"])
    ledger.bump_revision(db, projects.row_project(task))
    return receipt(db, task, saved, base)


def receipt(db, task, row, base):
    item = response(row)
    item["author_profile"] = profiles.visible_by_keys(db, [item["author"]], base).get(item["author"])
    return {
        "receipt": f"{projects.row_reference(task)} · Feedback saved",
        "feedback": item,
        "ready_event_id": row["id"] if row["action"] == "resume" else None,
    }
