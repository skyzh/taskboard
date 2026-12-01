"""Count confirmed app wakes until the signed recipient records new work."""

from datetime import datetime, timedelta, timezone

import tasks_audit as audit
from tasks_storage import has_table
from tasks_wake_subscriptions import MANAGED_READY_PROJECTS


LIMIT = 3
QUIET_INBOX_LIMIT = 6
QUIET_INBOX_GRACE = timedelta(minutes=5)
PAUSED_REASON = "three_accepted_without_signed_activity"
_ACCEPTED = "accept-app-wake"
_SIGNED = "recover-signed-work"
_OPERATOR = "resume-app-wake"


def observation_at():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def whole_second(value):
    return datetime.fromisoformat(value).isoformat(timespec="seconds").replace("+00:00", "Z")


def after_recovery(observed, observed_at, recovery):
    if recovery is None:
        return True
    boundary = datetime.fromisoformat(recovery)
    # An older sender or board may have recorded only whole seconds. A late
    # audit cannot determine which side of the recovery that confirmation fell on.
    if "." not in observed_at or "." not in recovery:
        observed = observed.replace(microsecond=0)
        boundary = boundary.replace(microsecond=0)
    return observed > boundary


def status(db, owner, project, *, now=None, quiet_inbox=False):
    record_type = f"app-wake:{project}" if project is not None else "app-wake:%"
    recovery = db.execute(
        """SELECT id, operation, at FROM audit_events
           WHERE actor = ? AND record_type LIKE ? AND operation IN (?, ?)
           ORDER BY id DESC LIMIT 1""", (owner, record_type, _SIGNED, _OPERATOR),
    ).fetchone()
    # Older project-scoped senders may run before the board has opened the
    # Inbox receipt schema. Their acceptances retain immediate counting.
    delivery = quiet_inbox and has_table(db, "inbox_wake_delivery")
    mode = "receipt.effective_delivery" if delivery else "NULL"
    receipt_join = """LEFT JOIN inbox_wake_delivery AS receipt
        ON receipt.recipient = accepted.actor AND receipt.receipt_ref = accepted.record_id""" if delivery else ""
    observations = db.execute(
        f"""SELECT accepted.at, {mode} AS delivery FROM audit_events AS accepted
            {receipt_join}
            WHERE accepted.actor = ? AND accepted.record_type LIKE ? AND accepted.operation = ?""",
        (owner, record_type, _ACCEPTED),
    )
    now = datetime.now(timezone.utc) if now is None else now
    eligible_at = []
    accepted_count = 0
    quiet_count = 0
    for row in observations:
        observed = datetime.fromisoformat(row["at"])
        if after_recovery(observed, row["at"], recovery["at"] if recovery else None):
            accepted_count += 1
            if row["delivery"] == "inbox":
                observed += QUIET_INBOX_GRACE
                quiet_count += 1
                if observed > now:
                    continue
            eligible_at.append(observed)
    eligible_at.sort()
    paused = len(eligible_at) >= LIMIT
    result = {
        "paused": paused,
        "reason": PAUSED_REASON if paused else None,
        "accepted_count": accepted_count,
        "paused_at": whole_second(eligible_at[LIMIT - 1].isoformat()) if paused else None,
        "latest_recovery_at": whole_second(recovery["at"]) if recovery else None,
        "recovery_kind": ({_SIGNED: "signed_work", _OPERATOR: "operator_resume"}[recovery["operation"]]
                          if recovery else None),
    }
    if not paused and quiet_count >= QUIET_INBOX_LIMIT:
        result["quiet_inbox_deferred"] = True
    return result


def record_acceptance(db, owner, project, event_key, at):
    """Record one confirmed carrier envelope in the caller's write transaction."""
    record_type = f"app-wake:{project}" if project is not None else "app-wake:board"
    existing = db.execute(
        """SELECT 1 FROM audit_events
           WHERE actor = ? AND record_type = ? AND operation = ? AND record_id = ?""",
        (owner, record_type, _ACCEPTED, event_key),
    ).fetchone()
    if existing is None:
        audit.record(db, scope="operator", actor=owner, operation=_ACCEPTED,
                     record_type=record_type, record_id=event_key, at=at)


def signed_recovery(db, owner, project, event_id, at):
    if project not in MANAGED_READY_PROJECTS and has_table(db, "agent_delivery_enrollments") and db.execute(
        "SELECT 1 FROM board_principals WHERE ledger_key = ? AND kind = 'agent'", (owner,),
    ).fetchone():
        audit.record(db, scope="private", actor=owner, operation=_SIGNED,
                     record_type="app-wake:board", record_id=str(event_id), at=at)
    if project in MANAGED_READY_PROJECTS:
        audit.record(db, scope="private", actor=owner, operation=_SIGNED,
                     record_type=f"app-wake:{project}", record_id=str(event_id), at=at)


def operator_resume(db, owner, project, at):
    if status(db, owner, project, now=datetime.fromisoformat(at))["paused"]:
        audit.record(db, scope="operator", actor=owner, operation=_OPERATOR,
                     record_type=f"app-wake:{project}", record_id="resume", at=at)
        return True
    return False
