"""Send one signed Inbox plan using the shared durable receipt ledger."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import os
from uuid import uuid4

from taskboard_server import wake_plan_receipts as receipts
from taskboard_server.managed_ready import _ATTEMPTS, _DELAY, _RETRY_WINDOW
from taskboard_server.notification_plan import read_plan
from taskboard_server.ready_command import inbox_document
import tasks_guidance
import tasks_storage


def _guidance():
    return tasks_guidance.load(os.environ.get("TASKS_AGENT_GUIDANCE_FILE"))


def _select(db, scope, at, guidance):
    blocked = receipts.command_blocks(db, scope, at, retry_delay=_DELAY)
    return read_plan(db, scope.board, scope.recipient, scope.project, at=at, guidance=guidance, blocked=blocked)


def operator_status(db, scope, at):
    """Show the next queued cue and recent exact outcomes without their payloads."""
    recent = receipts.command_status(db, scope, at, retry_delay=_DELAY)
    selected = _select(db, scope, at, _guidance())
    queued = None
    if selected is not None:
        plan = receipts.Plan.from_selection(selected, lane="idle")
        queued = {
            "cue_kind": plan.cue_kind,
            "cue_key": plan.cue_key,
            "source_event_id": plan.source_event,
            "external_event_id": receipts.COMMAND_EVENT_PREFIX + plan.identity,
            "state": "queued",
            "next_retry_at": None,
        }
    return {"queued": queued, "receipts": recent}


class InboxCommandDelivery:
    def __init__(self, sender):
        self.sender = sender
        self.db = sender.db
        self.guidance = _guidance()

    def tick(self, saved):
        sender = self.sender
        scope = receipts.Scope(saved["board"], sender.scope.project, saved["owner"])
        eligible = sender.idle_gate.eligible()
        now = datetime.fromtimestamp(sender.clock(), timezone.utc)
        at = now.isoformat()
        with tasks_storage.read(self.db):
            sender._check_subscription(saved)
            sender._check_history(saved)
            selected = _select(self.db, scope, at, self.guidance)
        if selected is None:
            return "idle", None
        plan = receipts.Plan.from_selection(selected, lane="idle")
        event_id = receipts.COMMAND_EVENT_PREFIX + plan.identity
        if not eligible or not sender.idle_gate.eligible(final=True):
            return "awaiting_idle", event_id
        plan = replace(plan, payload=inbox_document(selected, event_id))
        now = datetime.fromtimestamp(sender.clock(), timezone.utc)

        def still_eligible(db, candidate, check_at):
            if sender.stop_requested is not None and sender.stop_requested():
                return False
            sender._check_subscription(saved)
            selected_now = _select(db, candidate.scope, check_at, self.guidance)
            return selected_now is not None and (
                selected_now["cue_kind"], selected_now["cue_key"], selected_now["source_event_id"]
            ) == (candidate.cue_kind, candidate.cue_key, candidate.source_event)

        reservation = receipts.reserve(
            self.db, scope, plan, eligible=still_eligible, attempt_id=str(uuid4()), carrier=sender.scope.app,
            at=now.isoformat(), send_until=(now + timedelta(seconds=_RETRY_WINDOW)).isoformat(),
            reconcile_until=(now + timedelta(seconds=2 * _RETRY_WINDOW)).isoformat(), attempts_allowed=_ATTEMPTS,
        )
        if reservation is None:
            return "waiting", None
        outcome, reference = sender.command_delivery.deliver_inbox(reservation.payload)
        sender.idle_gate.reset()
        if outcome == "unknown":
            return outcome, event_id
        receipt = receipts.CarrierReceipt(
            reservation.cue_key, reservation.attempt_id, reservation.carrier, reference, outcome,
        )
        observed_at = datetime.fromtimestamp(sender.clock(), timezone.utc).isoformat()
        receipts.settle(self.db, scope, plan.identity, receipt, observed_at)
        return ("refused" if outcome == "rejected" else outcome), event_id
