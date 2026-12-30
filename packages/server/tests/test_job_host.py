"""Exercise both job hosts without contacting Raft or starting a listener."""

from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import MagicMock, patch

import tasks_service
import test_tasks_service as fixture
from postgres_fixture import disposable_schema
from tasks_storage import ScheduleBoard, open_job_ledger, write
from taskboard_server import job_host as jobs
from taskboard_server import managed_ready_operator


SERVER = "12345678-1234-4123-8123-123456789abc"
RAFT = {"server_id": SERVER, "client_id": "app", "client_secret": "fixture"}


class JobHostTest(fixture.BackendTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.path = self.root / "plan"
        self.database = self.root / "board" if not self.postgres_dsn else None
        self.dsn = disposable_schema(self.postgres_dsn, self.addCleanup) if self.postgres_dsn else None
        self.board = ScheduleBoard(self.path, self.dsn) if self.dsn else self.database
        if self.dsn:
            tasks_service.prepare_postgres(self.dsn, "https://fixture.invalid/", SERVER, initial_project=("T", "Test"))
        else:
            tasks_service.prepare(self.database, "https://fixture.invalid/", SERVER, legacy_preview=True)
        self.plan = dict(ledger="postgres" if self.dsn else str(self.board), server=SERVER, slug="test",
                         default="server", jobs={"schedule": "default"})
        self.write()
        env = patch.dict(os.environ, {
            "TASKS_RAFT_SERVER_ID": SERVER, "TASKS_RUNTIME_DIRECTORY_INSTALLATION_ID": SERVER,
            "TASKS_RUNTIME_ENROLLMENTS": json.dumps([dict(project="T", agent_subject=SERVER)]),
        }, clear=True)
        self.enterContext(env)
        if self.dsn:
            os.environ.update(TASKS_POSTGRES_DSN=self.dsn, TASKS_RUNTIME_SCAN_DIR=str(self.root))

    def write(self):
        self.path.write_text(json.dumps(self.plan))
        self.path.chmod(0o600)

    def load(self, host="server"):
        return jobs.load(self.path, host, database=self.database, postgres_dsn=self.dsn, raft=RAFT)

    def all_jobs(self):
        config = self.root / "config"
        scope = dict(project=None, recipient=SERVER, client="app", secret=str(self.root / "secret"),
                     goals=True, batches=True, state=str(self.root / "journal"))
        config.write_text(json.dumps(dict(ledger=self.plan["ledger"], server=SERVER, slug="test",
                                          board_wide=True, scopes=[scope])))
        config.chmod(0o600)
        self.plan.update(jobs=dict.fromkeys(jobs.JOBS, "default"), scope_config=str(config),
                         stats_transfer=[str(self.root / name) for name in ("assignment", "lock")])
        self.write()

    def test_same_service_for_both_defaults_and_independent_overrides(self):
        self.all_jobs()
        for host in jobs.HOSTS:
            self.plan["default"] = host
            self.write()
            with patch.object(jobs.service, "serve") as serve:
                self.load(host).run()
                args, options = serve.call_args
                self.assertEqual(args[2:5], (self.board, SERVER, "test"))
                self.assertEqual(args[5][0].recipient, SERVER)
                self.assertIs(options["stats"].func, jobs.sender_stats.run)
                self.assertEqual(options["stats"].keywords["serving"], host == "server")
                self.assertIs(options["state_factory"], jobs.sender_journal.state_factory)
                self.assertIs(options["initialize_state"], jobs.sender_journal.initialize_state)
                self.assertEqual(options["scheduled_work"].ledger, self.board)
                self.assertIs(options["extensions"].runtime, options["runtime"])
        self.assertIsNone(self.load())
        for job in jobs.JOBS:
            self.plan["jobs"][job] = "server"
            self.write()
            self.assertEqual(self.load().selected, {job})
            self.assertEqual(self.load("watcher").selected, set(jobs.JOBS) - {job})
            self.plan["jobs"][job] = "default"

    def test_reject_malformed_private_plan_and_wrong_board(self):
        for mapping in ({}, {"schedule": "both"}, {"expiry": "server"}, {"stats": "server"},
                        {"delivery": "server"}):
            self.plan["jobs"] = mapping
            self.write()
            with self.assertRaises(ValueError):
                self.load()
        self.path.write_text('{"jobs":{}, "jobs":{}}')
        with self.assertRaisesRegex(ValueError, "once"):
            self.load()
        self.all_jobs()
        with self.assertRaises(ValueError):
            jobs.load(self.path, "server", database=self.path, raft=RAFT)
        self.plan["slug"] = "different"
        self.write()
        with self.assertRaisesRegex(ValueError, "matching"):
            self.load()
        self.path.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "private"):
            self.load()

    def test_only_fixed_boards_can_host_jobs(self):
        self.all_jobs()
        for marker in ("marketplace_server_id", "oidc_issuer"):
            with closing(open_job_ledger(self.board)) as db, write(db):
                db.execute("INSERT INTO board_settings VALUES (?, ?)", (marker, SERVER))
            for host in jobs.HOSTS:
                self.plan["default"] = host
                self.write()
                with self.assertRaisesRegex(ValueError, "fixed Raft board"):
                    self.load(host)
            with closing(open_job_ledger(self.board)) as db, write(db):
                db.execute("DELETE FROM board_settings WHERE key = ?", (marker,))
        if self.dsn:
            with closing(open_job_ledger(self.board)) as db, write(db):
                db.execute("DROP TABLE board_settings")
        else:
            self.database.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "Cannot read"):
            self.load("watcher")
        if self.database:
            self.assertEqual(self.database.stat().st_size, 0)

    def test_split_host_needs_only_local_bindings(self):
        self.all_jobs()
        self.plan["jobs"].update(delivery="watcher", stats="watcher")
        self.write()
        del os.environ["TASKS_RUNTIME_ENROLLMENTS"]
        with self.assertRaisesRegex(ValueError, "enrollments"):
            self.load("watcher")
        Path(self.plan["scope_config"]).unlink()
        self.assertEqual(self.load().selected, {"schedule", "extensions"})

    def test_identity_retry_precedes_delivery_and_stats(self):
        self.all_jobs()
        host = self.load()
        waiting = jobs.JobTerm if self.dsn else host.stop
        wait = waiting.wait

        def skip_retry_delay(*args, **kwargs):
            return False if args[-1:] == (30,) else wait(*args, **kwargs)

        with (patch.object(jobs.service, "_verify_raft_server", side_effect=[OSError(), None]) as check,
              patch.object(waiting, "wait", skip_retry_delay),
              patch.object(jobs.ScheduledWork, "run") as issue,
              patch("taskboard_server.extension_tick.HourlyExtensions.run") as refresh,
              patch.object(jobs.service, "_run_scope") as send,
              patch.object(jobs.sender_stats, "run", side_effect=lambda *a, **kw: host.stop.set()) as sample):
            host.run()
            self.assertEqual(check.call_count, 2)
            issue.assert_called_once()
            refresh.assert_called_once()
            send.assert_called_once()
            sample.assert_called_once()
            self.assertFalse(host.status.exists())

    def test_two_workers_and_rotating_slot_take_over_only_after_drain(self):
        first, second, replacement = (self.load() for _ in range(3))
        entered = {host.stop: Event() for host in (first, second, replacement)}
        blocked = Event()

        def serve(*args, **kwargs):
            stop = args[6]
            shutdown = stop.shutdown if isinstance(stop, jobs.JobTerm) else stop
            entered[shutdown].set()
            Event.wait(shutdown, 10)

        def standby(delay):
            blocked.set()
            first.stop.wait(5)
            return second.stop.is_set()

        with patch.object(jobs.service, "serve", side_effect=serve) as run:
            with ExitStack() as workers:
                active = workers.enter_context(ExitStack())
                active.enter_context(first.running())
                self.assertTrue(entered[first.stop].wait(5))
                self.assertEqual(first.health(), "running")
                with patch.object(second.stop, "wait", side_effect=standby):
                    workers.enter_context(second.running())
                    self.assertTrue(blocked.wait(5))
                    run.assert_called_once()
                    self.assertEqual(second.health(), "standby")
                    active.close()
                    self.assertEqual(first.health(), "stopped")
                    self.assertTrue(entered[second.stop].wait(5))
                with self.assertRaises(BlockingIOError), jobs.ownership(self.board):
                    pass
            with replacement.running():
                self.assertTrue(entered[replacement.stop].wait(5))
            self.assertEqual(run.call_count, 3)
        with jobs.ownership(self.board):
            pass

    def test_lost_delivery_session_stops_all_jobs_before_recovered_checkout(self):
        host = self.load()
        host.active.set()
        delivery = Event()
        delivery.set()
        pool = MagicMock()
        pool.connection.return_value.__enter__.side_effect = delivery.clear
        term = jobs.JobTerm(host.stop, [lambda: True, delivery.is_set], pool, active=host.active)
        self.assertFalse(term.is_set())
        with self.assertRaises(jobs.PostgresUnavailable), term.connection():
            self.fail("Recovered lease escaped the stale election.")
        self.assertTrue(term.wait(0))
        self.assertEqual(host.health(), "standby")
        self.assertFalse(host.stop.is_set())
        delivery.set()
        self.assertTrue(term.is_set())

    def test_watcher_command_and_web_lifecycle(self):
        with self.assertRaisesRegex(ValueError, "No jobs"):
            self.load("watcher")
        self.plan["default"] = "watcher"
        self.write()
        with patch.object(jobs.Host, "run", autospec=True) as run:
            if self.dsn:
                self.assertEqual(managed_ready_operator.main(["run-jobs", "--plan", str(self.path)]), 0)
                run.assert_called_once()
            else:
                with self.assertRaises(SystemExit):
                    managed_ready_operator.main(["run-jobs", "--plan", str(self.path)])
                run.assert_not_called()
                with self.assertRaisesRegex(ValueError, "SQLite jobs"):
                    jobs.load(self.path, "server", database=self.board, raft=RAFT, enforce_placement=True)
        self.plan["default"] = "server"
        self.write()
        (self.root / "index.html").touch()
        os.environ.update(TASKS_JOB_PLAN=str(self.path), TASKS_PUBLIC_URL="https://fixture.invalid",
                          TASKS_PORTAL_UPSTREAM_TOKEN="fixture", TASKS_RAFT_CLIENT_ID="app",
                          TASKS_RAFT_CLIENT_SECRET="fixture")
        lifecycle = MagicMock()
        with (patch.object(tasks_service, "DIST", self.root), patch.object(tasks_service, "create_app"),
              patch("socket.socket"), patch.object(jobs.Host, "running", return_value=lifecycle),
              patch("waitress.serve", side_effect=RuntimeError("worker stopped"))):
            with self.assertRaisesRegex(RuntimeError, "worker stopped"):
                tasks_service.serve(self.database, "127.0.0.1", 9000, postgres_dsn=self.dsn, local_readonly=False)
            lifecycle.__enter__.assert_called_once()
            lifecycle.__exit__.assert_called_once()

    def test_schema_operations_do_not_load_or_start_server_jobs(self):
        os.environ.update(TASKS_JOB_PLAN=str(self.path), TASKS_PUBLIC_URL="https://fixture.invalid",
                          TASKS_PORTAL_UPSTREAM_TOKEN="fixture", TASKS_RAFT_CLIENT_ID="app",
                          TASKS_RAFT_CLIENT_SECRET="fixture")
        with (patch.object(jobs, "load") as load, patch.object(jobs.Host, "running") as running,
              patch("socket.socket") as listener):
            for operation in ("upgrade", "check", "check-upgrade"):
                with self.subTest(operation=operation):
                    tasks_service.serve(self.database, "127.0.0.1", 9000, postgres_dsn=self.dsn, local_readonly=False,
                                        schema_operation=operation)
            load.assert_not_called()
            running.assert_not_called()
            listener.assert_not_called()
