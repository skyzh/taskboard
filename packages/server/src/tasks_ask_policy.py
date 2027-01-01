"""Project Ask policy derived from saved receipts and current request state."""

import tasks_storage
from datetime import datetime, timedelta, timezone

import tasks_core as ledger
import tasks_projects as projects


WARNING = (
    "You have already sent several Asks on this ticket. If the same action will recur, consider asking "
    "for explicit standing approval with a defined scope, expiry or revocation, and exceptions. "
    "Ask separately for actions outside that scope."
)
PROJECT_FIELD = "ask_quota_project"
ASK_REQUEST = """(request.intent = 'ask' OR (request.intent IS NULL AND
    (request.question IS NOT NULL OR request.unblocks_task_id IS NOT NULL OR EXISTS (
        SELECT 1 FROM attention_wait_links WHERE request_id = request.id
    ))))"""
OVERRIDE_REASON = "ask_override_reason"


def pending_on_ticket(db, task, recipient, *, replacing_request=None, replacing_decision=None):
    if (task["state"] == "human_review" and task["waiting_on"] == recipient
            and task["event_id"] != replacing_decision and not ledger.event_context(task).get("human_wait")):
        return True
    other_requests = "AND request.id <> ?" if replacing_request is not None else ""
    args = (task["id"], recipient)
    if replacing_request is not None:
        args += (replacing_request,)
    return db.execute(
        f"""SELECT 1 FROM attention_requests AS request
            WHERE request.task_id = ? AND request.recipient = ?
              AND request.handled_at IS NULL AND request.canceled_at IS NULL
              AND {ASK_REQUEST} {other_requests}
            LIMIT 1""",
        args,
    ).fetchone() is not None


def ticket(count, threshold, days):
    return {"count": count, "threshold": threshold, "days": days,
            "warning": WARNING if threshold is not None and count >= threshold else None}


def instant(at):
    return datetime.fromisoformat(at).astimezone(timezone.utc)


def sql_instant(at):
    return at.replace(tzinfo=None).isoformat().rstrip("0").rstrip(".") if at.microsecond else (
        at.replace(tzinfo=None).isoformat(timespec="seconds")
    )


def time_range(at, days):
    now = instant(at)
    if days >= now.toordinal():
        cutoff = datetime.min.replace(tzinfo=timezone.utc)
    else:
        cutoff = now - timedelta(days=days)
    return sql_instant(cutoff), sql_instant(now)


def project_at(db, task, current, saved, *, event_id=None, at=None):
    if saved is not None:
        return saved
    if event_id is not None:
        predicate, point = "id > ?", event_id
    else:
        predicate, point = f"{ledger.event_time_sql('at', trim_fractional_zeros=True)} > ?", sql_instant(instant(at))
    # Legacy receipts have no explicit project stamp. Recover it from the
    # first subsequent move. Same-second legacy attention and moves cannot be ordered.
    row = db.execute(
        f"""SELECT {tasks_storage.json_value('context', 'audit.previous')} AS previous
            FROM events WHERE task_id = ? AND {predicate}
              AND action = 'log' AND {tasks_storage.json_value('context', 'audit.action')} = 'move-project'
            ORDER BY id LIMIT 1""",
        (task, point),
    ).fetchone()
    return projects.identifier(row["previous"])[0] if row and row["previous"] else current


def was_routed_to(db, task, previous, recipient):
    """Follow only the earlier events in one immutable Decision chain."""
    while previous is not None:
        row = db.execute(
            """SELECT id, action, waiting_on, context FROM events
               WHERE task_id = ? AND id = ? AND action IN ('assign-human', 'redirect-decision')""",
            (task, previous),
        ).fetchone()
        if row is None:
            return False
        if row["waiting_on"] == recipient:
            return True
        prior = ledger.event_context(row).get("request_event_id")
        previous = prior if row["action"] == "redirect-decision" and type(prior) is int and prior < row["id"] else None
    return False


def is_charged_request(db, request_id):
    return db.execute(
        f"SELECT 1 FROM attention_requests AS request WHERE request.id = ? AND {ASK_REQUEST}",
        (request_id,),
    ).fetchone() is not None


def charge_times(db, project, recipient, now, days):
    bounds = time_range(now, days)
    at = ledger.event_time_sql("request.raised_at", trim_fractional_zeros=True)
    requests = db.execute(
        f"""SELECT request.task_id, request.raised_at AS at, tasks.project_prefix,
                   {tasks_storage.json_value('request.question', 'ask_quota_project')} AS saved_project
            FROM attention_requests AS request JOIN tasks ON tasks.id = request.task_id
            WHERE request.recipient = ? AND {at} > ? AND {at} <= ?
              AND {ASK_REQUEST}""",
        (recipient, *bounds),
    ).fetchall()
    charges = [instant(row["at"]) for row in requests if project_at(
        db, row["task_id"], row["project_prefix"], row["saved_project"], at=row["at"],
    ) == project]
    at = ledger.event_time_sql("event.at", trim_fractional_zeros=True)
    decisions = db.execute(
        f"""SELECT event.id, event.task_id, event.at, event.action, event.context, tasks.project_prefix
            FROM events AS event JOIN tasks ON tasks.id = event.task_id
            WHERE event.waiting_on = ? AND {at} > ? AND {at} <= ?
              AND event.action IN ('assign-human', 'redirect-decision')
              AND {tasks_storage.json_value('event.context', 'human_wait')} IS NULL""",
        (recipient, *bounds),
    ).fetchall()
    for row in decisions:
        context = ledger.event_context(row)
        if project_at(db, row["task_id"], row["project_prefix"], context.get(PROJECT_FIELD), event_id=row["id"]) != project:
            continue
        if (escalation := context.get("attention_escalation")) and is_charged_request(db, escalation["request_id"]):
            continue
        if row["action"] == "redirect-decision" and was_routed_to(
            db, row["task_id"], context.get("request_event_id"), recipient,
        ):
            continue
        charges.append(instant(row["at"]))
    return sorted(charges)


def recipient(db, project, recipient, now, policy):
    limit, days = policy["recipient_ask_limit"], policy["recipient_ask_days"]
    charges = charge_times(db, project, recipient, now, days) if limit is not None else []
    remaining = max(0, limit - len(charges)) if limit is not None else None
    next_eligible = None
    if limit and remaining == 0:
        charge = charges[len(charges) - limit]
        if days <= datetime.max.toordinal() - charge.toordinal():
            next_eligible = charge + timedelta(days=days)
    return {"limit": limit, "days": days, "remaining": remaining,
            "next_eligible_at": next_eligible.isoformat().replace("+00:00", "Z") if next_eligible else None}
