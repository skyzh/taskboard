"""Race two hosts and exercise the same board pool from a request and a tick."""

from contextlib import closing
from threading import Event
from unittest.mock import patch

from taskboard_server import job_host
from taskboard_server.due_work import tick
import tasks_storage
import test_due_work as due
import test_tasks_service as fixture


class WorkerRuntimeTest(fixture.BackendTestCase):
    def setUp(self):
        self.work = due.DueWorkTest()
        self.work.postgres_dsn = self.postgres_dsn
        self.addCleanup(self.work.doCleanups)
        self.work.setUp()

    def test_one_owner_issues_and_successor_rechecks_the_same_slot(self):
        path = self.work.board.scratch / "plan"
        first, second = (job_host.load(path, "watcher") for _ in range(2))
        observed = []
        entered, completed, busy = Event(), Event(), Event()

        def run(*args, **options):
            observed.append(options["scheduled_work"]._attempt("full", due.DUE)["status"])
            (entered if args[2] is first.ledger else completed).set()
            args[6].wait(10)

        def blocked(_delay):
            busy.set()
            return second.stop.is_set() or not first.stop.wait(5)

        with patch.object(job_host.service, "serve", side_effect=run), patch("tasks_core.timestamp", return_value=due.DUE):
            with first.running(), patch.object(second.stop, "wait", side_effect=blocked):
                self.assertTrue(entered.wait(5))
                with second.running():
                    self.assertTrue(busy.wait(5))
                    self.assertEqual(observed, ["completed"])
                    first.stop.set()
                    self.assertTrue(completed.wait(5))
        self.assertEqual(observed, ["completed", "completed"])
        self.assertEqual(len(self.work.reviews()), 1)

    def test_old_revision_prevents_any_job_start(self):
        host = job_host.load(self.work.board.scratch / "plan", "watcher")
        with closing(self.work.board.connect()) as db, tasks_storage.write(db):
            db.execute("UPDATE taskboard_schema_revision SET version_num='0027_requester_reviews'")
        with patch.object(job_host.service, "serve") as run, self.assertRaisesRegex(ValueError, "upgrade"):
            host.run()
        run.assert_not_called()
        self.assertFalse(host.active.is_set())

    def test_shared_runtime_with_rollback_and_signed_read(self):
        board = self.work.board
        if self.postgres_dsn:
            from taskboard_server.postgres_runtime import PostgresRuntime
            runtime = PostgresRuntime(board.postgres_dsn)
            settings = {"postgres_runtime": runtime}
        else:
            runtime = tasks_storage.worker_runtime(self.work.ledger)
            settings = {"sqlite_runtime": runtime}
        with closing(runtime):
            app = board.app(portal_reader=True, **settings)
            board.provider.issued.discard("Avery")  # New authorization code for this test client.
            signed, _ = board.login(app, "Avery")
            with self.assertRaisesRegex(ValueError, "fixed Raft board"):
                tick(self.work.ledger, due.DUE, server="wrong", runtime=runtime)
            self.assertEqual(self.work.reviews(), [])
            with patch("tasks_core.timestamp", return_value=due.DUE):
                tick(self.work.ledger, due.DUE, server=fixture.SERVER, runtime=runtime)
                (key, _), = self.work.reviews()
                self.assertEqual(board.action(signed, "my-next")["work"]["goal_run"]["key"], key)

    def test_ready_watcher_uses_host_goal_state_and_stops_before_pool_close(self):
        from taskboard_cli.ready_checkpoint import WatcherClock
        from taskboard_server.goal_wake_state import goal_wake_state_factory
        from test_goal_wake import SignedFixture, BOARD, OWNER

        path = self.work.board.scratch / "plan"
        host = job_host.load(path, "watcher")
        signed = SignedFixture()
        delivered = Event()
        now = [0]

        def wait(seconds):
            now[0] += seconds
            if now[0] > 120:
                host.ready_worker.stop()

        def notify(offer, can_wake, record):
            self.assertTrue(can_wake())
            record("#00110022")
            return "wake-requested"

        def emit(event):
            if event["outcome"] == "goal-wake-requested":
                delivered.set()
                host.ready_worker.stop()

        def verify(*args, runtime, **options):
            self.assertTrue(delivered.wait(5))
            state = goal_wake_state_factory(runtime)(BOARD, OWNER, "T")
            self.assertIsNone(state.select(signed.current))

        host.add_ready_watcher(signed, OWNER, lambda _: True, self.fail, emit, notify_goal=notify,
                               clock=WatcherClock(monotonic=lambda: now[0], wait=wait))
        with patch.object(job_host.service, "serve", side_effect=verify):
            host.run()
        self.assertEqual(host.ready_worker.health(), {"status": "stopped"})

    def test_split_requires_postgres_before_launch(self):
        path = self.work.board.scratch / "plan"
        if self.postgres_dsn:
            with patch.object(job_host.Host, "run", autospec=True) as run:
                self.assertEqual(job_host.command(["--plan", str(path)]), 0)
                self.assertEqual(run.call_args.args[0].selected, {"schedule"})
        else:
            with self.assertRaisesRegex(ValueError, "SQLite jobs"):
                job_host.load(path, "watcher", enforce_placement=True)
            with job_host.ownership(self.work.ledger, "process"):
                with self.assertRaises(BlockingIOError), job_host.ownership(self.work.ledger, "process"):
                    self.fail("A second SQLite process acquired the board")
