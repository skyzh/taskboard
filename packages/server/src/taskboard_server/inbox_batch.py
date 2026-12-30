"""Journal direct sampled Inbox envelopes and record their exact member receipts."""

from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os

from taskboard_server.inbox_wake import PREVIEW_LIMIT, inbox_event_summary, inbox_wake_items
from taskboard_server.managed_ready import (
    IDLE_RECOVERY_PROFILES,
    _ATTEMPTS,
    _DELAY,
    _MAX_READY_AGE,
    _AppDeliveryPaused,
    _DeliveryEnrollmentChanged,
    _IdleGateClosed,
    _RETRY_WINDOW,
    _SampledChoiceChanged,
    _SampledStopRequested,
    _Unauthorized,
)
from taskboard_server.managed_ready_grant import RaftRetry
from taskboard_server.ready_raft import ReadyEventSendError, send_inbox_event
from taskboard_server.sender_poll_timing import timed
from taskboard_server.sender_journal import Journal
from taskboard_server.wake_plan_receipts import command_claimed
from taskboard_client.wake_text import INBOX_DRAIN, STALLED_WORK_SUMMARY, stalled_wake_text
import tasks_app_wake_activity as app_wake_activity
import tasks_audit as audit
import tasks_core as ledger
import tasks_goal_wake_receipts as goals
import tasks_guidance
from tasks_notification_log import WAKE_SCHEMA, record_wake
import tasks_projects as projects
from tasks_queries import BoardQueries
import tasks_ring1 as ring1
import tasks_wake_members as wake_members
import tasks_storage
from tasks_wake_subscriptions import GOAL_OCCURRENCES, MANAGED_READY_PROJECT, has_subscription


_SCHEMA = """
    CREATE TABLE IF NOT EXISTS inbox_batch (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        event_key TEXT NOT NULL,
        document BLOB NOT NULL,
        members TEXT NOT NULL,
        ledger_tip INTEGER NOT NULL,
        first_attempt REAL NOT NULL,
        ready_order_at TEXT,
        attempts INTEGER NOT NULL DEFAULT 0,
        retry_at REAL NOT NULL DEFAULT 0,
        renewed INTEGER NOT NULL DEFAULT 0,
        submitted INTEGER NOT NULL DEFAULT 0,
        accepted_at TEXT
    )
"""
_RECOVERY_PENDING = "inbox_recovery_pending"
_JOURNAL_COLUMNS = (
    "singleton, event_key, document, members, ledger_tip, first_attempt, ready_order_at, attempts, "
    "retry_at, renewed, submitted, accepted_at"
)
# These are carrier observations for every exact member. Signed pickup and
# dispositions are independent and remain unknown to this sender.
_HISTORY = """
    CREATE TABLE IF NOT EXISTS inbox_batch_history (
        event_key TEXT PRIMARY KEY,
        document BLOB NOT NULL,
        members TEXT NOT NULL,
        acceptance TEXT NOT NULL CHECK (acceptance IN ('accepted', 'unknown')),
        observed_at TEXT NOT NULL
    )
"""
# Keep the original journal row shape so a stock sender can resume it.
_PRESENCE = """
    CREATE TABLE IF NOT EXISTS inbox_batch_presence (
        event_key TEXT PRIMARY KEY,
        gate TEXT NOT NULL CHECK (gate IN ('idle', 'online')),
        observed_at TEXT NOT NULL
    )
"""

_DELIVERY_RECEIPTS = """
    CREATE TABLE IF NOT EXISTS inbox_batch_delivery (
        event_key TEXT PRIMARY KEY,
        requested_delivery TEXT,
        effective_delivery TEXT,
        delivery_warnings TEXT NOT NULL
    )
"""
_LANES = """
    CREATE TABLE IF NOT EXISTS inbox_batch_lanes (
        event_key TEXT PRIMARY KEY,
        lane TEXT NOT NULL CHECK (lane IN ('quiet', 'recovery')),
        recovery_number INTEGER UNIQUE,
        ready_age INTEGER,
        submitted_at REAL
    )
"""
_FALLBACK_WARNING_PREFIXES = {
    "delivery inbox is not available for this agent yet (its inbox has no app items)": "server",
    "delivery inbox is not available for this agent yet: its raft CLI is too old": "agent_cli_old",
    "delivery inbox is not available for this agent yet: Raft has no recent answer": "agent_cli_unknown",
}
_GOAL_KINDS = {"goal_review", "goal_explore", "goal_advance"}
_GOAL_PREFIX = "goal_"
_INBOX_STALLED_AGE = timedelta(minutes=2)


@dataclass(frozen=True)
class BatchMember:
    kind: str
    ticket: str
    key: str
    task_id: int
    source_event: int | None
    source_at: str | None
    wait_event: int | None = None
    blocker_event: int | None = None
    blocker_ticket: str | None = None


