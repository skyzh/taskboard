"""Reserve sends and reconcile exact receipts for authenticated inbox plans.

Callers verify the existing delivery grant before constructing a Scope or
passing a carrier observation. This module neither enrolls nor calls carriers.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json

import tasks_core as ledger
import tasks_ring1 as ring1
import tasks_storage


COMMAND_EVENT_PREFIX = "taskboard-inbox-command-"
_COMMAND_CARRIER_PREFIX = "command-inbox:"
_COMMAND_STATUS_LIMIT = 20


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS wake_receipt_plans (
        plan_id TEXT PRIMARY KEY,
        board TEXT NOT NULL,
        project TEXT NOT NULL REFERENCES projects (prefix),
        recipient TEXT NOT NULL REFERENCES board_principals (ledger_key),
        cue_kind TEXT NOT NULL,
        cue_key TEXT NOT NULL,
        ticket TEXT NOT NULL,
        source_event BIGINT NOT NULL REFERENCES events (id),
        lane TEXT NOT NULL CHECK (lane IN ('working', 'idle')),
        payload BLOB NOT NULL,
        send_until TEXT NOT NULL,
        reconcile_until TEXT NOT NULL,
        attempts_allowed INTEGER NOT NULL CHECK (attempts_allowed > 0)
    )""",
    """CREATE TABLE IF NOT EXISTS wake_receipt_attempts (
        attempt_id TEXT PRIMARY KEY,
        plan_id TEXT NOT NULL REFERENCES wake_receipt_plans (plan_id),
        ordinal INTEGER NOT NULL,
        carrier TEXT NOT NULL,
        reserved_at TEXT NOT NULL,
        acceptance TEXT CHECK (acceptance IN ('accepted', 'rejected')),
        receipt_ref TEXT,
        observed_at TEXT,
        delivered_at TEXT,
        acknowledged_at TEXT,
        UNIQUE (plan_id, ordinal)
    )""",
)


class Conflict(ValueError):
    """A plan or receipt does not match the original attempt."""


@dataclass(frozen=True)
class Scope:
    """The board, project and recipient taken from verified delivery authority."""

    board: str
    project: str
    recipient: str


@dataclass(frozen=True)
class Plan:
    scope: Scope
    cue_kind: str
    cue_key: str
    ticket: str
    source_event: int
    lane: str
    payload: bytes

    @classmethod
    def from_selection(cls, selected, *, lane):
        """Use the original inbox cue fields from the server's selected plan."""
        scope = Scope(selected["board"], selected["project"], selected["recipient"])
        return cls(scope, selected["cue_kind"], selected["cue_key"], selected["ticket"],
                   selected["source_event_id"], lane, selected["text"].encode())

    @property
    def identity(self):
        scope = self.scope
        fields = (scope.board, scope.project, scope.recipient, self.cue_kind, self.cue_key)
        return sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class Reservation:
    attempt_id: str
    cue_key: str
    carrier: str
    payload: bytes


@dataclass(frozen=True)
class CarrierReceipt:
    """The adapter's verified receipt for the original cue and attempt."""

    cue_key: str
    attempt_id: str
    carrier: str
    reference: str
    outcome: str


def ensure_schema(db):
    for statement in SCHEMA:
        db.execute(statement)


def _instant(value):
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        raise ValueError("Use a timestamp with a UTC offset.")
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _authorize(db, scope):
    board = ledger.live_board_url(db)
    if not board or scope.board != board.rstrip("/") or not ring1.visible(db, scope.project, scope.recipient):
        raise PermissionError("Use the authenticated board, project and recipient.")
    principal = db.execute(
        "SELECT kind FROM board_principals WHERE ledger_key = ?", (scope.recipient,),
    ).fetchone()
    if not principal or principal["kind"] != "agent":
        raise PermissionError("Use a signed agent's delivery scope.")


def _saved_plan(db, scope, plan_id):
    _authorize(db, scope)
    return db.execute(
        """SELECT * FROM wake_receipt_plans WHERE plan_id = ? AND board = ? AND project = ? AND recipient = ?""",
        (plan_id, scope.board, scope.project, scope.recipient),
    ).fetchone()


def _latest(db, plan_id):
    return db.execute(
        "SELECT * FROM wake_receipt_attempts WHERE plan_id = ? ORDER BY ordinal DESC LIMIT 1", (plan_id,),
    ).fetchone()


