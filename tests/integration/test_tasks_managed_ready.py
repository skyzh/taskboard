"""Exercise managed Ready and goal delivery against disposable fixtures."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, redirect_stdout
from dataclasses import replace
from datetime import datetime, timezone
from fcntl import flock, LOCK_EX, LOCK_NB
from functools import partial
from hashlib import sha256
from io import StringIO
import json
import os
import runpy
import sqlite3
import subprocess
import sys
from tempfile import TemporaryFile
from threading import Event, Lock, Timer, get_ident
from time import time
import unittest
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import urlsplit
from uuid import UUID

from taskboard_cli.ready_checkpoint import disposition, offer_work
from taskboard_server import sender_stats
from taskboard_server.managed_ready import ManagedReadySender, SampledIdleGate, SenderScope, initialize
from taskboard_server.managed_ready_grant import GrantStopped, ManagedReadyGrant
from taskboard_server.managed_ready_operator import _check_run_mode, locked_state, main as managed_ready
from taskboard_server.managed_ready_service import Enrollment, _read_slot_credential, serve
from taskboard_server.ready_command import ReadyCommand
from taskboard_server.ready_wake_operator import main as send_wake
from tasks_app_wake_activity import status as wake_status
from tasks_core import import_notification_on, timestamp
from tasks_goal_wake_receipts import receipt as goal_receipt
from tasks_notification_log import WAKE_SCHEMA
from tasks_release_info import release_info
import tasks_runtime_observations as runtime
from tasks_ring1 import mark_private
from tasks_storage import ScheduleBoard, open_sqlite, sender_board, write
from tasks_wake_subscriptions import GOAL_OCCURRENCES, OWNED_READY
from test_ready_wake_operator import ENDPOINT, ProviderResponse
from test_tasks_idle_offer import SignedBoard
import test_tasks_service
from tools.checkout import ROOT


PROJECT = "T"
TINYLLM = "TINYLLM"
RECIPIENT = "Avery"
BOARD = test_tasks_service.ORIGIN + test_tasks_service.BASE


def expected_ready_summary(ticket, event):
    return (
        f"Taskboard ticket {ticket} is Ready in your owned queue. Ready event {event}. Check signed Inbox first. "
        "Drive the ticket to Done. Set Waiting on a prerequisite ticket or verified external event. "
        "Use a Question for human decisions. Park when a known time changes readiness. Recheck signed Inbox. "
        "While Keep exploring is active, check signed Inbox after every result and before ending any turn. "
        f"{BOARD}/tickets/{ticket}"
    )


class SimulatedHeldCarrier:
    """Accept cues while the fixture recipient is stopped and lose the first reply."""

    def __init__(self):
        self.accepted = {}
        self.inbox = []

    def open(self, request, *, timeout):
        body = json.loads(request.data)
        key = body["externalEventId"]
        if key in self.accepted:
            return ProviderResponse(b'{"deduped":true}')
        self.accepted[key] = body
        raise TimeoutError("Fixture lost the reply after accepting the cue.")

    def start_fixture_recipient(self):
        self.inbox = list(self.accepted.values())


class ManagedReadyTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.service = test_tasks_service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.service.setUp()
        self.addCleanup(self.service.doCleanups)
        self.recipient = self.service.provider.wake_recipient(RECIPIENT)
        dist = self.service.scratch / "web"
        dist.mkdir()
        (dist / "index.html").write_text('<html><head><base href="./"></head><body>Board</body></html>', encoding="utf-8")
        self.app = self.service.app(portal_reader=True, dist=dist)

    def sign_in(self):
        self.service.provider.issued.discard(RECIPIENT)
        client, owner = self.service.login(self.app, RECIPIENT)
        return SignedBoard(self.service, client), owner

    def signal(self, owner, *args):
        with self.service.operator_args() as operator:
            result = subprocess.run(
                [sys.executable, "-B", str(ROOT / "tasks_ready_signal.py"), *operator,
                 "--shared-outbox", "--owner", owner, "--board-url", BOARD, *args],
                cwd=self.service.scratch, text=True, capture_output=True, timeout=10, check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def send(self, candidate):
        identity = self.recipient.identity
        output = StringIO()
        with TemporaryFile(dir=self.service.scratch) as grant, patch.dict(os.environ), redirect_stdout(output):
            grant.write(self.recipient.access_token.encode("ascii") + b"\n")
            grant.seek(0)
            if self.postgres_dsn:
                os.environ["TASKS_POSTGRES_DSN"] = self.service.postgres_dsn
                operator = []
            else:
                os.environ.pop("TASKS_POSTGRES_DSN", None)
                operator = ["--db", str(self.service.database)]
            status = send_wake([
                *operator, "--project", PROJECT, "--task", candidate["task_id"],
                "--event-id", str(candidate["event_id"]), "--server-id", identity.server_id,
                "--recipient-id", identity.subject, "--token-fd", str(os.dup(grant.fileno())),
            ])
        return status, json.loads(output.getvalue())

    def receipts(self):
        with closing(self.service.connect(write_existing=False)) as db:
            return [dict(row) for row in db.execute("SELECT * FROM wake_log")]

    def observe(self, source, owner, **observations):
        with closing(self.service.connect()) as db:
            import_notification_on(db, {"schema": WAKE_SCHEMA, "source": source, "recipient": owner,
                                        "observations": observations})

    def test_held_cue_retries_after_reply_loss_and_is_quiet_after_signed_pickup(self):
        board, owner = self.sign_in()
        board.invoke("set-wake-subscription", {"project": PROJECT, "event_type": OWNED_READY,
                                              "enabled": "true"}, write=True)
        self.signal(owner, "init")
        self.assertEqual(self.signal(owner, "scan")["queued"], [])
        ticket = board.invoke("create-task", {"project": PROJECT, "title": "Check the fixture",
                                              "step": "Open the sample."}, write=True)["receipt"].split()[0]
        ready = self.service.task_event(board.client, ticket)
        event = ready["event"]
        task_url = f"{BOARD}/#task-{ticket.removeprefix('T-')}"
        scanned = self.signal(owner, "scan")["queued"]
        candidate, = self.signal(owner, "pending")["pending"]
        self.assertEqual(scanned, [candidate])
        self.assertEqual(candidate, {"task_id": ticket, "event_id": event, "owner": owner,
                                     "ready_at": ready["at"], "task_url": task_url})

        carrier = SimulatedHeldCarrier()
        opener = Mock(wraps=carrier)
        with patch("taskboard_server.ready_wake_operator.build_opener", return_value=opener):
            self.assertEqual(self.send(candidate), (1, {"status": "unknown"}))
            opener.open.assert_called_once()
            key = f"taskboard-ready-{sha256(BOARD.encode()).hexdigest()}-{event}"
            self.assertEqual(list(carrier.accepted), [key])
            self.assertEqual(carrier.inbox, [])
            pending_receipt, = self.receipts()
            self.assertEqual((pending_receipt["source_event_id"], pending_receipt["acceptance"]), (event, "pending"))
            self.assertIsNone(pending_receipt["delivery"])
            self.assertIsNone(pending_receipt["start_event_id"])

            # Each invocation opens and closes the same board with its shared outbox.
            self.assertEqual(self.signal(owner, "scan")["queued"], [])
            pending = self.signal(owner, "pending", "--event-id", str(event))["pending"]
            self.assertEqual(pending, [candidate])
            self.assertEqual(self.send(pending[0]), (0, {"status": "accepted"}))
            accepted, = self.receipts()
            self.assertEqual((accepted["source_event_id"], accepted["recipient"], accepted["acceptance"]),
                             (event, owner, "accepted"))
            self.assertIsNone(accepted["delivery"])
            self.assertIsNone(accepted["next_result"])
            self.assertIsNone(accepted["start_event_id"])
            self.assertEqual(self.signal(owner, "pending", "--event-id", str(event))["pending"], [candidate])
            self.assertEqual(self.send(pending[0]), (0, {"status": "already_accepted"}))
            attempts = tuple(opener.open.call_args_list)
            self.assertEqual(len(attempts), 2)
            first, second = (call.args[0] for call in attempts)
            self.assertEqual(first.data, second.data)
            self.assertEqual(first.full_url, ENDPOINT)
            self.assertEqual(first.get_method(), "POST")
            self.assertEqual(first.get_header("Authorization"), f"Bearer {self.recipient.access_token}")
            self.assertEqual(json.loads(second.data), {
                "kind": "event", "externalEventId": key,
                "summary": expected_ready_summary(ticket, event),
            })
            self.assertEqual(self.receipts(), [accepted])
            self.assertEqual(carrier.inbox, [])

            # Only the carrier's Start and inbox are simulated. The pickup below is a signed board action.
            carrier.start_fixture_recipient()
            self.assertEqual(carrier.inbox, [json.loads(first.data)])
            delivered_url = urlsplit(carrier.inbox[0]["summary"].rsplit(" ", 1)[1])
            self.assertFalse(delivered_url.fragment)
            route = delivered_url.path.removeprefix(test_tasks_service.BASE)
            self.assertEqual(route, f"/tickets/{ticket}")
            public = self.app.test_client()
            for client in (board.client, public):
                with closing(self.service.call(client, route)) as response:
                    self.assertEqual(response.mimetype, "text/html")
                task = self.service.call(client, f"/api/v1/tasks/{ticket}").json["task"]
                self.assertEqual((task["key"], task["event_id"], task["state"]), (ticket, event, "ready"))
            self.service.call(public, "/channel:task-" + ticket.removeprefix("T-"), status=404)
            self.assertEqual(public.get(delivered_url.path, base_url=test_tasks_service.ORIGIN).status_code, 403)

            self.observe(ready, owner, delivery={"status": "delivered", "at": timestamp()})
            offer = offer_work(board, owner)
            self.assertEqual(offer, {"kind": "task", "task": ticket, "ready_event": event})
            self.observe(ready, owner, next_result={"status": "offered", "at": timestamp()})
            self.assertIsNone(disposition(board, owner, offer))
            offered, = self.receipts()
            self.assertEqual((offered["delivery"], offered["next_result"], offered["start_event_id"]),
                             ("delivered", "offered", None))

            board.invoke("advance-task", {"id": ticket, "transition": "start", "note": "Open the sample."},
                         write=True)
            start = self.service.task_event(board.client, ticket)["event"]
            self.assertGreater(start, event)
            self.assertEqual(disposition(board, owner, offer), "started")
            self.observe(ready, owner, start_event_id=start)

            board, reopened_owner = self.sign_in()
            self.assertEqual(reopened_owner, owner)
            self.assertIsNone(offer_work(board, reopened_owner))
            self.assertEqual(self.signal(owner, "scan")["queued"], [])
            self.assertEqual(self.signal(owner, "pending", "--event-id", str(event))["pending"], [])
            self.assertEqual(self.send(candidate),
                             (1, {"status": "not_attempted", "reason": "scope_or_ledger_check_failed"}))
            self.assertEqual(tuple(opener.open.call_args_list), attempts)
            self.assertEqual(self.receipts(), [{**offered, "start_event_id": start}])
            self.assertEqual(offered["acceptance_at"], accepted["acceptance_at"])
            self.assertEqual(list(carrier.accepted), [key])


class FakeManagedRaft:
    def __init__(self, identity):
        self.identity = identity
        self.calls = []
        self.accepted = {}
        self.on_request = lambda: None
        self.on_exchange = lambda: None
        self.on_event = self.accept
        self.request_status = "approved"
        self.exchange_status = 200

    def __call__(self, request):
        route = urlsplit(request.full_url).path.rsplit("/", 1)[-1]
        document = json.loads(request.data)
        self.calls.append((route, document))
        if route == "agent":
            self.on_request()
            return 200, {
                "requestId": "fixture-request", "status": self.request_status,
                "agent": {"id": self.identity.subject, "serverId": self.identity.server_id, "serverSlug": "fixture"},
                "scopes": ["agent:event:write"],
            }, {}
        if route == "token":
            self.on_exchange()
            if self.exchange_status == 400:
                return 400, {"error": "authorization_pending"}, {}
            return 200, {
                "access_token": "fixture-token", "token_type": "Bearer", "expires_in": 3600,
                "scope": "agent:event:write", "resource": document["resource"],
            }, {}
        return self.on_event(document)

    def accept(self, event):
        key = event["externalEventId"]
        if key in self.accepted:
            return 200, {"deduped": True}, {}
        self.accepted[key] = event
        return 202, {"status": "queued"}, {}


class ManagedSenderTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.service = test_tasks_service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.service.doCleanups)
        self.service.setUp()
        if self.postgres_dsn:
            # Keep the local journal anchored to the same private plan across restarts.
            self.ledger = self.service.scratch.resolve() / "host.json"
            self.ledger.touch(mode=0o600)
            self.target = ScheduleBoard(self.ledger, self.service.postgres_dsn)
        else:
            self.ledger = self.target = self.service.database.resolve()
        self.state = self.ledger.with_name("managed-sender.sqlite")
        self.identity = self.service.provider.wake_recipient(RECIPIENT).identity
        client, self.owner = self.service.login(self.service.app(portal_reader=True), RECIPIENT)
        self.board = SignedBoard(self.service, client)
        self.provider = FakeManagedRaft(self.identity)
        with sender_board(self.target, server=self.identity.server_id) as (_, binding):
            self.scope = SenderScope(binding, self.identity, "fixture-client")
        self.now = time()
        self.enterContext(patch("tasks_core.timestamp", side_effect=self.fixture_timestamp))
        self.enterContext(patch("tasks_app_wake_activity.observation_at", side_effect=lambda: (
            datetime.fromtimestamp(self.now, timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
        )))
        self.subscribe(True)

    def fixture_timestamp(self):
        return datetime.fromtimestamp(self.now, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    def subscribe(self, enabled):
        self.board.invoke("set-wake-subscription", {"project": self.scope.project, "event_type": OWNED_READY,
                                                   "enabled": str(enabled).lower()}, write=True)

    def enroll_tinyllm(self):
        self.service.cli("register-project", TINYLLM, "Fixture Tiny LLM", "--dri", self.owner)
        self.scope = replace(self.scope, project=TINYLLM)
        self.subscribe(True)

    def baseline(self, *, pilot=False, sampled=False):
        with closing(self.service.connect()) as db:
            return initialize(self.state, db, self.scope, pilot=pilot, sampled=sampled)

    def create(self, project=PROJECT):
        ticket = self.board.invoke("create-task", {"project": project, "title": "Check the sample",
                                                 "step": "Inspect the sample."}, write=True)["receipt"].split()[0]
        return self.service.task_event(self.board.client, ticket)

    def grant(self):
        return ManagedReadyGrant("fixture-client", "fixture-secret", server_slug="fixture",
                                 identity=self.identity, transport=self.provider, clock=lambda: self.now,
                                 jitter=lambda: 0)

    def tick(self, grant=None, *, idle_gate=None, event_id=None, sampled=False, stop_requested=None, goal_occurrences=False):
        with closing(self.service.connect()) as db, locked_state(self.state, self.ledger) as state:
            return ManagedReadySender(
                db, state, self.scope, grant or self.grant(), clock=lambda: self.now,
                idle_gate=idle_gate, event_id=event_id, sampled=sampled, stop_requested=stop_requested,
                goal_occurrences=goal_occurrences,
            ).tick()

    def receipts(self):
        with closing(self.service.connect(write_existing=False)) as db:
            return [dict(row) for row in db.execute("SELECT * FROM wake_log ORDER BY source_event_id")]

    def outcomes(self):
        return [(row["source_event_id"], row["acceptance"]) for row in self.receipts()]

    def calls(self):
        return [name for name, _ in self.provider.calls]

    def local_inbox_command(self, program, *arguments, name="inbox-command"):
        state = self.ledger.with_name(name + ".sqlite")
        argv = json.dumps([sys.executable, "-c", program, *arguments])
        command = ReadyCommand.parse(argv)
        options = [*self.operator_board(), "--state", str(state), "--server-id", self.identity.server_id,
                   "--recipient-id", self.identity.subject, "--delivery-command", argv, "--command-inbox"]
        with redirect_stdout(StringIO()):
            self.assertEqual(managed_ready([*options, "init-sampled"], transport=self.provider), 0)
        binding = "command-inbox:" + command.binding.removeprefix("command:")
        scope = replace(self.scope, app=binding, command_inbox=True)
        return command, scope, state, options

    def local_inbox_status(self, options):
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(managed_ready([*options, "delivery-status"], transport=self.provider), 0)
        return json.loads(output.getvalue())

    def local_inbox_tick(self, command, scope, state_path, gate):
        with closing(self.service.connect()) as db, locked_state(state_path, self.ledger) as state:
            return ManagedReadySender(
                db, state, scope, None, clock=lambda: self.now,
                idle_gate=gate, sampled=True, command_delivery=command,
            ).tick()

    @contextmanager
    def replay_board(self, path):
        # Native and command delivery must start at the very same signed state.
        with closing(self.service.connect()) as board:
            if self.postgres_dsn:
                # Contain all sender writes in a rollback-only repeatable snapshot.
                # Nested reads use savepoints since PostgreSQL forbids changing
                # transaction isolation inside an existing transaction.
                with board.connection.transaction(force_rollback=True), patch.object(board, "read", board.connection.transaction):
                    board.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                    yield board
            else:
                with closing(sqlite3.connect(path)) as copy:
                    board.backup(copy)
                with closing(open_sqlite(path)) as db:
                    yield db

    def replay_native_inbox_plan(self, label, plan):
        path = self.ledger.with_name(f"native-{label}.sqlite")
        state_path = path.with_suffix(".sender.sqlite")
        scope = self.scope if self.postgres_dsn else replace(self.scope, ledger_path=path)
        gate = SampledIdleGate(lambda: "idle", clock=lambda: self.now, include_boundary=True)
        provider = FakeManagedRaft(self.identity)
        grant = ManagedReadyGrant("fixture-client", "fixture-secret", server_slug="fixture",
                                 identity=self.identity, transport=provider, clock=lambda: self.now,
                                 jitter=lambda: 0)
        now = self.now
        try:
            with self.replay_board(path) as db:
                initialize(state_path, db, scope, sampled=True)
                with locked_state(state_path, self.ledger if self.postgres_dsn else path) as state:
                    sender = ManagedReadySender(db, state, scope, grant, clock=lambda: self.now,
                                               idle_gate=gate, sampled=True, inbox_batches=True)
                    for elapsed in (0, 10, 20, 30):
                        self.now = now + elapsed
                        outcome, key = sender.tick()
                    if plan is None:
                        self.assertEqual((outcome, key), ("idle", None))
                        self.assertEqual(provider.calls, [])
                        return
                    self.assertEqual(outcome, "accepted")
                    self.assertIn(plan["ticket"], provider.accepted[key]["summary"])
                    history = state.execute(
                        "SELECT members FROM inbox_batch_history WHERE event_key = ?", (key,),
                    ).fetchone()
                    member, = json.loads(history["members"])
                    self.assertEqual((member["kind"], member["key"], member["source_event"]),
                                     (plan["cue_kind"], plan["cue_key"], plan["source_event_id"]))
        finally:
            self.now = now

    def test_shared_service_keeps_ready_and_retry_isolated_across_two_dris(self):
        self.replay_shared_service_isolation(board_wide=False)

    def test_server_wide_service_keeps_one_worker_and_journal_per_agent(self):
        self.replay_shared_service_isolation(board_wide=True)

    def scan_settings(self):
        if not self.postgres_dsn:
            return {}
        root = self.ledger.parent / ".taskboard-stats"
        root.mkdir(mode=0o700, exist_ok=True)
        return {"TASKS_RUNTIME_SCAN_DIR": str(root), "TASKS_POSTGRES_DSN": self.service.postgres_dsn}

    def scan_plan(self, stock, pilot):
        root = self.ledger.parent
        state = root / ".taskboard-stats"
        state.mkdir(mode=0o700, exist_ok=True)
        plan = state / f"{self.identity.server_id}.json"
        plan.write_text(json.dumps({"stock": stock, "pilot": pilot, "assignment": str(root / "minutes.json"),
                                    "release_lock": str(root / "release.lock")}))
        plan.chmod(0o600)

    def directory_fixture(self):
        from taskboard_server import runtime_directory as directory
        from tasks_projects import register, set_owner

        app = self.service.app(portal_reader=True)
        owners, subjects = [], []
        for i in range(16):
            name = f"Reporter-{i}"
            subject = str(UUID(int=500 + i))
            self.service.provider.people[name] = {
                **self.service.provider.people[RECIPIENT], "sub": subject,
                "preferred_username": name.lower(), "name": name,
            }
            owners.append(self.service.login(app, name)[1])
            subjects.append(subject)
        with closing(self.service.connect()) as db, write(db):
            register(db, "TINYLLM", "Tiny", owners[0])
            for owner in owners[1:7]:
                set_owner(db, "TINYLLM", owner, True)
            register(db, "RAFTMCP", "MCP", owners[7])
            mark_private(db, "RAFTMCP", [owners[7]])

        stock = [{"project": "TINYLLM" if i < 7 else "RAFTMCP", "agent_subject": subjects[i]} for i in range(8)]
        pilot = [{"project": PROJECT, "agent_subject": subject} for subject in subjects[8:]]
        server = self.identity.server_id
        settings = {
            **self.scan_settings(),
            directory.INSTALLATION_SETTING: str(UUID(int=819)), "TASKS_RAFT_SERVER_ID": server,
            "TASKS_PROJECT_ROSTER": json.dumps(dict(zip(subjects[8:], owners[8:]))),
            "TASKS_RUNTIME_ENROLLMENTS": json.dumps(stock),
        }
        at = datetime(2026, 12, 12, 16, 0, 10, tzinfo=timezone.utc)
        assignment = self.ledger.parent / "minutes.json"
        lock = self.ledger.parent / "release.lock"
        lock.touch()
        assignment.write_text("{}")
        assignment.chmod(0o600)

        return owners, subjects, stock, pilot, settings, at, assignment, lock

    def test_integrated_stats_collects_only_ordinary_pairs(self):
        from taskboard_server import runtime_directory as directory

        owners, subjects, stock, extra, settings, at, assignment, lock = self.directory_fixture()
        pairs = stock + extra
        server = self.identity.server_id
        path = self.ledger.parent / ".taskboard-stats" / f"{server}.json"
        path.parent.mkdir(mode=0o700, exist_ok=True)
        path.write_text(json.dumps(dict(ordinary=pairs, installation=settings[directory.INSTALLATION_SETTING],
                                        assignment=str(assignment), release_lock=str(lock))))
        path.chmod(0o600)
        serving = pairs + [{"project": PROJECT, "agent_subject": self.identity.subject}]
        roster = json.loads(settings["TASKS_PROJECT_ROSTER"])
        roster[self.identity.subject] = self.owner
        env = {**settings, "TASKS_RUNTIME_ENROLLMENTS": json.dumps(serving),
               "TASKS_PROJECT_ROSTER": json.dumps(roster)}
        rows = [{"id": subject, "status": "active", "activity": "idle"}
                for subject in [*subjects, self.identity.subject]]
        sample = partial(sender_stats.sample, self.target, server, clock=lambda: at, environ=env,
                         transfer=(assignment, lock))
        with patch.object(directory, "_read_directory", return_value=rows) as scan:
            with self.assertRaises(directory.DirectoryError):
                sample()
            # The missing T pair cannot be replaced by a different serving pair.
            with self.assertRaises(directory.DirectoryError):
                sample(serving=True, environ={**env, "TASKS_RUNTIME_ENROLLMENTS": json.dumps(serving[:-2] + serving[-1:])})
            scan.assert_not_called()
            self.assertEqual(sample(serving=True)["counts"]["recorded"], 16)
            self.assertEqual(sample(serving=True)["status"], "already_claimed")
            scan.assert_called_once()
        self.assertEqual(json.loads(env["TASKS_RUNTIME_ENROLLMENTS"]), serving)
        with closing(self.service.connect()) as db:
            saved = db.execute("SELECT project, owner FROM runtime_observations").fetchall()
        self.assertEqual({tuple(row) for row in saved}, {(p["project"], owner) for p, owner in zip(pairs, owners)})

    def test_ordinary_scan_hands_the_full_roster_between_hosts(self):
        from taskboard_server import runtime_directory as directory

        owners, subjects, stock, extra, settings, at, assignment, lock = self.directory_fixture()
        pairs = stock + extra
        server = self.identity.server_id
        transfer = (assignment, lock)
        env = {**settings, "TASKS_RUNTIME_ENROLLMENTS": json.dumps(pairs)}
        rows = [{"id": subject, "status": "active", "activity": "idle"} for subject in subjects]

        def operator():
            return directory.worker("-" if self.postgres_dsn else str(self.ledger), runtime.timestamp(at.replace(second=0)),
                                    runtime.timestamp(at.replace(second=40)), str(UUID(int=821)))

        sender = partial(sender_stats.sample, self.target, server, clock=lambda: at, environ=env, transfer=transfer)
        with (patch.dict(os.environ, env, clear=True), patch.object(directory, "_now", lambda: at),
              patch.object(directory, "_read_directory", return_value=rows) as scan):
            for invalid in ([], extra):
                self.scan_plan(pairs, invalid)
                with self.assertRaises(directory.DirectoryError):
                    sender()
            path = self.ledger.parent / ".taskboard-stats" / f"{server}.json"
            plan = dict(ordinary=pairs, installation=settings[directory.INSTALLATION_SETTING],
                        assignment=str(assignment), release_lock=str(lock))
            path.write_text(json.dumps(plan))
            for changed in (dict(transfer=None), dict(transfer=transfer[::-1]), dict(environ=settings),
                            dict(environ={**env, directory.INSTALLATION_SETTING: str(UUID(int=820))})):
                with self.assertRaises(directory.DirectoryError):
                    sender(**changed)
            with patch.dict(os.environ, settings):
                self.assertEqual(operator()["status"], "directory_failed")
            roster = json.loads(env["TASKS_PROJECT_ROSTER"])
            del roster[subjects[-1]]
            stale = {**env, "TASKS_PROJECT_ROSTER": json.dumps(roster)}
            with patch.dict(os.environ, stale):
                self.assertEqual(operator()["status"], "directory_failed")
            scan.assert_not_called()
            self.assertEqual(sender()["counts"]["recorded"], 16)
            self.assertEqual(operator()["status"], "already_claimed")
            at = at.replace(minute=1)
            with self.assertRaises(directory.DirectoryError):
                sender(environ=stale)
            self.assertEqual(scan.call_count, 1)
            self.assertEqual(operator()["counts"]["recorded"], 16)
            self.assertEqual(sender()["status"], "already_claimed")
            at = at.replace(minute=2)
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda job: job(), [sender, operator]))
            self.assertEqual(sorted(r["status"] for r in results), ["already_claimed", "completed"])
            path.unlink()
            with self.assertRaises(directory.DirectoryError):
                sender()
            self.assertEqual(operator()["status"], "already_claimed")
            at = at.replace(minute=3)
            self.assertEqual(operator()["counts"]["recorded"], 16)
            self.assertEqual(scan.call_count, 4)
        with closing(self.service.connect()) as db:
            saved = db.execute("SELECT slot, project, owner FROM runtime_observations").fetchall()
        expected = {(runtime.timestamp(at.replace(minute=m, second=0)), pair["project"], owners[i])
                    for m in range(4) for i, pair in enumerate(pairs)}
        self.assertEqual({tuple(row) for row in saved}, expected)

    def test_combined_scan_preserves_stock_on_rotation_transfer_and_rollback(self):
        from taskboard_server.due_work import tick
        from taskboard_server import runtime_directory as directory
        owners, subjects, stock, pilot, settings, at, assignment, lock = self.directory_fixture()
        server = self.identity.server_id

        def operator():
            return directory.worker("-" if self.postgres_dsn else str(self.ledger), runtime.timestamp(at.replace(second=0)),
                                    runtime.timestamp(at.replace(second=40)), str(UUID(int=821)))

        def bundled(pairs):
            return sender_stats.sample(self.target, server, transfer=(assignment, lock), clock=lambda: at,
                                       environ={**settings, "TASKS_RUNTIME_ENROLLMENTS": json.dumps(pairs)})

        rows = [{"id": subject, "status": "active", "activity": "idle"} for subject in subjects]
        with (patch.dict(os.environ, settings, clear=True), patch.object(directory, "_now", lambda: at),
              patch.object(directory, "_read_directory", return_value=rows) as scan):
            # Unchanged operator environment before and after rotation.
            self.assertEqual(operator()["counts"]["recorded"], 8)
            self.assertEqual(operator()["status"], "already_claimed")
            self.scan_plan(stock, pilot)
            at = at.replace(minute=1)
            with self.assertRaisesRegex(directory.DirectoryError, "Stats plan"):
                bundled(pilot)
            counts = operator()["counts"]
            self.assertEqual((counts["recorded"], counts["pilot"]["preview"]), (8, 8))
            self.assertEqual(bundled(stock + pilot)["status"], "already_claimed")
            at = at.replace(minute=2)
            # In the bundled service issuance precedes delivery. It must not
            # consume the collector's minute or contact the directory itself.
            # Recurring ticks prune observations using the core wall clock.
            with (patch("tasks_core.timestamp", lambda: runtime.timestamp(at)),
                  patch("tasks_core._collect_operator_stats") as scan_hook):
                tick(self.target, runtime.timestamp(at))
                tick(self.target, runtime.timestamp(at), deferrals_only=True)
                scan_hook.assert_not_called()
            self.assertEqual(scan.call_count, 2)
            assignment.write_text(json.dumps({"server": server, "project": PROJECT, "subjects": subjects[8:],
                                              "from": "2026-12-12T16:02:00Z", "until": "2026-12-12T16:05:00Z"}))
            counts = bundled(stock + pilot)["counts"]
            self.assertEqual((counts["stock"]["recorded"], counts["recorded"]), (8, 8))
            self.assertEqual(operator()["status"], "already_claimed")
            at = at.replace(minute=3)
            with lock.open("rb") as exclusive:
                flock(exclusive, LOCK_EX | LOCK_NB)
                failed = bundled(stock + pilot)
                self.assertEqual((failed["status"], failed["counts"]["recorded"]), ("pilot_failed", 8))
            at = at.replace(minute=4)
            assignment.write_text("{}")
            self.assertEqual(operator()["counts"]["pilot"]["preview"], 8)
            at = at.replace(minute=5)
            self.assertEqual(bundled(stock + pilot)["counts"]["stock"]["recorded"], 8)
            at = at.replace(minute=6)
            (self.ledger.parent / ".taskboard-stats" / f"{server}.json").unlink()
            self.assertEqual(operator()["counts"]["recorded"], 8)
            self.assertEqual(scan.call_count, 7)
        with closing(self.service.connect()) as db:
            saved = db.execute("SELECT slot, project, owner FROM runtime_observations").fetchall()
        expected = {(runtime.timestamp(at.replace(minute=m, second=0)), pair["project"], owners[i])
                    for m in range(7) for i, pair in enumerate(stock + pilot) if i < 8 or m == 2}
        self.assertEqual({tuple(row) for row in saved}, expected)

    def test_directory_claim_survives_failure_restart_and_operator_handoff(self):
        from taskboard_server import runtime_directory as directory

        server = self.identity.server_id
        settings = {
            **self.scan_settings(),
            directory.INSTALLATION_SETTING: str(UUID(int=819)), "TASKS_RAFT_SERVER_ID": server,
            "TASKS_RUNTIME_ENROLLMENTS": json.dumps([{"project": PROJECT, "agent_subject": self.identity.subject}]),
        }
        at = datetime(2026, 12, 12, 16, 0, 10, tzinfo=timezone.utc)
        entered, release = Event(), Event()

        def ambiguous(*args):
            entered.set()
            self.assertTrue(release.wait(5))
            raise directory.DirectoryError("lost response")

        def operator():
            return directory.worker("-" if self.postgres_dsn else str(self.ledger), runtime.timestamp(at.replace(second=0)),
                                    runtime.timestamp(at.replace(second=40)), str(UUID(int=821)))

        preview = partial(sender_stats.sample, self.target, server, environ=settings, clock=lambda: at)
        with (patch.dict(os.environ, settings), patch.object(directory, "_now", lambda: at),
              patch.object(directory, "_read_directory", side_effect=ambiguous) as read,
              ThreadPoolExecutor(max_workers=1) as pool):
            with self.assertRaisesRegex(directory.DirectoryError, "Stats plan"):
                preview()
            self.scan_plan([], json.loads(settings["TASKS_RUNTIME_ENROLLMENTS"]))
            read.assert_not_called()
            pending = pool.submit(preview)
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(operator()["status"], "already_claimed")
            finally:
                release.set()
            with self.assertRaisesRegex(directory.DirectoryError, "lost response"):
                pending.result()
            self.assertEqual(preview()["status"], "already_claimed")
            self.assertEqual(read.call_count, 1)
            at = at.replace(minute=1)
            read.side_effect = None
            read.return_value = []
            self.assertEqual(operator()["status"], "completed")
            self.assertEqual(preview()["status"], "already_claimed")
            self.assertEqual(read.call_count, 2)

    def test_stats_resumes_after_failure_without_backfilling_or_repeating_a_minute(self):
        stop = Event()
        now = datetime(2026, 12, 12, 16, 0, 10, tzinfo=timezone.utc)
        moments = iter([now, now, now, now, now.replace(minute=3), now.replace(minute=3)])
        receipts = []
        sampler = Mock(side_effect=[OSError("private detail"), {"status": "completed"}])

        def report(receipt):
            receipts.append(receipt)
            if len(receipts) == 2:
                stop.set()

        with patch.object(stop, "wait"):
            sender_stats.run(self.ledger, self.identity.server_id, stop, report,
                             collect=sampler, clock=lambda: next(moments))
        self.assertEqual(sampler.call_count, 2)
        self.assertEqual(receipts, [{"slot": "2026-12-12T16:00:00Z", "status": "failed"},
                                    {"status": "completed"}])

    def shared_sender_fixture(self):
        self.ledger = self.ledger.resolve()
        app = self.service.app(portal_reader=True)
        root = self.ledger.parent
        scopes = []
        handles = []
        owners = []
        for number in range(17):
            name = f"Fixture-agent-{number}"
            handle = name.lower()
            self.service.provider.people[name] = {
                **self.service.provider.people[RECIPIENT],
                "sub": str(UUID(int=200 + number)), "preferred_username": handle, "name": name,
            }
            identity = self.service.provider.wake_recipient(name).identity
            client, owner = self.service.login(app, name)
            if number == 0:
                first_client = client
            SignedBoard(self.service, client).invoke("set-wake-subscription", {
                "project": PROJECT, "event_type": OWNED_READY, "enabled": "true",
            }, write=True)
            self.service.call(client, f"/api/v1/agent-delivery/{owner}", method="PUT",
                              json={"mechanism": "raft_app", "revision": 0})
            journal = root / f"original-{number}.sqlite"
            with closing(self.service.connect()) as db:
                initialize(journal, db, SenderScope(self.scope.ledger_path, identity, "fixture-client"), sampled=True)
            scopes.append(Enrollment(identity.subject, PROJECT, journal, "fixture-client", None,
                                     True, True, board_wide=True))
            handles.append(handle)
            owners.append(owner)
        installation = str(UUID(int=819))
        settings = {
            **self.scan_settings(),
            "TASKS_RAFT_SERVER_ID": self.identity.server_id,
            "TASKS_RUNTIME_DIRECTORY_INSTALLATION_ID": installation,
            "TASKS_RAFT_CLIENT_ID": "fixture-client", "TASKS_RAFT_CLIENT_SECRET": "fixture upstream detail",
            "TASKS_PROJECT_ROSTER": json.dumps({scope.recipient: name for scope, name in zip(scopes, handles)}),
            "TASKS_RUNTIME_ENROLLMENTS": json.dumps([
                {"project": PROJECT, "agent_subject": scope.recipient} for scope in scopes[:8]
            ]),
        }
        at = datetime(2026, 12, 12, 16, 0, 10, tzinfo=timezone.utc)
        assignment, lock = root / "minutes.json", root / "release.lock"
        lock.touch()
        policy = {"server": self.identity.server_id, "project": PROJECT,
                  "subjects": [scope.recipient for scope in scopes[:8]],
                  "from": "2026-12-12T16:01:00Z", "until": "2026-12-12T16:05:00Z"}
        assignment.write_text(json.dumps(policy))
        assignment.chmod(0o600)
        self.scan_plan([], json.loads(settings["TASKS_RUNTIME_ENROLLMENTS"]))

        return scopes, handles, owners, settings, at, assignment, lock, first_client

    def test_server_wide_startup_checks_one_raft_identity_and_restores_all_original_journals(self):
        scopes, handles, owners, settings, at, assignment, lock, _ = self.shared_sender_fixture()
        root = self.ledger.parent
        inodes = {scope.state: scope.state.stat().st_ino for scope in scopes}
        status = root / "status.json"
        denied_detail = settings["TASKS_RAFT_CLIENT_SECRET"]
        policy = json.loads(assignment.read_text())
        installation = settings["TASKS_RUNTIME_DIRECTORY_INSTALLATION_ID"]
        directory_calls = []

        def directory(request):
            with lock.open("rb") as free:
                flock(free, LOCK_EX | LOCK_NB)
            directory_calls.append(urlsplit(request.full_url).path)
            binding = {"server_id": self.identity.server_id, "installation_id": installation}
            if request.full_url.endswith("/lookup"):
                return 200, binding
            if request.full_url.endswith("/installation-token"):
                return 200, {**binding, "groups": ["agent"], "token_type": "Bearer",
                             "access_token": "fixture-token", "expires_in": 60}
            return 200, {**binding, "agents": [
                {"id": scope.recipient, "status": "active", "activity": "busy"} for scope in scopes
            ]}

        collect = partial(sender_stats.sample, environ=settings, clock=lambda: at, transport=directory)
        with self.assertRaises(ValueError):
            collect(self.target, str(UUID(int=820)))
        self.assertFalse(directory_calls)

        def run_example(release, sampler):
            config = root / "host.json"
            secret = root / "fixture-secret"
            secret.write_text("fixture-secret")
            secret.chmod(0o600)
            config.write_text(json.dumps({
                "ledger": "postgres" if self.postgres_dsn else str(self.ledger), "server": self.identity.server_id, "slug": "fixture",
                "board_wide": True, "scopes": [
                    {"project": PROJECT, "recipient": scope.recipient, "state": str(scope.state),
                     "client": scope.client, "secret": str(secret), "goals": True, "batches": True}
                    for scope in scopes
                ],
            }))
            config.chmod(0o600)
            host = runpy.run_path(str(ROOT / "examples" / "shared_sender.py"))
            with (patch.dict(os.environ, self.scan_settings()),
                  patch.object(sender_stats, "run", partial(sender_stats.run, collect=sampler, clock=lambda: at))):
                self.assertEqual(host["main"]([str(release), "--config", str(config), "--status", str(status),
                                               "--scheduled-work",
                                               "--stats-transfer", str(assignment), str(lock)]), 0)

        def run_service(build, *, identity_timeout=False, counters=False, failure=False):
            directory_calls.clear()
            sampler = Mock(side_effect=OSError(denied_detail)) if failure else collect
            release = root / build / "release"
            release.mkdir(parents=True, exist_ok=True)
            manifest = b"fixture artifact"
            (release / "SHA256SUMS").write_bytes(manifest)
            (release.parent / "active-release.json").write_text(json.dumps({
                "manifest": sha256(manifest).hexdigest(), "commit": build,
                "built_at": self.fixture_timestamp(), "deployed_at": self.fixture_timestamp(),
            }), encoding="ascii")
            stop = Event()
            snapshots = []

            def read(route, key):
                if route == "context":
                    if identity_timeout:
                        raise TimeoutError(denied_detail)
                    return {"server": {"id": self.identity.server_id, "slug": "fixture"}, "agent": {"id": "sender"}}
                self.assertEqual(route, "server")
                return {"runtimeContext": {"agentId": "sender", "serverId": self.identity.server_id},
                        "agents": [{"name": name, "status": "active", "activity": "online", "activityDetail": "Idle"}
                                   for name in handles]}

            carrier = patch("taskboard_server.sender_presence._get", side_effect=read)

            def write_status(path, data):
                snapshots.append(data)
                if data["active"] == 17 and data.get("stats", {}).get("status") != "starting":
                    for scope in scopes:
                        with self.assertRaises(BlockingIOError):
                            with locked_state(scope.state, self.ledger):
                                self.fail("The running scope must exclusively own its original journal.")
                    stop.set()
                elif all(row["status"] == "failed" for row in data["scopes"]):
                    stop.set()

            transport = Mock(side_effect=AssertionError("App transport is disabled in this fixture."))
            timer = Timer(6, stop.set)
            with (
                # Keep scheduled cleanup on the same clock as the sampler.
                patch("tasks_core.timestamp", lambda: runtime.timestamp(at)),
                carrier as raft_call,
                patch("taskboard_server.sender_presence._profile", return_value=("sender", "fixture")),
                patch.object(subprocess, "Popen", side_effect=AssertionError("Unexpected child")) as child,
                patch.dict(os.environ, {"TASKBOARD_SENDER_COUNTS": "1" if counters else "0"}),
                patch("taskboard_server.managed_ready_service._write_status", side_effect=write_status),
                patch("taskboard_server.managed_ready_service.locked_state", wraps=locked_state) as lock_journal,
            ):
                timer.start()
                try:
                    if counters:
                        with patch("taskboard_server.managed_ready_service.Event", return_value=stop):
                            run_example(release, sampler)
                    else:
                        serve(status, release, self.target, self.identity.server_id, "fixture", scopes, stop,
                              "fixture-secret", transport=transport, stats=sender_stats.run if identity_timeout else None)
                finally:
                    timer.cancel()
                    timer.join()
            transport.assert_not_called()
            snapshot = snapshots[-1]
            self.assertEqual((snapshot["commit"], snapshot["enrolled"]), (build, 17))
            if identity_timeout:
                self.assertEqual(snapshot["stats"], {"status": "identity_failed"})
                self.assertFalse(directory_calls)
            elif failure:
                self.assertEqual(snapshot["stats"]["status"], "failed")
                self.assertNotIn(denied_detail, json.dumps(snapshots))
            elif counters and at.minute == 0:
                self.assertEqual(snapshot["stats"]["status"], "preview")
                self.assertEqual(snapshot["stats"]["counts"]["preview"], 8)
                self.assertEqual(snapshot["stats"]["counts"]["recorded"], 0)
            elif counters:
                self.assertEqual(snapshot["stats"]["status"], "completed", snapshot["stats"])
                self.assertEqual(snapshot["stats"]["counts"]["recorded"], 8)
                self.assertEqual(directory_calls.count("/api/app-installation/agents"), 1)
                self.assertNotIn(denied_detail, json.dumps(snapshots))
                with closing(self.service.connect()) as db:
                    self.assertEqual(db.execute(
                        "SELECT COUNT(*) FROM runtime_observations WHERE run_id = ?",
                        (snapshot["stats"]["run_id"],),
                    ).fetchone()[0], 8)
                repeat = collect(self.target, self.identity.server_id, transfer=(assignment, lock))
                self.assertEqual(repeat["status"], "already_claimed")
                self.assertEqual(directory_calls.count("/api/app-installation/agents"), 1)
            else:
                self.assertNotIn("stats", snapshot)
            if counters:
                self.assertEqual(snapshot["scheduled_work"]["full"]["status"], "completed")
                values = snapshot["scheduler_counts"]
                self.assertEqual(set(values), {"monotonic_ns", "parent_cpu_ns", "children_cpu_ns", "events"})
                initial = snapshots[0]["scheduler_counts"]
                self.assertEqual(initial["events"], {})
                self.assertEqual(values["events"]["context_reads"], 1)
                self.assertEqual(values["events"].get("presence_reads", 0), 0)
                child.assert_not_called()
                if initial["children_cpu_ns"] is not None and values["children_cpu_ns"] is not None:
                    self.assertGreaterEqual(values["children_cpu_ns"], initial["children_cpu_ns"])
                self.assertEqual(values["events"].get("iterations"), 17, snapshot["scopes"][0])
                self.assertEqual(values["events"]["ticks"], 17)
                for row in snapshots:
                    events = row["scheduler_counts"]["events"]
                    self.assertEqual(events.get("iterations", 0), sum(
                        events.get("delivery_cpu_" + key, 0) for key in ("completed", "missing", "in_flight")
                    ))
                self.assertTrue(all(type(value) is int for value in values["events"].values()))
                metrics = json.dumps([row["scheduler_counts"] for row in snapshots])
                for scope, handle in zip(scopes, handles):
                    self.assertNotIn(handle, metrics)
                    self.assertNotIn(scope.recipient, metrics)
            else:
                self.assertNotIn("scheduler_counts", snapshot)
            self.assertEqual([call.args[0] for call in raft_call.call_args_list], ["context"])
            if identity_timeout:
                lock_journal.assert_not_called()
                self.assertEqual(snapshot["active"], 0)
                self.assertEqual({(row["status"], row["reason"]) for row in snapshot["scopes"]},
                                 {("failed", "raft_identity_timeout")})
                self.assertNotIn(denied_detail, json.dumps(snapshots))
            else:
                self.assertEqual(snapshot["active"], 17)
                self.assertTrue(all(row["status"] in {"idle", "awaiting_idle"} for row in snapshot["scopes"]))
                self.assertEqual(lock_journal.call_count, 17)
            self.assertEqual({path: path.stat().st_ino for path in inodes}, inodes)

        def runtime_rows():
            with closing(self.service.connect()) as db:
                return [tuple(row) for row in db.execute(
                    """SELECT choice.mechanism, runtime.revision, runtime.state
                       FROM agent_delivery_runtime AS runtime
                       JOIN agent_delivery_enrollments AS choice ON choice.owner = runtime.owner
                           AND choice.revision = runtime.enrollment_revision
                       ORDER BY runtime.owner""",
                )]

        original_build = "a" * 40
        run_service(original_build)
        running = [("raft_app", original_build, "running")] * 17
        self.assertEqual(runtime_rows(), running)
        originals = {path: path.read_bytes() for path in inodes}
        run_service("b" * 40, identity_timeout=True)
        self.assertEqual(runtime_rows(), running)
        self.assertEqual({path: path.read_bytes() for path in inodes}, originals)
        run_service(original_build, counters=True)
        self.assertEqual(runtime_rows(), running)

        def standalone():
            with closing(self.service.connect()) as db, write(db):
                return sum(runtime.record(db, PROJECT, owner, runtime.timestamp(at), str(UUID(int=821)),
                                          "thinking", "active; thinking") for owner in owners[:8])

        self.assertEqual(standalone(), 8)
        run_service(original_build, counters=True, failure=True)
        at = at.replace(minute=1)
        assignment.write_text(json.dumps({**policy, "subjects": policy["subjects"][:-1]}))
        with self.assertRaisesRegex(ValueError, "exact enrolled"):
            collect(self.target, self.identity.server_id, transfer=(assignment, lock))
        assignment.write_text(json.dumps(policy))
        self.assertEqual(collect(self.target, self.identity.server_id)["status"], "already_claimed")
        at = at.replace(minute=2)
        original_record = runtime.record_directory

        def interrupted(*args):
            with lock.open("rb") as probe, self.assertRaises(BlockingIOError):
                flock(probe, LOCK_EX | LOCK_NB)
            original_record(*args)
            raise OSError("rollback")

        with patch.object(runtime, "record_directory", interrupted), self.assertRaisesRegex(OSError, "rollback"):
            collect(self.target, self.identity.server_id, transfer=(assignment, lock))
        self.assertEqual(collect(self.target, self.identity.server_id)["status"], "already_claimed")
        at = at.replace(minute=3)
        run_service(original_build, counters=True)
        self.assertEqual(standalone(), 0)  # Count all eight rejected late attempts.
        at = at.replace(minute=4)
        run_service(original_build, counters=True)  # Restart retains the original journal identities.
        at = at.replace(minute=5)
        result = collect(self.target, self.identity.server_id, transfer=(assignment, lock))
        self.assertEqual(result["status"], "preview")
        self.assertEqual(standalone(), 8)
        with closing(self.service.connect()) as db:
            rows = db.execute("""SELECT slot, COUNT(DISTINCT owner), COUNT(directory_activity),
                                 COUNT(raft_status) FROM runtime_observations GROUP BY slot ORDER BY slot""")
            self.assertEqual([tuple(row) for row in rows], [
                (f"2026-12-12T16:0{minute}:00Z", 8, shared, 8 - shared)
                for minute, shared in ((0, 0), (3, 8), (4, 8), (5, 0))
            ])

    def test_stats_failure_during_lost_reply_and_restart(self):
        self.replay_stats_failure(revoke=False)

    def test_stats_failure_and_revocation_before_retry(self):
        self.replay_stats_failure(revoke=True)

    def replay_stats_failure(self, *, revoke):
        from taskboard_server import managed_ready_service as service, runtime_directory, sender_presence
        from tasks_ring1 import bump_revision, set_member, visible

        scopes, handles, owners, settings, at, assignment, lock, client = self.shared_sender_fixture()
        target = scopes[0]
        root = self.ledger.parent
        release = root / "release"
        release.mkdir()
        (release / "SHA256SUMS").write_bytes(b"fixture")
        name = "Fixture-agent-0"
        owner = owners[0]
        self.board = SignedBoard(self.service, client)
        self.now = at.replace(minute=1).timestamp()
        event = self.create()["event"]
        with closing(self.service.connect()) as db, write(db):
            mark_private(db, PROJECT, owners)
        provider = FakeManagedRaft(self.service.provider.wake_recipient(name).identity)
        agents = [{"name": handle, "id": scope.recipient, "status": "active",
                   "activity": "online", "activityDetail": "Idle"} for scope, handle in zip(scopes, handles)]
        server = self.identity.server_id

        def read(route, key):
            if route == "context":
                return {"server": {"id": server, "slug": "fixture"}, "agent": {"id": "sender"}}
            return {"runtimeContext": {"agentId": "sender", "serverId": server}, "agents": agents}

        def lose_reply(body):
            provider.accept(body)
            raise TimeoutError

        def generation(minute):
            slot = at.replace(minute=minute)
            self.now = slot.timestamp()
            stop, sampled = Event(), Event()
            outcomes, receipts, fresh = {}, [], []
            completed = Lock()
            run_scope = service._run_scope
            presence = sender_presence.BoardPresence.read
            provider.on_event = lose_reply if minute == 1 else provider.accept
            directory = [dict(id=scope.recipient, status="active", activity="idle") for scope in scopes]
            collect = (Mock(side_effect=OSError("private fixture")) if minute == 1 else
                       partial(sender_stats.sample, environ=settings, clock=lambda: slot))

            def stats(ledger, server, stop, report):
                def record(receipt):
                    report(receipt)
                    receipts.append(receipt)
                    sampled.set()

                sender_stats.run(ledger, server, stop, record, clock=lambda: slot, collect=collect,
                                 transfer=(assignment, lock))

            def observe(board, handle, subject, **kwargs):
                result = presence(board, handle, subject, **kwargs)
                if subject == target.recipient and kwargs.get("fresh"):
                    fresh.append((result, provider.calls[-1][0]))
                    if minute == 2 and revoke:
                        with closing(self.service.connect()) as db, write(db):
                            set_member(db, PROJECT, owner, False)
                            bump_revision(db, PROJECT)
                return result

            # Run a single poll for each sibling. Advance the target by one
            # nominal poll per Idle sample, then hold it at the first outcome.
            def worker(ledger, server, slug, scope, stop, report, *args, **kwargs):
                def record(status, **details):
                    report(status, **details)
                    if status == "starting":
                        return
                    if scope == target and status == "awaiting_idle" and self.now < slot.timestamp() + 60:
                        self.now += 10
                        return
                    with completed:
                        outcomes[scope.recipient] = status
                        if len(outcomes) == len(scopes):
                            stop.set()
                    stop.wait()

                if not sampled.wait(10):
                    stop.set()
                    return
                polling = Mock(wraps=stop)
                polling.wait.side_effect = lambda seconds: stop.is_set()
                run_scope(ledger, server, slug, scope, polling, record, *args, **kwargs)

            timer = Timer(15, stop.set)
            with (
                patch.object(service, "_run_scope", worker),
                patch.object(service, "monotonic", lambda: self.now),
                patch.object(service, "ManagedReadySender", partial(ManagedReadySender, clock=lambda: self.now)),
                patch.object(service, "release_info", return_value={"commit": "a"*40}),
                patch.object(sender_presence, "_get", read),
                patch.object(sender_presence, "_profile", return_value=("sender", "fixture")),
                patch.object(sender_presence.BoardPresence, "read", observe),
                patch.object(runtime_directory, "_read_directory", return_value=directory),
            ):
                timer.start()
                try:
                    serve(root / "status.json", release, self.target, server, "fixture", scopes, stop,
                          "fixture-secret", transport=provider, stats=stats)
                finally:
                    timer.cancel()
                    timer.join()
            self.assertEqual(len(outcomes), 17, outcomes)
            self.assertTrue(all(outcomes[s.recipient] in {"idle", "awaiting_idle"} for s in scopes[1:]), outcomes)
            expected = "waiting" if revoke else "accepted"
            self.assertEqual(outcomes[target.recipient], "retry" if minute == 1 else expected)
            self.assertEqual(fresh, [("idle", "token")])
            receipt, = receipts
            self.assertEqual(receipt["status"], "failed" if minute == 1 else "completed", receipt)
            self.assertEqual(receipt["slot"], runtime.timestamp(slot.replace(second=0)))
            self.assertNotIn("private fixture", json.dumps(receipt))
            with closing(self.service.connect()) as db:
                rows = db.execute("SELECT slot, owner FROM runtime_observations").fetchall()
                self.assertCountEqual([tuple(row) for row in rows], [] if minute == 1 else [
                    (runtime.timestamp(slot.replace(second=0)), principal) for principal in owners[:8]
                ])
                self.assertEqual(visible(db, PROJECT, owner), minute == 1 or not revoke)

        def siblings():
            return [(s.state.stat().st_ino, s.state.read_bytes()) for s in scopes[1:]]

        generation(1)
        original = siblings()
        with locked_state(target.state, self.ledger) as state:
            pending = dict(state.execute("SELECT * FROM inbox_batch").fetchone())
        self.assertEqual((pending["attempts"], pending["submitted"], pending["accepted_at"]), (1, 1, None))
        self.assertLess(pending["retry_at"], at.replace(minute=2).timestamp())
        self.assertEqual(self.outcomes(), [(event, "pending")])
        self.assertEqual(len(provider.accepted), 1)
        generation(2)
        self.assertEqual(siblings(), original)
        attempt = ["agent", "token", "agent-events"]
        self.assertEqual([route for route, _ in provider.calls], attempt + (attempt[:2] if revoke else attempt))
        grant_recipients = [body["agentId"] for route, body in provider.calls if route == "agent"]
        self.assertEqual(grant_recipients, [target.recipient, target.recipient])
        bodies = [body for route, body in provider.calls if route == "agent-events"]
        self.assertEqual(bodies, [bodies[0]] * (1 if revoke else 2))
        self.assertEqual(bodies[0]["externalEventId"], pending["event_key"])
        self.assertEqual(provider.accepted, {pending["event_key"]: bodies[0]})
        self.assertEqual(self.outcomes(), [(event, "pending" if revoke else "accepted")])
        with locked_state(target.state, self.ledger) as state:
            batches = [dict(row) for row in state.execute("SELECT * FROM inbox_batch")]
            self.assertEqual(batches, [pending] if revoke else [])
            history = state.execute("SELECT event_key, members, acceptance FROM inbox_batch_history")
            self.assertEqual([tuple(row) for row in history], [] if revoke else [
                (pending["event_key"], pending["members"], "accepted")
            ])
            member, = json.loads(pending["members"])
            self.assertEqual(member["source_event"], event)

    def test_fresh_server_enrollment_requires_restoring_an_existing_legacy_journal(self):
        self.service.call(self.board.client, f"/api/v1/agent-delivery/{self.owner}", method="PUT",
                          json={"mechanism": "raft_app", "revision": 0})
        fresh = replace(self.scope, project=None, board_wide=True)
        with closing(self.service.connect()) as db:
            with self.assertRaisesRegex(ValueError, "Restore the recipient's original sender journal"):
                initialize(self.state, db, fresh, sampled=True)
        self.assertFalse(self.state.exists())

    def test_fresh_server_enrollment_rejects_another_raft_server(self):
        identity = replace(self.identity, server_id="ffffffff-ffff-4fff-8fff-ffffffffffff")
        fresh = replace(self.scope, identity=identity, project=None, board_wide=True)
        with closing(self.service.connect()) as db:
            with self.assertRaises(PermissionError):
                initialize(self.state, db, fresh, sampled=True)
        self.assertFalse(self.state.exists())

    def test_fresh_server_default_respects_off_and_requires_a_grant(self):
        client, owner = self.service.login(self.service.app(portal_reader=True), "Blake")
        identity = self.service.provider.wake_recipient("Blake").identity
        fresh = SenderScope(self.scope.ledger_path, identity, "fixture-client", project=None, board_wide=True)
        provider = FakeManagedRaft(identity)
        provider.request_status = "pending"
        grant = ManagedReadyGrant("fixture-client", "fixture-secret", server_slug="fixture",
                                 identity=identity, transport=provider, clock=lambda: self.now)
        self.service.cli("register-project", "OPS", "Fixture Operations", "--dri", owner)
        SignedBoard(self.service, client).invoke("create-task", {
            "project": "OPS", "title": "Inspect the sample", "step": "Check the result.",
        }, write=True)
        with closing(self.service.connect()) as db:
            initialize(self.state, db, fresh, sampled=True)
            with locked_state(self.state, self.ledger) as state:
                sender = ManagedReadySender(db, state, fresh, grant, clock=lambda: self.now,
                                            idle_gate=Mock(status="idle", eligible=Mock(return_value=True)), sampled=True,
                                            inbox_batches=True, enrollment_revision=0)
                self.assertEqual(sender.tick(), ("grant_stopped", None))
            self.assertEqual([route for route, _ in provider.calls], ["agent"])

            off_path = self.state.with_name("disabled-sender.sqlite")
            self.service.call(client, f"/api/v1/agent-delivery/{owner}", method="PUT",
                              json={"mechanism": "off", "revision": 0})
            with self.assertRaisesRegex(GrantStopped, "enrollment_off"):
                initialize(off_path, db, fresh, sampled=True)
            self.assertFalse(off_path.exists())
        self.assertFalse(provider.accepted)

    def replay_shared_service_isolation(self, *, board_wide):
        app = self.service.app(portal_reader=True)
        other_client, other_owner = (None, None) if board_wide else self.service.login(app, "Blake")
        second = self.service.provider.wake_recipient("Blake").identity
        self.service.cli("register-project", TINYLLM, "Fixture Tiny LLM", "--dri", other_owner or self.owner)
        self.baseline(sampled=True)
        root = self.ledger.parent
        second_state = root / "other-state.sqlite"
        if board_wide:
            self.service.call(self.board.client, f"/api/v1/agent-delivery/{self.owner}", method="PUT",
                              json={"mechanism": "raft_app", "revision": 0})
        else:
            SignedBoard(self.service, other_client).invoke("set-wake-subscription", {
                "project": TINYLLM, "event_type": OWNED_READY, "enabled": "true",
            }, write=True)
            with closing(self.service.connect()) as db:
                initialize(second_state, db, SenderScope(self.scope.ledger_path, second, "fixture-client", TINYLLM), sampled=True)
        delivery_project = "OPS" if board_wide else TINYLLM
        if board_wide:
            self.service.cli("register-project", delivery_project, "Fixture Operations", "--dri", self.owner)
        first_task = self.create(TINYLLM if board_wide else PROJECT)["event"]
        pending_events = {first_task}
        if board_wide:
            pending_events.add(self.create(delivery_project)["event"])
        def create_other_work(client):
            key = SignedBoard(self.service, client).invoke("create-task", {
                "project": delivery_project, "title": "Other scope", "step": "Inspect the other sample.",
            }, write=True)["receipt"].split()[0]
            return key, self.service.task_event(client, key)["event"]

        second_key, second_task = (None, None) if board_wide else create_other_work(other_client)
        secret = root / "fixture-secret"
        secret.write_text("fixture-secret", encoding="ascii")
        secret.chmod(0o600)
        artifact = root / "release"
        artifact.mkdir()
        manifest = b"fixture artifact"
        (artifact / "SHA256SUMS").write_bytes(manifest)
        build = "a" * 40
        (root / "active-release.json").write_text(json.dumps({
            "manifest": sha256(manifest).hexdigest(), "commit": build,
            "built_at": self.fixture_timestamp(), "deployed_at": self.fixture_timestamp(),
        }), encoding="ascii")
        status = root / "status.json"
        first_scope = Enrollment(self.identity.subject, PROJECT, self.state, "fixture-client", secret,
                                 False, False, board_wide)
        fresh_project = None if board_wide else TINYLLM
        second_scope = Enrollment.from_config({
            "recipient": second.subject, "project": fresh_project, "state": str(second_state),
            "client": "fixture-client", "secret": str(secret), "goals": False, "batches": False,
        }, board_wide=board_wide)
        scopes = [first_scope, second_scope]
        seen = {}
        identities = {}
        providers = {self.identity.subject: self.provider, second.subject: FakeManagedRaft(second)}
        lock = Lock()
        self.provider.on_event = lambda body: (429, {"error": "fixture_limit"}, {"Retry-After": "120"})

        first_attempted = Event()
        waiting_for_sign_in = Event()

        def initialize_fresh(*args, **kwargs):
            try:
                return initialize(*args, **kwargs)
            except GrantStopped as wait:
                if str(wait) == "awaiting_sign_in":
                    waiting_for_sign_in.set()
                raise

        def run_service(stop):
            metadata_reads = 0

            def read_release(path):
                nonlocal metadata_reads
                metadata_reads += 1
                return {"commit": None} if board_wide and metadata_reads == 1 else release_info(path)

            def transport(request):
                route = urlsplit(request.full_url).path.rsplit("/", 1)[-1]
                with lock:
                    if route == "agent":
                        identities[get_ident()] = json.loads(request.data)["agentId"]
                    recipient = identities[get_ident()]
                    provider = providers[recipient]
                    result = provider(request)
                    if route == "agent-events":
                        seen[recipient] = seen.get(recipient, 0) + 1
                        if recipient == self.identity.subject:
                            first_attempted.set()
                        if len(seen) == 2:
                            stop.set()
                    return result

            with patch("taskboard_server.managed_ready_service.initialize", side_effect=initialize_fresh), patch(
                "taskboard_server.managed_ready_service._verify_raft_server",
            ), patch("taskboard_server.managed_ready_service._recipient_status", return_value=lambda: "idle"), patch(
                "taskboard_server.managed_ready_service.SampledIdleGate",
                side_effect=lambda *args, **kwargs: Mock(status="idle", eligible=Mock(return_value=True)),
            ), patch("taskboard_server.managed_ready_service._POLL_SECONDS", .02), patch(
                "taskboard_server.managed_ready_service._observed_at", side_effect=self.fixture_timestamp,
            ), patch("taskboard_server.managed_ready_service.release_info", side_effect=read_release):
                fd = os.open(secret, os.O_RDONLY)
                inherited = [replace(scope, secret=None) for scope in scopes]
                credential = _read_slot_credential(inherited, ("fixture-client", str(fd)))
                serve(status, artifact, self.target, self.identity.server_id, "fixture", inherited, stop,
                      credential, transport=transport)

        stop = Event()
        # Worker failures become service status. Keep fixture assertions on the test thread.
        with ThreadPoolExecutor(max_workers=1) as executor:
            service = executor.submit(run_service, stop)
            try:
                if board_wide:
                    self.assertTrue(first_attempted.wait(10), "First sender never attempted delivery")
                    self.assertTrue(waiting_for_sign_in.wait(10), "Second sender never requested sign-in")
                    self.assertFalse(second_state.exists())
                    other_client, other_owner = self.service.login(app, "Blake")
                    second_key, second_task = create_other_work(other_client)
                service.result(timeout=10)
            finally:
                stop.set()
        self.assertEqual(seen, {self.identity.subject: 1, second.subject: 1})
        expected = ([(second_task, "accepted")] if board_wide else
                    [(first_task, "pending"), (second_task, "accepted")])
        self.assertEqual(self.outcomes(), expected)
        with locked_state(self.state, self.ledger) as state:
            pending = state.execute("SELECT members, retry_at FROM inbox_batch").fetchone()
            self.assertEqual({member["source_event"] for member in json.loads(pending["members"])}, pending_events)
            self.assertGreater(pending["retry_at"], self.now + 60)
        with locked_state(second_state, self.ledger) as state:
            accepted = state.execute("SELECT members FROM inbox_batch_history WHERE acceptance = 'accepted'").fetchone()
            member, = json.loads(accepted["members"])
            self.assertEqual((member["source_event"], member["ticket"]), (second_task, second_key))
        self.assertFalse(status.exists())
        if board_wide:
            for client, owner, preference in ((self.board.client, self.owner, 1), (other_client, other_owner, 0)):
                enrolled = self.service.call(client, f"/api/v1/agent-delivery/{owner}").json
                self.assertEqual((enrolled["mechanism"], enrolled["revision"]), ("raft_app", preference))
                self.assertEqual(enrolled["runtime"]["state"], "running")
                self.assertEqual(enrolled["runtime"]["revision"], build)
                self.assertEqual({cue["state"] for cue in enrolled["cues"]}, {"enabled"})
        stop = Event()
        timer = Timer(.4, stop.set)
        timer.start()
        try:
            run_service(stop)
        finally:
            timer.cancel()
            timer.join()
        self.assertEqual(seen, {self.identity.subject: 1, second.subject: 1})
        self.assertEqual(self.outcomes(), expected)
        if board_wide:
            self.now += 1
            SignedBoard(self.service, other_client).invoke("advance-task", {
                "id": second_key, "transition": "start", "note": "Inspect the delivered work.",
            }, write=True)
            with closing(self.service.connect()) as db:
                recovered = wake_status(db, other_owner, None)
            self.assertEqual((recovered["accepted_count"], recovered["recovery_kind"]), (0, "signed_work"))

    def test_exact_deferral_releases_into_the_pinned_agent_event(self):
        self.replay_scheduled_agent_event(recurring=False)

    def test_reusable_schedule_releases_into_the_pinned_agent_event(self):
        self.replay_scheduled_agent_event(recurring=True)

    def test_exact_deferral_releases_into_automatic_sampled_delivery(self):
        self.replay_scheduled_agent_event(recurring=False, sampled=True)

    def test_reusable_schedule_releases_into_automatic_sampled_delivery(self):
        self.replay_scheduled_agent_event(recurring=True, sampled=True)

    def test_tinyllm_deferral_releases_into_sampled_delivery(self):
        self.enroll_tinyllm()
        self.replay_scheduled_agent_event(recurring=False, sampled=True)

    def test_tinyllm_recurrence_releases_into_sampled_delivery(self):
        self.enroll_tinyllm()
        self.replay_scheduled_agent_event(recurring=True, sampled=True)

    def replay_scheduled_agent_event(self, *, recurring, sampled=False):
        def as_utc(seconds):
            return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

        ticket = self.create(self.scope.project)["task"]
        due = int(self.now) + 120
        if recurring:
            self.board.invoke("ticket-recurrence", {
                "id": ticket, "change": "enable", "cadence_hours": 24, "next_at": as_utc(due),
            }, write=True)
        else:
            self.board.invoke("advance-task", {
                "id": ticket, "transition": "park", "note": "Check at the scheduled instant.",
                "defer_until": as_utc(due),
            }, write=True)
        parked = self.service.task_event(self.board.client, ticket)
        through = self.baseline(pilot=not sampled, sampled=sampled)
        before = self.outcomes()
        self.assertGreaterEqual(through, parked["event"])

        def scheduler_tick(seconds):
            return json.loads(self.service.cli("recurring-tick", "--as-of", as_utc(seconds)))

        early = scheduler_tick(due - 1)
        self.assertEqual((early["issued"], early.get("released_deferrals")), (0, None))
        self.assertEqual(self.service.task_event(self.board.client, ticket), parked)
        self.assertEqual(self.outcomes(), before)
        self.assertIsNone(offer_work(self.board, self.owner))

        released = scheduler_tick(due)
        self.assertEqual((released["issued"], released.get("released_deferrals")),
                         (1, None) if recurring else (0, [ticket]))
        ready = self.service.task_event(self.board.client, ticket)
        event = ready["event"]
        self.assertGreater(event, through)
        self.assertEqual(ready["at"], as_utc(due))
        self.assertEqual(self.outcomes(), [*before, (event, "pending")])
        if recurring:
            with closing(self.service.connect(write_existing=False)) as db:
                run, = db.execute("SELECT due_at, ready_event_id FROM recurring_review_runs").fetchall()
                self.assertEqual(tuple(run), (as_utc(due), event))
        replay = scheduler_tick(due)
        self.assertEqual((replay["issued"], replay.get("released_deferrals")), (0, None))
        self.assertEqual(self.outcomes(), [*before, (event, "pending")])
        self.assertEqual(self.service.task_event(self.board.client, ticket), ready)

        status = "idle"
        gate = SampledIdleGate(lambda: status, clock=lambda: self.now - due)
        grant = self.grant()

        def poll(offset):
            self.now = due + offset
            with patch("tasks_core.timestamp", return_value=as_utc(self.now)):
                return self.tick(grant, idle_gate=gate, event_id=None if sampled else event, sampled=sampled)

        # The disposable operator tick already produced a future-dated row.
        # Reaching the Idle threshold early must still leave the carrier unopened.
        for offset in (-50, -40, -30, -20, -10, -1):
            self.assertEqual(poll(offset), ("waiting", None))
        self.assertEqual(self.calls(), [])

        def become_busy():
            nonlocal status
            status = "working"

        self.provider.on_exchange = become_busy
        self.assertEqual(poll(0), ("awaiting_idle", event))
        self.assertEqual(self.calls(), ["agent", "token"])
        self.assertEqual(self.outcomes(), [*before, (event, "pending")])
        status = "idle"
        for offset in (10, 20, 30, 40):
            self.assertEqual(poll(offset), ("awaiting_idle", event))

        def lose_reply(document):
            self.provider.accept(document)
            raise TimeoutError("Fixture lost the response after acceptance.")

        self.provider.on_event = lose_reply
        self.assertEqual(poll(50), ("retry", event))
        self.assertEqual(self.outcomes(), [*before, (event, "pending")])

        gate = SampledIdleGate(lambda: status, clock=lambda: self.now - due)
        grant = self.grant()
        self.provider.on_exchange = lambda: None
        self.provider.on_event = self.provider.accept
        for offset in (60, 70, 80, 90):
            self.assertEqual(poll(offset), ("awaiting_idle", event))
        self.assertEqual(poll(100), ("accepted", event))
        self.assertEqual(self.outcomes(), [*before, (event, "accepted")])
        expected = {
            "kind": "event", "externalEventId": f"taskboard-ready-{sha256(BOARD.encode()).hexdigest()}-{event}",
            "summary": expected_ready_summary(ticket, event),
        }
        self.assertEqual([document for route, document in self.provider.calls if route == "agent-events"],
                         [expected, expected])
        self.assertEqual(list(self.provider.accepted.values()), [expected])

        with patch("tasks_core.timestamp", return_value=as_utc(self.now)):
            offer = offer_work(self.board, self.owner)
            self.assertEqual(offer, {"kind": "task", "task": ticket, "ready_event": event})
            self.board.invoke("advance-task", {
                "id": ticket, "transition": "start", "note": "Take the exact signed Inbox offer.",
            }, write=True)
            self.assertEqual(disposition(self.board, self.owner, offer), "started")
        calls = tuple(self.calls())
        self.assertEqual(poll(110), ("idle", None) if sampled else ("pilot_event_unavailable", event))
        self.assertEqual(tuple(self.calls()), calls)

    def test_sampled_idle_keeps_one_cue_pending_and_retries_exactly(self):
        through = self.baseline()
        event = self.create()["event"]
        origin = self.now
        observation = "Status: active; online: Idle"

        def status():
            if observation == "Status: active; online: Idle":
                return "idle"
            return "unavailable"

        gate = SampledIdleGate(status, clock=lambda: self.now - origin)
        grant = self.grant()

        def poll(offset):
            self.now = origin + offset
            return self.tick(grant, idle_gate=gate)

        for offset in (0, 10, 20, 30):
            self.assertEqual(poll(offset), ("awaiting_idle", event))
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.outcomes(), [(event, "pending")])

        def bare_online():
            nonlocal observation
            observation = "Status: active; online"

        self.provider.on_exchange = bare_online
        self.assertEqual(poll(40), ("awaiting_idle", event))
        self.assertEqual(self.calls(), ["agent", "token"])
        self.assertEqual(self.outcomes(), [(event, "pending")])
        with locked_state(self.state, self.ledger) as state:
            saved = state.execute("SELECT through_event, attempts, attempt_event FROM sender").fetchone()
            self.assertEqual(tuple(saved), (through, 0, None))

        self.assertEqual(poll(50), ("awaiting_idle", event))
        observation = "Status: active; online: Idle"
        for offset in (60, 70, 80, 90):
            self.assertEqual(poll(offset), ("awaiting_idle", event))

        def lose_reply(document):
            nonlocal observation
            observation = "Status: active; working"
            self.provider.accept(document)
            raise TimeoutError("Fixture accepted after the final read and lost the reply.")

        self.provider.on_event = lose_reply
        self.assertEqual(poll(100), ("retry", event))
        self.assertEqual(self.outcomes(), [(event, "pending")])
        self.assertEqual(poll(110), ("awaiting_idle", event))

        observation = "Status: active; online: Idle"
        gate = SampledIdleGate(status, clock=lambda: self.now - origin)
        for offset in (120, 130, 140, 150):
            self.assertEqual(poll(offset), ("awaiting_idle", event))
        self.provider.on_event = self.provider.accept
        self.assertEqual(poll(160), ("accepted", event))
        self.assertEqual(poll(170), ("idle", None))
        self.assertEqual(self.outcomes(), [(event, "accepted")])
        documents = [document for route, document in self.provider.calls if route == "agent-events"]
        self.assertEqual(len(documents), 2)
        self.assertEqual(documents[0], documents[1])
        self.assertEqual(list(self.provider.accepted), [documents[0]["externalEventId"]])

    def test_sampled_idle_requires_fresh_explicit_observations(self):
        for interruption in ("working", "unavailable", "unknown", RuntimeError("carrier did not respond")):
            with self.subTest(interruption=interruption):
                instant = 0
                observation = "idle"
                readings = []

                def status():
                    readings.append(instant)
                    if isinstance(observation, RuntimeError):
                        raise observation
                    return observation

                gate = SampledIdleGate(status, clock=lambda: instant)
                for instant in (0, 5, 10, 20, 30):
                    self.assertFalse(gate.eligible())
                self.assertEqual(readings, [0, 10, 20, 30])
                instant = 40
                observation = interruption
                self.assertFalse(gate.eligible())
                observation = "idle"
                for instant in (50, 60, 70, 80):
                    self.assertFalse(gate.eligible())
                instant = 90
                self.assertTrue(gate.eligible())

    def test_sampled_idle_resets_when_polls_are_missed(self):
        instant = 0
        gate = SampledIdleGate(lambda: "idle", clock=lambda: instant)
        for instant in (0, 40, 50, 60, 70):
            self.assertFalse(gate.eligible())
        instant = 80
        self.assertTrue(gate.eligible())
        instant = 100
        self.assertFalse(gate.eligible(final=True))

    def test_sampled_idle_honors_opt_out_during_final_read(self):
        self.baseline()
        ready = self.create()["event"]
        origin = self.now
        grant = self.grant()
        reads = []

        def status():
            reads.append(self.now - origin)
            if reads[-2:] == [40, 40]:
                self.subscribe(False)
            return "idle"

        gate = SampledIdleGate(status, clock=lambda: self.now - origin)
        for elapsed in (0, 10, 20, 30):
            self.now = origin + elapsed
            self.assertEqual(self.tick(grant, idle_gate=gate), ("awaiting_idle", ready))
        self.now = origin + 40
        self.assertEqual(self.tick(grant, idle_gate=gate), ("subscription_stopped", None))
        self.assertEqual(reads, [0, 10, 20, 30, 40, 40])
        self.assertEqual(self.calls(), ["agent", "token"])
        self.assertEqual(self.outcomes(), [(ready, "pending")])
        self.assertEqual(self.tick(self.grant(), idle_gate=gate), ("subscription_stopped", None))

    def test_sampled_idle_yields_to_signed_start_during_final_read(self):
        self.baseline()
        created = self.create()
        ready = created["event"]
        offer = offer_work(self.board, self.owner)
        self.assertEqual(offer["ready_event"], ready)
        origin = datetime.fromisoformat(created["at"]).timestamp()
        grant = self.grant()
        reads = []

        def status():
            reads.append(self.now - origin)
            if reads[-2:] == [40, 40]:
                self.board.invoke("advance-task", {
                    "id": offer["task"], "transition": "start", "note": "Take the cue from signed Inbox.",
                }, write=True)
            return "idle"

        gate = SampledIdleGate(status, clock=lambda: self.now - origin)
        for elapsed in (0, 10, 20, 30):
            self.now = origin + elapsed
            self.assertEqual(self.tick(grant, idle_gate=gate, event_id=ready), ("awaiting_idle", ready))
        self.now = origin + 40
        self.assertEqual(self.tick(grant, idle_gate=gate, event_id=ready), ("superseded", ready))
        self.assertEqual(reads, [0, 10, 20, 30, 40, 40])
        self.assertEqual(disposition(self.board, self.owner, offer), "started")
        self.assertEqual(self.calls(), ["agent", "token"])
        self.assertEqual(self.outcomes(), [(ready, "pending")])

    def test_changed_journal_owner_prevents_delivery_before_transport(self):
        self.baseline()
        event = self.create()["event"]
        with locked_state(self.state, self.ledger) as state, state:
            state.execute("UPDATE sender SET owner = 'another-owner' WHERE singleton = 1")
        with self.assertRaisesRegex(ValueError, "Managed Ready sender scope changed"):
            self.tick()
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.outcomes(), [(event, "pending")])

    def test_reopens_state_after_lost_reply_and_uses_the_same_event_id(self):
        old = self.create()
        self.assertGreaterEqual(self.baseline(), old["event"])
        self.service.cli("register-project", "COURSE", "Fixture course", "--dri", self.owner)
        self.create("COURSE")
        self.assertEqual(self.tick(), ("idle", None))
        ready = self.create()
        event_id = ready["event"]

        def lose_reply(event):
            self.provider.accept(event)
            raise TimeoutError("Fixture accepted before losing the response.")

        self.provider.on_event = lose_reply
        self.assertEqual(self.tick(), ("retry", event_id))
        self.assertEqual(self.outcomes(), [(old["event"], "pending"), (event_id, "pending")])
        self.assertEqual(self.tick(), ("waiting", None))
        self.now += 10
        self.provider.on_event = self.provider.accept
        self.assertEqual(self.tick(), ("accepted", event_id))
        self.assertEqual(self.tick(), ("idle", None))
        self.assertEqual(self.calls(), ["agent", "token", "agent-events"] * 2)
        attempts = [body for route, body in self.provider.calls if route == "agent-events"]
        self.assertEqual(attempts, [attempts[0]] * 2)
        self.assertTrue(attempts[0]["externalEventId"].endswith(f"-{event_id}"))
        old_receipt, receipt = self.receipts()
        self.assertEqual(old_receipt["acceptance"], "pending")
        self.assertEqual((receipt["source_event_id"], receipt["recipient"], receipt["acceptance"]),
                         (event_id, self.owner, "accepted"))
        for field in ("delivery", "next_result", "start_event_id"):
            self.assertIsNone(receipt[field])

    def test_attempts_survive_restart_and_later_work_can_advance(self):
        self.baseline()
        first = self.create()["event"]
        second = self.create()["event"]
        self.provider.on_event = lambda _: (503, {}, {})
        for _ in range(4):
            self.assertEqual(self.tick(), ("retry", first))
            self.now += 10
        self.assertEqual(self.tick(), ("attempt_window_ended", first))
        self.provider.on_event = self.provider.accept
        self.assertEqual(self.tick(), ("accepted", second))
        self.assertEqual(self.outcomes(), [(first, "unknown"), (second, "accepted")])

    def test_pending_scope_matches_managed_sender_project(self):
        self.baseline()
        self.service.cli("register-project", "OPS", "Fixture operations", "--dri", self.owner)
        self.board.invoke("set-wake-subscription", {
            "project": "OPS", "event_type": OWNED_READY, "enabled": "true",
        }, write=True)
        self.create("OPS")
        self.assertEqual(self.tick(), ("idle", None))
        self.assertEqual(self.outcomes(), [])
        self.assertEqual(self.calls(), [])

    def test_expired_pending_wake_without_an_attempt_leaves_acceptance_unknown(self):
        self.baseline()
        event = self.create()["event"]
        self.now += 24 * 60 * 60 + 1
        self.assertEqual(self.tick(), ("attempt_window_ended", event))
        self.assertEqual(self.tick(), ("idle", None))
        receipt, = self.receipts()
        self.assertEqual((receipt["source_event_id"], receipt["acceptance"]), (event, "unknown"))
        self.assertIsNone(receipt["delivery"])
        self.assertIsNone(receipt["start_event_id"])
        self.assertEqual(self.calls(), [])
        pending = self.service.call(self.board.client, "/api/v1/notifications/log", query_string={
            "kind": "wake", "state": "pending",
        }).json
        self.assertEqual(pending["items"], [])

    def test_rate_limit_delay_survives_restart(self):
        for status, expected in ((429, "retry"), (401, "renewal_needed"), (200, "retry")):
            with self.subTest(status=status):
                self.state = self.ledger.with_name(f"managed-{status}.sqlite")
                self.baseline()
                event = self.create()["event"]
                self.provider.calls.clear()
                self.provider.on_event = lambda _: (status, {}, {"Retry-After": "40"})
                self.assertEqual(self.tick(), (expected, event))
                self.now += 39
                self.assertEqual(self.tick(), ("waiting", None))
                self.assertEqual(self.calls(), ["agent", "token", "agent-events"])
                self.now += 1
                self.provider.on_event = self.provider.accept
                self.assertEqual(self.tick(), ("accepted", event))

    def test_one_process_can_open_the_managed_state_at_a_time(self):
        self.baseline()
        with locked_state(self.state, self.ledger):
            with self.assertRaises(BlockingIOError), locked_state(self.state, self.ledger):
                self.fail("Two senders acquired the same sidecar.")
        self.assertEqual(self.tick(), ("idle", None))

    def test_sampled_state_cannot_change_project(self):
        project_scope = self.scope
        tinyllm_scope = replace(project_scope, project=TINYLLM)
        self.baseline(sampled=True)
        with locked_state(self.state, self.ledger) as state:
            _check_run_mode(state, None, sampled=True, scope=project_scope)
            with self.assertRaisesRegex(ValueError, "sampled sender project"):
                _check_run_mode(state, None, sampled=True, scope=tinyllm_scope)

        self.enroll_tinyllm()
        self.state = self.ledger.with_name("tinyllm-sender.sqlite")
        self.baseline(sampled=True)
        with locked_state(self.state, self.ledger) as state:
            _check_run_mode(state, None, sampled=True, scope=tinyllm_scope)
            with self.assertRaisesRegex(ValueError, "sampled sender project"):
                _check_run_mode(state, None, sampled=True, scope=project_scope)
            with self.assertRaises(ValueError):
                _check_run_mode(state, 1, scope=project_scope)

    def test_tinyllm_stops_if_project_becomes_ring1(self):
        self.enroll_tinyllm()
        self.baseline(sampled=True)
        self.create(TINYLLM)
        with closing(self.service.connect()) as db, write(db):
            mark_private(db, TINYLLM, [self.owner])
        gate = SampledIdleGate(lambda: "idle", include_boundary=True)
        self.assertEqual(self.tick(idle_gate=gate, sampled=True, goal_occurrences=True), ("subscription_stopped", None))
        self.assertEqual(self.calls(), [])

    def operator_board(self):
        if not self.postgres_dsn:
            return ["--db", str(self.ledger)]
        self.ledger.write_text(json.dumps({"ledger": "postgres", "server": self.identity.server_id}))
        self.ledger.chmod(0o600)
        self.enterContext(patch.dict(os.environ, TASKS_POSTGRES_DSN=self.service.postgres_dsn))
        return ["--postgres-plan", str(self.ledger)]

    def test_sender_shared_journal_persists_without_a_private_file(self):
        args = [*self.operator_board(), "--shared-journal", "--client-id", "fixture-client",
                "--server-id", self.identity.server_id, "--recipient-id", self.identity.subject]
        with redirect_stdout(StringIO()):
            self.assertEqual(managed_ready([*args, "init-sampled"], transport=self.provider), 0)
            self.assertEqual(managed_ready([*args, "delivery-status"], transport=self.provider), 0)
            self.assertEqual(managed_ready([*args, "init-sampled"], transport=self.provider), 1)
        self.assertFalse(self.state.exists())
        self.assertEqual(self.calls(), [])

    def test_sender_board_binding_and_exclusive_restart(self):
        args = [*self.operator_board(), "--state", str(self.state), "--client-id", "fixture-client",
                "--server-id", self.identity.server_id, "--recipient-id", self.identity.subject]

        def invoke(command):
            with redirect_stdout(StringIO()):
                return managed_ready([*args, command], transport=self.provider)

        self.assertEqual(invoke("init-sampled"), 0)
        with locked_state(self.state, self.ledger) as state:
            saved = state.execute("SELECT ledger FROM sender").fetchone()[0]
            self.assertEqual(invoke("delivery-status"), 1)
        self.assertEqual(invoke("delivery-status"), 0)
        if self.postgres_dsn:
            self.assertTrue(saved.startswith("postgres:"))
            self.assertNotIn(self.service.postgres_dsn, saved)
            other = test_tasks_service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
            self.addCleanup(other.doCleanups)
            other.setUp()
            client, owner = other.login(other.app(portal_reader=True), RECIPIENT)
            self.assertEqual(owner, self.owner)
            SignedBoard(other, client).invoke("set-wake-subscription", {
                "project": self.scope.project, "event_type": OWNED_READY, "enabled": "true",
            }, write=True)
            with (patch.dict(os.environ, TASKS_POSTGRES_DSN=other.postgres_dsn),
                  patch("taskboard_server.managed_ready_operator._operator_delivery_status") as status):
                self.assertEqual(invoke("delivery-status"), 1)
                status.assert_not_called()
            self.assertEqual(invoke("delivery-status"), 0)
        else:
            self.assertEqual(saved, str(self.ledger.resolve()))
        self.subscribe(False)
        self.assertNotEqual(invoke("delivery-status"), 0)
        self.assertEqual(self.calls(), [])

    def test_operator_initializes_and_runs_against_one_signed_owner(self):
        fixture_args = [
            *self.operator_board(), "--state", str(self.state), "--client-id", "fixture-client",
            "--server-id", self.identity.server_id, "--recipient-id", self.identity.subject,
        ]
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(managed_ready([*fixture_args, "init"], transport=self.provider), 0)
        self.assertEqual(json.loads(output.getvalue())["status"], "initialized")
        self.assertEqual(self.calls(), [])
        ready = self.create()
        output = StringIO()
        with (TemporaryFile(dir=self.ledger.parent) as secret, redirect_stdout(output),
              patch("taskboard_server.managed_ready_operator.Event") as stop):
            secret.write(b"fixture-secret\n")
            secret.seek(0)
            stop.return_value.is_set.side_effect = [False, True]
            self.assertEqual(managed_ready(
                [*fixture_args, "run", "--server-slug", "fixture", "--secret-fd", str(os.dup(secret.fileno()))],
                transport=self.provider,
            ), 0)
        self.assertEqual([json.loads(line) for line in output.getvalue().splitlines()], [
            {"status": "running"}, {"status": "accepted", "ready_event": ready["event"]}, {"status": "stopped"},
        ])
        self.assertEqual(self.calls(), ["agent", "token", "agent-events"])

    def test_operator_pilot_restarts_and_delivers_only_the_pinned_event(self):
        command = "taskboard_server.managed_ready_operator"
        args = [
            *self.operator_board(), "--state", str(self.state), "--client-id", "fixture-client",
            "--server-id", self.identity.server_id, "--recipient-id", self.identity.subject,
        ]
        with redirect_stdout(StringIO()):
            self.assertEqual(managed_ready([*args, "init-pilot"], transport=self.provider), 0)
        other = self.create()
        self.board.invoke("set-priority", {"id": other["task"], "priority": "high"}, write=True)
        unrelated = other["event"]
        pinned = self.create()["event"]
        fallback = offer_work(self.board, self.owner)
        self.assertEqual(fallback["ready_event"], unrelated)
        origin = self.now
        runtime = "Idle"
        stop_at = 50
        reads = []

        def carrier(route, key):
            nonlocal runtime
            if route == "context":
                return {"server": {"id": self.identity.server_id, "slug": "fixture"}, "agent": {"id": "sender"}}
            self.assertEqual(route, "server")
            reads.append(self.now - origin)
            suffix = f": {runtime}" if runtime else ""
            if self.now - origin == 50:
                runtime = "Idle"
            return {"runtimeContext": {"agentId": "sender", "serverId": self.identity.server_id},
                    "agents": [{"name": RECIPIENT, "id": self.identity.subject, "status": "active", "activity": "online",
                                "activityDetail": suffix.removeprefix(": ")}]}


        def wait(seconds):
            self.now += seconds

        def run(mode, *options):
            output = StringIO()
            with (TemporaryFile(dir=self.ledger.parent) as secret, redirect_stdout(output),
                  patch(f"{command}.Event") as stop,
                  patch("taskboard_server.sender_presence._profile", return_value=("sender", "fixture")),
                  patch("taskboard_server.sender_presence._get", side_effect=carrier),
                  patch("taskboard_server.sender_presence.monotonic", side_effect=lambda: self.now - origin),
                  patch(f"{command}.monotonic", side_effect=lambda: self.now - origin),
                  patch(f"{command}.ManagedReadySender", partial(ManagedReadySender, clock=lambda: self.now)),
                  patch(f"{command}.ManagedReadyGrant", partial(ManagedReadyGrant, clock=lambda: self.now))):
                secret.write(b"fixture-secret\n")
                secret.seek(0)
                stop.return_value.is_set.side_effect = lambda: self.now - origin >= stop_at
                stop.return_value.wait.side_effect = wait
                result = managed_ready([
                    *args, mode, "--server-slug", "fixture",
                    "--secret-fd", str(os.dup(secret.fileno())), *options,
                ], transport=self.provider)
            return result, [json.loads(line)["status"] for line in output.getvalue().splitlines()]

        def lose_reply(document):
            nonlocal runtime
            self.provider.accept(document)
            runtime = "Working"
            raise TimeoutError("Fixture accepted before reply and recipient became busy.")

        self.provider.on_event = lose_reply
        self.assertEqual(run("run-pilot", "--event-id", str(pinned)),
                         (1, ["pilot_running", "retry", "pilot_stopped"]))
        self.assertEqual(reads, [0, 10, 20, 30, 40, 40])
        self.assertEqual(self.outcomes(), [(unrelated, "pending"), (pinned, "pending")])

        # Ordinary run and a different pilot event both reject the enrolled state.
        self.assertEqual(run("run"), (1, ["managed_sender_failed"]))
        self.assertEqual(run("run-pilot", "--event-id", str(unrelated)), (1, ["managed_sender_failed"]))
        self.assertEqual(self.calls(), ["agent", "token", "agent-events"])

        stop_at = 160
        runtime = ""
        self.provider.on_event = self.provider.accept
        self.assertEqual(run("run-pilot", "--event-id", str(pinned)),
                         (0, ["pilot_running", "accepted"]))
        self.assertEqual(reads[-7:], [50, 60, 70, 80, 90, 100, 100])
        self.assertEqual(self.outcomes(), [(unrelated, "pending"), (pinned, "accepted")])
        documents = [document for route, document in self.provider.calls if route == "agent-events"]
        self.assertEqual(documents, [documents[0]] * 2)
        self.assertEqual(list(self.provider.accepted), [documents[0]["externalEventId"]])
        self.assertEqual(run("run-pilot", "--event-id", str(pinned)),
                         (1, ["pilot_running", "pilot_event_unavailable"]))
        self.assertEqual([route for route, _ in self.provider.calls].count("agent-events"), 2)
        # Resume the same signed fallback queue after the bounded sender exits.
        self.assertEqual(offer_work(self.board, self.owner), fallback)
        self.board.invoke("advance-task", {
            "id": fallback["task"], "transition": "start", "note": "Resume the other Ready ticket.",
        }, write=True)
        self.assertEqual(disposition(self.board, self.owner, fallback), "started")

    def test_operator_sampled_stream_rechecks_signed_priority_and_stops_on_opt_out(self):
        command = "taskboard_server.managed_ready_operator"
        args = [
            *self.operator_board(), "--state", str(self.state), "--client-id", "fixture-client",
            "--server-id", self.identity.server_id, "--recipient-id", self.identity.subject,
        ]
        with redirect_stdout(StringIO()):
            self.assertEqual(managed_ready([*args, "init-sampled"], transport=self.provider), 0)
        earlier = self.create()
        priority = self.create()

        def set_priority(ticket, value):
            self.board.invoke("set-priority", {"id": ticket, "priority": value}, write=True)

        set_priority(priority["task"], "high")
        self.assertEqual(offer_work(self.board, self.owner)["ready_event"], priority["event"])
        origin = self.now
        reads = []
        sends = []
        stop_at = 60

        def carrier(route, key):
            if route == "context":
                return {"server": {"id": self.identity.server_id, "slug": "fixture"}, "agent": {"id": "sender"}}
            self.assertEqual(route, "server")
            offset = int(self.now - origin)
            reads.append(offset)
            if offset == 10:
                raise TimeoutError
            if reads[-2:] == [50, 50]:
                # The final Idle read is fresh. The exact signed choice then changes.
                set_priority(priority["task"], "normal")
                set_priority(earlier["task"], "high")
            return {"runtimeContext": {"agentId": "sender", "serverId": self.identity.server_id},
                    "agents": [{"name": RECIPIENT, "id": self.identity.subject, "status": "active", "activity": "online",
                                "activityDetail": "Idle"}]}


        def wait(seconds):
            self.now += seconds

        def run(mode, *options):
            output = StringIO()
            with (TemporaryFile(dir=self.ledger.parent) as secret, redirect_stdout(output),
                  patch(f"{command}.Event") as stop,
                  patch("taskboard_server.sender_presence._profile", return_value=("sender", "fixture")),
                  patch("taskboard_server.sender_presence._get", side_effect=carrier),
                  patch("taskboard_server.sender_presence.monotonic", side_effect=lambda: self.now - origin),
                  patch(f"{command}.monotonic", side_effect=lambda: self.now - origin),
                  patch(f"{command}.ManagedReadySender", partial(ManagedReadySender, clock=lambda: self.now)),
                  patch(f"{command}.ManagedReadyGrant", partial(ManagedReadyGrant, clock=lambda: self.now))):
                secret.write(b"fixture-secret\n")
                secret.seek(0)
                stop.return_value.is_set.side_effect = lambda: self.now - origin >= stop_at
                stop.return_value.wait.side_effect = wait
                result = managed_ready([
                    *args, mode, "--server-slug", "fixture",
                    "--secret-fd", str(os.dup(secret.fileno())), *options,
                ], transport=self.provider)
            return result, [json.loads(line) for line in output.getvalue().splitlines()]

        def accept(document):
            sends.append((int(self.now - origin), document["externalEventId"]))
            return self.provider.accept(document)

        self.provider.on_event = accept
        rejected = [{"status": "managed_sender_failed"}]
        self.assertEqual(run("run"), (1, rejected))
        self.assertEqual(run("run-pilot", "--event-id", str(priority["event"])), (1, rejected))
        self.assertEqual(self.calls(), [])
        code, output = run("run-sampled")
        self.assertEqual(code, 0)
        self.assertNotIn("superseded", [receipt["status"] for receipt in output])
        self.assertEqual(reads, [0, 10, 20, 30, 40, 50, 50])
        self.assertEqual(sends, [])
        self.assertEqual(self.outcomes(), [(earlier["event"], "pending"), (priority["event"], "pending")])

        set_priority(earlier["task"], "normal")
        set_priority(priority["task"], "high")
        stop_at = 140

        def accept_and_start(document):
            result = accept(document)
            offer = offer_work(self.board, self.owner)
            self.assertEqual(offer["ready_event"], priority["event"])
            self.board.invoke("advance-task", {
                "id": offer["task"], "transition": "start", "note": "Take the exact signed choice.",
            }, write=True)
            self.subscribe(False)
            return result

        self.provider.on_event = accept_and_start
        code, output = run("run-sampled")
        self.assertEqual(code, 0)
        (offset, key), = sends
        self.assertEqual(offset, 90)
        with locked_state(self.state, self.ledger) as state:
            row = state.execute("SELECT members FROM inbox_batch_history WHERE event_key = ?", (key,)).fetchone()
            self.assertEqual([member["source_event"] for member in json.loads(row["members"])],
                             [priority["event"], earlier["event"]])
        self.assertEqual(output[-1], {"status": "subscription_stopped"})
        self.assertEqual(self.outcomes(), [(earlier["event"], "accepted"), (priority["event"], "accepted")])
        stop_at = 150
        self.assertEqual(run("run-sampled"), (0, [{"status": "running"}, {"status": "subscription_stopped"}]))
        self.assertEqual(len(sends), 1)

    def test_sampled_stream_waits_for_higher_priority_work_in_another_project(self):
        self.service.cli("register-project", "COURSE", "Fixture course", "--dri", self.owner)
        self.replay_cross_project_priority("COURSE")

    def test_tinyllm_stream_waits_for_higher_priority_project_t_work(self):
        self.enroll_tinyllm()
        self.replay_cross_project_priority(PROJECT)

    def replay_cross_project_priority(self, other_project):
        self.baseline(sampled=True)
        enrolled = self.create(self.scope.project)
        other = self.create(other_project)
        self.board.invoke("set-priority", {"id": other["task"], "priority": "high"}, write=True)
        self.assertEqual(offer_work(self.board, self.owner)["ready_event"], other["event"])

        origin = self.now
        gate = SampledIdleGate(lambda: "idle", clock=lambda: self.now - origin, include_boundary=True)
        grant = self.grant()

        def poll(offset):
            self.now = origin + offset
            return self.tick(grant, idle_gate=gate, sampled=True)

        for offset in (0, 10, 20, 30):
            self.assertEqual(poll(offset), ("idle", None))
        self.assertEqual(self.calls(), [])
        self.assertIn((enrolled["event"], "pending"), self.outcomes())

        self.board.invoke("advance-task", {
            "id": other["task"], "transition": "start", "note": "Take the higher-priority assignment.",
        }, write=True)
        self.assertEqual(offer_work(self.board, self.owner)["ready_event"], enrolled["event"])
        self.assertEqual(poll(40), ("accepted", enrolled["event"]))

    def test_sampled_stream_follows_signed_wake_selection_around_running_worker(self):
        self.baseline(sampled=True)
        higher, deliverable = self.create(), self.create()
        self.board.invoke("set-priority", {"id": higher["task"], "priority": "high"}, write=True)
        self.board.invoke("delegate", {
            "id": higher["task"], "worker": self.owner, "role": "build", "brief": "Check the sample.",
        }, write=True)
        self.board.invoke("worker-handoff", {
            "run": "W-1", "transition": "start", "handle": "fixture-worker", "subagent": True,
        }, write=True)

        self.assertEqual(self.board.invoke("my-next", {"scope": "all"})["work"]["key"], higher["task"])
        self.assertEqual(self.board.invoke("my-next", {"scope": "all", "for_wake": "true"})["work"]["key"],
                         deliverable["task"])
        projected = self.board.invoke("my-inbox-wake", {"scope": "all"})["work"]
        self.assertEqual((projected["key"], projected["source_event"]), (deliverable["task"], deliverable["event"]))

        origin = datetime.fromisoformat(deliverable["at"]).timestamp()
        gate = SampledIdleGate(lambda: "idle", clock=lambda: self.now - origin, include_boundary=True)
        grant = self.grant()
        for offset in (0, 10, 20, 30):
            self.now = origin + offset
            status = "accepted" if offset == 30 else "awaiting_idle"
            self.assertEqual(self.tick(grant, idle_gate=gate, sampled=True), (status, deliverable["event"]))
        self.assertEqual(self.outcomes(), [(higher["event"], "pending"), (deliverable["event"], "accepted")])

    def test_sampled_stream_discovers_signed_unpark_before_any_delivery_receipt(self):
        added = self.create()
        self.service.allow_long_parks(PROJECT)
        self.board.invoke("advance-task", {
            "id": added["task"], "transition": "park", "note": "Wait for confirmation.", "review_after": "2099-01-01",
        }, write=True)
        baseline = self.baseline(sampled=True)
        self.board.invoke("advance-task", {
            "id": added["task"], "transition": "unpark", "note": "Confirmation received.",
        }, write=True)
        ready = self.service.task_event(self.board.client, added["task"])
        event = ready["event"]
        self.assertGreater(event, baseline)
        self.assertEqual(self.outcomes(), [(added["event"], "pending")])
        self.assertEqual(self.board.invoke("my-inbox-wake", {"scope": "all"})["work"]["source_event"], event)

        origin = self.now
        gate = SampledIdleGate(lambda: "idle", clock=lambda: self.now - origin, include_boundary=True)
        grant = self.grant()

        def lose_reply(document):
            self.provider.accept(document)
            raise TimeoutError("Fixture lost the acceptance reply.")

        def poll(offset):
            self.now = origin + offset
            return self.tick(grant, idle_gate=gate, sampled=True)

        self.provider.on_event = lose_reply
        for offset in (0, 10, 20):
            self.assertEqual(poll(offset), ("awaiting_idle", event))
        self.assertEqual(poll(30), ("retry", event))
        self.assertEqual(self.outcomes(), [(added["event"], "pending")])
        gate = SampledIdleGate(lambda: "idle", clock=lambda: self.now - origin, include_boundary=True)
        grant = self.grant()
        self.provider.on_event = self.provider.accept
        for offset in (40, 50, 60):
            self.assertEqual(poll(offset), ("awaiting_idle", event))
        self.assertEqual(poll(70), ("accepted", event))
        self.assertEqual(self.outcomes(), [(added["event"], "pending"), (event, "accepted")])
        self.assertEqual(poll(80), ("idle", None))
        documents = [document for route, document in self.provider.calls if route == "agent-events"]
        self.assertEqual(len(documents), 2)
        self.assertEqual(documents[0], documents[1])

    def test_sampled_stream_preserves_unresolved_attempt_when_priority_changes(self):
        self.baseline(sampled=True)
        first = self.create()
        second = self.create()
        origin = self.now
        gate = SampledIdleGate(lambda: "idle", clock=lambda: self.now - origin, include_boundary=True)
        grant = self.grant()

        def poll(offset):
            self.now = origin + offset
            return self.tick(grant, idle_gate=gate, sampled=True)

        self.provider.on_event = lambda document: (503, {}, {})
        for offset in (0, 10, 20):
            self.assertEqual(poll(offset), ("awaiting_idle", first["event"]))
        self.assertEqual(poll(30), ("retry", first["event"]))
        self.board.invoke("set-priority", {"id": second["task"], "priority": "high"}, write=True)
        self.assertEqual(poll(40), ("waiting", None))
        self.assertEqual(poll(50), ("waiting", None))
        with locked_state(self.state, self.ledger) as state:
            saved = state.execute("SELECT attempt_event, attempts, first_attempt FROM sender").fetchone()
            self.assertEqual(tuple(saved), (first["event"], 1, origin + 30))
        self.assertEqual(self.calls().count("agent-events"), 1)

        self.board.invoke("set-priority", {"id": second["task"], "priority": "normal"}, write=True)
        self.provider.on_event = self.provider.accept
        self.assertEqual(poll(60), ("awaiting_idle", first["event"]))
        self.assertEqual(poll(70), ("accepted", first["event"]))
        self.assertEqual(self.outcomes(), [(first["event"], "accepted"), (second["event"], "pending")])
        self.assertEqual(self.calls().count("agent-events"), 2)

    def test_sampled_operator_stop_after_oauth_or_final_idle_leaves_pending(self):
        self.baseline(sampled=True)
        ready = self.create()["event"]
        for phase in ("oauth", "final-idle"):
            with self.subTest(phase=phase):
                origin = self.now
                stopping = False
                reads = []

                def request_stop():
                    nonlocal stopping
                    stopping = True

                def read_status():
                    reads.append(self.now - origin)
                    if phase == "final-idle" and reads[-2:] == [30, 30]:
                        request_stop()
                    return "idle"

                self.provider.on_exchange = request_stop if phase == "oauth" else lambda: None
                self.provider.calls.clear()
                gate = SampledIdleGate(read_status, clock=lambda: self.now - origin, include_boundary=True)
                grant = self.grant()

                def poll(offset):
                    self.now = origin + offset
                    return self.tick(grant, idle_gate=gate, sampled=True, stop_requested=lambda: stopping)

                for offset in (0, 10, 20):
                    self.assertEqual(poll(offset), ("awaiting_idle", ready))
                self.assertEqual(poll(30), ("waiting", None))
                self.assertTrue(stopping)
                self.assertEqual(self.calls(), ["agent", "token"])
                self.assertEqual(reads, [0, 10, 20, 30] if phase == "oauth" else [0, 10, 20, 30, 30])
                self.assertEqual(self.outcomes(), [(ready, "pending")])
                with locked_state(self.state, self.ledger) as state:
                    saved = state.execute("SELECT attempt_event, attempts FROM sender").fetchone()
                    self.assertEqual(tuple(saved), (None, 0))

    def test_sampled_local_command_reuses_signed_cue_and_persists_outcomes(self):
        command = "taskboard_server.managed_ready_operator"
        script = self.ledger.with_name("fictional_command.py")
        calls = script.with_suffix(".jsonl")
        effects = script.with_suffix(".effect")
        script.write_text(
            'import json, os, sys\n'
            'from pathlib import Path\n'
            'assert sys.argv[2] == "literal; exit 42"\n'
            'assert "TASKBOARD_FIXTURE_OAUTH_SECRET" not in os.environ\n'
            'cue = json.load(sys.stdin)\n'
            'ledger = Path(sys.argv[1])\n'
            'count = len(ledger.read_text().splitlines()) if ledger.exists() else 0\n'
            'with ledger.open("a") as handle:\n'
            '    handle.write(json.dumps(cue) + "\\n")\n'
            'status = ["unknown", "accepted", "rejected"][count]\n'
            'effect = ledger.with_suffix(".effect")\n'
            'if not count:\n'
            '    effect.write_text(cue["external_event_id"])\n'
            'elif status == "accepted":\n'
            '    assert effect.read_text() == cue["external_event_id"]\n'
            'print(json.dumps({"external_event_id": cue["external_event_id"], "status": status}))\n',
            encoding="utf-8",
        )
        args = [
            *self.operator_board(), "--state", str(self.state),
            "--server-id", self.identity.server_id, "--recipient-id", self.identity.subject,
        ]
        argv = [sys.executable, str(script), str(calls), "literal; exit 42"]
        options = ["--delivery-command", json.dumps(argv)]
        with redirect_stdout(StringIO()):
            self.assertEqual(managed_ready([*args, *options, "init-sampled"], transport=self.provider), 0)
        first, second = self.create(), self.create()
        origin = self.now
        stop_at = 80

        def wait(seconds):
            self.now += seconds

        def run(*command_options):
            output = StringIO()
            with (redirect_stdout(output), patch(f"{command}.Event") as stop,
                  patch(f"{command}._pilot_status", return_value=lambda **kw: "idle"),
                  patch(f"{command}.monotonic", side_effect=lambda: self.now - origin),
                  patch(f"{command}.ManagedReadySender", partial(ManagedReadySender, clock=lambda: self.now)),
                  patch(f"{command}.ManagedReadyGrant", side_effect=AssertionError("Unexpected OAuth")) as oauth,
                  patch.dict(os.environ, {"TASKBOARD_FIXTURE_OAUTH_SECRET": "fictional-secret"})):
                stop.return_value.is_set.side_effect = lambda: self.now - origin >= stop_at
                stop.return_value.wait.side_effect = wait
                result = managed_ready([
                    *args, *command_options, "run-sampled", "--server-slug", "fixture",
                ], transport=self.provider)
                oauth.assert_not_called()
            return result, [json.loads(line) for line in output.getvalue().splitlines()]

        other = ["--delivery-command", json.dumps([*argv, "different configuration"])]
        self.assertEqual(run(*other), (1, [{"status": "running"}, {"status": "managed_sender_failed"}]))
        self.assertFalse(calls.exists())
        code, outcomes = run(*options)
        self.assertEqual(code, 0)
        self.assertIn({"status": "retry", "ready_event": first["event"]}, outcomes)
        self.assertIn({"status": "accepted", "ready_event": first["event"]}, outcomes)
        raw = [json.loads(row) for row in calls.read_text().splitlines()]
        signal = {
            "schema": "taskboard.ready-command.v1", "board": BOARD, "project": "T",
            "external_event_id": f"taskboard-ready-{sha256(BOARD.encode()).hexdigest()}-{first['event']}",
            "ticket_url": f"{BOARD}/tickets/{first['task']}",
            "source": first,
            "recipient": {"server_id": self.identity.server_id, "subject": self.identity.subject,
                          "principal": self.owner},
        }
        self.assertEqual(raw, [signal, signal])
        self.assertEqual(effects.read_text(), signal["external_event_id"])
        self.assertEqual(self.outcomes(), [(first["event"], "accepted"), (second["event"], "pending")])
        self.assertEqual(offer_work(self.board, self.owner)["ready_event"], second["event"])

        self.board.invoke("advance-task", {
            "id": first["task"], "transition": "start", "note": "Take the exact signed cue.",
        }, write=True)
        stop_at = 130
        code, outcomes = run(*options)
        self.assertEqual(code, 0)
        self.assertIn({"status": "rejected", "ready_event": second["event"]}, outcomes)
        self.assertEqual(self.outcomes(), [(first["event"], "accepted"), (second["event"], "rejected")])
        with closing(self.service.connect()) as db:
            self.assertEqual([row[0] for row in db.execute("SELECT carrier FROM wake_log ORDER BY source_event_id")],
                             ["local_command", "local_command"])
        self.assertEqual(len(calls.read_text().splitlines()), 3)
        stop_at = 180
        self.assertEqual(run(*options), (0, [{"status": "running"}, {"status": "stopped"}]))
        self.assertEqual(len(calls.read_text().splitlines()), 3)
        self.assertEqual(self.calls(), [])

    def test_native_goal_review_and_explore_share_sender_without_faking_completion(self):
        self.replay_native_goal_review_and_explore()

    def test_local_inbox_command_replays_ready_and_stalled_plans(self):
        self.now = int(self.now)
        calls = self.ledger.with_name("inbox-command-calls.jsonl")
        program = (
            "import json, sys\n"
            "from pathlib import Path\n"
            "calls = Path(sys.argv[1])\n"
            "first = not calls.exists()\n"
            "payload = sys.stdin.buffer.read()\n"
            "with calls.open('ab') as journal:\n"
            "    journal.write(payload)\n"
            "cue = json.loads(payload)\n"
            "receipt = {key: cue[key] for key in ('external_event_id', 'request_key', 'source_event_id')}\n"
            "receipt.update(status='refused' if first else 'accepted', receipt_ref='fixture-receipt')\n"
            "print(json.dumps(receipt))\n"
        )
        command, scope, state, options = self.local_inbox_command(program, str(calls))
        gate = SampledIdleGate(lambda: "idle", clock=lambda: self.now, include_boundary=True)

        def tick():
            return self.local_inbox_tick(command, scope, state, gate)

        def signed_plan(source, kind, cue_kind):
            key = f"{cue_kind}:{source['event']}"
            result = self.board.invoke("my-notification-plan", {"project": "T", "cue_key": key})
            plan = result["plan"]
            self.assertEqual((result["version"], plan["kind"], plan["cue_kind"]), (1, kind, cue_kind))
            self.replay_native_inbox_plan(kind, plan)
            return plan

        def assert_command_plan(payload, plan, event_id):
            envelope = json.loads(payload)
            self.assertEqual(envelope["schema"], "taskboard.inbox-command.v1")
            self.assertEqual((envelope["external_event_id"], envelope["request_key"]), (event_id, plan["cue_key"]))
            for field in ("board", "project", "recipient", "kind", "source_event_id", "ticket", "ticket_url", "text"):
                self.assertEqual(envelope[field], plan[field])

        ready = self.create()
        ready_plan = signed_plan(ready, "ready", "ready")
        queued = self.local_inbox_status(options)["queued"]
        ready_id = queued["external_event_id"]
        self.assertEqual((queued["state"], queued["cue_key"]), ("queued", ready_plan["cue_key"]))
        offer = offer_work(self.board, self.owner)

        for _ in range(3):
            self.assertEqual(tick(), ("awaiting_idle", ready_id))
            self.now += 10
        self.assertEqual(tick(), ("refused", ready_id))
        refused, = self.local_inbox_status(options)["receipts"]
        self.assertEqual(refused["state"], "refused")
        self.assertIsNotNone(refused["next_retry_at"])
        before = calls.read_bytes()
        self.assertEqual(tick(), ("idle", None))
        self.assertEqual(calls.read_bytes(), before)

        self.now = datetime.fromisoformat(refused["next_retry_at"]).timestamp()
        gate.reset()
        for _ in range(3):
            self.assertEqual(tick(), ("awaiting_idle", ready_id))
            self.now += 10
        self.assertEqual(tick(), ("accepted", ready_id))
        self.assertEqual(calls.read_bytes(), before + before)
        assert_command_plan(before, ready_plan, ready_id)
        status = self.local_inbox_status(options)
        self.assertEqual([(row["state"], row["next_retry_at"]) for row in status["receipts"]], [("accepted", None)])
        self.assertIsNone(status["queued"])
        self.assertIsNone(disposition(self.board, self.owner, offer))
        self.assertIsNone(self.receipts()[0]["start_event_id"])
        self.board.invoke("advance-task", {
            "id": ready["task"], "transition": "start", "note": "Start the signed Ready cue.",
        }, write=True)
        self.assertEqual(disposition(self.board, self.owner, offer), "started")
        self.board.invoke("advance-task", {
            "id": ready["task"], "transition": "done", "note": "Finish the fixture.",
        }, write=True)

        stalled = self.create()["task"]
        self.board.invoke("advance-task", {
            "id": stalled, "transition": "start", "note": "Start the stalled fixture.",
        }, write=True)
        self.now += 125
        source = self.service.task_event(self.board.client, stalled)
        stalled_plan = signed_plan(source, "stalled", "in_progress")
        queued = self.local_inbox_status(options)["queued"]
        stalled_id = queued["external_event_id"]
        self.assertEqual(queued["cue_key"], stalled_plan["cue_key"])
        for _ in range(3):
            self.assertEqual(tick(), ("awaiting_idle", stalled_id))
            self.now += 10
        self.assertEqual(tick(), ("accepted", stalled_id))
        payloads = calls.read_bytes().splitlines()
        self.assertEqual(len(payloads), 3)
        assert_command_plan(payloads[-1], stalled_plan, stalled_id)
        self.assertEqual(self.board.invoke("my-cue-pauses", {})["acknowledged_stalled"], {})
        self.board.invoke("acknowledge-stalled-cue", {"id": stalled, "event": str(source["event"])}, write=True)
        self.assertEqual(self.board.invoke("my-cue-pauses", {})["acknowledged_stalled"], {stalled: source["event"]})
        self.assertEqual(self.calls(), [])

    def test_local_inbox_timeout_keeps_original_cue_across_restart_and_transport_change(self):
        self.now = int(self.now)
        calls = self.ledger.with_name("timed-out-inbox-command.jsonl")
        program = (
            "import sys, time\n"
            "with open(sys.argv[1], 'ab') as journal:\n"
            "    journal.write(sys.stdin.buffer.read())\n"
            "time.sleep(10)\n"
        )
        command, scope, state, options = self.local_inbox_command(program, str(calls))
        ready = self.create()
        queued = self.local_inbox_status(options)["queued"]
        key = queued["external_event_id"]
        gate = SampledIdleGate(lambda: "idle", clock=lambda: self.now, include_boundary=True)
        for _ in range(3):
            self.assertEqual(self.local_inbox_tick(command, scope, state, gate), ("awaiting_idle", key))
            self.now += 10
        with patch("taskboard_server.ready_command._TIMEOUT", 0.5):
            outcome = self.local_inbox_tick(command, scope, state, gate)
        self.assertEqual(outcome, ("unknown", key))
        original = calls.read_bytes()
        self.assertEqual(json.loads(original)["external_event_id"], key)
        self.assertEqual(json.loads(original)["source_event_id"], ready["event"])
        receipt, = self.local_inbox_status(options)["receipts"]
        self.assertEqual((receipt["state"], receipt["next_retry_at"]), ("unknown", None))

        self.now += 60
        replacement, replacement_scope, replacement_state, _ = self.local_inbox_command(
            program, str(calls), "changed-argv", name="replacement-inbox",
        )
        restarted = SampledIdleGate(lambda: "idle", clock=lambda: self.now, include_boundary=True)
        for _ in range(4):
            self.assertEqual(self.local_inbox_tick(command, scope, state, restarted), ("idle", None))
            self.assertEqual(self.local_inbox_tick(replacement, replacement_scope, replacement_state, restarted),
                             ("idle", None))
            self.now += 10
        self.assertEqual(calls.read_bytes(), original)
        self.replay_native_inbox_plan("timeout", None)
        self.assertEqual(self.calls(), [])

    def test_tinyllm_ready_review_and_explore_share_sender_without_faking_completion(self):
        self.enroll_tinyllm()
        self.replay_native_goal_review_and_explore()

    def replay_native_goal_review_and_explore(self):
        self.baseline(sampled=True)
        project = self.scope.project
        origin = datetime(2030, 4, 1, 16, tzinfo=timezone.utc).timestamp()

        def stamp(offset):
            return datetime.fromtimestamp(origin + offset, timezone.utc).isoformat().replace("+00:00", "Z")

        def invoke(action, data, *, write=False, offset=0):
            with patch("tasks_core.timestamp", return_value=stamp(offset)):
                return self.board.invoke(action, data, write=write)

        invoke("save-goal", {
            "kind": "standing", "project": project, "summary": "Private goal content used solely to verify omission.",
        }, write=True)
        goal = f"{project}-1"
        invoke("set-goal-review-time", {"id": goal, "time": "09:00"}, write=True)
        review = f"review:{goal}:2030-04-01"
        explore = f"explore:{goal}:2030-04-01"
        self.now = origin

        def idle_gate():
            return SampledIdleGate(lambda: "idle", clock=lambda: self.now-origin, include_boundary=True)

        gate, grant = idle_gate(), self.grant()

        def poll(offset):
            self.now = origin + offset
            with patch("tasks_core.timestamp", return_value=stamp(offset)):
                return self.tick(grant, idle_gate=gate, sampled=True, goal_occurrences=True)

        def saved(key):
            with closing(self.service.connect()) as db:
                return goal_receipt(db, self.owner, key)

        self.assertEqual(poll(0), ("idle", None))
        self.assertEqual(self.calls(), [])
        preference = {"project": project, "event_type": GOAL_OCCURRENCES}
        invoke("set-wake-subscription", {**preference, "enabled": "true"}, write=True)
        ready_ticket = invoke("create-task", {
            "project": project, "title": "Take the Ready item first.", "step": "Read it.",
        }, write=True)
        ready = ready_ticket["receipt"].split()[0]
        ready_event = self.service.task_event(self.board.client, ready)["event"]
        for offset in (10, 20):
            self.assertEqual(poll(offset), ("awaiting_idle", ready_event))
        self.assertEqual(poll(30), ("accepted", ready_event))
        self.assertIsNone(saved(review))
        for transition in ("start", "done"):
            invoke("advance-task", {"id": ready, "transition": transition, "note": "Checked."}, write=True, offset=30)

        for offset in (40, 50, 60):
            self.assertEqual(poll(offset), ("awaiting_idle", review))

        def lose_reply(document):
            self.provider.accept(document)
            raise TimeoutError("Fixture lost the accepted Scheduled Review response.")

        self.provider.on_event = lose_reply
        self.assertEqual(poll(70), ("retry", review))
        self.assertEqual((saved(review)["acceptance"], saved(review)["attempts"]), ("pending", 1))

        gate, grant = idle_gate(), self.grant()
        self.provider.on_event = self.provider.accept
        for offset in (80, 90, 100):
            self.assertEqual(poll(offset), ("awaiting_idle", review))
        self.assertEqual(poll(110), ("accepted", review))
        self.assertEqual((saved(review)["acceptance"], saved(review)["attempts"]), ("accepted", 2))
        due = invoke("my-goal-occurrences", {"project": project}, offset=110)["items"]
        self.assertEqual({item["key"] for item in due}, {review, explore})

        for offset in (120, 130, 140):
            self.assertEqual(poll(offset), ("awaiting_idle", explore))
        self.assertEqual(poll(150), ("accepted", explore))
        self.assertEqual(saved(explore)["acceptance"], "accepted")
        self.assertEqual(poll(160), ("idle", None))
        documents = [document for route, document in self.provider.calls if route == "agent-events"]
        ready_doc, review_doc, replay, explore_doc = documents
        self.assertIn(f"/tickets/{ready}", ready_doc["summary"])
        self.assertEqual(review_doc, replay)
        self.assertNotEqual(review_doc["externalEventId"], explore_doc["externalEventId"])
        for document, key, kind in ((review_doc, review, "Scheduled Review"), (explore_doc, explore, "Explore")):
            self.assertIn(f"Taskboard {kind} for {goal}.", document["summary"])
            self.assertIn(key, document["summary"])
            self.assertTrue(document["summary"].endswith(f"{BOARD}/tickets/{goal}"))
            self.assertNotIn("Private goal content", document["summary"])
            self.assertLess(len(document["summary"].encode("utf-16-le")) // 2, 300)
        self.assertEqual(self.outcomes(), [(ready_event, "accepted")])

        done = invoke("complete-goal-occurrence", {
            "id": goal, "occurrence_key": review, "note": "Recorded signed review outcome.",
            "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        }, write=True, offset=170)
        self.assertEqual(done["occurrence_key"], review)
        self.assertEqual([item["key"] for item in invoke("my-goal-occurrences", {"project": project}, offset=170)["items"]],
                         [explore])

    def test_native_goal_wake_rechecks_running_workers_without_hiding_manual_occurrences(self):
        self.baseline(sampled=True)
        instant = "2030-04-01T16:00:00Z"
        origin = datetime.fromisoformat(instant).timestamp()
        self.now = origin
        reads = []
        wake_order = ["review:T-1:2030-04-01", "explore:T-1:2030-04-01"]

        def goal_keys(action, options, field):
            return [item["key"] for item in self.board.invoke(action, options)[field]]

        def sampled_keys():
            return goal_keys("my-inbox-wake", {"scope": "all", "include_occurrences": "true"}, "goal_candidates")

        def manual_keys():
            return goal_keys("my-goal-occurrences", {}, "items")

        def read_status():
            reads.append(self.now - origin)
            if reads[-2:] == [30, 30]:
                self.board.invoke("worker-handoff", {
                    "run": "W-1", "transition": "start", "handle": "fictional-worker",
                }, write=True)
            return "idle"

        gate = SampledIdleGate(read_status, clock=lambda: self.now - origin, include_boundary=True)
        grant = self.grant()

        def poll(offset):
            self.now = origin + offset
            return self.tick(grant, idle_gate=gate, sampled=True, goal_occurrences=True)

        with patch("tasks_core.timestamp", return_value=instant):
            self.board.invoke("set-wake-subscription", {
                "project": PROJECT, "event_type": GOAL_OCCURRENCES, "enabled": "true",
            }, write=True)
            self.board.invoke("save-goal", {"kind": "standing", "summary": "Check the signed sample."}, write=True)
            self.board.invoke("set-goal-review-time", {"id": "T-1", "time": "09:00"}, write=True)
            self.board.invoke("advance-task", {
                "id": "T-1", "transition": "start", "note": "Start the sample.",
            }, write=True)
            event = self.service.task_event(self.board.client, "T-1")["event"]
            self.board.invoke("acknowledge-stalled-cue", {"id": "T-1", "event": str(event)}, write=True)
            self.board.invoke("delegate", {
                "id": "T-1", "worker": self.owner, "role": "build", "brief": "Check the second fixture.",
            }, write=True)
            self.assertEqual(sampled_keys(), wake_order)
            for offset in (0, 10, 20):
                self.assertEqual(poll(offset), ("awaiting_idle", wake_order[0]))

            self.assertEqual(poll(30), ("waiting", None))
            self.assertEqual(sampled_keys(), [])
            self.assertEqual(manual_keys(), wake_order[::-1])
            self.assertEqual(poll(40), ("idle", None))
            self.assertEqual(self.calls(), ["agent", "token"])
            with closing(self.service.connect()) as db:
                self.assertTrue(all(goal_receipt(db, self.owner, key) is None for key in wake_order))

            self.board.invoke("worker-handoff", {
                "run": "W-1", "transition": "stop", "note": "The fixture is stopped.",
            }, write=True)
            self.assertEqual(sampled_keys(), wake_order)
            self.assertEqual(poll(50), ("accepted", wake_order[0]))
            self.assertEqual(self.calls(), ["agent", "token", "agent-events"])

    def test_native_goal_wake_preserves_unsupported_timed_choice(self):
        self.baseline(sampled=True)
        early = "2030-04-01T15:00:00Z"
        due = "2030-04-01T16:00:00Z"
        with patch("tasks_core.timestamp", return_value=early):
            self.board.invoke("save-goal", {
                "kind": "dated", "summary": "Check the dated sample.", "deadline": "2030-04-06",
            }, write=True)
            self.board.invoke("advance-task", {
                "id": "T-1", "transition": "start", "note": "Begin the dated sample.",
            }, write=True)
            self.board.invoke("advance-task", {
                "id": "T-1", "transition": "park", "note": "Review at the timed boundary.", "defer_until": due,
            }, write=True)
        status, stdout, stderr = self.service.shared_cli(
            self.board.client, "wake-subscribe", GOAL_OCCURRENCES, "--project", PROJECT,
        )
        self.assertEqual((status, stderr), (0, ""))
        self.assertIn(GOAL_OCCURRENCES, stdout)
        origin = datetime.fromisoformat(due).timestamp()
        gate = SampledIdleGate(lambda: "idle", clock=lambda: self.now-origin, include_boundary=True)
        self.now = origin
        with patch("tasks_core.timestamp", return_value=due):
            candidates = self.board.invoke("my-inbox-wake", {
                "scope": "all", "include_occurrences": "true",
            })["goal_candidates"]
            self.assertEqual([item["key"].split(":")[0] for item in candidates], ["timed", "explore"])
            grant = self.grant()
            for offset in (0, 10, 20, 30):
                self.now = origin + offset
                self.assertEqual(self.tick(grant, idle_gate=gate, sampled=True, goal_occurrences=True), ("idle", None))
        self.assertEqual(self.calls(), [])

    def test_native_goal_oversize_records_terminal_failure_without_oauth(self):
        with closing(self.service.connect()) as db, write(db):
            db.execute("UPDATE board_settings SET value = ? WHERE key = 'live_url'", (BOARD + "/" + "x" * 2000,))
        self.baseline(sampled=True)
        instant = "2030-04-01T16:00:00Z"
        origin = datetime.fromisoformat(instant).timestamp()
        with patch("tasks_core.timestamp", return_value=instant):
            self.board.invoke("save-goal", {"kind": "standing", "summary": "Check the sample."}, write=True)
            self.board.invoke("set-wake-subscription", {
                "project": PROJECT, "event_type": GOAL_OCCURRENCES, "enabled": "true",
            }, write=True)
            gate = SampledIdleGate(lambda: "idle", clock=lambda: self.now-origin, include_boundary=True)
            self.now = origin
            grant = self.grant()
            key = "explore:T-1:2030-04-01"

            def poll(offset):
                self.now = origin + offset
                return self.tick(grant, idle_gate=gate, sampled=True, goal_occurrences=True)

            for offset in (0, 10, 20):
                self.assertEqual(poll(offset), ("awaiting_idle", key))
            self.assertEqual(poll(30), ("goal_payload_too_long", key))
            self.assertEqual(poll(40), ("idle", None))
        with closing(self.service.connect()) as db:
            receipt = goal_receipt(db, self.owner, key)
            self.assertEqual((receipt["acceptance"], receipt["attempts"]), ("unsendable", 0))
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.outcomes(), [])

    def test_native_goal_opt_out_during_final_idle_does_not_stop_ready_sender(self):
        self.baseline(sampled=True)
        origin = datetime(2030, 4, 1, 16, tzinfo=timezone.utc).timestamp()
        instant = "2030-04-01T16:00:00Z"
        with patch("tasks_core.timestamp", return_value=instant):
            self.board.invoke("save-goal", {"kind": "standing", "summary": "Check the signed sample."}, write=True)
        preference = {"project": PROJECT, "event_type": GOAL_OCCURRENCES}
        self.board.invoke("set-wake-subscription", {**preference, "enabled": "true"}, write=True)
        self.now = origin
        reads = []

        def sample():
            reads.append(self.now-origin)
            if reads[-2:] == [30, 30]:
                self.board.invoke("set-wake-subscription", {**preference, "enabled": "false"}, write=True)
            return "idle"

        gate = SampledIdleGate(sample, clock=lambda: self.now-origin, include_boundary=True)
        grant = self.grant()

        def poll(offset):
            self.now = origin + offset
            with patch("tasks_core.timestamp", return_value=instant):
                return self.tick(grant, idle_gate=gate, sampled=True, goal_occurrences=True)

        key = "explore:T-1:2030-04-01"
        for offset in (0, 10, 20):
            self.assertEqual(poll(offset), ("awaiting_idle", key))
        self.assertEqual(poll(30), ("waiting", None))
        self.assertEqual(self.calls(), ["agent", "token"])
        with closing(self.service.connect()) as db:
            self.assertIsNone(goal_receipt(db, self.owner, key))
        self.assertEqual(poll(40), ("idle", None))
        with patch("tasks_core.timestamp", return_value=instant):
            ready = self.create()["event"]
        self.assertEqual(poll(50), ("accepted", ready))
        self.assertEqual(self.outcomes(), [(ready, "accepted")])

    def test_subscription_removed_during_oauth_stops_before_exchange(self):
        self.baseline()
        event = self.create()["event"]
        self.provider.on_request = lambda: self.subscribe(False)
        self.assertEqual(self.tick(), ("subscription_stopped", None))
        self.assertEqual(self.calls(), ["agent"])
        self.assertEqual(self.outcomes(), [(event, "pending")])
        self.subscribe(True)
        self.assertEqual(self.tick(), ("subscription_stopped", None))
        self.assertEqual(self.calls(), ["agent"])

    def test_rapid_opt_out_and_opt_in_still_stops_the_original_sender(self):
        self.baseline()
        self.create()
        self.subscribe(False)
        self.subscribe(True)
        self.assertEqual(self.tick(), ("subscription_stopped", None))
        self.assertEqual(self.calls(), [])

    def test_pending_grant_or_exchange_stays_stopped_on_restart(self):
        queued = []
        for request_status, exchange_status, calls in (
            ("pending", 200, ["agent"]),
            ("approved", 400, ["agent", "token"]),
        ):
            with self.subTest(request_status=request_status, exchange_status=exchange_status):
                self.state = self.ledger.with_name(f"managed-{exchange_status}.sqlite")
                self.baseline()
                queued.append((self.create()["event"], "pending"))
                self.provider.request_status = request_status
                self.provider.exchange_status = exchange_status
                self.provider.calls.clear()
                self.assertEqual(self.tick(), ("grant_stopped", None))
                self.assertEqual(self.tick(), ("grant_stopped", None))
                self.assertEqual(self.calls(), calls)
                self.assertEqual(self.outcomes(), queued)

    def test_ready_event_rechecked_after_exchange(self):
        self.baseline()
        ready = self.create()

        def start():
            self.board.invoke("advance-task", {"id": ready["task"], "transition": "start",
                                              "note": "Inspect the sample."}, write=True)
        self.provider.on_exchange = start
        self.assertEqual(self.tick(), ("superseded", ready["event"]))
        self.assertEqual(self.calls(), ["agent", "token"])
        self.assertEqual(self.outcomes(), [(ready["event"], "pending")])

    def test_a_second_401_stops_after_one_renewal(self):
        self.baseline()
        event = self.create()["event"]
        self.provider.on_event = lambda _: (401, {}, {})
        grant = self.grant()
        self.assertEqual(self.tick(grant), ("renewal_needed", event))
        self.now += 10
        self.assertEqual(self.tick(grant), ("grant_stopped", None))
        self.assertEqual(self.tick(), ("grant_stopped", None))
        self.assertEqual(self.calls(), ["agent", "token", "agent-events"] * 2)
        self.assertEqual(self.outcomes(), [(event, "pending")])
