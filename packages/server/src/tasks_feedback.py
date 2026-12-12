"""Optional ticket feedback stored in the ordinary Activity ledger."""

from hashlib import sha256

import tasks_activity_deletions as activity_deletions
import tasks_core as ledger
import tasks_notification_log as notification_log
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


def detail(db, task, *, can_submit):
    settings = prompt(db, task["id"])
    rows = db.execute(
        f"""SELECT id, actor, at, note, context FROM events
           WHERE task_id = ? AND action IN ('log', 'resume')
             AND json_type(context, '$.ticket_feedback') = 'object'
             AND {activity_deletions.visible_sql(db)}
           ORDER BY id DESC""",
        (task["id"],),
    )
    return {
        **settings, "can_submit": can_submit and settings["enabled"],
        "responses": [response(row) for row in rows],
    }


def configure(db, task, actor, enabled, question):
    settings = {"enabled": enabled, "question": question}
    if settings != prompt(db, task["id"]):
        ledger.record(
            db, task["id"], "log", actor, task["state"],
            "Feedback enabled." if enabled else "Feedback disabled.", None, [], {"feedback_prompt": settings},
        )
        ledger.bump_revision(db, projects.row_project(task))
    return {"receipt": f"{projects.row_reference(task)} · Feedback settings saved", **settings}


def submit(db, task, actor, answer, request_key):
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
        return receipt(task, prior)

    settings = prompt(db, number)
    if not settings["enabled"]:
        raise ValueError("Feedback is disabled for this record.")
    # A blocking Decision owns the current event until the intended person
    # answers or the requester withdraws it. Preserve that exact request.
    becomes_ready = task["state"] not in ("ready", "human_review")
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
    return receipt(task, saved)


def receipt(task, row):
    return {
        "receipt": f"{projects.row_reference(task)} · Feedback saved",
        "feedback": response(row),
        "ready_event_id": row["id"] if row["action"] == "resume" else None,
    }
