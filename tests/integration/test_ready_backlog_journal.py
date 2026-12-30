"""Two senders sharing one exact Ready backlog episode and its retry deadline."""

from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock

from taskboard_server import ready_backlog_state as backlog
from taskboard_server.ready_backlog_delivery import ReadyBacklogDelivery
from taskboard_server.sender_journal import Journal, scope_key
from taskboard_server.sender_schedule import ScopeSchedule, SenderSchedule
import tasks_core as ledger
from tasks_storage import write
import test_tasks_service as fixture


class HostedBacklogTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.board.doCleanups)
        self.board.setUp()
        app = self.board.app(portal_reader=True)
        _, self.owner = self.board.login(app, "Avery")
        self.saved = {
            "board": fixture.ORIGIN + fixture.BASE, "server": "fixture",
            "owner": self.owner, "recipient": "test-agent",
        }
        self.scope = scope_key(self.saved, None)
        self.now = 1_900_000_000.25
        with closing(self.board.connect()) as db:
            Journal(db, self.scope).initialize(("board", self.saved["board"], "fixture", "test-agent",
                                                self.owner, "test-app", 1), 0, -2, None)

    def document(self, episode):
        return ReadyBacklogDelivery.document(self.saved, "T", episode)

    def test_backlog_timing_survives_import_and_never_transfers_to_another_episode(self):
        at = "2030-03-17T17:00:00.125Z"
        with closing(sqlite3.connect(":memory:")) as source, closing(self.board.connect()) as db:
            backlog.initialize(source)
            backlog.observe(source, "T", True, make_document=self.document)
            self.assertTrue(backlog.accept(source, "T", 1, receipt=(self.owner, at)))
            with write(db):
                backlog.import_in_transaction(db, self.scope, source)
            state = Journal(db, self.scope)
            self.assertEqual(backlog.snapshot(state, self.saved)[0]["accepted_at"], at)
            backlog.observe(state, "T", False, make_document=self.document)
            backlog.observe(state, "T", True, make_document=self.document)
            self.assertFalse(backlog.accept(state, "T", 1, receipt=(self.owner, at)))
            self.assertEqual(backlog.snapshot(state, self.saved), [
                dict(project="T", episode=2, accepted=False, accepted_at=None, active=True)])
            later = "2030-03-17T17:05:00Z"
            self.assertTrue(backlog.accept(state, "T", 2, receipt=(self.owner, later)))
            self.assertEqual(backlog.snapshot(state, self.saved)[0]["accepted_at"], later)
            backlog.observe(state, "T", False, make_document=self.document)
            backlog.observe(state, "T", True, make_document=self.document)
            self.assertTrue(backlog.accept(state, "T", 3))
            self.assertIsNone(backlog.snapshot(state, self.saved)[0]["accepted_at"])

    def test_racing_services_submit_once_outside_transaction_and_keep_retry_bytes(self):
        with closing(self.board.connect()) as db, write(db):
            ledger.create_task_record(db, Namespace(title="Example task", dri=self.owner, brief="", project="T",
                                                     by=self.owner, step="Verify."),
                                      [], state="ready", at="2030-01-02T03:04:06Z")
        gate = Barrier(2)

        def send(_):
            with closing(self.board.connect()) as db:
                documents = []
                grant = Mock()

                def token(*, preflight):
                    preflight()
                    self.assertFalse(db.in_transaction)
                    gate.wait(timeout=10)
                    return "test-grant"

                def transport(request, *, isolated_retry):
                    self.assertFalse(db.in_transaction)
                    self.assertTrue(isolated_retry)
                    documents.append(request.data)
                    raise OSError("No receipt")

                grant.token.side_effect = token
                grant.event_transport.side_effect = transport
                sender = SimpleNamespace(
                    db=db, state=Journal(db, self.scope), scope=SimpleNamespace(board_wide=True), grant=grant,
                    clock=lambda: self.now, stop_requested=lambda: False, app_delivery="inbox",
                    paused_project=lambda: None, _check_subscription=Mock(), _check_history=Mock(),
                    _check_app_delivery_pause=Mock(),
                )
                delivery = ReadyBacklogDelivery(sender, lambda *_: {
                    "ready_backlog_enabled": True, "ready_backlog_threshold": 0,
                })
                delivery.tick(self.saved)
                return documents

        with ThreadPoolExecutor(2) as workers:
            self.assertEqual([body for result in workers.map(send, range(2)) for body in result], [self.document(1)])

        with closing(self.board.connect()) as db:
            state = Journal(db, self.scope)
            row = backlog.read(state, "T")
            self.assertEqual(row.document, self.document(1))
            self.assertTrue(row.retry_at > self.now)
            self.assertFalse(backlog.pending(Journal(db, "another-recipient")))
            self.assertFalse(backlog.claim(state, row, self.now, self.now + 90))
            deadline = row.retry_at + 10
            self.assertTrue(backlog.claim(state, row, row.retry_at, deadline))
            self.assertFalse(backlog.retry(state, "T", 1, deadline + 90, expected=row.retry_at))
            self.assertFalse(backlog.accept(state, "T", 1, expected=row.retry_at))
            self.assertTrue(backlog.accept(state, "T", 1, expected=deadline))
            self.assertFalse(backlog.pending(state))
            self.assertFalse(backlog.claim(state, row, deadline, deadline + 10))
            backlog.observe(state, "T", False, make_document=self.document)
            fresh = backlog.observe(state, "T", True, make_document=self.document)
            self.assertEqual(fresh.document, self.document(2))
            self.assertFalse(backlog.accept(state, "T", 1, expected=deadline))

    def test_import_preserves_identity_and_scheduler_reads_pending_and_recovery(self):
        with closing(sqlite3.connect(":memory:")) as source, closing(self.board.connect()) as db:
            backlog.initialize(source)
            backlog.observe(source, "T", True, make_document=self.document)
            backlog.retry(source, "T", 1, self.now + 80)
            with source:
                source.execute("UPDATE ready_backlog_episodes SET document = ?", (self.document(2),))
            with self.assertRaisesRegex(ValueError, "episode"), write(db):
                backlog.import_in_transaction(db, self.scope, source)
            with source:
                source.execute("UPDATE ready_backlog_episodes SET document = ?", (self.document(1),))
            with write(db):
                self.assertEqual(backlog.import_in_transaction(db, self.scope, source), 1)
            state = Journal(db, self.scope)
            self.assertEqual(backlog.read(state, "T"), backlog.read(source, "T"))
            sender = SimpleNamespace(state=state, recovery_profile="balanced", clock=lambda: self.now)
            plan = ScopeSchedule(SenderSchedule(10, clock=lambda: 0), self.owner)
            plan.previous = ("settled",)
            plan.observe(sender, "idle", {"pending": False, "retry_at": 0})
            self.assertIsNone(plan.previous)
            backlog.observe(state, "T", False, make_document=self.document)
            plan.previous = ("settled",)
            plan.observe(sender, "idle", {"pending": False, "retry_at": 0})
            self.assertEqual(plan.previous, ("settled",))
            with write(db), self.assertRaisesRegex(ValueError, "Commit"):
                backlog.claim(state, backlog.read(state, "T"), self.now, self.now + 10)
