"""Run a project-scoped, single-recipient sender against an existing SQLite board."""

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, time

from raft_auth import Identity
from taskboard_server.sender_journal import Journal, scope_key
import tasks_core as ledger
from taskboard_server.managed_ready_grant import GrantStopped, RaftRetry
from taskboard_server.ready_raft import GoalEventTooLong, ReadyEventSendError, goal_event_document, send_goal_event
from taskboard_server.ready_signal import connect, parse_board_url
from taskboard_server.ready_wake import (
    ReadyWakeEventChanged,
    ReadyWakeOwnerChanged,
    WakeRecipient,
    launch_ready_wake,
    ready_wake_owner,
)
from taskboard_server.wake_plan_receipts import command_ready_claimed
import tasks_agent_delivery as agent_delivery
import tasks_app_wake_activity as app_wake_activity
import tasks_goal_wake_receipts as goal_receipts
from tasks_goals import PACIFIC
import tasks_projects as projects
from tasks_queries import BoardQueries
import tasks_ring1 as ring1
import tasks_storage
from tasks_notification_log import WAKE_SCHEMA
from tasks_wake_subscriptions import GOAL_OCCURRENCES, MANAGED_READY_PROJECT, OWNED_READY, has_subscription


_ATTEMPTS = 4
_RETRY_WINDOW = 5 * 60
_DELAY = 10
_MAX_SAMPLE_GAP = 2 * _DELAY
_MAX_READY_AGE = 24 * 60 * 60
_MINIMUM_IDLE = 30
# Positive markers are reserved for the legacy one-event pilot. Keep zero for
# existing Project T state so changing its checkout does not reset the baseline.
SAMPLED_STATE_BY_PROJECT = {MANAGED_READY_PROJECT: 0, "TINYLLM": -1}
_SERVER_JOURNAL_MARKER = -2
_COMMAND_INBOX_MARKER = -3

_SCHEMA = """
    CREATE TABLE sender (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        ledger TEXT NOT NULL,
        board TEXT NOT NULL,
        server TEXT NOT NULL,
        recipient TEXT NOT NULL,
        owner TEXT NOT NULL,
        app TEXT NOT NULL,
        subscription INTEGER NOT NULL,
        through_event INTEGER NOT NULL,
        attempt_event INTEGER,
        attempts INTEGER NOT NULL DEFAULT 0,
        first_attempt REAL,
        retry_at REAL NOT NULL DEFAULT 0,
        renewed INTEGER NOT NULL DEFAULT 0,
        stopped TEXT
    )
"""


IDLE_RECOVERY_PROFILES = {"balanced": 300, "early": 180, "patient": 600}


class SampledIdleGate:
    """Process-local eligibility from observed recipient activity."""

    def __init__(self, read_status, *, clock=monotonic, include_boundary=False, online_after=None, board_presence=False):
        self.read_status = read_status
        self.coverage = getattr(read_status, "coverage", None)
        self.board_presence = board_presence
        self.clock = clock
        self.include_boundary = include_boundary
        self.online_after = online_after
        self.reset()

    def reset(self):
        if self.coverage is not None:
            self.coverage.reset()
        self.status = None
        self.first_observed = None
        self.last_sample = None

    def eligible(self, *, final=False, status="idle", first_sample=False):
        eligible = self._eligible(final, status, first_sample)
        if final and self.coverage is not None:
            # Both batched wakes and pending singleton goals use this verdict.
            self.coverage.finish(eligible)
        return eligible

    def _eligible(self, final, status, first_sample):
        now = self.clock()
        if final or first_sample or self.last_sample is None or now - self.last_sample >= _DELAY:
            try:
                current = self.read_status(fresh=True) if self.board_presence and final else self.read_status()
            except (OSError, RuntimeError, ValueError):
                current = None
            sampled_at = self.clock()
            missed_poll = self.last_sample is not None and sampled_at - self.last_sample >= _MAX_SAMPLE_GAP
            self.last_sample = sampled_at
            if current not in ("idle", "online"):
                self.first_observed = None
            elif current != self.status or missed_poll:
                self.first_observed = sampled_at
            self.status = current
        if self.first_observed is None:
            return False
        if self.status != status and not (
            status == "idle" and self.status == "online"
            and self.online_after is not None and time() >= self.online_after
        ):
            return False
        if first_sample:
            return True
        observed = self.last_sample - self.first_observed
        return observed > _MINIMUM_IDLE or (self.include_boundary and observed == _MINIMUM_IDLE)


