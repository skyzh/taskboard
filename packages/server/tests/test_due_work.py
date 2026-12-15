"""Exercise the bundled scheduler against a disposable signed SQLite board."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
import json
from threading import Barrier, Event
from unittest import TestCase
from unittest.mock import patch

from taskboard_server import job_host
from taskboard_server.due_work import tick
from taskboard_server.scheduled_work import ScheduledWork
import test_tasks_service as fixture


SETUP = "2030-04-01T17:00:00Z"
DUE = "2030-04-01T17:01:00Z"
RESTART = "2030-04-01T17:12:00Z"


class DueWorkTest(TestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest()
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.owner, _ = self.board.login(self.board.app(portal_reader=True), "Avery")
        with patch("tasks_core.timestamp", return_value=SETUP):
            self.board.action(self.owner, "save-goal", {"kind": "standing", "summary": "Review the sample."})
            self.board.action(self.owner, "save-goal-schedule", {
                "goal_id": "G-1", "action": "review", "state": "active", "cadence": "interval",
                "time_zone": "UTC", "cadence_hours": 1, "anchor_at": DUE,
            })

    def reviews(self):
        with closing(self.board.connect()) as db:
            return [tuple(row) for row in db.execute(
                "SELECT key, due_at FROM goal_outcome_runs WHERE goal_id = 'G-1' AND action = 'review'"
            )]

    def test_deferrals_release_tickets_but_only_full_tick_issues_review_after_restart(self):
        with patch("tasks_core.timestamp", return_value=SETUP):
            ticket = self.board.action(self.owner, "create-task", {
                "title": "Wait for the scheduled check", "step": "Check the result.",
            })["receipt"].split()[0]
            self.board.action(self.owner, "advance-task", {
                "id": ticket, "transition": "park", "note": "Check at the agreed time.", "defer_until": DUE,
            })
        tick(self.board.database, SETUP)
        tick(self.board.database, DUE, deferrals_only=True)
        self.assertEqual(self.reviews(), [])
        with closing(self.board.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE action = 'unpark'").fetchone()[0], 1)
        with patch("tasks_core.timestamp", return_value=RESTART), patch("tasks_core._collect_operator_stats") as stats:
            tick(self.board.database, RESTART)
            (key, due), = self.reviews()
            self.assertEqual(due, DUE)
            tick(self.board.database, RESTART)
            self.assertEqual(self.reviews(), [(key, DUE)])
            stats.assert_not_called()

    def test_service_issues_review_between_half_hour_operator_ticks(self):
        # A downstream timer last ran at 17:00 and will not run until 17:30.
        # Only the service crosses the 17:01 deadline.
        tick(self.board.database, SETUP)
        stop = Event()

        def issue(*args, **kwargs):
            try:
                tick(*args, **kwargs)
            finally:
                stop.set()

        with patch("tasks_core.timestamp", return_value=DUE):
            work = ScheduledWork(self.board.database, clock=lambda: datetime.fromisoformat(DUE).timestamp(),
                                 issue=issue)
            work.run(stop)
            work.before_delivery()
            (key, due), = self.reviews()
            self.assertEqual(due, DUE)
            self.assertEqual(self.board.action(self.owner, "my-next")["work"]["goal_run"]["key"], key)
        tick(self.board.database, "2030-04-01T17:30:00Z")
        self.assertEqual(self.reviews(), [(key, DUE)])

    def test_competing_full_ticks_issue_one_review_visible_in_signed_inbox(self):
        ready = Barrier(2)

        def run():
            ready.wait(timeout=5)
            tick(self.board.database, DUE)

        with patch("tasks_core.timestamp", return_value=DUE):
            with ThreadPoolExecutor(max_workers=2) as workers:
                first, second = workers.submit(run), workers.submit(run)
                first.result()
                second.result()
            (key, due), = self.reviews()
            self.assertEqual(due, DUE)
            inbox = self.board.action(self.owner, "my-next")
            self.assertEqual(inbox["work"]["goal_run"]["key"], key)

    def test_failed_full_tick_rolls_back_and_next_tick_catches_up(self):
        with patch("tasks_core.rollouts.sweep", side_effect=RuntimeError("fixture failure")):
            with self.assertRaisesRegex(RuntimeError, "fixture failure"):
                tick(self.board.database, DUE)
        self.assertEqual(self.reviews(), [])
        tick(self.board.database, RESTART)
        (_, due), = self.reviews()
        self.assertEqual(due, DUE)

    def test_host_switch_preserves_one_signed_review_and_skips_raft_for_schedule(self):
        server = fixture.SERVER
        path = self.board.scratch / "plan"
        ledger = self.board.database
        for owner, at in (("watcher", SETUP), ("server", DUE), ("watcher", RESTART)):
            path.write_text(json.dumps(dict(default=owner, jobs={"schedule": "default"},
                                            ledger=str(ledger), server=server, slug="fixture")))
            path.chmod(0o600)
            host = job_host.load(str(path), owner, database=ledger, raft={"server_id": server})

            def issue(*args, **kwargs):
                try:
                    tick(*args, **kwargs)
                finally:
                    host.stop.set()

            work = ScheduledWork(ledger, clock=lambda: datetime.fromisoformat(at).timestamp(), issue=issue)
            with (patch("tasks_core.timestamp", return_value=at),
                  patch.object(job_host, "ScheduledWork", return_value=work),
                  patch.object(job_host.service, "_verify_raft_server") as verify):
                host.run()
                verify.assert_not_called()
                self.assertEqual(work.snapshot()["full"]["status"], "completed")
                if at != SETUP:
                    (key, due), = self.reviews()
                    self.assertEqual(due, DUE)
                    self.assertEqual(self.board.action(self.owner, "my-next")["work"]["goal_run"]["key"], key)

    def test_watcher_rejects_wrong_or_missing_pin_before_due_review(self):
        path = self.board.scratch / "plan"
        with (patch("tasks_core.timestamp", return_value=DUE),
              patch.object(job_host.service, "_verify_raft_server") as verify):
            for server in ("00000000-0000-4000-8000-000000000001", fixture.SERVER):
                if server == fixture.SERVER:
                    with closing(self.board.connect()) as db, db:
                        db.execute("DELETE FROM board_settings WHERE key = 'raft_server_id'")
                path.write_text(json.dumps(dict(default="watcher", jobs={"schedule": "default"},
                                                ledger=str(self.board.database), server=server, slug="fixture")))
                path.chmod(0o600)
                with self.assertRaisesRegex(ValueError, "fixed Raft board"):
                    job_host.load(path, "watcher")
                self.assertEqual(self.reviews(), [])
                verify.assert_not_called()
