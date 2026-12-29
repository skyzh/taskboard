"""Bound the work of sender reads on boards dominated by another owner's history."""

from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

import tasks_core as ledger
from postgres_fixture import disposable_schema
from tasks_queries import BoardQueries
from tasks_service import prepare, prepare_postgres
from tasks_storage import Postgres, write


class SenderPollQueriesTest(unittest.TestCase):
    postgres_dsn = None

    def test_unrelated_tasks_do_not_require_current_state_for_every_ticket(self):
        base = "https://example.test/tasks"
        if self.postgres_dsn:
            dsn = disposable_schema(self.postgres_dsn, self.addCleanup)
            prepare_postgres(dsn, base, None, initial_project=("T", "Fixture tasks"))
            db = self.enterContext(closing(Postgres(dsn)))
        else:
            path = Path(self.enterContext(TemporaryDirectory())) / "board.sqlite"
            prepare(path, base, None, initial_project=("T", "Fixture tasks"))
            db = self.enterContext(closing(sqlite3.connect(path)))
            db.row_factory = sqlite3.Row
        board = BoardQueries(db, base, principal="Avery")
        now = "2030-04-01T19:00:00Z"
        with write(db):
            for i in range(1, 1003):
                db.execute(
                    "INSERT INTO tasks (id, title, dri, brief, project_prefix, project_number) VALUES (?, 'Item', ?, '', 'T', ?)",
                    (i, "Avery" if i <= 2 else "Blake", i),
                )
            db.execute("""
                INSERT INTO events (task_id, action, actor, at, state, note, links)
                SELECT id, 'add', dri, ?, 'ready', 'Check.', '[]' FROM tasks
            """, (now,))
            event = ledger.record(db, 2, "assign-human", "Avery", "human_review", "Approve?", "Sam", [])
            db.execute("INSERT INTO decision_reminders VALUES (?, ?)", (event, now))
        if self.postgres_dsn:
            db.execute("ANALYZE tasks, events")
        else:
            db.execute("ANALYZE")

        # Count SQLite VM instructions instead of timing a busy test runner.
        # A full current-state projection per poll exceeded 140,000 steps here.
        # Allow headroom for planner differences above the ~13,000-step scoped reads.
        ticks = []
        if not self.postgres_dsn:
            db.set_progress_handler(lambda: ticks.append(1), 100)
        asks = board.requested_asks("Avery", project=None, today=now[:10], now=now, due_only=True)
        cues = board.virtual_ticket_cues("Avery", project=None, now=now, limit=1)
        if not self.postgres_dsn:
            db.set_progress_handler(None, 0)
            self.assertLess(len(ticks) * 100, 50_000)
        self.assertEqual([ask["ticket"] for ask in asks], ["T-2"])
        self.assertEqual([cue["ticket"] for cue in cues], ["T-1"])
