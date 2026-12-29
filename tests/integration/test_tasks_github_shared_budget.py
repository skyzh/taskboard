"""Verify shared rolling GitHub request admission on a private disposable ledger."""

from concurrent.futures import ProcessPoolExecutor
from contextlib import closing, nullcontext
from multiprocessing import get_context
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import tasks_github_auth as auth
from tasks_storage import Postgres, write


def _attempt(target):
    if isinstance(target, Path):
        budget = auth.SharedGitHubRequestBudget(target, clock=lambda: 1000)
    else:
        budget = auth.LedgerGitHubRequestBudget(lambda: closing(Postgres(target)), clock=lambda: 1000)
    try:
        budget.reserve("deploy", authenticated=True)
    except auth.GitHubRequestBudgetDeferred as error:
        return error.reason
    return "admitted"


class SharedGitHubRequestBudgetTest(unittest.TestCase):
    postgres_dsn = None

    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.home / ".local/state/taskboard/github-rest-budget.sqlite3"
        self.path.parent.mkdir(mode=0o700, parents=True)
        self.now = 1000.25
        self.budget = auth.SharedGitHubRequestBudget(self.path, clock=lambda: self.now)

    def activate(self):
        if self.postgres_dsn:
            import test_tasks_service as fixture

            self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
            self.addCleanup(self.board.doCleanups)
            self.board.setUp()
            self.board.app()
            self.budget = auth.LedgerGitHubRequestBudget(self.connection, clock=lambda: self.now)
        else:
            self.path.touch(mode=0o600)

    def connection(self):
        return closing(self.board.connect() if self.postgres_dsn else sqlite3.connect(self.path))

    def rows(self):
        with self.connection() as db:
            return [tuple(row) for row in db.execute("SELECT * FROM github_rest_attempts")]

    def deny(self, lane, *, reason, retry_at=None):
        with self.assertRaises(auth.GitHubRequestBudgetDeferred) as raised:
            self.budget.reserve(lane, authenticated=False)
        self.assertEqual((raised.exception.reason, raised.exception.retry_at), (reason, retry_at))

    def test_service_home_enablement_is_independent_of_ledger_presence(self):
        with patch.object(Path, "home", return_value=self.home):
            self.assertIsNone(auth.shared_github_rest_budget())
            self.assertFalse(self.path.exists())
            self.path.touch(mode=0o600)
            self.assertIsNone(auth.shared_github_rest_budget())
            marker = self.path.with_suffix(".enabled")
            marker.touch(mode=0o600)
            self.assertEqual(auth.shared_github_rest_budget().path, self.path)
            self.path.unlink()
            with self.assertRaisesRegex(auth.GitHubRequestBudgetDeferred, "github_shared_budget_unavailable"):
                auth.shared_github_rest_budget().reserve("deploy", authenticated=True)
            marker.chmod(0o644)
            with self.assertRaisesRegex(auth.GitHubRequestBudgetDeferred, "github_shared_budget_unavailable"):
                auth.shared_github_rest_budget()
        self.assertFalse(self.path.exists())

    def test_counts_both_authentication_modes_and_expires_exactly_after_an_hour(self):
        self.activate()
        for number in range(480):
            self.budget.reserve("events", authenticated=bool(number % 2))
        self.deny("events", reason="github_shared_budget_exhausted", retry_at=4601)
        for number in range(520):
            self.budget.reserve("deploy", authenticated=bool(number % 2))
        self.assertEqual(len(self.rows()), 1000)
        self.assertEqual({(lane, mode) for _, lane, mode in self.rows()},
                         {("deploy", 0), ("deploy", 1), ("events", 0), ("events", 1)})
        self.now = 4600.249999
        self.deny("deploy", reason="github_shared_budget_exhausted", retry_at=4601)
        self.now = 4600.25
        self.budget.reserve("events", authenticated=True)
        self.assertEqual(self.rows(), [(4600.25, "events", 1)])

    def test_exhaustion_waits_for_both_combined_and_events_capacity(self):
        self.activate()
        for _ in range(520):
            self.budget.reserve("deploy", authenticated=True)
        self.now += 60
        for _ in range(480):
            self.budget.reserve("events", authenticated=True)
        self.deny("events", reason="github_shared_budget_exhausted", retry_at=4661)
        self.deny("deploy", reason="github_shared_budget_exhausted", retry_at=4601)

    def test_refuses_to_initialize_or_change_a_corrupt_or_unrelated_file(self):
        self.activate()
        if self.postgres_dsn:
            with self.connection() as db, write(db):
                db.execute("ALTER TABLE github_rest_attempts RENAME TO unrelated")
            self.deny("deploy", reason="github_shared_budget_unavailable")
            with self.connection() as db:
                self.assertIsNone(db.execute("SELECT to_regclass('github_rest_attempts')").fetchone()[0])
                self.assertEqual(db.execute("SELECT COUNT(*) FROM unrelated").fetchone()[0], 0)
            return
        self.path.write_bytes(b"disposable input that is not SQLite")
        self.deny("deploy", reason="github_shared_budget_unavailable")
        self.assertEqual(self.path.read_bytes(), b"disposable input that is not SQLite")

        self.path.unlink()
        self.activate()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE unrelated (sample TEXT)")
        self.deny("events", reason="github_shared_budget_unavailable")
        with closing(sqlite3.connect(self.path)) as db:
            tables = db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        self.assertEqual(tables, [("unrelated",)])

    def test_refuses_unsafe_permissions_links_or_a_busy_writer(self):
        self.activate()
        if self.postgres_dsn:
            self.budget.reserve("deploy", authenticated=True)
            with self.connection() as lock, write(lock), self.connection() as peer:
                peer.execute("SET lock_timeout = '100ms'")
                self.budget = auth.LedgerGitHubRequestBudget(lambda: nullcontext(peer), clock=lambda: self.now)
                self.deny("events", reason="github_shared_budget_unavailable")
            self.assertEqual(self.rows(), [(1000.25, "deploy", 1)])
            return
        self.path.chmod(0o640)
        self.deny("deploy", reason="github_shared_budget_unavailable")
        self.path.chmod(0o400)
        self.deny("deploy", reason="github_shared_budget_unavailable")
        self.path.chmod(0o600)

        original = self.path.with_suffix(".fixture")
        self.path.rename(original)
        self.path.symlink_to(original)
        self.deny("deploy", reason="github_shared_budget_unavailable")
        self.path.unlink()
        os.link(original, self.path)
        self.deny("events", reason="github_shared_budget_unavailable")
        original.unlink()
        self.budget.reserve("deploy", authenticated=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            with patch.object(auth, "_BUSY_TIMEOUT", 0):
                self.deny("events", reason="github_shared_budget_unavailable")
        self.assertEqual(self.rows(), [(1000.25, "deploy", 1)])

    def test_separate_processes_cannot_share_the_last_permit(self):
        self.activate()
        self.budget.reserve("deploy", authenticated=True)
        with self.connection() as db, write(db):
            for _ in range(998):
                db.execute("INSERT INTO github_rest_attempts VALUES (?, 'deploy', 0)", (1000,))
        target = self.board.postgres_dsn if self.postgres_dsn else self.path
        with ProcessPoolExecutor(max_workers=4, mp_context=get_context("spawn")) as workers:
            results = list(workers.map(_attempt, [target] * 4))
        self.assertEqual(results.count("admitted"), 1)
        self.assertEqual(results.count("github_shared_budget_exhausted"), 3)
        self.assertEqual(len(self.rows()), 1000)
