"""Count confirmed app wakes until the signed recipient records new work."""

from datetime import datetime, timedelta, timezone

import tasks_audit as audit
from tasks_storage import has_table
from tasks_wake_subscriptions import MANAGED_READY_PROJECTS


LIMIT = 3
PAUSED_REASON = "three_accepted_without_signed_activity"
IDLE_RECOVERY_INTERVAL = timedelta(minutes=3)
IDLE_RECOVERY_PAUSED_REASON = "three_idle_recovery_attempts_without_signed_activity"
_ACCEPTED = "accept-app-wake"
_IDLE_RECOVERY_ACCEPTED = "accept-idle-recovery"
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


def recent_signed_work(db, owner, project, since, now):
    row = db.execute(
        """SELECT a.at FROM audit_events a
           JOIN events e ON e.id = CASE WHEN a.operation = 'recover-signed-work' THEN CAST(a.record_id AS BIGINT) END
           JOIN tasks t ON t.id = e.task_id
           WHERE a.actor = ? AND a.operation = ? AND a.record_type = ?
             AND e.actor = a.actor AND t.project_prefix = ?
           ORDER BY a.id DESC LIMIT 1""",
        (owner, _SIGNED, f"app-wake:{project}" if project in MANAGED_READY_PROJECTS else "app-wake:board", project),
    ).fetchone()
    return bool(row and since < datetime.fromisoformat(row["at"]) <= now)


def _latest_recovery(db, owner, record_type):
    return db.execute(
        """SELECT id, operation, at FROM audit_events
           WHERE actor = ? AND record_type LIKE ? AND operation IN (?, ?)
           ORDER BY id DESC LIMIT 1""", (owner, record_type, _SIGNED, _OPERATOR),
    ).fetchone()


def status(db, owner, project, *, now=None, quiet_inbox=False):
    record_type = f"app-wake:{project}" if project is not None else "app-wake:%"
    recovery = _latest_recovery(db, owner, record_type)
    episodes = _episodes(db, owner, None, operation=_ACCEPTED, record_type=record_type)
    series = _since_reset(episodes, recovery)
    eligible_at = max(series.values(), default=[], key=lambda group: (len(group), group))
    paused = len(eligible_at) >= LIMIT
    return {
        "paused": paused,
        "reason": PAUSED_REASON if paused else None,
        "accepted_count": len(eligible_at),
        "paused_at": whole_second(eligible_at[LIMIT - 1].isoformat()) if paused else None,
        "latest_recovery_at": whole_second(recovery["at"]) if recovery else None,
        "recovery_kind": ({_SIGNED: "signed_work", _OPERATOR: "operator_resume"}[recovery["operation"]]
                          if recovery else None),
    }


def _episodes(db, owner, now, *, operation=_IDLE_RECOVERY_ACCEPTED, record_type="app-wake:board"):
    """Group confirmed envelopes by member. Keep unkeyed legacy receipts separate."""
    fields = "NULL AS cue_kind, NULL AS cue_key, NULL AS project, NULL AS ticket"
    joins = ""
    if has_table(db, "inbox_wake_members"):
        fields = "m.cue_kind, m.cue_key, t.project_prefix AS project, m.ticket"
        joins = """LEFT JOIN inbox_wake_members m
                   ON m.recipient = a.actor AND m.receipt_ref = a.record_id AND m.acceptance = 'accepted'
                   LEFT JOIN tasks t ON t.id = m.task_id AND t.project_prefix = m.project"""
    fallback = "0"
    if operation == _ACCEPTED and has_table(db, "inbox_wake_delivery"):
        joins += """ LEFT JOIN inbox_wake_delivery d
                     ON d.recipient = a.actor AND d.receipt_ref = a.record_id"""
        fallback = "CASE WHEN d.requested_delivery = 'inbox' AND d.effective_delivery = 'wake' THEN 1 ELSE 0 END"
        condition = "AND (d.effective_delivery IS NULL OR d.effective_delivery <> 'inbox')"
    else:
        condition = ""
    rows = db.execute(f"""
        SELECT a.record_id, a.at, {fields}, {fallback} AS fallback FROM audit_events a {joins}
        WHERE a.actor = ? AND a.record_type LIKE ? AND a.operation = ? {condition}
    """, (owner, record_type, operation))
    episodes = {}
    for row in rows:
        at = datetime.fromisoformat(row["at"])
        if now is None or at <= now:
            key = row["cue_kind"], row["cue_key"]
            attempt = (at, row["at"], row["project"], row["ticket"], row["fallback"])
            episodes.setdefault(key, {}).setdefault(row["record_id"], attempt)
    return {key: sorted(values.values()) for key, values in episodes.items()}


def _since_reset(episodes, reset):
    result = {}
    for key, rows in episodes.items():
        times = [at for at, stamp, *_ in rows if not reset or after_recovery(at, stamp, reset["at"])]
        if times:
            result[key] = times
    return result


