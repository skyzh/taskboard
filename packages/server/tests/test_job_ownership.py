"""Verify job ownership across independent plans without starting a worker."""

from dataclasses import replace

from taskboard_server.scheduled_work import ownership
from tasks_storage import ScheduleBoard
import test_tasks_service as fixture


class JobOwnershipTest(fixture.BackendTestCase):
    def board(self):
        board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        board.setUp()
        self.addCleanup(board.doCleanups)
        board.app()
        if self.postgres_dsn:
            return ScheduleBoard(board.scratch / "server-plan", board.postgres_dsn)
        return board.database

    def test_same_board_and_job_contend_across_plans_but_other_jobs_can_run(self):
        server = self.board()
        watcher = replace(server, plan=server.plan.with_name("watcher-plan")) if self.postgres_dsn else server
        for job in ("schedule", "delivery", "stats"):
            with self.subTest(job=job):
                with ownership(server, job):
                    with self.assertRaises(BlockingIOError), ownership(watcher, job):
                        self.fail("second worker acquired the same job")
                    with ownership(watcher, "delivery" if job == "schedule" else "schedule"):
                        pass
                with ownership(watcher, job):
                    pass

    def test_independent_boards_can_run_the_same_job_and_failure_releases_ownership(self):
        first, second = self.board(), self.board()
        with ownership(first):
            with self.assertRaisesRegex(RuntimeError, "worker stopped"), ownership(second):
                raise RuntimeError("worker stopped")
            with ownership(second):
                pass
