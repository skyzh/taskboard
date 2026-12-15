"""Exercise UTC scheduling without an external timer, network or real sleeps."""

from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Timer
from unittest import TestCase
from unittest.mock import Mock, patch

from taskboard_server import managed_ready_service as service
from taskboard_server.scheduled_work import ScheduledWork, ownership


class Clock:
    def __init__(self, *offsets):
        self.start = datetime.fromisoformat("2030-04-01T17:00:00Z").timestamp()
        self.offsets = iter(offsets)
        self.wait(0)

    def is_set(self):
        return self.offset is None

    def wait(self, seconds):
        self.offset = next(self.offsets, None)

    def __call__(self):
        return self.start + self.offset


class ScheduledWorkTest(TestCase):
    def test_full_includes_deferrals_and_long_pause_catches_up_once(self):
        clock = Clock(11, 30, 60, 90, 120, 1875)
        calls = []
        work = ScheduledWork("board", clock=clock,
                             issue=lambda ledger, at, deferrals_only: calls.append((at[11:19], deferrals_only)))
        work.run(clock)
        self.assertEqual(calls, [
            ("17:00:11", False), ("17:00:30", True), ("17:01:00", False),
            ("17:01:30", True), ("17:02:00", False), ("17:31:15", False),
        ])

    def test_failed_full_does_not_skip_deferrals_or_the_next_minute(self):
        clock = Clock(0, 30, 60)
        issue = Mock(side_effect=[ValueError("private"), None, ValueError("private"), None])
        work = ScheduledWork("board", clock=clock, issue=issue)
        work.run(clock)
        self.assertEqual([call.kwargs["deferrals_only"] for call in issue.call_args_list],
                         [False, True, True, False])
        self.assertEqual(work.snapshot()["full"]["status"], "completed")
        self.assertNotIn("private", json.dumps(work.snapshot()))

    def test_different_status_paths_cannot_claim_one_ledger(self):
        with TemporaryDirectory() as root:
            ledger = Path(root) / "board"
            with ownership(ledger), self.assertRaises(BlockingIOError):
                with ownership(ledger):
                    self.fail("second owner")
            with ownership(ledger):
                pass

    def test_local_work_survives_raft_failure_and_does_not_expose_job_errors(self):
        with TemporaryDirectory() as root:
            release = Path(root)
            (release / "SHA256SUMS").write_text("fixture")
            stop = Event()
            timer = Timer(5, stop.set)
            self.addCleanup(timer.cancel)
            timer.start()
            scope = Mock(key=(None, "agent"), board_wide=True)
            work = ScheduledWork("board", issue=Mock(side_effect=[ValueError("private"), None]))
            snapshots = []

            def record(path, data):
                snapshots.append(data)
                if data["scheduled_work"]["full"]["status"] == "failed":
                    stop.set()

            with (
                patch.object(service, "release_info", return_value={"commit": "checked"}),
                patch.object(service, "_verify_raft_server", side_effect=ValueError("private")),
                patch.object(service, "_write_status", side_effect=record),
                patch.object(service, "_run_scope") as send,
            ):
                service.serve(release / "status", release, "board", "server", "slug", [scope],
                              stop, None, scheduled_work=work)
            send.assert_not_called()
            self.assertEqual(snapshots[-1]["scopes"][0]["status"], "failed")
            self.assertEqual(snapshots[-1]["scheduled_work"]["deferrals"]["status"], "completed")
            self.assertNotIn("private", json.dumps(snapshots))
