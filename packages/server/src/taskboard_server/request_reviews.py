"""Requester deadlines are independent of the recipient's Inbox deferral."""

from datetime import datetime, timedelta

import tasks_recurring
import tasks_storage
import tasks_workflow_settings
from taskboard_server.request_fields import RequestError, inbox_reminder, text


KINDS = ("question_review", "decision_review")


def deadline(value, now):
    at = inbox_reminder({"at": value})
    if at <= now:
        raise RequestError("Choose a future UTC time for the requester review.")
    return at


def schedule(db, project, kind, identifier, now, data):
    # Older ledgers remain usable during a staged upgrade.
    if not tasks_storage.has_table(db, "requester_reviews"):
        if "review_at" in data:
            raise RequestError("Upgrade the ledger before setting a requester review.", 409)
        return
    if "review_at" in data:
        due = deadline(data["review_at"], now)
    else:
        hours = tasks_workflow_settings.effective(db, project)["waiting_review_hours"] or 3
        due = tasks_recurring.utc_text(datetime.fromisoformat(now) + timedelta(hours=hours))
    db.execute(
        "INSERT INTO requester_reviews (kind, request_id, due_at) VALUES (?, ?, ?)",
        (kind, identifier, due),
    )


def keep(db, item, data, now):
    due = deadline(data["at"], now)
    evidence = text(data, "evidence")
    kind = "attention" if item["kind"] == "question_review" else "decision"
    if item["cue_key"] != data["cue_key"] or not db.execute(
        """UPDATE requester_reviews SET due_at = ?, evidence = ?
           WHERE kind = ? AND request_id = ? AND due_at = ?""",
        (due, evidence, kind, item["request_id"], item["remind_on"]),
    ).rowcount:
        raise RequestError("Refresh your Inbox and review the current request.", 409)
    return {"receipt": f"{item['ticket']} · Request kept open until review at {due}",
            "cue_key": item["cue_key"], "review_at": due}
