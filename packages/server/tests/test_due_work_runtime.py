"""Scheduled work must return its lease after a failed or successful tick."""

from contextlib import closing
from unittest.mock import MagicMock, patch

from taskboard_server import due_work
import test_due_work
import test_tasks_service


class DueWorkRuntimeTest(test_tasks_service.BackendTestCase):
    def test_failure_returns_lease_and_next_tick_issues_once(self):
        fixture = test_due_work.DueWorkTest()
        fixture.postgres_dsn = self.postgres_dsn
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        runtime = MagicMock()
        with closing(fixture.board.connect()) as db, patch.object(due_work, "open_job_ledger") as opened:
            lease = runtime.connection.return_value
            lease.__enter__.return_value = db
            with self.assertRaisesRegex(ValueError, "fixed Raft board"):
                due_work.tick(fixture.ledger, test_due_work.DUE, server="other", runtime=runtime)
            self.assertEqual(fixture.reviews(), [])
            self.assertIs(lease.__exit__.call_args.args[0], ValueError)
            due_work.tick(fixture.ledger, test_due_work.DUE, server=test_tasks_service.SERVER, runtime=runtime)
            self.assertEqual(len(fixture.reviews()), 1)
            self.assertEqual(runtime.connection.call_count, 2)
            self.assertEqual(lease.__exit__.call_count, 2)
            lease.__exit__.assert_called_with(None, None, None)
            opened.assert_not_called()