def reserve(db, scope, plan, *, eligible, attempt_id, carrier, at, send_until, reconcile_until, attempts_allowed):
    """Commit a send permit once, before returning frozen bytes to an adapter.

    The server supplies the plan, retry policy and current selection check.
    Eligibility is checked in the same write transaction. A prior reservation
    may already have reached the carrier, so restart never grants another
    permit without a definitive rejection.
    """
    if scope != plan.scope:
        raise PermissionError("The current plan is outside the authenticated scope.")
    now, deadline, lookup_deadline = map(_instant, (at, send_until, reconcile_until))
    if type(attempts_allowed) is not int or attempts_allowed < 1 or deadline > lookup_deadline:
        raise ValueError("Choose a positive attempt budget and an ordered lookup window.")
    plan_id = plan.identity
    with tasks_storage.write(db):
        saved = _saved_plan(db, scope, plan_id)
        if now >= (saved["send_until"] if saved is not None else deadline) or not eligible(db, plan, at):
            return None
        if saved is None:
            db.execute(
                """INSERT INTO wake_receipt_plans VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (plan_id, scope.board, scope.project, scope.recipient, plan.cue_kind, plan.cue_key,
                 plan.ticket, plan.source_event, plan.lane, plan.payload, deadline, lookup_deadline, attempts_allowed),
            )
            saved = _saved_plan(db, scope, plan_id)
        if (saved["ticket"], saved["source_event"], saved["lane"]) != (plan.ticket, plan.source_event, plan.lane):
            raise Conflict("That cue already has a different source or delivery lane.")
        last = _latest(db, plan_id)
        if last is not None and (last["acceptance"] != "rejected" or last["ordinal"] >= saved["attempts_allowed"]):
            return None
        ordinal = last["ordinal"] + 1 if last is not None else 1
        inserted = db.execute(
            """INSERT INTO wake_receipt_attempts (attempt_id, plan_id, ordinal, carrier, reserved_at)
               VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING""",
            (attempt_id, plan_id, ordinal, carrier, now),
        )
        if not inserted.rowcount:
            return None
        return Reservation(attempt_id, saved["cue_key"], carrier, bytes(saved["payload"]))


def inspect(db, scope, plan_id, at):
    """Read an existing attempt without creating a new send permit."""
    with tasks_storage.read(db):
        plan = _saved_plan(db, scope, plan_id)
        if plan is None:
            return None
        attempt = _latest(db, plan_id)
        state = (attempt["acceptance"] or "unknown") if attempt is not None else "planned"
        if attempt is not None and attempt["delivered_at"] is not None:
            state = "delivered"
        return {
            "cue_key": plan["cue_key"], "state": state, "payload": bytes(plan["payload"]),
            "attempt": dict(attempt) if attempt is not None else None,
            "may_inspect_carrier": state == "unknown" and _instant(at) < plan["reconcile_until"],
        }


def _scoped_attempts(db, scope, *, command_only=False, limit=None):
    _authorize(db, scope)
    statement = """
        SELECT p.plan_id, p.cue_kind, p.cue_key, p.source_event AS source_event_id, p.send_until, p.attempts_allowed,
               a.ordinal, a.carrier, a.acceptance, a.observed_at
        FROM wake_receipt_plans AS p
        JOIN wake_receipt_attempts AS a ON a.plan_id = p.plan_id
        WHERE p.board = ? AND p.project = ? AND p.recipient = ?
          AND a.ordinal = (SELECT MAX(last.ordinal) FROM wake_receipt_attempts AS last WHERE last.plan_id = p.plan_id)
    """
    parameters = (scope.board, scope.project, scope.recipient)
    if command_only:
        statement += " AND substr(a.carrier, 1, ?) = ?"
        parameters += (len(_COMMAND_CARRIER_PREFIX), _COMMAND_CARRIER_PREFIX)
    if limit is not None:
        statement += " ORDER BY COALESCE(a.observed_at, a.reserved_at) DESC, p.source_event DESC, p.plan_id LIMIT ?"
        parameters += (limit,)
    return db.execute(statement, parameters)


def _command_retry_at(attempt, now, retry_delay):
    if attempt["acceptance"] != "rejected" or attempt["ordinal"] >= attempt["attempts_allowed"]:
        return None
    retry_at = (datetime.fromisoformat(attempt["observed_at"]) + timedelta(seconds=retry_delay)).isoformat(
        timespec="microseconds"
    )
    return retry_at if max(retry_at, now) < attempt["send_until"] else None


def command_status(db, scope, at, *, retry_delay):
    """Read recent command receipts, excluding envelope and receipt contents."""
    now = _instant(at)
    states = {None: "unknown", "accepted": "accepted", "rejected": "refused"}
    return [
        {"cue_kind": attempt["cue_kind"], "cue_key": attempt["cue_key"],
         "source_event_id": attempt["source_event_id"], "external_event_id": COMMAND_EVENT_PREFIX + attempt["plan_id"],
         "state": states[attempt["acceptance"]],
         "next_retry_at": _command_retry_at(attempt, now, retry_delay)}
        for attempt in _scoped_attempts(db, scope, command_only=True, limit=_COMMAND_STATUS_LIMIT)
    ]


def command_blocks(db, scope, at, *, retry_delay):
    """Return command cues with an unresolved or currently ineligible retry."""
    now = _instant(at)
    blocked = set()
    for attempt in _scoped_attempts(db, scope):
        retry_at = _command_retry_at(attempt, now, retry_delay)
        if not attempt["carrier"].startswith(_COMMAND_CARRIER_PREFIX) or retry_at is None or now < retry_at:
            blocked.add((attempt["cue_kind"], attempt["cue_key"]))
    return blocked


def _command_claims(db, recipient, *, project=None, source_event=None):
    if not tasks_storage.has_table(db, "wake_receipt_plans"):
        return ()
    return db.execute(
        """SELECT p.cue_kind, p.cue_key
           FROM wake_receipt_plans AS p
           WHERE p.recipient = ? AND (? IS NULL OR p.project = ?)
             AND (? IS NULL OR p.source_event = ?)
             AND EXISTS (SELECT 1 FROM wake_receipt_attempts AS a
                         WHERE a.plan_id = p.plan_id AND substr(a.carrier, 1, ?) = ?)""",
        (recipient, project, project, source_event, source_event, len(_COMMAND_CARRIER_PREFIX), _COMMAND_CARRIER_PREFIX),
    )


def command_claimed(db, recipient, project=None):
    """Return command-owned cues from the caller's authorized snapshot."""
    return {tuple(row) for row in _command_claims(db, recipient, project=project)}


def command_ready_claimed(db, recipient, source_event):
    """Check whether the Inbox command owns the exact legacy Ready event."""
    return any(row["cue_kind"] == "ready" for row in _command_claims(db, recipient, source_event=source_event))


def settle(db, scope, plan_id, receipt, at):
    """Persist exact upstream evidence before acknowledging it to the adapter."""
    at = _instant(at)
    if receipt.outcome not in ("accepted", "rejected", "delivered") or not receipt.reference:
        raise ValueError("Supply a verified acceptance, rejection or delivery reference.")
    with tasks_storage.write(db):
        plan = _saved_plan(db, scope, plan_id)
        if plan is None:
            raise PermissionError("That plan is outside the authenticated scope.")
        attempt = db.execute(
            "SELECT * FROM wake_receipt_attempts WHERE plan_id = ? AND attempt_id = ?",
            (plan_id, receipt.attempt_id),
        ).fetchone()
        if attempt is None or receipt.cue_key != plan["cue_key"] or receipt.carrier != attempt["carrier"]:
            raise Conflict("Use the original cue, attempt and carrier.")
        recorded = attempt["acceptance"]
        expected = "accepted" if receipt.outcome == "delivered" else receipt.outcome
        if recorded is not None and (recorded != expected or attempt["receipt_ref"] != receipt.reference):
            raise Conflict("That attempt already has a different receipt.")
        if recorded and (receipt.outcome != "delivered" or attempt["delivered_at"] is not None):
            return
        if at < (attempt["observed_at"] or attempt["reserved_at"]) or at >= plan["reconcile_until"]:
            raise Conflict("That observation is outside the attempt's reconciliation window.")
        if receipt.outcome == "delivered" and recorded != "accepted":
            raise Conflict("Record the matching acceptance before confirming delivery.")
        if receipt.outcome == "delivered":
            db.execute("UPDATE wake_receipt_attempts SET delivered_at = ? WHERE attempt_id = ?", (at, receipt.attempt_id))
        else:
            db.execute(
                """UPDATE wake_receipt_attempts SET acceptance = ?, receipt_ref = ?, observed_at = ? WHERE attempt_id = ?""",
                (receipt.outcome, receipt.reference, at, receipt.attempt_id),
            )


def acknowledge(db, scope, plan_id, receipt, at):
    """Acknowledge an already stored exact receipt, including on restart."""
    at = _instant(at)
    with tasks_storage.write(db):
        plan = _saved_plan(db, scope, plan_id)
        if plan is None:
            raise PermissionError("That plan is outside the authenticated scope.")
        if receipt.cue_key != plan["cue_key"]:
            raise Conflict("Use the original cue key.")
        updated = db.execute(
            """UPDATE wake_receipt_attempts SET acknowledged_at = COALESCE(acknowledged_at, ?)
               WHERE plan_id = ? AND attempt_id = ? AND carrier = ? AND acceptance = ? AND receipt_ref = ?
                 AND observed_at <= ?""",
            (at, plan_id, receipt.attempt_id, receipt.carrier, receipt.outcome, receipt.reference, at),
        )
        if not updated.rowcount:
            raise Conflict("Persist the exact receipt before acknowledging it.")
