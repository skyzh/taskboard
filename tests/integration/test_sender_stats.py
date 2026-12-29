"""Exercise sender Stats against disposable ledgers with a fake directory."""

from contextlib import closing
from datetime import datetime, timezone
from functools import partial
import json
import os
from threading import Event
import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID

from taskboard_server import runtime_directory as directory, sender_stats
from tasks_storage import ScheduleBoard
import test_tasks_managed_ready


class SenderStatsTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def test_preview_transfer_and_server_mismatch(self):
        fixture = test_tasks_managed_ready.ManagedSenderTest()
        fixture.postgres_dsn = self.postgres_dsn
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        root = fixture.ledger.parent
        server, subject = fixture.identity.server_id, fixture.identity.subject
        ledger = ScheduleBoard(fixture.ledger, fixture.service.postgres_dsn) if self.postgres_dsn else fixture.ledger
        pilot = [{"project": "T", "agent_subject": subject}]
        fixture.scan_plan([], pilot)
        settings = {
            "TASKS_RAFT_SERVER_ID": server, directory.INSTALLATION_SETTING: str(UUID(int=819)),
            "TASKS_RUNTIME_SCAN_DIR": str(root / ".taskboard-stats"),
            "TASKS_PROJECT_ROSTER": json.dumps({subject: fixture.owner}),
            "TASKS_RUNTIME_ENROLLMENTS": json.dumps(pilot),
        }
        at = datetime(2026, 12, 12, 16, 0, 10, tzinfo=timezone.utc)
        sample = partial(sender_stats.sample, ledger, server, environ=settings, clock=lambda: at)
        assignment, lock = root / "minutes.json", root / "release.lock"
        lock.touch()
        assignment.write_text(json.dumps({
            "server": server, "project": "T", "subjects": [subject],
            "from": "2026-12-12T16:01:00Z", "until": "2026-12-12T16:02:00Z",
        }))
        assignment.chmod(0o600)
        with patch.object(directory, "_read_directory", return_value=[
            {"id": subject, "status": "active", "activity": "idle"},
        ]) as scan:
            other = str(UUID(int=820))
            with self.assertRaisesRegex(ValueError, "fixed Raft board"):
                sender_stats.sample(ledger, other, environ={**settings, "TASKS_RAFT_SERVER_ID": other},
                                    clock=lambda: at)
            scan.assert_not_called()
            if self.postgres_dsn:
                with self.assertRaisesRegex(directory.DirectoryError, "persistent scan state"):
                    sample(environ={**settings, "TASKS_RUNTIME_SCAN_DIR": ""})
                scan.assert_not_called()
            stop = Event()
            receipts = []

            def report(receipt):
                receipts.append(receipt)
                stop.set()

            runtime = MagicMock()
            with closing(fixture.service.connect()) as db, patch.object(sender_stats, "open_job_ledger") as opened:
                lease = runtime.connection.return_value
                lease.__enter__.return_value = db
                sender_stats.run(ledger, server, stop, report, runtime=runtime, clock=lambda: at,
                                 collect=partial(sender_stats.sample, environ=settings, clock=lambda: at))
                opened.assert_not_called()
                runtime.connection.assert_called_once_with()
                lease.__exit__.assert_called_once_with(None, None, None)
                self.assertEqual(receipts[0]["counts"]["preview"], 1)
            self.assertEqual(sample()["status"], "already_claimed")
            environment = {**settings, "TASKS_POSTGRES_DSN": fixture.service.postgres_dsn or ""}
            with patch.dict(os.environ, environment, clear=True), patch.object(directory, "_now", lambda: at):
                result = directory.worker("-" if self.postgres_dsn else str(ledger),
                                          "2026-12-12T16:00:00Z", "2026-12-12T16:00:40Z", str(UUID(int=821)))
                self.assertEqual(result["status"], "already_claimed")
            at = at.replace(minute=1)
            self.assertEqual(sample(transfer=(assignment, lock))["counts"]["recorded"], 1)
            self.assertEqual(scan.call_count, 2)
        with closing(fixture.service.connect()) as db:
            rows = db.execute("SELECT owner, slot FROM runtime_observations").fetchall()
            self.assertEqual([tuple(row) for row in rows], [(fixture.owner, "2026-12-12T16:01:00Z")])