_LEGACY_PRIVATE_SUMMARY = "Open your signed Taskboard Inbox for the next actionable item."
_PRIVATE_SUMMARY = f"Open your signed Taskboard Inbox. {INBOX_DRAIN}"
# Accepted byte-for-byte by the sender pin used for the diagnostic handback.
_LEGACY_PRIVATE_STALLED_SUMMARY = (
    "Open your signed Taskboard Inbox. Take the next actionable item in signed Inbox and repeat. "
    "Do not end your turn until Inbox is fully drained of actionable work. Record blockers and continue "
    "to the next item. Follow each goal’s saved mode. Stalled In progress: see signed Inbox. "
    "Resume or Park with a reason and revisit."
)
_PRIVATE_SUMMARIES = (_LEGACY_PRIVATE_SUMMARY, _PRIVATE_SUMMARY, _LEGACY_PRIVATE_STALLED_SUMMARY,
                      f"{_PRIVATE_SUMMARY} {STALLED_WORK_SUMMARY}")


@timed("inbox_selector")
def select_batch_members(db, board_name, owner, project_filter, wake_at, *, observed, allows_ready,
                         goal_enabled=True, ticket_only=False, include_context=False, direct=False, now=None,
                         lane=None, ready_recovery_age=None, ready_order_at=None, legacy_ready_order=False,
                         blocked=(), pending_singleton=False, paused_project=None, evidence_readers=None, first_only=False,
                         frozen=None):
    """Use one ledger snapshot to select exact App batch members without sending."""
    if now is None:
        now = datetime.fromisoformat(wake_at).timestamp()
    stalled_before = datetime.fromtimestamp(now, timezone.utc) - _INBOX_STALLED_AGE
    board = BoardQueries(db, board_name, principal=owner, evidence_readers=evidence_readers)
    selected, members = [], []
    pending_goal = False
    held = None
    for item in inbox_wake_items(board, owner, project=None, wake_at=wake_at, sender_order=True,
                                 ready_order_at=ready_order_at, legacy_ready_order=legacy_ready_order):
        if lane == "quiet" and item.kind == "in_progress":
            continue
        if first_only and item.kind not in ("ready", "review"):
            continue
        if lane == "recovery" and item.kind not in ("ready", "review", "in_progress"):
            continue
        # Sender order places this group after ordinary work and before Goals.
        if item.kind == "ask_recheck" and members and members[0].kind != "ask_recheck":
            continue
        project = projects.identifier(item.ticket)[0]
        if project == paused_project:
            continue
        if ticket_only and (project != MANAGED_READY_PROJECT or item.kind != "ready"):
            continue
        if project_filter is not None and project != project_filter:
            break
        if item.kind.startswith(_GOAL_PREFIX) and not goal_enabled:
            break
        task = ledger.find_task(db, projects.resolve(db, item.ticket))
        if task is None:
            break
        if not projects.current_cue(
            db, project, item.due_at or task["at"],
            event=None if item.due_at is not None else item.source_event,
        ):
            continue
        if item.kind == "ready" and task["current_action"] == "resume":
            release = ledger.event_context(task)
            wait_event = release.get("confirmed_blocker_event")
            if wait_event is not None and db.execute(
                "SELECT 1 FROM events WHERE id = ? AND actor = 'Taskboard'", (item.source_event,),
            ).fetchone():
                resolution = board.linked_wait_resolution(task["id"], project, wait_event)
                if resolution:
                    item = replace(
                        item, key=f"ready:{item.source_event}:{wait_event}:{resolution['blocker_event']}",
                        checklist_blocker="blocker_completion_event" in release,
                        **resolution,
                    )
        if ticket_only and item.wait_event is not None:
            continue
        if frozen is not None and (item.kind, item.key) not in frozen:
            continue
        if (item.kind, item.key) in blocked:
            continue
        if lane != "recovery" and observed(item.kind, item.key):
            continue
        source_at = None
        if item.kind == "ready":
            if task["dri"] != owner or item.source_event != task["event_id"] or task["state"] != "ready":
                break
            ready_at = datetime.fromisoformat(task["at"]).timestamp()
            if now < ready_at:
                break
            blocker_completed_again = item.blocker_event is not None and item.blocker_event > item.source_event
            if lane == "recovery":
                if now - ready_at < ready_recovery_age:
                    continue
            elif not blocker_completed_again and not allows_ready(item.source_event):
                continue
            source_at = task["at"]
        elif item.kind == "review" and lane == "recovery":
            if not item.assigned_at or now - datetime.fromisoformat(item.assigned_at).timestamp() < ready_recovery_age:
                continue
        elif item.kind == "in_progress" and datetime.fromisoformat(task["at"]) > stalled_before:
            continue
        elif item.kind in _GOAL_KINDS:
            if task["dri"] != owner:
                break
            existing = goals.receipt(db, owner, item.key)
            if existing is not None and existing["acceptance"] == "pending":
                pending_goal = True
                break
            if existing is not None:
                continue
        if lane == "recovery":
            if held is None:
                held = app_wake_activity.recovery_holds(db, owner, datetime.fromtimestamp(now, timezone.utc))
            if (item.kind, item.key) in held:
                continue
        selected.append(
            replace(item, title=task["title"]) if len(selected) < PREVIEW_LIMIT and not item.title else item
        )
        members.append(BatchMember(
            item.kind, item.ticket, item.key, task["id"], item.source_event, source_at,
            item.wait_event, item.blocker_event, item.blocker_ticket,
        ))
        # Both split lanes batch simultaneous work. Keep the legacy direct envelope shape.
        if direct and (lane is None or pending_singleton):
            break
    requires_generic = project_filter is None and any(
        ring1.private(db, projects.identifier(ticket)[0])
        for item in selected for ticket in (item.ticket, item.blocker_ticket) if ticket is not None
    )
    stalled = {}
    if include_context and members:
        stalled = board.stalled_wake_context(owner, project=project_filter, wake_at=wake_at,
                                             before=stalled_before if direct else None)
        if stalled:
            # Older senders recheck project privacy from the primary members on retry.
            represented = {projects.identifier(item.ticket)[0] for item in selected}
            tickets = [ticket for ticket in stalled["tickets"]
                       if projects.identifier(ticket)[0] in represented]
            stalled = {"tickets": tickets, "more": stalled["more"] or tickets != stalled["tickets"]}
    return members, tuple(selected), pending_goal, requires_generic, stalled