@dataclass(frozen=True)
class OnlineReadyTrial:
    revision: int
    expires_at: float


class _IdleGateClosed(RuntimeError):
    pass


class _PilotCueChanged(RuntimeError):
    pass


class _SampledChoiceChanged(RuntimeError):
    pass


class _SampledStopRequested(RuntimeError):
    pass


class _AppDeliveryPaused(RuntimeError):
    pass


class _QuietInboxDeferred(RuntimeError):
    """The quiet Inbox limit was reached during the pickup grace period."""


class _DeliveryEnrollmentChanged(RuntimeError):
    pass


class _Unauthorized(RuntimeError):
    pass


@dataclass(frozen=True)
class SenderScope:
    ledger_path: Path | str
    identity: Identity
    app: str
    project: str | None = MANAGED_READY_PROJECT
    board_wide: bool = False
    command_inbox: bool = False

    def validate_mode(self, *, sampled, direct=True):
        if self.command_inbox:
            if not sampled or self.board_wide or self.project is None:
                raise ValueError("Inbox command delivery requires one sampled project.")
            return
        if self.board_wide and not (sampled and direct):
            raise ValueError("Board-wide delivery requires sampled direct Raft delivery.")
        if self.board_wide and self.project is None:
            return
        if self.project not in SAMPLED_STATE_BY_PROJECT:
            raise ValueError("Choose an enrolled managed sender project.")
        if self.project != MANAGED_READY_PROJECT and not (sampled and direct):
            raise ValueError("Tiny LLM requires direct sampled Raft delivery.")

    def sampled_marker(self):
        if self.command_inbox:
            return _COMMAND_INBOX_MARKER
        return _SERVER_JOURNAL_MARKER if self.board_wide and self.project is None else SAMPLED_STATE_BY_PROJECT[self.project]

    def binding(self, db, *, owner=None):
        if owner is None:
            owner = ready_wake_owner(db, self.identity)
        board = ledger.live_board_url(db)
        if not board:
            raise ValueError("Configure the board URL before starting the managed sender.")
        return (str(self.ledger_path), parse_board_url(board), self.identity.server_id,
                self.identity.subject, owner, self.app)

    def subscription(self, db):
        owner = ready_wake_owner(db, self.identity)
        checks_privacy = self.command_inbox or self.project != MANAGED_READY_PROJECT
        if ((checks_privacy and ring1.private(db, self.project))
                or not has_subscription(db, self.project, owner, OWNED_READY)):
            raise GrantStopped("subscription_stopped")
        # Signed opt-outs and opt-ins both advance this audit record. A rapid
        # opt-out and opt-in between polls still ends the original authorization.
        revision = db.execute(
            """SELECT MAX(id) FROM audit_events
               WHERE scope = 'private' AND actor = ? AND operation = 'set-wake-subscription'
                 AND record_type = 'wake_subscription' AND record_id = ?""",
            (owner, f"{self.project}/{OWNED_READY}"),
        ).fetchone()[0]
        if revision is None:
            raise GrantStopped("subscription_stopped")
        return (*self.binding(db, owner=owner), revision)


def saved_binding(saved):
    """Return the journal fields in SenderScope.binding order."""
    return tuple(saved[key] for key in ("ledger", "board", "server", "recipient", "owner", "app"))


def _latest(db):
    return db.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]


