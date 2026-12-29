"""Scoped carrier reservations on the board connection, with offline file import."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from threading import Barrier
from types import SimpleNamespace

from taskboard_cli.goal_wake import GoalWakeState as LegacyState
from taskboard_server.goal_wake_state import goal_wake_state_factory
from taskboard_server.worker_import import import_worker
import tasks_storage
import test_tasks_service as fixture

BOARD = "https://example.test/tasks/"
ACTOR = "test-agent"
DAY = "2026-12-29"
ASK = {"cue_key": "decision:1:" + DAY, "ticket": "T-1", "remind_on": DAY}
SNAPSHOT = {
    "busy": False, "ordinary_busy": False, "day": DAY, "drain_event": 7, "cues": [],
    "standing": {"ticket": "T-1", "completed_checks": 0, "continuation_event": 1},
}


class HostedGoalWakeTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.board.doCleanups)
        self.board.setUp()
        self.board.app()
        self.binding = {"board_url": BOARD, "actor": ACTOR, "project": "T"}

    def connection(self):
        return closing(self.board.connect())

    def service(self):
        return goal_wake_state_factory(SimpleNamespace(connection=self.connection))(BOARD, ACTOR, "T")

    def test_racing_services_preserve_ambiguous_and_confirmed_receipts(self):
        gate = Barrier(2)

        def compete(_):
            service = self.service()
            offer = service.select(SNAPSHOT)
            gate.wait(timeout=10)
            return service.reserve(offer), service.reserve_ask(ASK)

        with ThreadPoolExecutor(max_workers=2) as workers:
            goals, asks = zip(*workers.map(compete, range(2)))
        self.assertCountEqual(goals, (True, False))
        self.assertCountEqual(asks, (True, False))
        restarted = self.service()
        self.assertIsNone(restarted.select(SNAPSHOT))
        self.assertFalse(restarted.ask_available(ASK["cue_key"]))
        restarted.release_unstarted_ask(ASK["cue_key"])
        self.assertTrue(restarted.reserve_ask(ASK))
        restarted.record_ask_wake(ASK["cue_key"], "#12345678")
        restarted.release_unstarted_ask(ASK["cue_key"])
        self.assertFalse(self.service().reserve_ask(ASK))

    def test_idle_connection_reused_and_scopes_isolated(self):
        with self.connection() as db:
            factory = goal_wake_state_factory(SimpleNamespace(connection=lambda: nullcontext(db)))
            state = factory(BOARD, ACTOR, "T")
            self.assertEqual(state.scope, f"{BOARD}\n{ACTOR}\nT")
            self.assertEqual(state.project, "T")
            offer = state.select(SNAPSHOT)
            self.assertTrue(state.reserve(offer))
            state.release_unstarted(offer)
            self.assertTrue(state.reserve(offer))
            state.requested(offer, "#87654321")
            state.release_unstarted(offer)
            self.assertFalse(state.reserve(offer))
            self.assertFalse(db.in_transaction)
            for other in ((BOARD, ACTOR, "U"), (BOARD, "other", "T"), (BOARD + "other/", ACTOR, "T")):
                self.assertTrue(factory(*other).reserve(offer))
            with tasks_storage.write(db), self.assertRaisesRegex(ValueError, "idle board"):
                state.reserve_ask(ASK)
            self.assertFalse(db.in_transaction)
        self.assertEqual(self.service().reminder(offer), "#87654321")

    def test_checked_import_preserves_episode_and_retry_disposition(self):
        path = self.board.scratch / "watcher.sqlite"
        old = LegacyState(path, BOARD, ACTOR)
        offer = old.select(SNAPSHOT)
        self.assertTrue(old.reserve(offer))
        old.requested(offer, "#11111111")
        old.observe_busy()
        self.assertTrue(old.reserve_ask(ASK))
        with self.connection() as db:
            with self.assertRaisesRegex(ValueError, "another board"):
                import_worker(db, path, "goal", **{**self.binding, "actor": "other"})
            path.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "private"):
                import_worker(db, path, "goal", **self.binding)
            path.chmod(0o600)
            self.assertEqual(import_worker(db, path, "goal", **self.binding), 4)
        state = self.service()
        self.assertEqual(state.reminder(offer), "#11111111")
        self.assertFalse(state.reserve_ask(ASK))
        state.release_unstarted_ask(ASK["cue_key"])
        with self.connection() as db:
            self.assertEqual(import_worker(db, path, "goal", **self.binding), 0)
        self.assertTrue(state.ask_available(ASK["cue_key"]))
        self.assertFalse(old.ask_available(ASK["cue_key"]))
        self.assertEqual(state.select({**SNAPSHOT, "standing": {"ticket": "T-1", "completed_checks": 1}})[
            "goal_key"], "drain:T-1:2")
        old.record_ask_wake(ASK["cue_key"], "#22222222")
        with self.connection() as db, self.assertRaisesRegex(ValueError, "different worker"):
            import_worker(db, path, "goal", **self.binding)

    def test_refuse_import_after_activation(self):
        path = self.board.scratch / "watcher.sqlite"
        LegacyState(path, BOARD, ACTOR)
        self.service()
        with self.connection() as db, self.assertRaisesRegex(ValueError, "already exists"):
            import_worker(db, path, "goal", **self.binding)