def wake_attempts(db, owner, *, now):
    """General counter, including fallback and unknown delivery, excluding known quiet Inbox."""
    episodes = _episodes(db, owner, now, operation=_ACCEPTED, record_type="app-wake:%")
    current = _since_reset(episodes, _latest_recovery(db, owner, "app-wake:%"))
    current.pop((None, None), None)
    return current


def recovery_attempts(db, owner, *, now):
    """Confirmed Idle wake times since reset, grouped by exact work identity."""
    current = _since_reset(_episodes(db, owner, now), _latest_recovery(db, owner, "app-wake:%"))
    current.pop((None, None), None)
    return current


def recovery_holds(db, owner, now):
    """A signed reset must not make a previously notified source new again."""
    reset = _latest_recovery(db, owner, "app-wake:%")
    # Every accepted recovery also enters the general counter. Count the two
    # limits independently so an acceptance without Idle evidence still caps
    # sends, without treating it as a confirmed Idle wake or double counting.
    general = _episodes(db, owner, now, operation=_ACCEPTED, record_type="app-wake:%")
    idle = _episodes(db, owner, now)
    held = {key for episodes in (general, idle) for key, rows in episodes.items()
            if len(rows) >= LIMIT or (reset and not after_recovery(*rows[0][:2], reset["at"]))}
    held.update(key for key, rows in idle.items() if now < rows[-1][0] + IDLE_RECOVERY_INTERVAL)
    # A quiet request can become a real wake before the first Idle poll.
    held.update(key for key, rows in general.items()
                if any(fallback and now < at + IDLE_RECOVERY_INTERVAL for at, _, _, _, fallback in rows))
    return held


def idle_recovery_status(db, owner, *, now, visible=None):
    """Report the most advanced series, never the sum of unrelated reminders."""
    recovery = _latest_recovery(db, owner, "app-wake:%")
    recovery_at = recovery["at"] if recovery else None
    episodes = _episodes(db, owner, now)
    series = [[(at, stamp) for at, stamp, *_ in rows if after_recovery(at, stamp, recovery_at)]
              for rows in episodes.values()]
    attempts = max(series, default=[], key=lambda group: (len(group), group))
    history = {}
    if visible:
        exhausted = [rows[LIMIT - 1] for rows in episodes.values()
                     if len(rows) >= LIMIT and rows[LIMIT - 1][2] and visible(rows[LIMIT - 1][2])]
        if exhausted:
            _, at, project, ticket, _ = max(exhausted)
            history["last_exhausted"] = {"project": project, "ticket": ticket, "at": at}
    paused_at = deadline = None
    if len(attempts) >= LIMIT:
        opens = max(attempts[0][0] + LIMIT * IDLE_RECOVERY_INTERVAL,
                    attempts[-1][0] + IDLE_RECOVERY_INTERVAL)
        deadline = opens.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        if now >= opens:
            paused_at = deadline
    return {
        **history,
        "attempts": len(attempts),
        "remaining": max(0, LIMIT - len(attempts)),
        "pause_deadline": deadline,
        "reset_kind": ({_SIGNED: "signed_work", _OPERATOR: "operator_resume"}[recovery["operation"]]
                       if recovery else None),
        "last_attempt_at": attempts[-1][1] if attempts else None,
        "paused": paused_at is not None,
        "reason": IDLE_RECOVERY_PAUSED_REASON if paused_at is not None else None,
        "paused_at": paused_at,
        "latest_recovery_at": recovery_at,
    }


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


def record_idle_recovery(db, owner, event_key, at):
    """Record a newly confirmed Idle recovery envelope in the caller's write transaction."""
    if db.execute(
        """SELECT 1 FROM audit_events
           WHERE actor = ? AND record_type = 'app-wake:board' AND operation = ? AND record_id = ?""",
        (owner, _IDLE_RECOVERY_ACCEPTED, event_key),
    ).fetchone() is not None:
        return False
    audit.record(db, scope="operator", actor=owner, operation=_IDLE_RECOVERY_ACCEPTED,
                 record_type="app-wake:board", record_id=event_key, at=at)
    return True


def signed_recovery(db, owner, project, event_id, at):
    if project not in MANAGED_READY_PROJECTS and has_table(db, "agent_delivery_enrollments") and db.execute(
        "SELECT 1 FROM board_principals WHERE ledger_key = ? AND kind = 'agent'", (owner,),
    ).fetchone():
        audit.record(db, scope="private", actor=owner, operation=_SIGNED,
                     record_type="app-wake:board", record_id=str(event_id), at=at)
    if project in MANAGED_READY_PROJECTS:
        audit.record(db, scope="private", actor=owner, operation=_SIGNED,
                     record_type=f"app-wake:{project}", record_id=str(event_id), at=at)


def operator_resume(db, owner, project, at, *, idle_recovery=False):
    now = datetime.fromisoformat(at)
    active = (idle_recovery_status(db, owner, now=now)["attempts"] if idle_recovery
              else status(db, owner, project, now=now)["paused"])
    if active:
        audit.record(db, scope="operator", actor=owner, operation=_OPERATOR,
                     record_type="app-wake:board" if idle_recovery else f"app-wake:{project}", record_id="resume", at=at)
        return True
    return False
