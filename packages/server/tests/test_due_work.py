"""Exercise the bundled scheduler against a disposable signed board."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
import json
import os
from threading import Barrier, Event
from unittest.mock import patch

from tasks_storage import write
from taskboard_server import job_host
from taskboard_server.due_work import tick
from taskboard_server.scheduled_work import ScheduledWork
import test_tasks_service as fixture


SETUP = "2030-04-01T17:00:00Z"
DUE = "2030-04-01T17:01:00Z"
RESTART = "2030-04-01T17:12:00Z"


class DueWorkTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.owner, _ = self.board.login(self.board.app(portal_reader=True), "Avery")
        self.database = None if self.postgres_dsn else self.board.database
        self.source = "postgres" if self.postgres_dsn else str(self.database)
        if self.postgres_dsn:
            context = patch.dict(os.environ, TASKS_POSTGRES_DSN=self.board.postgres_dsn)
            context.start()
            self.addCleanup(context.stop)
        self.ledger = self.plan()
        with patch("tasks_core.timestamp", return_value=SETUP):
            self.board.action(self.owner, "save-goal", {"kind": "standing", "summary": "Review the sample."})
            self.board.action(self.owner, "save-goal-schedule", {
                "goal_id": "G-1", "action": "review", "state": "active", "cadence": "interval",
                "time_zone": "UTC", "cadence_hours": 1, "anchor_at": DUE,
            })

    def plan(self):
        path = self.board.scratch / "plan"
        path.write_text(json.dumps(dict(default="watcher", jobs={"schedule": "default"},
                                        ledger=self.source, server=fixture.SERVER, slug="fixture")))
        path.chmod(0o600)
        return job_host.load(path, "watcher").ledger

    def test_server_rejects_different_ledger(self):
        with self.assertRaisesRegex(ValueError, "serving"):
            job_host.load(self.board.scratch / "plan", "server", database=self.board.scratch,
                          raft={"server_id": fixture.SERVER})

    def test_postgres_plan_requires_explicit_connection(self):
        path = self.board.scratch / "plan"
        data = json.loads(path.read_text())
        data["ledger"] = "postgres"
        path.write_text(json.dumps(data))
        with patch.dict(os.environ, TASKS_POSTGRES_DSN=""):
            with self.assertRaisesRegex(ValueError, "TASKS_POSTGRES_DSN"):
                job_host.load(path, "watcher")

    def test_all_jobs_load_on_each_host_with_one_board_and_private_scan_directory(self):
        root = self.board.scratch
        path = root / "plan"
        config = root / "scopes"
        scan = root / "scan"
        scan.mkdir(mode=0o700)
        transfer = (root / "minutes", root / "release.lock")
        scope = dict(project=None, recipient=fixture.SERVER, client="app", secret=str(root / "secret"),
                     goals=True, batches=True, state=str(root / "journal"))
        board = dict(server=fixture.SERVER, slug="fixture", ledger=self.source)
        config.write_text(json.dumps(dict(**board, board_wide=True, scopes=[scope])))
        config.chmod(0o600)
        plan = dict(**board, jobs=dict.fromkeys(job_host.JOBS, "default"), scope_config=str(config),
                    stats_transfer=list(map(str, transfer)))
        env = dict(TASKS_RAFT_SERVER_ID=fixture.SERVER, TASKS_RUNTIME_DIRECTORY_INSTALLATION_ID=fixture.SERVER,
                   TASKS_RUNTIME_ENROLLMENTS=json.dumps([dict(project="T", agent_subject=fixture.SERVER)]),
                   TASKS_RUNTIME_SCAN_DIR=str(scan))
        with patch.dict(os.environ, env):
            for owner in job_host.HOSTS:
                path.write_text(json.dumps(dict(plan, default=owner)))
                options = dict(database=self.database, postgres_dsn=self.board.postgres_dsn,
                               raft={"server_id": fixture.SERVER})
                host = job_host.load(path, owner, **options)
                self.assertEqual(host.selected, set(job_host.JOBS))
                self.assertEqual(host.ledger, self.ledger)
                self.assertEqual(host.transfer, transfer)
                self.assertEqual([scope.state for scope in host.scopes], [root / "journal"])
                if owner == "server":
                    with self.assertRaisesRegex(ValueError, "serving"):
                        job_host.load(path, owner, **dict(options, postgres_dsn="different"))
                if self.postgres_dsn:
                    with patch.dict(os.environ, TASKS_RUNTIME_SCAN_DIR=""):
                        with self.assertRaisesRegex(ValueError, "TASKS_RUNTIME_SCAN_DIR"):
                            job_host.load(path, owner, **options)
        self.assertFalse((root / "journal").exists())

    def test_competing_owners_use_one_lock_and_release_it(self):
        with job_host.ownership(self.ledger):
            with self.assertRaises(BlockingIOError), job_host.ownership(self.plan()):
                self.fail("second owner acquired lock")
        with job_host.ownership(self.plan()):
            tick(self.ledger, DUE)
        self.assertEqual(len(self.reviews()), 1)

    def test_incompatible_checklist_blocks_tick(self):
        with closing(self.board.connect()) as db, write(db):
            db.execute("ALTER TABLE task_steps RENAME TO old_steps")
            db.execute("CREATE TABLE task_steps(task_id INTEGER, position INTEGER, label TEXT, checked INTEGER, "
                       "PRIMARY KEY(position, task_id))")
        with self.assertRaisesRegex(ValueError, "checklist"):
            tick(self.ledger, DUE)
        self.assertEqual(self.reviews(), [])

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
        tick(self.ledger, SETUP)
        tick(self.ledger, DUE, deferrals_only=True)
        self.assertEqual(self.reviews(), [])
        with closing(self.board.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE action = 'unpark'").fetchone()[0], 1)
        with patch("tasks_core.timestamp", return_value=RESTART), patch("tasks_core._collect_operator_stats") as stats:
            tick(self.ledger, RESTART)
            (key, due), = self.reviews()
            self.assertEqual(due, DUE)
            tick(self.ledger, RESTART)
            self.assertEqual(self.reviews(), [(key, DUE)])
            stats.assert_not_called()

    def test_service_issues_review_between_half_hour_operator_ticks(self):
        # A downstream timer last ran at 17:00 and will not run until 17:30.
        # Only the service crosses the 17:01 deadline.
        tick(self.ledger, SETUP)
        stop = Event()

        def issue(*args, **kwargs):
            try:
                tick(*args, **kwargs)
            finally:
                stop.set()

        with patch("tasks_core.timestamp", return_value=DUE):
            work = ScheduledWork(self.ledger, clock=lambda: datetime.fromisoformat(DUE).timestamp(),
                                 issue=issue)
            work.run(stop)
            work.before_delivery()
            (key, due), = self.reviews()
            self.assertEqual(due, DUE)
            self.assertEqual(self.board.action(self.owner, "my-next")["work"]["goal_run"]["key"], key)
        tick(self.ledger, "2030-04-01T17:30:00Z")
        self.assertEqual(self.reviews(), [(key, DUE)])

    def test_competing_full_ticks_issue_one_review_visible_in_signed_inbox(self):
        ready = Barrier(2)

        def run():
            ready.wait(timeout=5)
            tick(self.ledger, DUE)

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
                tick(self.ledger, DUE)
        self.assertEqual(self.reviews(), [])
        tick(self.ledger, RESTART)
        (_, due), = self.reviews()
        self.assertEqual(due, DUE)

    def test_host_switch_preserves_one_signed_review_and_skips_raft_for_schedule(self):
        server = fixture.SERVER
        path = self.board.scratch / "plan"
        for owner, at in (("watcher", SETUP), ("server", DUE), ("watcher", RESTART)):
            path.write_text(json.dumps(dict(default=owner, jobs={"schedule": "default"},
                                            ledger=self.source, server=server, slug="fixture")))
            path.chmod(0o600)
            host = job_host.load(str(path), owner, database=self.database,
                                 postgres_dsn=self.board.postgres_dsn, raft={"server_id": server})

            def issue(*args, **kwargs):
                try:
                    tick(*args, **kwargs)
                finally:
                    host.stop.set()

            work = ScheduledWork(host.ledger, clock=lambda: datetime.fromisoformat(at).timestamp(), issue=issue)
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

    def test_loaded_watcher_rechecks_binding_before_every_write(self):
        host = job_host.load(self.board.scratch / "plan", "watcher")

        def verify(*args, scheduled_work, **kwargs):
            self.assertEqual(scheduled_work._attempt("full", SETUP)["status"], "completed")
            with closing(self.board.connect()) as db, write(db):
                db.execute("DELETE FROM board_settings WHERE key = 'raft_server_id'")
            for mode in ("full", "deferrals"):
                self.assertEqual(scheduled_work._attempt(mode, DUE)["status"], "failed")

        with patch.object(job_host.service, "serve", side_effect=verify) as serve:
            host.run()
            serve.assert_called_once()
        self.assertEqual(self.reviews(), [])

    def test_watcher_rejects_wrong_or_missing_pin_before_due_review(self):
        path = self.board.scratch / "plan"
        with (patch("tasks_core.timestamp", return_value=DUE),
              patch.object(job_host.service, "_verify_raft_server") as verify):
            for server in ("00000000-0000-4000-8000-000000000001", fixture.SERVER):
                if server == fixture.SERVER:
                    with closing(self.board.connect()) as db, write(db):
                        db.execute("DELETE FROM board_settings WHERE key = 'raft_server_id'")
                path.write_text(json.dumps(dict(default="watcher", jobs={"schedule": "default"},
                                                ledger=self.source, server=server, slug="fixture")))
                path.chmod(0o600)
                with self.assertRaisesRegex(ValueError, "fixed Raft board"):
                    job_host.load(path, "watcher")
                self.assertEqual(self.reviews(), [])
                verify.assert_not_called()
