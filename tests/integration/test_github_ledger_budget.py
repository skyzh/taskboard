"""Shared GitHub allowance across independent readers and process restarts."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import test_tasks_service as fixture
from tasks_github import RefreshDeferred, _send, github_request
from tasks_github_auth import GitHubRequestBudgetDeferred, LedgerGitHubRequestBudget, shared_github_rest_budget
from tasks_storage import write


class LedgerBudgetTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.board.app()
        self.now = 1000.25

    def connect(self):
        return closing(self.board.connect())

    def service(self):
        return LedgerGitHubRequestBudget(self.connect, clock=lambda: self.now)

    def test_competing_services_expiry_and_restart(self):
        with self.connect() as db, write(db):
            for lane, attempts in (("events", 479), ("deploy", 519)):
                for _ in range(attempts):
                    db.execute("INSERT INTO github_rest_attempts VALUES (?, ?, 0)", (self.now, lane))
        gate = Barrier(2)

        def request(lane):
            budget = self.service()
            gate.wait(timeout=10)
            try:
                budget.reserve(lane, authenticated=True)
            except GitHubRequestBudgetDeferred as error:
                return error.reason, error.retry_at
            return "admitted", None

        with ThreadPoolExecutor(max_workers=2) as pool:
            for lane in ("events", "deploy"):
                self.assertCountEqual(list(pool.map(request, [lane, lane])), [
                    ("admitted", None), ("github_shared_budget_exhausted", 4601),
                ])
        self.now = 4600.249999
        with self.assertRaisesRegex(GitHubRequestBudgetDeferred, "github_shared_budget_exhausted"):
            self.service().reserve("deploy", authenticated=False)
        self.now = 4600.25
        self.service().reserve("events", authenticated=True)
        with self.connect() as db:
            rows = db.execute("SELECT * FROM github_rest_attempts").fetchall()
            self.assertEqual([tuple(row) for row in rows], [(self.now, "events", 1)])

    def test_enabled_events_reader_commits_even_if_transport_fails(self):
        home = self.board.scratch
        marker = home / ".local/state/taskboard/github-rest-budget.enabled"
        marker.parent.mkdir(parents=True)
        with patch.object(Path, "home", return_value=home), patch("tasks_github.build_opener") as opener:
            self.assertIsNone(shared_github_rest_budget(connection=self.connect))
            marker.touch(mode=0o600)
            opener.return_value.open.side_effect = TimeoutError
            with self.assertRaises(TimeoutError):
                _send(github_request("/rate_limit"), connection=self.connect)
            with self.connect() as db, write(db):
                rows = db.execute("SELECT lane, authenticated FROM github_rest_attempts").fetchall()
                self.assertEqual([tuple(row) for row in rows], [("events", 0)])
                with self.assertRaisesRegex(RefreshDeferred, "github_shared_budget_unavailable"):
                    _send(github_request("/rate_limit"), connection=lambda: nullcontext(db))
                self.assertTrue(db.in_transaction)
            opener.return_value.open.assert_called_once()
            self.assertFalse(marker.with_suffix(".sqlite3").exists())

    def test_single_host_reuses_an_idle_connection(self):
        with self.connect() as db:
            budget = LedgerGitHubRequestBudget(lambda: nullcontext(db), clock=lambda: self.now)
            budget.reserve("deploy", authenticated=True)
            budget.reserve("events", authenticated=False)
            self.assertFalse(db.in_transaction)
            self.assertEqual(db.execute("SELECT count(*) FROM github_rest_attempts").fetchone()[0], 2)
        with self.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM github_rest_attempts").fetchone()[0], 2)
