"""Operator-selected offline sources and atomic sender handover."""
from contextlib import closing
from types import SimpleNamespace
import sqlite3
import test_tasks_service as fixture
from taskboard_server import managed_ready_service as service, sender_journal, worker_import
from tasks_github_auth import SharedGitHubRequestBudget, LedgerGitHubRequestBudget, GitHubRequestBudgetDeferred
from tasks_storage import write


class WorkerImportTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.board.app()
        self.db = self.enterContext(closing(self.board.connect()))
        self.path = self.board.scratch / "selected.sqlite"
        self.path.touch(mode=0o600)

    def test_import_once_preserves_expiry_and_original(self):
        old = SharedGitHubRequestBudget(self.path, clock=lambda: 1000.125)
        for _ in range(480):
            old.reserve("events", authenticated=True)
        original = self.path.read_bytes()
        self.assertEqual(worker_import.import_worker(self.db, self.path, "budget"), 480)
        new = LedgerGitHubRequestBudget(lambda: closing(self.board.connect()), clock=lambda: 4600.1)
        with self.assertRaises(GitHubRequestBudgetDeferred) as error:
            new.reserve("events", authenticated=True)
        self.assertEqual(error.exception.retry_at, 4601)
        new.clock = lambda: 4600.125
        new.reserve("events", authenticated=True)
        self.assertEqual(worker_import.import_worker(self.db, self.path, "budget"), 0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM github_rest_attempts").fetchone()[0], 1)
        self.assertEqual(self.path.read_bytes(), original)
        old.reserve("deploy", authenticated=False)
        with self.assertRaisesRegex(ValueError, "different worker"):
            worker_import.import_worker(self.db, self.path, "budget")

    def test_scan_source_must_be_private_and_destination_empty(self):
        with closing(sqlite3.connect(self.path)) as old, old:
            old.execute("CREATE TABLE scans (server TEXT PRIMARY KEY, slot TEXT NOT NULL)")
            old.execute("INSERT INTO scans VALUES ('server', '2026-12-29T12:00:00Z')")
        self.path.chmod(0o666)
        with self.assertRaisesRegex(ValueError, "private"):
            worker_import.import_worker(self.db, self.path, "scans")
        self.path.chmod(0o600)
        with write(self.db):
            self.db.execute("INSERT INTO directory_scan_claims VALUES ('other', '2026-12-29T12:00:00Z')")
        with self.assertRaisesRegex(ValueError, "active"):
            worker_import.import_worker(self.db, self.path, "scans")
        with write(self.db):
            self.db.execute("DELETE FROM directory_scan_claims")
        self.assertEqual(worker_import.import_worker(self.db, self.path, "scans"), 1)
        self.assertEqual(worker_import.import_worker(self.db, self.path, "scans"), 0)

    def test_handover_is_atomic_and_replays_once(self):
        binding = ("anchor", "https://board.example", "server", "recipient", "owner", "app", 1)
        saved = dict(board=binding[1], server=binding[2], recipient=binding[3])
        journals = {}
        for project, marker in service.SAMPLED_STATE_BY_PROJECT.items():
            journal = sender_journal.Journal(self.db, sender_journal.scope_key(saved, project))
            journal.initialize(binding, 17 + marker, marker, project)
            journals[project] = journal
        state = journals["T"]
        original = journals["TINYLLM"]
        enrolled = SimpleNamespace(project="T", retiring=(("TINYLLM", None),))
        with write(self.db):
            row = original._sender()
            row["attempt_event"] = 19
            original._save(row)
        with self.assertRaisesRegex(ValueError, "pending"):
            service._join_board_wide(self.db, state, enrolled, state.sender(), None)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sender_handover").fetchone()[0], 0)
        with write(self.db):
            row["attempt_event"] = None
            original._save(row)
        for _ in range(2):
            service._join_board_wide(self.db, state, enrolled, state.sender(), None)
        self.assertEqual(original.sender()["stopped"], "subscription_stopped")
        self.assertEqual([tuple(r) for r in self.db.execute(
            "SELECT project, through_event FROM sender_handover ORDER BY project"
        )], [("T", 17), ("TINYLLM", 16)])
