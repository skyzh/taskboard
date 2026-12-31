"""Run the existing sampled Raft sender for several enrolled scopes in one process."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, nullcontext
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from fcntl import LOCK_EX, LOCK_NB, flock
from functools import partial
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
from tempfile import NamedTemporaryFile
from threading import Event, Lock
from time import monotonic

from raft_auth import Identity
from taskboard_server.managed_ready import (
    IDLE_RECOVERY_PROFILES, ManagedReadySender, OnlineReadyTrial, SAMPLED_STATE_BY_PROJECT, SampledIdleGate,
    SenderScope, initialize, saved_binding,
)
from taskboard_server.managed_ready_grant import GrantStopped, ManagedReadyGrant, http_json
from taskboard_server.managed_ready_operator import (
    _POLL_SECONDS, _operator_delivery_status, _recipient_status, _verify_raft_server, locked_state,
)
from taskboard_server import ready_backlog_state
from taskboard_server.ready_backlog_delivery import ReadyBacklogDelivery
from taskboard_server.ready_wake_operator import _Parser, _private_file, _read_token, _token_fd, _uuid
from taskboard_server.sender_journal import Journal, scope_key
from taskboard_server.sender_poll_timing import PollTiming
from taskboard_server.sender_schedule import SchedulerCounts, ScopeSchedule, SenderSchedule
import tasks_agent_delivery as agent_delivery
from tasks_release_info import release_info
from tasks_storage import has_table, job_anchor, read, sender_board, service_ledger, worker_runtime, write
from tasks_wake_subscriptions import MANAGED_READY_PROJECT, OWNED_READY


_MAX_SCOPES = 64
_INACTIVE = {"subscription_stopped", "grant_stopped"}
_NON_RUNNING = _INACTIVE | {"starting", "state_locked", "failed", "awaiting_sign_in", "enrollment_off", "enrollment_changed"}
_TRANSIENT = (sqlite3.OperationalError, OSError)
_POLL_FAILURE_TYPES = (AssertionError, AttributeError, KeyError, RuntimeError, TypeError, ValueError,
                       sqlite3.DatabaseError, sqlite3.IntegrityError, sqlite3.ProgrammingError)


@dataclass(frozen=True)
class Enrollment:
    recipient: str
    project: str | None
    state: Path
    client: str
    secret: Path | None
    goals: bool
    batches: bool
    board_wide: bool = False
    retiring: tuple[tuple[str, Path], ...] = ()
    online_ready: OnlineReadyTrial | None = None
    app_delivery: str | None = None
    recovery_profile: str | None = None
    pause_marker: Path | None = None

    @property
    def key(self):
        return self.project, self.recipient

    @classmethod
    def from_config(cls, row, *, board_wide, default_delivery=None, default_recovery=None):
        optional = {"retiring", "online_ready", "app_delivery", "recovery_profile"} if board_wide else set()
        if not isinstance(row, dict) or row.keys() - optional != {
            "recipient", "project", "state", "client", "secret", "goals", "batches",
        }:
            raise ValueError("Supply the exact enrolled-scope configuration.")
        secret = Path(row["secret"]) if row["secret"] is not None else None
        app_delivery = row.get("app_delivery", default_delivery)
        if (app_delivery is not None or "app_delivery" in row) and app_delivery not in ("inbox", "wake"):
            raise ValueError("Choose Inbox or wake for the enrolled App sender.")
        profile = row.get("recovery_profile", default_recovery if app_delivery == "inbox" else None)
        if (profile is not None or "recovery_profile" in row) and (
            not isinstance(profile, str) or (profile != "legacy" and (
                profile not in IDLE_RECOVERY_PROFILES or app_delivery != "inbox"
            ))
        ):
            raise ValueError("Choose balanced, early, patient, or legacy for the enrolled sender.")
        if profile == "legacy":
            profile = None
        retiring = row.get("retiring", {})
        if (not isinstance(retiring, dict) or row["project"] in retiring
                or (row["project"] is None and retiring)
                or any(project not in SAMPLED_STATE_BY_PROJECT for project in retiring)):
            raise ValueError("Choose distinct original projects for the retiring journals.")
        journals = tuple((project, Path(path)) for project, path in retiring.items())
        if any(not path.is_absolute() for _, path in journals):
            raise ValueError("Use absolute paths to the original retiring journals.")
        trial = None
        if "online_ready" in row:
            saved_trial = row["online_ready"]
            if (row["project"] not in (None, MANAGED_READY_PROJECT) or row["batches"] is not True
                    or not isinstance(saved_trial, dict) or set(saved_trial) != {"revision", "expires_at"}
                    or type(saved_trial["revision"]) is not int or saved_trial["revision"] <= 0
                    or not isinstance(saved_trial["expires_at"], str)
                    or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z",
                                        saved_trial["expires_at"])):
                raise ValueError("Supply the Project T Online Ready trial's signed revision and UTC expiry.")
            trial = OnlineReadyTrial(saved_trial["revision"], datetime.fromisoformat(saved_trial["expires_at"]).timestamp())
        scope = cls(_uuid(row["recipient"]), row["project"], Path(row["state"]), row["client"],
                    secret, row["goals"], row["batches"], board_wide, journals, trial, app_delivery, profile)
        valid_project = scope.project in SAMPLED_STATE_BY_PROJECT or (board_wide and scope.project is None)
        if (not valid_project or not scope.state.is_absolute()
                or (secret is not None and not secret.is_absolute()) or not isinstance(scope.client, str)
                or not scope.client or type(scope.goals) is not bool or type(scope.batches) is not bool):
            raise ValueError("Use an existing sampled scope and its private state and credential paths.")
        return scope


def _config(path, *, job_board=None):
    with os.fdopen(_private_file(path), encoding="utf-8") as source:
        data = json.load(source)
    if (not isinstance(data, dict) or data.keys() - {"board_wide", "app_delivery", "recovery_profile"}
            != {"ledger", "server", "slug", "scopes"}
            or type(data.get("board_wide", False)) is not bool):
        raise ValueError("Supply one board, one Raft server, and the approved scopes.")
    slug, rows = data["slug"], data["scopes"]
    if (not isinstance(slug, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", slug)
            or not isinstance(rows, list) or not 1 <= len(rows) <= _MAX_SCOPES):
        raise ValueError("Supply a valid server slug and a bounded nonempty set of scopes.")
    server = _uuid(data["server"])
    ledger = service_ledger(data["ledger"], path, server, job_board)
    board_wide = data.get("board_wide", False)
    # The documented public configuration enables quiet Inbox. Keep existing
    # installations that remove its selector on the Idle-gated rollback path.
    default_delivery = data.get("app_delivery")
    if "app_delivery" in data and (not board_wide or default_delivery != "inbox"):
        raise ValueError("Use Inbox for the upgraded board-wide App default.")
    default_recovery = data.get("recovery_profile", "balanced" if board_wide else None)
    if "recovery_profile" in data and (not board_wide or not isinstance(default_recovery, str)
                                       or default_recovery not in (*IDLE_RECOVERY_PROFILES, "legacy")):
        raise ValueError("Choose a supported board-wide recovery profile.")
    scopes = [Enrollment.from_config(row, board_wide=board_wide, default_delivery=default_delivery,
                                     default_recovery=default_recovery) for row in rows]
    if sum(scope.online_ready is not None for scope in scopes) > 1:
        raise ValueError("Configure the Online Ready trial for at most one recipient.")
    owners = {scope.recipient if board_wide else scope.key for scope in scopes}
    if len(owners) != len(scopes):
        raise ValueError("Configure one journal per recipient in board-wide mode.")
    journals = [path.resolve() for scope in scopes for path in (scope.state, *(file for _, file in scope.retiring))]
    if len(set(journals)) != len(journals):
        raise ValueError("Configure a distinct saved state for each scope.")
    if board_wide:
        marker = path.with_name(path.name + ".pause-T")
        scopes = [replace(scope, pause_marker=marker) for scope in scopes]
    return ledger, server, slug, scopes


def _delivery_gate(db, identity, enrolled, presence=None):
    # Active trials use their ticket-only path until the configured deadline.
    online_after = enrolled.online_ready.expires_at if enrolled.online_ready else 0
    return SampledIdleGate(
        _recipient_status(db, identity, allow_online=enrolled.board_wide, presence=presence,
                          measure=bool(presence and presence.counts and enrolled.board_wide
                                       and not enrolled.online_ready and enrolled.app_delivery != "inbox")),
        clock=monotonic, include_boundary=True, board_presence=presence is not None,
        online_after=online_after if enrolled.board_wide else None,
    )


def _observed_at():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _progress(state):
    if isinstance(state, Journal):
        with read(state.db):
            saved = state._sender()
            batches = [row["retry_at"] for slot in ("active", "recovery") if (row := state._get(slot=slot))]
            return {"pending": saved["attempt_event"] is not None or bool(batches),
                    "retry_at": max([saved["retry_at"], *batches])}
    saved = state.execute("SELECT attempt_event, retry_at FROM sender WHERE singleton = 1").fetchone()
    batches = [row["retry_at"] for table in ("inbox_batch", "inbox_recovery_pending") if has_table(state, table)
               for row in state.execute(f"SELECT retry_at FROM {table}")]
    return {"pending": saved["attempt_event"] is not None or bool(batches),
            "retry_at": max([saved["retry_at"], *batches])}


def _join_board_wide(db, state, enrolled, saved, ledger):
    """Transfer every original journal at a quiet boundary, preserving each project cursor."""
    if isinstance(state, Journal):
        return _join_shared(db, state, enrolled, saved)
    if has_table(state, "board_wide_handover"):
        return
    owner = saved["owner"]
    with read(db):
        projects = {row["project"] for row in db.execute(
            "SELECT project FROM wake_subscriptions WHERE owner = ? AND event_type = ?", (owner, OWNED_READY),
        )}
        projects.update(row["project"] for row in db.execute(
            """SELECT SUBSTR(record_type, 10) AS project FROM audit_events
               WHERE actor = ? AND operation = 'accept-app-wake' AND record_type LIKE 'app-wake:%'""", (owner,),
        ))
        pending_goal = db.execute(
            "SELECT 1 FROM goal_wake_receipts WHERE recipient = ? AND acceptance = 'pending' LIMIT 1", (owner,),
        ).fetchone()
    required = (projects & SAMPLED_STATE_BY_PROJECT.keys()) - {enrolled.project}
    if required - {project for project, _ in enrolled.retiring}:
        raise ValueError("Provide every retiring project journal for this recipient.")
    if _progress(state)["pending"] or pending_goal:
        raise ValueError("Settle the pending legacy send before transferring delivery.")
    binding = ("ledger", "board", "server", "recipient", "owner")
    with ExitStack() as stack, state:
        state.execute("BEGIN IMMEDIATE")
        state.execute("CREATE TABLE board_wide_handover (project TEXT PRIMARY KEY, through_event BIGINT NOT NULL)")
        state.execute("INSERT INTO board_wide_handover VALUES (?, ?)", (enrolled.project, saved["through_event"]))
        for project, path in enrolled.retiring:
            original = stack.enter_context(locked_state(path, ledger))
            row = original.execute("SELECT * FROM sender WHERE singleton = 1").fetchone()
            marker = original.execute("SELECT event FROM pilot").fetchone()
            if (row is None or marker is None or marker[0] != SAMPLED_STATE_BY_PROJECT[project]
                    or any(row[key] != saved[key] for key in binding) or _progress(original)["pending"]):
                raise ValueError("Verify the exact retiring enrollment and settle its pending send.")
            state.execute("INSERT INTO board_wide_handover VALUES (?, ?)", (project, row["through_event"]))
            if has_table(original, "inbox_batch_history"):
                history = original.execute("SELECT * FROM inbox_batch_history")
                state.executemany(
                    "INSERT INTO inbox_batch_history VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                    (tuple(receipt) for receipt in history),
                )
            if has_table(original, "inbox_batch_delivery"):
                state.executemany(
                    "INSERT INTO inbox_batch_delivery VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
                    (tuple(receipt) for receipt in original.execute("SELECT * FROM inbox_batch_delivery")),
                )


def _join_shared(db, state, enrolled, saved):
    """Transfer all retiring cursors and exact history under one board writer."""
    with write(db):
        if db.execute("SELECT 1 FROM sender_handover WHERE scope = ?", (state.scope,)).fetchone():
            return
        owner = saved["owner"]
        required = {row[0] for row in db.execute("""
            SELECT project FROM wake_subscriptions WHERE owner = ? AND event_type = ?
            UNION SELECT SUBSTR(record_type, 10) FROM audit_events
            WHERE actor = ? AND operation = 'accept-app-wake' AND record_type LIKE 'app-wake:%'
        """, (owner, OWNED_READY, owner))}
        projects = [enrolled.project, *(project for project, _ in enrolled.retiring)]
        if required.intersection(SAMPLED_STATE_BY_PROJECT).difference(projects):
            raise ValueError("Provide every retiring project journal for this recipient.")
        if db.execute("SELECT 1 FROM goal_wake_receipts WHERE recipient = ? AND acceptance = 'pending' LIMIT 1",
                      (owner,)).fetchone():
            raise ValueError("Settle the pending legacy send before transferring delivery.")
        for project in projects:
            original = Journal(db, scope_key(saved, project))
            row = original._sender()
            if (row["marker"] != SAMPLED_STATE_BY_PROJECT[project] or row["attempt_event"] is not None
                    or any(row[k] != saved[k] for k in ("ledger", "board", "server", "recipient", "owner"))
                    or original._get() or original._get(slot="recovery")):
                raise ValueError("Verify the exact retiring enrollment and settle its pending send.")
            db.execute("INSERT INTO sender_handover VALUES (?, ?, ?)", (state.scope, project, row["through_event"]))
            if original.scope == state.scope:
                continue
            for item in db.execute("""
                SELECT event_key, document, members, metadata FROM sender_journal WHERE scope = ?
            """, (original.scope,)):
                existing = db.execute("""
                    SELECT document, members, metadata FROM sender_journal WHERE scope = ? AND event_key = ?
                """, (state.scope, item[0])).fetchone()
                if existing is None:
                    db.execute("INSERT INTO sender_journal VALUES (?, ?, NULL, ?, ?, ?)", (state.scope, *item))
                elif tuple(existing) != tuple(item)[1:]:
                    raise ValueError("Conflicting sender history at handover.")
            if db.execute("""
                SELECT 1 FROM sender_ready_backlog WHERE scope = ? AND active = 1 AND accepted = 0
            """, (original.scope,)).fetchone():
                raise ValueError("Settle retiring backlog deliveries before handover.")
            db.execute("""
                INSERT INTO sender_ready_backlog
                SELECT ?, project, episode, active, document, accepted, retry_at
                FROM sender_ready_backlog WHERE scope = ? AND project = ?
            """, (state.scope, original.scope, project))
            row["stopped"] = "subscription_stopped"
            original._save(row)


def _worker_observation(db, owner, enrollment, build, observed_state, *, quiet_inbox=False, recovery_profile=None, scan=None):
    if build:
        with write(db):
            agent_delivery.report(db, owner, enrollment["revision"], revision=build,
                                  state=observed_state, observed_at=_observed_at(), quiet_inbox=quiet_inbox,
                                  recovery_profile=recovery_profile, scan=scan)


def _backlog_settings(db, project):
    from tasks_workflow_settings import effective

    return effective(db, project)


def _run_scope(ledger, server, slug, enrolled, stop, report, transport, slot_secret, read_build,
               timing=None, *, legacy_private_stalled=False, schedule=None, scheduled_work=None, presence=None, runtime=None,
               state_factory=None, initialize_state=None):
    identity = Identity(server, enrolled.recipient, "agent", None, None, None)
    failure_reason = "journal_setup_failed"
    poll_step = None
    try:
        with sender_board(
            ledger, server=server, runtime=runtime, shared_journal=state_factory is not None,
        ) as (db, binding), ExitStack() as stack:
            anchor = job_anchor(ledger)
            scope = SenderScope(binding, identity, enrolled.client, enrolled.project, enrolled.board_wide)
            while not stop.is_set():
                try:
                    journal = (state_factory(enrolled.state, anchor, db=db, scope=scope) if state_factory
                               else locked_state(enrolled.state, anchor))
                    state = stack.enter_context(journal)
                    break
                except FileNotFoundError:
                    if enrolled.project is not None:
                        raise
                    try:
                        (initialize_state or initialize)(enrolled.state, db, scope, sampled=True)
                    except FileExistsError:
                        continue  # Another startup completed the atomic journal creation.
                    except GrantStopped as wait:
                        report(str(wait))
                        stop.wait(_POLL_SECONDS)
            else:
                return
            saved = (state.sender() if isinstance(state, Journal)
                     else state.execute("SELECT * FROM sender WHERE singleton = 1").fetchone())
            with read(db):
                if saved is None or scope.binding(db) != saved_binding(saved):
                    raise ValueError("Provide initialized state for the exact enrolled recipient.")
            if saved["stopped"] in _INACTIVE:
                report(saved["stopped"])
                return
            failure_reason = "sender_setup_failed"
            if not enrolled.board_wide:
                _operator_delivery_status(db, state, scope, resume=False)
            counts = schedule.counts if schedule else None
            gate = _delivery_gate(db, identity, enrolled, presence)
            secret = slot_secret if enrolled.secret is None else _read_token(_private_file(enrolled.secret))
            grant = ManagedReadyGrant(enrolled.client, secret, server_slug=slug, identity=identity, transport=transport)
            del secret
            try:
                sender = ManagedReadySender(db, state, scope, grant, idle_gate=gate, sampled=True,
                                            stop_requested=stop.is_set, goal_occurrences=True,
                                            inbox_batches=True, online_ready=enrolled.online_ready,
                                            app_delivery=enrolled.app_delivery, recovery_profile=enrolled.recovery_profile,
                                            legacy_private_stalled=legacy_private_stalled, scheduler_counts=counts,
                                            pause_marker=enrolled.pause_marker)
                if enrolled.board_wide and enrolled.project is not None:
                    _join_board_wide(db, state, enrolled, saved, anchor)
                backlog = ReadyBacklogDelivery(sender, _backlog_settings)
                progress = _progress(state)
                report("starting" if enrolled.board_wide else "running", **progress)
                failure_reason = "sender_poll_failed"
                plan = ScopeSchedule(schedule, saved["owner"]) if schedule else None
                last_enrollment = None
                paused = None
                next_readback = 0
                measure = timing.poll if timing is not None else nullcontext
                if counts:
                    measure = counts.delivery_iteration
                while not stop.is_set():
                    if scheduled_work:
                        scheduled_work.before_delivery()
                        if stop.is_set():
                            break
                    with measure():
                        try:
                            poll_step = "enrollment"
                            skipped = False
                            enrollment = None
                            if enrolled.board_wide:
                                current_pause = sender.paused_project()
                                if plan and current_pause != paused:
                                    plan.reset("reset_project_pause")
                                    if gate.coverage is not None:
                                        gate.coverage.reset()
                                paused = current_pause
                                if schedule:
                                    enrollment = schedule.enrollment(db, saved["owner"])
                                else:
                                    with read(db):
                                        enrollment = agent_delivery.get(db, saved["owner"])
                                if enrollment != last_enrollment:
                                    if plan:
                                        plan.reset("reset_enrollment")
                                    gate.reset()
                                    grant.invalidate()
                                    next_readback = 0
                                    sender.inbox_batch.scan = None
                                    sender.enrollment_revision = enrollment["revision"]
                                    last_enrollment = enrollment
                            if enrollment is not None and enrollment["mechanism"] == "off":
                                if counts:
                                    counts.add("disabled")
                                outcome = "enrollment_off"
                            elif plan and not plan.poll(db, gate):
                                skipped = True
                                outcome = "awaiting_idle" if plan.waiting_for_idle else "idle"
                            else:
                                poll_step = "delivery"
                                if counts:
                                    counts.add("ticks")
                                outcome, _ = sender.tick()
                                if outcome not in _NON_RUNNING:
                                    poll_step = "ready_backlog"
                                    backlog.tick(saved)
                            poll_step = "runtime_readback"
                            readback_due = monotonic() >= next_readback or outcome in _INACTIVE
                            if enrollment is not None and readback_due and outcome != "enrollment_changed":
                                observed_state = "stopped" if outcome in _NON_RUNNING else "running"
                                scan = sender.inbox_batch.scan if observed_state == "running" else None
                                if scan is not None:
                                    scan = dict(scan, backlog=ready_backlog_state.snapshot(state, saved))
                                _worker_observation(
                                    db, saved["owner"], enrollment, read_build(), observed_state,
                                    quiet_inbox=enrolled.app_delivery == "inbox",
                                    recovery_profile=enrolled.recovery_profile,
                                    scan=scan,
                                )
                                next_readback = monotonic() + 30
                            # A skip follows a settled poll. This scope holds the
                            # journal lock and neither delivery nor backlog ran.
                            if not skipped:
                                poll_step = "journal_progress"
                                progress = _progress(state)
                                if plan:
                                    plan.observe(sender, outcome, progress)
                            report(outcome, **progress, **({"paused_project": paused} if paused else {}))
                        except _TRANSIENT:
                            if plan:
                                plan.reset("reset_transient")
                            gate.reset()
                            report("retrying")
                        else:
                            if outcome in _INACTIVE:
                                return
                    poll_step = None
                    stop.wait(_POLL_SECONDS)
            finally:
                if gate.coverage is not None:
                    gate.coverage.reset()
                grant.clear()
    except BlockingIOError:
        report("state_locked")
    except GrantStopped:
        report("subscription_stopped")
    except Exception as error:
        # The private status file records the category, never provider errors or credentials.
        if poll_step is None:
            report("failed", reason=failure_reason)
        else:
            failure_type = type(error)
            report("failed", reason=failure_reason, poll_step=poll_step,
                   error_type=failure_type.__name__ if failure_type in _POLL_FAILURE_TYPES else "other")

    finally:
        if timing is not None:
            timing.finish()


def _write_status(path, data):
    output = NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False)
    temporary = Path(output.name)
    try:
        output.write(json.dumps(data))
        output.write("\n")
        output.flush()
        flock(output, LOCK_EX | LOCK_NB)
        os.replace(temporary, path)
        return output
    except BaseException:
        output.close()
        temporary.unlink(missing_ok=True)
        raise


class _Publisher:
    held = None

    def publish(self, path, data):
        old = self.held
        self.held = _write_status(path, data)
        if old is not None:
            old.close()

    def close(self):
        if self.held is not None:
            self.held.close()


def _read_slot_credential(scopes, credential):
    clients = {scope.client for scope in scopes if scope.secret is None}
    if not clients and credential is None:
        return None
    if credential is None or clients != {credential[0]}:
        raise ValueError("The selected-slot credential must match its configured app client.")
    return _read_token(_token_fd(credential[1]))


def serve(path, release, ledger, server, slug, scopes, stop, slot_secret, *, transport=http_json,
          stats=None, scheduled_work=None, extensions=None, planned=False, runtime=None, state_factory=None, initialize_state=None):
    timing_recipient = os.environ.get("TASKBOARD_SENDER_TIMING_RECIPIENT")
    timed_scope = None
    if timing_recipient and scopes:
        matches = [scope for scope in scopes if scope.recipient == timing_recipient]
        if len(matches) != 1:
            raise ValueError("Sender timing requires exactly one enrolled recipient.")
        timed_scope = matches[0]
    sums = release / "SHA256SUMS"
    manifest = None if planned and not sums.exists() else sha256(sums.read_bytes()).hexdigest()
    build = None

    def read_build():
        # A normal checked deployment writes the release receipt after worker health passes.
        nonlocal build
        if build is None and manifest is not None:
            build = release_info(release)["commit"]
        return build

    shared = len(scopes) > 1 and not timed_scope
    counts = None
    if shared and scopes[0].board_wide and os.environ.get("TASKBOARD_SENDER_COUNTS") == "1":
        counts = SchedulerCounts()
    progress = {scope.key: {"status": "starting"} for scope in scopes}
    lock = Lock()

    def report(scope, status, **details):
        with lock:
            progress[scope.key] = {"status": status, "observed_at": _observed_at(), **details}

    stats_status = {"status": "starting"} if stats else None

    def report_stats(receipt):
        nonlocal stats_status
        with lock:
            stats_status = receipt

    def snapshot():
        with lock:
            latest_stats = stats_status
            rows = [{"project": project, "recipient": recipient, **value}
                    for (project, recipient), value in progress.items()]
        if scopes and scopes[0].board_wide:
            for row in rows:
                row["scope"] = "board"
        publisher.publish(path, {
            "pid": os.getpid(), "manifest": manifest, "commit": read_build(),
            "enrolled": len(rows), "active": sum(row["status"] not in _NON_RUNNING for row in rows),
            "scopes": rows,
            **({"extensions": extensions.status} if extensions else {}),
            **({"scheduled_work": scheduled_work.snapshot()} if scheduled_work else {}),
            **({"stats": latest_stats} if latest_stats else {}),
            **({"scheduler_counts": counts.snapshot()} if counts else {}),
        })

    with closing(_Publisher()) as publisher:
        snapshot()
        workers = len(scopes) + int(stats is not None) + int(scheduled_work is not None) + int(extensions is not None)
        with ThreadPoolExecutor(max_workers=workers) as pool, ExitStack() as cleanup:
            cleanup.callback(stop.set)
            if extensions:
                pool.submit(extensions.run, stop)
            if scheduled_work:
                pool.submit(scheduled_work.run, stop)
            # Every scope uses this service's Raft context. Verify it once while
            # keeping recipient resolution, grant checks and Idle polling per scope.
            identity_verified = False
            while scopes or stats:
                try:
                    presence = _verify_raft_server(server, slug, counts=counts)
                    identity_verified = True
                    break
                except (OSError, ValueError, KeyError, TypeError) as error:
                    reason = "raft_identity_timeout" if isinstance(error, TimeoutError) else "raft_identity_check_failed"
                    for scope in scopes:
                        report(scope, "failed", reason=reason)
                    if stats:
                        report_stats({"status": "identity_failed"})
                    snapshot()
                    if not planned or stop.wait(30):
                        break
            if identity_verified:
                # A lone scope costs less to poll directly. Keep diagnostic timing
                # comparable with the full legacy poll.
                board = (server, tuple(scope.recipient for scope in scopes))
                schedule = SenderSchedule(_POLL_SECONDS, counts=counts, board=board) if shared else None
                for scope in scopes:
                    pool.submit(_run_scope, ledger, server, slug, scope, stop,
                                lambda status, scope=scope, **details: report(scope, status, **details),
                                transport, slot_secret, read_build,
                                PollTiming() if scope is timed_scope else None,
                                legacy_private_stalled=timed_scope is not None,
                                schedule=schedule if scope.board_wide else None, scheduled_work=scheduled_work,
                                presence=presence, runtime=runtime, state_factory=state_factory,
                                initialize_state=initialize_state)
                if stats:
                    pool.submit(stats, ledger, server, stop, report_stats)
            while not stop.wait(1):
                snapshot()
    path.unlink(missing_ok=True)


def require_current_jobs(runtime):
    """Check the committed application revision before starting any job."""
    from taskboard_server.migrate import application_head

    with runtime.connection() as db, read(db):
        versions = [row[0] for row in db.execute("SELECT version_num FROM taskboard_schema_revision")]
    if versions != [application_head()]:
        raise ValueError("Complete the application upgrade before starting jobs.")


def require_sender_schema(ledger):
    from taskboard_server.migrate import require_sender_schema as validate

    validate(ledger)


def command(argv, *, stats=None, release=None):
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--scheduled-work", action="store_true",
                        help="Issue due board work each minute and release deferrals every 30 seconds.")
    parser.add_argument("--shared-stats", action="store_true",
                        help="Preview enrolled Stats in this process. Writes require --stats-transfer.")
    parser.add_argument("--stats-transfer", nargs=2, type=Path, metavar=("ASSIGNMENT", "RELEASE_LOCK"),
                        help="Use the private minute assignment and existing release lock for shared Stats.")
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--status", required=True, type=Path)
    parser.add_argument("--slot-credential", nargs=2, metavar=("CLIENT", "FD"),
                        help="App binding and private descriptor from the selected serving slot.")
    args = parser.parse_args(argv)
    stop = Event()
    old_signals = {name: signal.signal(name, lambda *_: stop.set()) for name in (signal.SIGINT, signal.SIGTERM)}
    try:
        directory = args.status.parent.stat()
        if directory.st_uid != os.geteuid() or directory.st_mode & 0o077:
            raise ValueError("Use a private status directory owned by the operator.")
        ledger, server, slug, scopes = _config(args.config)
        configured_stats = args.shared_stats and stats is None
        if configured_stats:
            from taskboard_server.sender_stats import run as stats
        if args.stats_transfer:
            if stats is None:
                raise ValueError("Select shared Stats before assigning minutes.")
            stats = partial(stats, transfer=args.stats_transfer)
        if stats and not scopes[0].board_wide:
            raise ValueError("Shared Stats requires the server-wide sender.")
        slot_secret = _read_slot_credential(scopes, args.slot_credential)
        lock_path = args.status.with_name(args.status.name + ".lock")
        with os.fdopen(os.open(lock_path, os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600), "rb") as lock:
            flock(lock, LOCK_EX | LOCK_NB)
            if isinstance(ledger, Path):
                require_sender_schema(ledger)
            with ExitStack() as stack:
                from taskboard_server.due_work import tick
                from taskboard_server.scheduled_work import JobTerm, ScheduledWork, ownership

                board = stack.enter_context(closing(worker_runtime(ledger, len(scopes))))
                if args.scheduled_work and not scopes[0].board_wide:
                    raise ValueError("Scheduled work requires the server-wide sender.")
                selected = (("schedule", args.scheduled_work), ("delivery", True), ("stats", stats))
                checks = [stack.enter_context(ownership(ledger, job)) for job, enabled in selected if enabled]
                term = JobTerm(stop, checks, board) if any(checks) else None
                if term is not None:
                    board = term
                require_current_jobs(board)
                scheduled_work = None
                if args.scheduled_work:
                    scheduled_work = ScheduledWork(ledger, server=server, issue=partial(tick, runtime=board))
                if configured_stats:
                    stats = partial(stats, runtime=board)
                serve(args.status, release or Path(__file__).resolve().parents[4], ledger, server, slug,
                      scopes, term or stop, slot_secret, stats=stats, scheduled_work=scheduled_work, runtime=board)
                if term is not None and term.lost:
                    return 1
    except (OSError, ValueError, TypeError, AttributeError):
        parser.exit(1, "Managed notification service could not start.\n")
    finally:
        for name, handler in old_signals.items():
            signal.signal(name, handler)
    return 0