def initialize(state_path, db, scope, *, pilot=False, sampled=False):
    """Create private state for a sampled enrollment or a legacy sender."""
    if pilot and sampled:
        raise ValueError("Choose one managed sender mode.")
    scope.validate_mode(sampled=sampled)
    with tasks_storage.read(db):
        if scope.board_wide:
            if scope.project is not None:
                raise ValueError("Reuse the original state for a migrated enrollment.")
            owner = ready_wake_owner(db, scope.identity, allow_missing=True)
            if owner is None:
                raise GrantStopped("awaiting_sign_in")
            binding = scope.binding(db, owner=owner)
            enrollment = agent_delivery.get(db, owner)
            if enrollment["mechanism"] != "raft_app":
                raise GrantStopped("enrollment_off")
            prior_delivery = db.execute(
                """SELECT 1 FROM wake_subscriptions WHERE owner = ?
                   UNION ALL SELECT 1 FROM agent_delivery_runtime WHERE owner = ?
                   UNION ALL SELECT 1 FROM audit_events WHERE actor = ? AND operation = 'accept-app-wake'
                   LIMIT 1""", (owner, owner, owner),
            ).fetchone()
            if prior_delivery:
                raise ValueError("Restore the recipient's original sender journal.")
            binding = (*binding, enrollment["revision"])
            through = 0
        else:
            binding = scope.subscription(db)
            through = _latest(db)
    if isinstance(state_path, Journal):
        if state_path.db is not db:
            raise ValueError("Use a managed journal on the current board connection.")
        marker = scope.sampled_marker() if sampled else None if pilot else "legacy"
        state_path.initialize(binding, through, marker, scope.project)
        return through
    with TemporaryDirectory(prefix=".managed-ready-", dir=state_path.parent) as scratch:
        staged = Path(scratch) / "sender.sqlite"
        with closing(connect(staged, "rwc")) as state, state:
            staged.chmod(0o600)
            state.execute(_SCHEMA)
            if pilot or sampled:
                state.execute("CREATE TABLE pilot (event INTEGER)")
                # The sampled marker also prevents older operators from
                # opening this state as legacy or as a positive-event pilot.
                marker = scope.sampled_marker() if sampled else None
                state.execute("INSERT INTO pilot VALUES (?)", (marker,))
            state.execute(
                """INSERT INTO sender (singleton, ledger, board, server, recipient, owner, app,
                                      subscription, through_event)
                   VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (*binding, through),
            )
        os.link(staged, state_path)
    return through


class ManagedReadySender:
    def __init__(self, db, state, scope, grant, *, clock=time, idle_gate=None, event_id=None, sampled=False,
                 stop_requested=None, command_delivery=None, goal_occurrences=False, inbox_batches=False,
                 enrollment_revision=None, online_ready=None, app_delivery=None, recovery_profile=None,
                 legacy_private_stalled=False, scheduler_counts=None, pause_marker=None, evidence_readers=None):
        self.evidence_readers = evidence_readers
        self.pause_marker = pause_marker
        self.scheduler_counts = scheduler_counts
        scope.validate_mode(sampled=sampled, direct=command_delivery is None)
        if goal_occurrences and (not sampled or grant is None):
            raise ValueError("Goal occurrences require direct sampled Raft delivery.")
        if (grant is None) != (command_delivery is not None) or (command_delivery is not None and not sampled):
            raise ValueError("Choose direct Raft or the sampled command transport.")
        if sampled and (idle_gate is None or event_id is not None):
            raise ValueError("Sampled delivery requires the Idle gate and has no pinned event.")
        if inbox_batches and (not sampled or grant is None):
            raise ValueError("Inbox batches require direct sampled Raft delivery.")
        if app_delivery is not None and (app_delivery not in ("inbox", "wake") or not inbox_batches):
            raise ValueError("Choose Inbox or wake for the sampled App sender.")
        if recovery_profile is not None and (recovery_profile not in IDLE_RECOVERY_PROFILES
                                             or not scope.board_wide or app_delivery != "inbox"):
            raise ValueError("Choose a supported recovery profile for board-wide Inbox delivery.")
        if online_ready is not None and (not scope.board_wide or not inbox_batches
                                         or scope.project not in (None, MANAGED_READY_PROJECT)):
            raise ValueError("The Online Ready trial requires board-wide Inbox delivery for Project T.")
        if isinstance(state, Journal):
            if state.db is not db:
                raise ValueError("Use a managed journal on the current board connection.")
            if event_id is not None and (type(event_id) is not int or event_id <= 0 or idle_gate is None):
                raise ValueError("A pilot requires a positive event number and Idle gate.")
            marker = scope.sampled_marker() if sampled else event_id if event_id is not None else "legacy"
            saved = state.sender()
            if scope_key(saved, scope.project) != state.scope:
                raise ValueError("Use the sender journal for this project.")
            with tasks_storage.read(db):
                self._check_binding(saved, scope.binding(db))
            state.validate_mode(marker)
        self.db = db
        self.state = state
        self.scope = scope
        self.grant = grant
        self.clock = clock
        self.idle_gate = idle_gate
        self.event_id = event_id
        self.sampled = sampled
        self.stop_requested = stop_requested
        self.command_delivery = command_delivery
        self.goal_occurrences = goal_occurrences
        self.enrollment_revision = enrollment_revision
        self.online_ready = online_ready
        self.app_delivery = app_delivery
        self.recovery_profile = recovery_profile
        self.inbox_batch = None
        self.inbox_command = None
        if inbox_batches:
            from taskboard_server.inbox_batch import InboxBatchDelivery

            self.inbox_batch = InboxBatchDelivery(self, legacy_private_stalled=legacy_private_stalled)
        if scope.command_inbox:
            from taskboard_server.inbox_command import InboxCommandDelivery

            if command_delivery is None:
                raise ValueError("Choose the local Inbox command transport.")
            self.inbox_command = InboxCommandDelivery(self)

    def paused_project(self):
        """Presence only. Never open the operator marker or follow a link."""
        if self.pause_marker is not None:
            try:
                self.pause_marker.lstat()
            except FileNotFoundError:
                return None
            return MANAGED_READY_PROJECT
        return None

    def online_ready_enabled(self):
        trial = self.online_ready
        return (trial is not None and trial.revision == self.enrollment_revision
                and self.clock() < trial.expires_at)

    def _check_subscription(self, saved):
        if self.scope.board_wide:
            self._check_binding(saved, self.scope.binding(self.db))
            if agent_delivery.get(self.db, saved["owner"]) != {
                "mechanism": "raft_app", "revision": self.enrollment_revision,
            }:
                raise _DeliveryEnrollmentChanged
            return
        current = self.scope.subscription(self.db)
        self._check_binding(saved, current[:6])
        if current[6] != saved["subscription"]:
            raise GrantStopped("subscription_stopped")

    def _check_app_delivery_pause(self, saved, *, direct=False):
        if not self.sampled or self.grant is None:
            return
        project = None if self.scope.board_wide else self.scope.project
        pause = app_wake_activity.status(
            self.db, saved["owner"], project, now=datetime.fromtimestamp(self.clock(), timezone.utc),
            quiet_inbox=self.app_delivery == "inbox",
        )
        if pause["paused"]:
            raise _AppDeliveryPaused
        if direct and pause.get("quiet_inbox_deferred"):
            raise _QuietInboxDeferred

    def _check_binding(self, saved, current):
        if current != saved_binding(saved):
            raise ValueError("Managed Ready sender scope changed.")

    def _check_history(self, saved, ledger_tip=0):
        tip = _latest(self.db)
        if tip < max(ledger_tip, saved["attempt_event"] or saved["through_event"]):
            raise ValueError("Ledger history is behind the managed Ready sender.")
        return tip

    def _candidate(self, saved, *, pending_only=False):
        with tasks_storage.read(self.db):
            self._check_subscription(saved)
            self._check_app_delivery_pause(saved)
            self._check_history(saved)
            if self.sampled:
                return self._sampled_candidate(saved)
            return self.db.execute(
                ledger.current_tasks_sql(self.db) + f"""
                WHERE tasks.dri = ? AND tasks.project_prefix = ? AND events.state = 'ready'
                  AND events.id > ? AND (? IS NULL OR events.id = ?)
                  AND {projects.cue_event_sql('tasks.project_prefix', 'events.id')}
                  AND (NOT ? OR EXISTS (
                    SELECT 1 FROM wake_log
                    WHERE source_event_id = events.id AND recipient = tasks.dri AND acceptance = 'pending'
                  ))
                ORDER BY events.id LIMIT 1
                """,
                (saved["owner"], self.scope.project, saved["through_event"], self.event_id, self.event_id, pending_only),
            ).fetchone()

    def _sampled_candidate(self, saved):
        if self.scope.project and self.scope.project == self.paused_project():
            return None
        now = datetime.fromtimestamp(self.clock(), timezone.utc)
        today = now.astimezone(PACIFIC).date().isoformat()
        instant = now.isoformat(timespec="seconds").replace("+00:00", "Z")
        owner = saved["owner"]
        board = BoardQueries(self.db, saved["board"], principal=owner, evidence_readers=self.evidence_readers)
        for pickup in board.actionable_work(owner, project=None, today=today, wake_at=instant,
                                            delivery=True, all_owned_ready=True):
            if pickup["kind"] != "ready":
                break
            event = pickup["source_event"]
            ready = ledger.find_task(self.db, pickup["id"])
            if ready is None or ready["event_id"] != event or projects.row_project(ready) != self.scope.project:
                break
            # An older Ready item still belongs in signed Inbox.
            if event <= saved["through_event"]:
                continue
            if command_ready_claimed(self.db, owner, event):
                continue
            if projects.current_cue(self.db, self.scope.project, ready["at"], event=event):
                return ready if self._receipt_allows_attempt(event, owner) else None
        return None

    def _ready_receipt(self, event):
        return self.db.execute(
            "SELECT recipient, acceptance FROM wake_log WHERE source_event_id = ?", (event,),
        ).fetchone()

    def _receipt_allows_attempt(self, event, owner):
        receipt = self._ready_receipt(event)
        return receipt is None or (receipt["recipient"] == owner and receipt["acceptance"] == "pending")

    def _expire_sampled_attempt(self, saved, now):
        event, owner = saved["attempt_event"], saved["owner"]
        if now < saved["retry_at"]:
            return "waiting", None
        with tasks_storage.read(self.db):
            source = self.db.execute("SELECT task_id FROM events WHERE id = ?", (event,)).fetchone()
            row = ledger.find_task(self.db, source["task_id"]) if source else None
            current = (row is not None and row["event_id"] == event and row["state"] == "ready"
                       and row["dri"] == owner and projects.row_project(row) == self.scope.project
                       and projects.current_cue(self.db, self.scope.project, row["at"], event=event)
                       and self._receipt_allows_attempt(event, owner))
        if current:
            if not self._expired(row, now, saved["first_attempt"], saved["attempts"]):
                return "waiting", None
            self._record_unknown(row, owner)
        self._finish(event)
        return ("attempt_window_ended", event) if current else ("idle", None)

    @staticmethod
    def _expired(row, now, first_attempt, attempts):
        ready_at = datetime.fromisoformat(row["at"]).timestamp()
        return attempts >= _ATTEMPTS or now >= first_attempt + _RETRY_WINDOW or now >= ready_at + _MAX_READY_AGE

    def _record_unknown(self, row, owner):
        ledger.import_notification_on(self.db, {
            "schema": WAKE_SCHEMA,
            "source": {"task": projects.row_reference(row), "event": row["event_id"], "at": row["at"]},
            "recipient": owner,
            "observations": {"acceptance": {"status": "unknown", "at": ledger.timestamp()}},
        })

    def _finish(self, event, *, retry_at=0):
        if isinstance(self.state, Journal):
            through = self._snapshot["through_event"] if self.sampled else event
            self.state.advance(self._snapshot, through_event=through, attempt_event=None, attempts=0,
                               first_attempt=None, retry_at=retry_at, renewed=0)
            return
        with self.state:
            self.state.execute(
                """UPDATE sender SET through_event = CASE WHEN ? THEN through_event ELSE ? END,
                                     attempt_event = NULL, attempts = 0,
                                     first_attempt = NULL, retry_at = ?, renewed = 0 WHERE singleton = 1""",
                (self.sampled, event, retry_at),
            )

    def _clear_grant(self):
        if self.grant is not None:
            self.grant.clear()

    def _retry_delay(self):
        return self.grant.retry_delay() if self.grant is not None else 0

    def _stop(self, reason):
        self._clear_grant()
        if isinstance(self.state, Journal):
            self.state.update_sender(stopped=reason)
            return reason, None
        with self.state:
            self.state.execute("UPDATE sender SET stopped = ? WHERE singleton = 1", (reason,))
        return reason, None

    def _retry(self, outcome, event, *, delay=0, renewed=False):
        delay = max(_DELAY, delay, self._retry_delay())
        if isinstance(self.state, Journal):
            self.state.advance(self._snapshot, retry_at=max(self._snapshot["retry_at"], self.clock() + delay),
                               renewed=max(self._snapshot["renewed"], int(renewed)))
            return outcome, event
        with self.state:
            self.state.execute(
                """UPDATE sender SET retry_at = MAX(retry_at, ?), renewed = MAX(renewed, ?)
                   WHERE singleton = 1""",
                (self.clock() + delay, int(renewed)),
            )
        return outcome, event

    def tick(self):
        """Handle one eligible event, persisting the attempt before transport."""
        saved = (self.state.sender() if isinstance(self.state, Journal)
                 else self.state.execute("SELECT * FROM sender WHERE singleton = 1").fetchone())
        if isinstance(self.state, Journal):
            self._snapshot = dict(saved)
        if saved["stopped"]:
            self._clear_grant()
            return saved["stopped"], None
        try:
            if self.inbox_command is not None:
                return self.inbox_command.tick(saved)
            if self.inbox_batch is not None and saved["attempt_event"] is None:
                return self.inbox_batch.tick(saved)
            eligible = self.idle_gate is None or self.idle_gate.eligible()
            if self.inbox_batch is not None:
                # Settle the existing Ready key before sending a new Inbox envelope.
                return self._tick(saved, eligible=eligible)
            if isinstance(self.state, Journal):
                pending = self.state.pending() or self.state.pending(recovery=True)
            else:
                pending = any(tasks_storage.has_table(self.state, table)
                              and self.state.execute(f"SELECT 1 FROM {table}").fetchone()
                              for table in ("inbox_batch", "inbox_recovery_pending"))
            if pending:
                raise ValueError("Settle the pending Inbox batch before changing delivery mode.")
            return self._tick(saved, eligible=eligible)
        except _QuietInboxDeferred:
            return "quiet_inbox_deferred", None
        except (_AppDeliveryPaused, _DeliveryEnrollmentChanged) as error:
            if self.idle_gate is not None:
                self.idle_gate.reset()
            return ("delivery_paused" if isinstance(error, _AppDeliveryPaused) else "enrollment_changed"), None
        except GrantStopped:
            try:
                with tasks_storage.read(self.db):
                    self._check_subscription(saved)
            except GrantStopped:
                return self._stop("subscription_stopped")
            return self._stop("grant_stopped")

    def _goal_candidate(self, saved):
        if self.scope.project and self.scope.project == self.paused_project():
            return None
        with tasks_storage.read(self.db):
            self._check_subscription(saved)
            self._check_app_delivery_pause(saved)
            owner = saved["owner"]
            project = self.scope.project
            if ring1.private(self.db, project) or not has_subscription(self.db, project, owner, GOAL_OCCURRENCES):
                return None
            instant = datetime.fromtimestamp(self.clock(), timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
            board = BoardQueries(self.db, saved["board"], principal=owner, evidence_readers=self.evidence_readers)
            selection = board.inbox_wake_occurrences(owner, project=None, wake_at=instant)
            if selection.get("work") or selection.get("ask_recheck"):
                return None
            for item in selection.get("goal_candidates", ()):
                key, ticket = item["key"], item["ticket"]
                if not key.startswith(("review:", "explore:")) or projects.identifier(ticket)[0] != project:
                    return None
                receipt = goal_receipts.receipt(self.db, owner, key)
                if receipt is None or receipt["acceptance"] == "pending":
                    return key, ticket
            return None

    def _tick_goal(self, saved, *, eligible, now, pending_only=False):
        if now < saved["retry_at"]:
            return "waiting", None
        cue = self._goal_candidate(saved)
        if cue is None:
            return "idle", None
        key, ticket = cue
        owner = saved["owner"]
        task_id = projects.resolve(self.db, ticket)
        previous = goal_receipts.receipt(self.db, owner, key)
        if (pending_only and previous is None) or (previous is not None and previous["acceptance"] != "pending"):
            return "idle", None
        attempts = previous["attempts"] if previous else 0
        first = previous["first_attempt"] if previous else now
        renewed = previous["renewed"] if previous else False

        def record(acceptance, *, retry_at=0, accepted_app_at=None, claim=False):
            at = ledger.timestamp()
            with tasks_storage.write(self.db):
                if claim and isinstance(self.state, Journal):
                    current = goal_receipts.receipt(self.db, owner, key)
                    if (dict(current) if current else None) != (dict(previous) if previous else None):
                        return False
                    if self.state._sender()["stopped"] or self.state._get() or self.state._get(slot="recovery"):
                        return False
                goal_receipts.record_in_transaction(
                    self.db, owner, key, task_id, acceptance=acceptance, attempts=attempts,
                    first_attempt=first, retry_at=retry_at, renewed=renewed, observed_at=at,
                )
                if acceptance == "accepted":
                    app_wake_activity.record_acceptance(self.db, owner, self.scope.project,
                                                        document["externalEventId"], accepted_app_at)

        if previous and now < previous["retry_at"]:
            return "waiting", None
        if attempts >= _ATTEMPTS or now >= first + _RETRY_WINDOW:
            record("unknown")
            return "attempt_window_ended", key
        if not eligible:
            return "awaiting_idle", key

        try:
            document = goal_event_document(saved["board"], self.scope.identity.subject, ticket, key)
        except GoalEventTooLong:
            record("unsendable")
            return "goal_payload_too_long", key

        def preflight():
            if self.stop_requested is not None and self.stop_requested():
                raise _SampledStopRequested
            if self._goal_candidate(saved) != cue:
                raise _SampledChoiceChanged

        def submit(request):
            if not self.idle_gate.eligible(final=True):
                raise _IdleGateClosed
            preflight()
            if self.stop_requested is not None and self.stop_requested():
                raise _SampledStopRequested
            status, payload = self.grant.event_transport(request)
            if status == 401:
                raise _Unauthorized
            return status, payload

        attempts += 1
        if record("pending", retry_at=now + _DELAY, claim=True) is False:
            return "waiting", None
        delay = 0
        outcome = "retry"
        try:
            token = self.grant.token(preflight=preflight)
            preflight()
            send_goal_event(document, access_token=token, transport=submit)
        except (_IdleGateClosed, _SampledChoiceChanged, _SampledStopRequested, _AppDeliveryPaused) as error:
            goal_receipts.restore(self.db, owner, key, previous)
            if isinstance(error, _AppDeliveryPaused):
                raise
            return ("awaiting_idle", key) if isinstance(error, _IdleGateClosed) else ("waiting", None)
        except _Unauthorized:
            if renewed:
                return self._stop("grant_stopped")
            self.grant.invalidate()
            renewed = True
            outcome = "renewal_needed"
        except RaftRetry as error:
            delay = error.delay
        except ReadyEventSendError:
            pass
        else:
            record("accepted", accepted_app_at=app_wake_activity.observation_at())
            if delay := self._retry_delay():
                self._retry("accepted", key, delay=delay)
            self.idle_gate.reset()
            return "accepted", key

        self.idle_gate.reset()
        delay = max(_DELAY, delay, self._retry_delay())
        record("pending", retry_at=self.clock() + delay)
        return self._retry(outcome, key, delay=delay)

    def _tick(self, saved, *, eligible):
        row = self._candidate(saved)
        now = self.clock()
        if self.sampled and saved["attempt_event"] is not None and (
            row is None or row["event_id"] != saved["attempt_event"]
        ):
            return self._expire_sampled_attempt(saved, now)
        if row is None:
            if saved["attempt_event"] is not None and now >= saved["retry_at"]:
                self._finish(saved["attempt_event"])
            if self.event_id is not None:
                return "pilot_event_unavailable", self.event_id
            if self.goal_occurrences:
                return self._tick_goal(saved, eligible=eligible, now=now)
            return "idle", None
        if now < saved["retry_at"]:
            return "waiting", None
        event = row["event_id"]
        with tasks_storage.read(self.db):
            receipt = self._ready_receipt(event)
        if self.event_id is not None and receipt is None:
            return "pilot_event_unavailable", event
        if receipt is not None:
            if receipt["recipient"] != saved["owner"]:
                raise ValueError("The Ready receipt belongs to a different recipient.")
            if receipt["acceptance"] in ("accepted", "rejected"):
                self._finish(event)
                outcome = "already_accepted" if receipt["acceptance"] == "accepted" else "rejected"
                return outcome, event
        current_attempt = event == saved["attempt_event"]
        attempts = saved["attempts"] if current_attempt else 0
        first_attempt = saved["first_attempt"] if current_attempt else now
        renewed = saved["renewed"] if current_attempt else 0
        ready_at = datetime.fromisoformat(row["at"]).timestamp()
        if (self.sampled or self.event_id is not None) and now < ready_at:
            return "waiting", None
        if self._expired(row, now, first_attempt, attempts):
            if self.sampled and not attempts and receipt is None:
                return "idle", None
            if attempts or (receipt is not None and receipt["acceptance"] == "pending"):
                self._record_unknown(row, saved["owner"])
            self._finish(event)
            return "attempt_window_ended", event
        if not eligible:
            return "awaiting_idle", event
        if isinstance(self.state, Journal):
            if not self.state.advance(self._snapshot, attempt_event=event, attempts=attempts + 1,
                                      first_attempt=first_attempt, retry_at=now + _DELAY, renewed=renewed):
                return "waiting", None
        else:
            with self.state:
                self.state.execute(
                    """UPDATE sender SET attempt_event = ?, attempts = ?, first_attempt = ?,
                                         retry_at = ?, renewed = ? WHERE singleton = 1""",
                    (event, attempts + 1, first_attempt, now + _DELAY, renewed),
                )

        def check_stop():
            if self.sampled and self.stop_requested is not None and self.stop_requested():
                raise _SampledStopRequested

        def preflight():
            check_stop()
            with tasks_storage.read(self.db):
                self._check_subscription(saved)
                self._check_app_delivery_pause(saved)

        def require_current_delivery():
            preflight()
            if self.idle_gate is not None:
                idle = self.idle_gate.eligible(final=True)
                current = self._candidate(saved, pending_only=True)
                if current is None or current["event_id"] != event:
                    if self.sampled:
                        raise _SampledChoiceChanged
                    raise _PilotCueChanged
                if not idle or ((self.sampled or self.event_id is not None) and self.clock() < ready_at):
                    raise _IdleGateClosed
            check_stop()

        def submit(request):
            require_current_delivery()
            try:
                status, payload = self.grant.event_transport(request)
            except RaftRetry:
                if self.sampled:
                    self.idle_gate.reset()
                raise
            if status == 401:
                raise _Unauthorized
            return status, payload

        def submit_command(cue):
            require_current_delivery()
            return self.command_delivery(cue)

        try:
            token = self.grant.token(preflight=preflight) if self.grant is not None else None
            preflight()
            outcome = launch_ready_wake(
                self.db, project=self.scope.project, task=projects.row_reference(row), event_id=event,
                recipient=WakeRecipient(self.scope.identity, token),
                transport=submit if self.grant is not None else None,
                command_delivery=submit_command if self.command_delivery is not None else None,
            )
        except (_IdleGateClosed, _SampledChoiceChanged, _SampledStopRequested, _AppDeliveryPaused) as error:
            fields = ("attempt_event", "attempts", "first_attempt", "retry_at", "renewed")
            if isinstance(self.state, Journal):
                self.state.advance(self._snapshot, **{key: saved[key] for key in fields})
            else:
                with self.state:
                    self.state.execute(
                        """UPDATE sender SET attempt_event = ?, attempts = ?, first_attempt = ?,
                                             retry_at = ?, renewed = ? WHERE singleton = 1""",
                        tuple(saved[key] for key in fields),
                    )
            if isinstance(error, _AppDeliveryPaused):
                raise
            return ("awaiting_idle", event) if isinstance(error, _IdleGateClosed) else ("waiting", None)
        except (ReadyWakeEventChanged, ReadyWakeOwnerChanged, _PilotCueChanged):
            outcome = "superseded"
        except _Unauthorized:
            if renewed:
                return self._stop("grant_stopped")
            self.grant.invalidate()
            return self._retry("renewal_needed", event, renewed=True)
        except RaftRetry as retry:
            return self._retry("retry", event, delay=retry.delay)
        except PermissionError:
            # The one-shot sender may observe the opt-out between the checks.
            preflight()
            raise
        if outcome == "unknown":
            if self.sampled:
                self.idle_gate.reset()
            return self._retry("retry", event)
        delay = self._retry_delay()
        self._finish(event, retry_at=self.clock() + delay if delay else 0)
        if self.sampled and outcome in ("accepted", "already_accepted"):
            self.idle_gate.reset()
        return outcome, event