class InboxBatchDelivery:
    def __init__(self, sender, *, legacy_private_stalled=False):
        self._observed = None
        self.scan = None
        self.attempt_key = None
        self.sender = sender
        self.legacy_private_stalled = legacy_private_stalled
        self.db = sender.db
        self.state = sender.state
        self.project = None if sender.scope.board_wide else sender.scope.project
        self.guidance = tasks_guidance.load(os.environ.get("TASKS_AGENT_GUIDANCE_FILE"))
        self.portable = self.state if isinstance(self.state, Journal) else None
        if self.portable:
            self.online_journal = True
            return
        marker, = self.state.execute("SELECT event FROM pilot").fetchone()
        if marker != sender.scope.sampled_marker():
            raise ValueError("Use state initialized for this sampled sender project.")
        with self.state:
            self.state.execute(_SCHEMA)
            self.state.execute(_SCHEMA.replace("inbox_batch", _RECOVERY_PENDING, 1))
            for table in ("inbox_batch", _RECOVERY_PENDING):
                if "ready_order_at" not in tasks_storage.table_columns(self.state, table):
                    self.state.execute(f"ALTER TABLE {table} ADD COLUMN ready_order_at TEXT")
            self.state.execute(_HISTORY)
            self.state.execute(_PRESENCE)
            self.state.execute(_DELIVERY_RECEIPTS)
            self.state.execute(_LANES)
            self.online_journal = "online_ready" in tasks_storage.table_columns(self.state, "inbox_batch")
            if sender.online_ready is not None and not self.online_journal:
                self.state.execute("ALTER TABLE inbox_batch ADD COLUMN online_ready INTEGER NOT NULL DEFAULT 0")
                self.online_journal = True

    def _was_observed(self, kind, key):
        if self._observed is None and self.portable:
            self._observed = self.portable.observed_in_transaction()
        if self._observed is None:
            self._observed = {(row[0], row[1]) for row in self.state.execute("""
                SELECT json_extract(member.value, '$.kind'), json_extract(member.value, '$.key')
                FROM inbox_batch_history
                LEFT JOIN inbox_batch_lanes AS batch ON batch.event_key = inbox_batch_history.event_key,
                     json_each(inbox_batch_history.members) AS member
                WHERE batch.lane IS NULL OR batch.lane = 'quiet'
            """)}
        return (kind, key) in self._observed

    @timed("inbox_selection")
    def _selected(self, saved, ledger_tip=0, *, include_context=False, ticket_only=False, direct=False, lane=None,
                  ready_age=None, ready_order_at=None, legacy_ready_order=False, pending_singleton=False, frozen=None):
        now = self.sender.clock()
        owner = saved["owner"]
        wake_at = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        with tasks_storage.read_with_schema_cache(self.db):
            self.sender._check_subscription(saved)
            first_only = False
            if lane is None:
                try:
                    self.sender._check_app_delivery_pause(saved)
                except _AppDeliveryPaused:
                    # Legacy enrollment still gates other notifications and the Online trial.
                    if ticket_only:
                        raise
                    first_only = True
            tip = self.sender._check_history(saved, ledger_tip)
            if self.project is not None and ring1.private(self.db, self.project):
                return [], (), tip, False, False, {}
            goal_enabled = self.project is None or (self.sender.goal_occurrences and has_subscription(
                self.db, self.project, owner, GOAL_OCCURRENCES,
            ))
            blocked = command_claimed(self.db, owner, self.project)
            if lane == "recovery":
                blocked = set(blocked) | self._recent_submissions(saved, now)
            counts = self.sender.scheduler_counts
            if counts:
                counts.add("selector_calls")
            members, selected, pending_goal, requires_generic, stalled = select_batch_members(
                self.db, saved["board"], owner, self.project, wake_at,
                observed=self._was_observed, evidence_readers=self.sender.evidence_readers,
                allows_ready=lambda event: self.sender._receipt_allows_attempt(event, owner),
                goal_enabled=goal_enabled, ticket_only=ticket_only, include_context=include_context,
                direct=direct or lane == "recovery", now=now, lane=lane,
                ready_recovery_age=ready_age, ready_order_at=ready_order_at, legacy_ready_order=legacy_ready_order,
                first_only=first_only, frozen=frozen, blocked=blocked, pending_singleton=pending_singleton,
                paused_project=self.sender.paused_project(),
            )
            if first_only and not members:
                raise _AppDeliveryPaused
            if counts:
                counts.add("selector_returns")
                counts.add("members", len(members))
            return members, selected, tip, pending_goal, requires_generic, stalled

    def _clear(self, journal):
        if self.portable:
            self.portable.discard(journal)
            return
        with self.state:
            self.state.execute("""
                DELETE FROM inbox_batch_lanes
                WHERE lane = 'quiet' AND event_key = (
                    SELECT event_key FROM inbox_batch WHERE singleton = 1 AND submitted = 0 AND accepted_at IS NULL
                )
            """)
            self.state.execute("DELETE FROM inbox_batch WHERE singleton = 1")

    def _move_recovery(self, *, suspend):
        if self.portable:
            return self.portable.move_recovery(suspend=suspend)
        active = "inbox_batch"
        source, target = (active, _RECOVERY_PENDING) if suspend else (_RECOVERY_PENDING, active)
        with self.state:
            self.state.execute(f"INSERT INTO {target} ({_JOURNAL_COLUMNS}) SELECT {_JOURNAL_COLUMNS} FROM {source}")
            self.state.execute(f"DELETE FROM {source} WHERE singleton = 1")

    def _prepare(self, saved, members, items, guidance, now, tip, stalled, *, ready_order_at, ticket_only=False,
                 lane=None, ready_age=None):
        resolution_fields = {"wait_event", "blocker_event", "blocker_ticket"}
        exact = json.dumps([
            {field: value for field, value in asdict(member).items() if value is not None or field not in resolution_fields}
            for member in members
        ], separators=(",", ":"))
        identity_parts = [saved["board"], saved["server"], saved["recipient"], self.project, exact]
        recovery_number = None
        if lane == "recovery":
            if self.portable:
                recovery_number = saved["recovery_number"] + 1
            else:
                recovery_number, = self.state.execute(
                    "SELECT COALESCE(MAX(recovery_number), 0) + 1 FROM inbox_batch_lanes",
                ).fetchone()
            identity_parts.extend((lane, recovery_number))
        identity = json.dumps(identity_parts)
        key = "taskboard-inbox-" + sha256(identity.encode()).hexdigest()
        ready_refs = tuple((member.ticket, wake_members.member_id(key, position))
                           for position, member in enumerate(members[:PREVIEW_LIMIT]) if member.kind == "ready")
        if items:
            summary = inbox_event_summary(items, project=self.project, guidance=guidance, ready_refs=ready_refs,
                                          stalled_context=stalled, board_url=saved["board"])
        elif stalled and self.legacy_private_stalled:
            summary = _LEGACY_PRIVATE_STALLED_SUMMARY
        else:
            context = stalled_wake_text(stalled, compact=True)
            summary = _PRIVATE_SUMMARY + (f" {context}" if context else "")
        document = {"kind": "event", "externalEventId": key, "summary": summary}
        delivery = "wake" if lane == "recovery" else self.sender.app_delivery
        if delivery is not None:
            document["delivery"] = delivery
        document = json.dumps(document).encode()
        if self.portable:
            row = dict(singleton=1, event_key=key, document=document, members=exact, ledger_tip=tip,
                       first_attempt=now, ready_order_at=ready_order_at, attempts=0, retry_at=0,
                       renewed=0, submitted=0, accepted_at=None, online_ready=int(ticket_only),
                       lane=lane, ready_age=ready_age, recovery_number=recovery_number)
            return row if self.portable.prepare(row) else None
        with self.state:
            self.state.execute("""
                INSERT INTO inbox_batch (singleton, event_key, document, members, ledger_tip, first_attempt, ready_order_at)
                VALUES (1, ?, ?, ?, ?, ?, ?)
            """, (key, document, exact, tip, now, ready_order_at))
            if ticket_only:
                self.state.execute("UPDATE inbox_batch SET online_ready = 1 WHERE singleton = 1")
            # Older senders could retain the lane when discarding an unsubmitted quiet batch.
            reuse_quiet_lane = lane == "quiet" and self.state.execute("""
                SELECT 1 FROM inbox_batch_lanes AS saved
                WHERE saved.event_key = ? AND saved.lane = 'quiet' AND saved.submitted_at IS NULL
                  AND NOT EXISTS (SELECT 1 FROM inbox_batch_history WHERE event_key = saved.event_key)
                  AND NOT EXISTS (SELECT 1 FROM inbox_batch_delivery WHERE event_key = saved.event_key)
                  AND NOT EXISTS (SELECT 1 FROM inbox_batch_presence WHERE event_key = saved.event_key)
            """, (key,)).fetchone() is not None
            if lane is not None and not reuse_quiet_lane:
                self.state.execute("""INSERT INTO inbox_batch_lanes (event_key, lane, recovery_number, ready_age)
                                      VALUES (?, ?, ?, ?)""", (key, lane, recovery_number, ready_age))
        return self.state.execute("SELECT * FROM inbox_batch WHERE singleton = 1").fetchone()

    def _settle(self, saved, journal, members, acceptance, *, lane=None):
        """Commit the applicable item receipts together before clearing the journal."""
        accepted_at = journal["accepted_at"]
        observed = app_wake_activity.whole_second(accepted_at) if accepted_at else ledger.timestamp()
        if self.portable:
            def record(db, row):
                presence = row.get("presence")
                if presence:
                    presence = dict(zip(("gate", "observed_at"), presence, strict=True))
                self._record(saved, row, members, acceptance, lane, observed, presence, row.get("delivery"))

            return self.portable.finish(journal, acceptance=acceptance, observed_at=observed, record=record)
        presence = self.state.execute(
            "SELECT gate, observed_at FROM inbox_batch_presence WHERE event_key = ?", (journal["event_key"],),
        ).fetchone() if acceptance == "accepted" else None
        delivery = wake_members.journal_delivery(self.state, journal["event_key"])
        with tasks_storage.write(self.db):
            self._record(saved, journal, members, acceptance, lane, observed, presence, delivery)
        with self.state:
            self.state.execute(
                "INSERT INTO inbox_batch_history VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                (journal["event_key"], journal["document"], journal["members"], acceptance, observed),
            )
            self.state.execute("DELETE FROM inbox_batch WHERE singleton = 1")

    def _record(self, saved, journal, members, acceptance, lane, observed, presence, delivery):
        owner = saved["owner"]
        accepted_at = journal["accepted_at"]
        changed = False
        self.sender._check_binding(saved, self.sender.scope.binding(self.db))
        self.sender._check_history(saved, journal["ledger_tip"])
        history_members = [None] * len(members)
        for position, member in enumerate(members):
            project = projects.identifier(member.ticket)[0]
            if (self.project is not None and ring1.private(self.db, project)
                    or not ring1.visible(self.db, project, owner)):
                continue
            row = ledger.find_task(self.db, member.task_id)
            if row is None or projects.row_reference(row) != member.ticket:
                continue
            history_members[position] = member
            if row["dri"] != owner:
                continue
            if member.kind == "ready":
                if lane == "recovery" or not self.sender._receipt_allows_attempt(member.source_event, owner):
                    continue
                observations = {"acceptance": {"status": acceptance, "at": observed}, "carrier": "raft_app"}
                if acceptance == "accepted":
                    observations["receipt_ref"] = journal["event_key"].removeprefix("taskboard-inbox-")
                event, recorded = record_wake(self.db, {
                    "schema": WAKE_SCHEMA, "recipient": owner,
                    "source": {"task": member.ticket, "event": member.source_event, "at": member.source_at},
                    "observations": observations,
                })
                if recorded:
                    audit.record(self.db, scope="operator", actor=None, operation="record-notification",
                                 record_type="wake_log", record_id=event, at=observed)
                    changed = True
            elif member.kind in _GOAL_KINDS and goals.receipt(self.db, owner, member.key) is None:
                goals.record_in_transaction(
                    self.db, owner, member.key, member.task_id, acceptance=acceptance,
                    attempts=journal["attempts"], first_attempt=journal["first_attempt"], retry_at=0,
                    renewed=journal["renewed"], observed_at=observed,
                )
                changed = True
        changed |= wake_members.record(self.db, recipient=owner, envelope=journal["event_key"],
                                       members=history_members, acceptance=acceptance, at=accepted_at or observed,
                                       presence=(presence["gate"], presence["observed_at"]) if presence is not None else None,
                                       delivery=delivery)
        if changed:
            ledger.bump_revision(self.db)
        if acceptance == "accepted":
            app_wake_activity.record_acceptance(self.db, owner, self.project, journal["event_key"], accepted_at)
            if (lane == "recovery" and presence is not None and presence["gate"] in ("idle", "online")
                    and delivery is not None and delivery[1] == "wake"):
                app_wake_activity.record_idle_recovery(self.db, owner, journal["event_key"], presence["observed_at"])

    def _recent_submissions(self, saved, now):
        # Uncertain transport doesn't count as an acceptance. Pace only its own
        # members until the original response interval ends, including after restart.
        cutoff = now - app_wake_activity.IDLE_RECOVERY_INTERVAL.total_seconds()
        if self.portable:
            if saved["last_recovery"] is None or saved["last_recovery"] <= cutoff:
                return set()
            rows = self.db.execute("""
                SELECT members FROM sender_journal WHERE scope = ? AND slot IS NULL
                AND json_extract(metadata, '$.lane') = 'recovery'
                AND CAST(json_extract(metadata, '$.submitted_at') AS DOUBLE PRECISION) > ?
            """, (self.portable.scope, cutoff))
        else:
            rows = self.state.execute("""
                SELECT members FROM inbox_batch_history JOIN inbox_batch_lanes USING (event_key)
                WHERE lane = 'recovery' AND submitted_at > ?
            """, (cutoff,))
        return {(m["kind"], m["key"]) for row in rows for m in json.loads(row[0])}

    @staticmethod
    def _ready_order(journal, now):
        if journal is not None and journal["ready_order_at"] is not None:
            return journal["ready_order_at"], False
        # A pre-upgrade envelope used the earlier FIFO order. Recheck it at the original attempt.
        instant = journal["first_attempt"] if journal is not None else now
        at = datetime.fromtimestamp(instant, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        return at, journal is not None

    def tick(self, saved):
        # Only settlement appends history, and it ends the tick. Reuse the
        # journal lookup across preflights, never the signed eligibility read.
        try:
            return self._tick(saved)
        finally:
            self._observed = None

    def _expired(self, journal, members, now):
        if journal["attempts"] >= _ATTEMPTS:
            return True
        deadline = journal["first_attempt"] + _RETRY_WINDOW
        if now < deadline:
            return False
        # An interrupted submission may never have reached Raft. Only a claim
        # from the original window can cross it once. Older rows have just
        # the lease end, which must itself be inside the original window.
        if not self.portable or not journal["submitted"] or "sending_until" not in journal:
            return True
        if journal.get("claimed_at", journal["sending_until"]) >= deadline:
            return True
        cutoff = now - _MAX_READY_AGE
        return journal["first_attempt"] <= cutoff or any(
            not member.source_at or datetime.fromisoformat(member.source_at).timestamp() <= cutoff
            for member in members if member.kind == "ready"
        )

    def _tick(self, saved):
        now = self.sender.clock()
        journal = (self.portable.pending() if self.portable else
                   self.state.execute("SELECT * FROM inbox_batch WHERE singleton = 1").fetchone())
        lane = "quiet" if self.sender.recovery_profile is not None else None
        ready_age = None
        if journal is None:
            suspended = (self.portable.pending(recovery=True) if self.portable else
                         self.state.execute(f"SELECT ledger_tip FROM {_RECOVERY_PENDING} WHERE singleton = 1").fetchone())
            if suspended is not None and (lane is None or not self._selected(
                saved, suspended["ledger_tip"], direct=True, lane="quiet",
            )[0]):
                self._move_recovery(suspend=False)
                journal = (self.portable.pending() if self.portable else
                           self.state.execute("SELECT * FROM inbox_batch WHERE singleton = 1").fetchone())
        if journal is not None:
            members = [BatchMember(**item) for item in json.loads(journal["members"])]
            key = journal["event_key"]
            frozen = ((journal.get("lane"), journal.get("ready_age")) if self.portable else
                      self.state.execute("SELECT lane, ready_age FROM inbox_batch_lanes WHERE event_key = ?", (key,)).fetchone())
            lane, ready_age = tuple(frozen) if frozen is not None else (None, None)
            if journal["accepted_at"] is not None:
                if self._settle(saved, journal, members, "accepted", lane=lane) is False:
                    return "waiting", None
                return "accepted", key
            if self.portable and now < journal.get("sending_until", 0):
                return "waiting", None
        delivery = json.loads(journal["document"]).get("delivery") if journal is not None else self.sender.app_delivery
        direct = delivery == "inbox"
        # Cold and settled boards need no presence read. A pending poll still
        # observes Idle, and dispatch performs its own fresh authorization.
        ready_order_at, legacy_ready_order = self._ready_order(journal, now)
        initial = None
        if journal is None and not direct and self.sender.idle_gate.board_presence:
            initial = self._selected(saved, lane=lane, ready_order_at=ready_order_at)
            if not initial[0] and not initial[3] and lane is None:
                self.sender.idle_gate.reset()
                self.scan = {"at": datetime.fromtimestamp(now, timezone.utc).isoformat(),
                             "empty": True, "attempts": []}
                return "idle", None
        gate = self.sender.idle_gate
        cold = initial is not None and lane is None and gate.last_sample is None
        eligible = direct or gate.eligible(first_sample=lane == "recovery")
        if cold and gate.coverage is not None:
            gate.coverage.begin()
        # Give newly quiet work its own send even while a prior recovery
        # awaits reconciliation. Preserve the exact previously submitted row.
        if journal is not None and lane == "recovery" and self.sender.recovery_profile is not None:
            quiet, _, _, _, _, _ = self._selected(saved, journal["ledger_tip"], direct=True, lane="quiet")
            if quiet:
                if journal["submitted"]:
                    self._move_recovery(suspend=True)
                else:
                    self._clear(journal)
                journal, lane, ready_age = None, "quiet", None
                direct = eligible = True
        online = (lane is None and not eligible and self.sender.online_ready_enabled()
                  and self.sender.idle_gate.eligible(status="online"))
        # Select the original lane for a pending batch, even if this poll or a
        # restarted sender can only deliver it after strict Idle.
        ticket_only = bool(journal["online_ready"]) if journal is not None and self.online_journal else False
        if journal is None:
            ticket_only = online
        elif ticket_only and self.sender.idle_gate.status != "idle":
            # A frozen trial envelope cannot become an ordinary Online wake.
            eligible = False
        online = online and ticket_only
        if eligible or ticket_only:
            initial = None
        selected, items, tip, pending_goal, requires_generic, stalled = initial or self._selected(
            saved, journal["ledger_tip"] if journal else 0, include_context=eligible and journal is None,
            ticket_only=ticket_only, direct=direct, lane=lane, ready_age=ready_age,
            ready_order_at=ready_order_at, legacy_ready_order=legacy_ready_order,
            frozen={(m.kind, m.key) for m in members} if journal is not None and lane == "recovery" else None,
            pending_singleton=journal is not None and len(members) == 1,
        )
        if journal is None and lane == "quiet" and not selected and not pending_goal:
            lane = "recovery"
            ready_age = IDLE_RECOVERY_PROFILES[self.sender.recovery_profile]
            selected, items, tip, _, requires_generic, stalled = self._selected(
                saved, lane=lane, ready_age=ready_age, ready_order_at=ready_order_at,
            )
            if selected:
                eligible = self.sender.idle_gate.eligible(first_sample=True)
                direct = False
        # Timestamp a real selection only. A skipped scheduler poll is not a scan.
        attempts = self.scan["attempts"] if self.scan and journal and self.attempt_key == key else []
        self.scan = {"at": datetime.fromtimestamp(self.sender.clock(), timezone.utc).isoformat(),
                     "empty": not (selected or journal or pending_goal or ticket_only), "attempts": attempts}
        if journal is not None:
            expired = self._expired(journal, members, now)
            privacy_changed = requires_generic and json.loads(journal["document"])["summary"] not in _PRIVATE_SUMMARIES
            if selected != members or expired or privacy_changed:
                if journal["submitted"]:
                    self._settle(saved, journal, members, "unknown", lane=lane)
                else:
                    self._clear(journal)
                return ("attempt_window_ended" if expired else "batch_superseded"), key
            if now < journal["retry_at"]:
                return "waiting", None
        elif pending_goal and not selected:
            # A prior singleton attempt must finish under its original external event key.
            return self.sender._tick_goal(
                saved, eligible=self.sender.idle_gate.eligible() if direct else eligible, now=now, pending_only=True,
            )
        if not selected or now < saved["retry_at"]:
            return "idle", None
        if not eligible and not online:
            return "awaiting_idle", None
        if journal is None:
            try:
                with tasks_storage.read(self.db):
                    project = self.project
                    if project is None and not requires_generic:
                        batch_projects = {projects.identifier(member.ticket)[0] for member in selected}
                        if len(batch_projects) == 1:
                            project = batch_projects.pop()
                    prompt = self.guidance.project_prompt(self.db, project, tasks_guidance.APP_DELIVERY)["prompt"]
                journal = self._prepare(saved, selected, () if requires_generic else items, prompt, now, tip, stalled,
                                        ready_order_at=ready_order_at, ticket_only=ticket_only,
                                        lane=lane, ready_age=ready_age)
            except ValueError:
                return "batch_payload_unavailable", None
            if journal is None:
                return "waiting", None
        return self._attempt(saved, journal, selected, now, ticket_only=ticket_only, online=online, direct=direct,
                             lane=lane, ready_age=ready_age)

    def _restore_submission(self, journal, claimed, *, delay=0):
        if self.portable:
            self.portable.restore(claimed, journal)
            if delay:
                self.portable.update_sender(retry_at=self.sender.clock() + delay)
            return
        with self.state:
            self.state.execute("UPDATE inbox_batch SET submitted = ? WHERE singleton = 1", (journal["submitted"],))
            if delay:
                self._remember_deadline(self.sender.clock() + delay)

    def _attempt(self, saved, journal, members, now, *, ticket_only, online, direct, lane, ready_age):
        sender = self.sender
        key = journal["event_key"]
        final_presence = None
        ready_order_at, legacy_ready_order = self._ready_order(journal, now)

        def check_stop():
            if sender.stop_requested is not None and sender.stop_requested():
                raise _SampledStopRequested

        def preflight():
            check_stop()
            current, _, _, _, requires_generic, _ = self._selected(
                saved, journal["ledger_tip"], ticket_only=ticket_only, direct=direct, lane=lane, ready_age=ready_age,
                ready_order_at=ready_order_at, legacy_ready_order=legacy_ready_order,
                frozen={(m.kind, m.key) for m in members} if lane == "recovery" else None,
                pending_singleton=len(members) == 1,
            )
            private = requires_generic and json.loads(journal["document"])["summary"] not in _PRIVATE_SUMMARIES
            if current != members or private:
                raise _SampledChoiceChanged

        submitted_at = None

        def submit(request):
            nonlocal final_presence, submitted_at
            eligible = direct or (sender.idle_gate.eligible(final=True, status="online") if online
                                  else sender.idle_gate.eligible(final=True, first_sample=lane == "recovery"))
            if not eligible or (ticket_only and not online and sender.idle_gate.status != "idle"):
                raise _IdleGateClosed
            if not direct:
                observed = datetime.fromtimestamp(sender.clock(), timezone.utc).isoformat(timespec="microseconds")
                final_presence = (sender.idle_gate.status, observed.replace("+00:00", "Z"))
            preflight()
            if self.portable:
                if not self.portable.submitted(claimed, sender.clock()):
                    raise _SampledChoiceChanged
            else:
                with self.state:
                    self.state.execute("UPDATE inbox_batch SET submitted = 1 WHERE singleton = 1")
                    if lane == "recovery":
                        self.state.execute("""UPDATE inbox_batch_lanes SET submitted_at = COALESCE(submitted_at, ?)
                                              WHERE event_key = ?""", (sender.clock(), key))
            check_stop()
            if online and not sender.online_ready_enabled():
                raise _IdleGateClosed
            paused = sender.paused_project()
            if paused and any(projects.identifier(member.ticket)[0] == paused for member in members):
                raise _SampledChoiceChanged
            submitted_at = sender.clock()
            # Grant acquisition and the final preflight can outlive a takeover.
            if self.portable and journal["submitted"] and self._expired(journal, members, submitted_at):
                raise _SampledChoiceChanged
            try:
                if lane == "recovery":
                    status, payload = sender.grant.event_transport(request, isolated_retry=True)
                else:
                    status, payload = sender.grant.event_transport(request)
            except RaftRetry as error:
                if error.rejected:
                    self._restore_submission(journal, claimed, delay=error.delay)
                raise
            if status == 401:
                self._restore_submission(journal, claimed)
                raise _Unauthorized
            return status, payload

        claimed = None
        if self.portable:
            claimed = self.portable.claim(key, now=now, retry_at=now + _DELAY,
                                          expected_attempts=journal["attempts"])
            if claimed is None:
                return "waiting", None
        else:
            with self.state:
                self.state.execute(
                    """UPDATE inbox_batch SET attempts = attempts + 1, retry_at = ?
                       WHERE singleton = 1""", (now + _DELAY,),
                )
        renewed = journal["renewed"]
        delay, outcome = 0, "retry"
        try:
            token = sender.grant.token(preflight=preflight)
            preflight()
            receipt = send_inbox_event(journal["document"], access_token=token, transport=submit)
        except (_IdleGateClosed, _SampledChoiceChanged, _SampledStopRequested,
                _AppDeliveryPaused, _DeliveryEnrollmentChanged) as error:
            if self.portable:
                self.portable.restore(claimed, journal, cancel=True)
            else:
                with self.state:
                    self.state.execute(
                        "UPDATE inbox_batch SET attempts = ?, retry_at = ?, submitted = ? WHERE singleton = 1",
                        (journal["attempts"], journal["retry_at"], journal["submitted"]),
                    )
            if isinstance(error, (_AppDeliveryPaused, _DeliveryEnrollmentChanged)):
                raise
            return ("awaiting_idle", key) if isinstance(error, _IdleGateClosed) else ("waiting", None)
        except _Unauthorized:
            if renewed:
                return sender._stop("grant_stopped")
            sender.grant.invalidate()
            renewed = True
            outcome = "renewal_needed"
        except RaftRetry as error:
            delay = error.delay
        except ReadyEventSendError:
            pass
        else:
            accepted_at = app_wake_activity.observation_at()
            # A deduplicated retry does not say which attempt was admitted.
            presence = final_presence if receipt.status == "queued" and (lane != "recovery" or not journal["submitted"]) else None
            requested = json.loads(journal["document"]).get("delivery")
            delivery = None
            if requested is not None or receipt.effective_delivery is not None:
                warnings = sorted({
                    reason for prefix, reason in _FALLBACK_WARNING_PREFIXES.items()
                    if any(warning.startswith(prefix) for warning in receipt.warnings)
                })
                delivery = (requested, receipt.effective_delivery, json.dumps(warnings))
            delay = sender._retry_delay()
            if self.portable:
                confirmed = self.portable.accepted(claimed, accepted_at, presence=presence, delivery=delivery)
                if confirmed is None:
                    return "waiting", None
                if delay:
                    self.portable.update_sender(retry_at=sender.clock() + delay)
            else:
                with self.state:
                    self.state.execute("UPDATE inbox_batch SET accepted_at = ? WHERE singleton = 1", (accepted_at,))
                    if presence is not None:
                        self.state.execute("INSERT INTO inbox_batch_presence VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                                           (key, *presence))
                    if delivery is not None:
                        self.state.execute("INSERT INTO inbox_batch_delivery VALUES (?, ?, ?, ?)", (key, *delivery))
                    if delay:
                        self._remember_deadline(sender.clock() + delay)
                confirmed = self.state.execute("SELECT * FROM inbox_batch WHERE singleton = 1").fetchone()
            if self._settle(saved, confirmed, members, "accepted", lane=lane) is False:
                return "waiting", None
            sender.idle_gate.reset()
            return "accepted", key

        sender.idle_gate.reset()
        provider_delay = sender._retry_delay()
        retry_at = sender.clock() + max(_DELAY, delay, provider_delay)
        if self.portable:
            if self.portable.retry(claimed, retry_at=retry_at, renewed=renewed):
                if lane != "recovery" or provider_delay:
                    self.portable.update_sender(retry_at=retry_at if lane != "recovery" else sender.clock() + provider_delay)
        else:
            with self.state:
                self.state.execute(
                    "UPDATE inbox_batch SET retry_at = ?, renewed = ? WHERE singleton = 1",
                    (retry_at, int(renewed)),
                )
                if lane != "recovery":
                    self._remember_deadline(retry_at)
                elif provider_delay:
                    self._remember_deadline(sender.clock() + provider_delay)
        if submitted_at is not None:
            retry = datetime.fromtimestamp(retry_at, timezone.utc).isoformat()
            if self.attempt_key != key or not self.scan["attempts"]:
                self.attempt_key = key
                self.scan["attempts"] = [
                    {"ticket": m.ticket, "event_id": m.source_event,
                     "at": datetime.fromtimestamp(submitted_at, timezone.utc).isoformat(),
                     "first_retry_at": retry} for m in members if m.kind == "ready"
                ]
            for attempt in self.scan["attempts"]:
                attempt["retry_at"] = retry
        return outcome, key

    def _remember_deadline(self, retry_at):
        self.state.execute("UPDATE sender SET retry_at = MAX(retry_at, ?) WHERE singleton = 1", (retry_at,))
