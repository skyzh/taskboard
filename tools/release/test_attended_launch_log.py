"""Check attended launch capture without changing admission, stdout or rollback."""

from contextlib import redirect_stderr
import errno
import io
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import attended_launch_log as log
from decision_answer_launch import DecisionAnswerLaunch
import test_decision_answer_launch as fixture


class AttendedLogStorageTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory(dir=os.environ.get("SRE55_TEST_SSD"))))
        self.target = self.directory / log._NAME
        self.enterContext(patch.object(log, "_SSD", self.directory))
        self.enterContext(patch.object(log, "_DIRECTORY", Path(".")))
        self.enterContext(patch.dict(os.environ, {"TASKBOARD_ATTENDED_LAUNCH_LOG": "1", "INVOCATION_ID": "2" * 32}))

    def test_absent_mount_leaves_failure_and_stderr_safe(self):
        buffer = io.StringIO()
        with redirect_stderr(buffer), self.assertRaisesRegex(OSError, "fictional-private-value"):
            with log.capture_attended_launch():
                raise OSError(errno.ENOSPC, "fictional-private-value")
        self.assertFalse(self.target.exists())
        self.assertEqual(buffer.getvalue(), "Taskboard attended launch SSD diagnostic unavailable.\n")

    def test_bounded_records_and_private_modes(self):
        with patch.object(Path, "is_mount", return_value=True):
            for number in range(1, 301):
                invocation = f"{number:032x}"
                with patch.dict(os.environ, {"INVOCATION_ID": invocation}), log.capture_attended_launch() as trace:
                    trace.update(stage="save_claim", outcome="claim_unavailable", errno=errno.EACCES)
        previous = self.target.with_name(log._NAME + ".1")
        paths = sorted(self.directory.iterdir())
        self.assertEqual(set(paths), {self.target, previous})
        records = []
        for path in (previous, self.target):
            info = path.stat()
            self.assertLessEqual(info.st_size, log._MAX_BYTES)
            self.assertEqual((stat.S_IMODE(info.st_mode), info.st_uid), (0o600, os.getuid()))
            records.extend(map(json.loads, path.read_bytes().splitlines()))
        indices = [int(row["invocation"], 16) for row in records]
        self.assertGreater(indices[0], 1)
        self.assertEqual(indices, list(range(indices[0], 301)))

    def test_disabled_and_invalid_invocation_leave_no_file(self):
        with patch.object(Path, "is_mount", return_value=True):
            with patch.dict(os.environ, {"TASKBOARD_ATTENDED_LAUNCH_LOG": "0"}), log.capture_attended_launch():
                pass
            with patch.dict(os.environ, {"INVOCATION_ID": "fictional-private-value"}), log.capture_attended_launch():
                pass
        self.assertFalse(self.target.exists())


class AttendedLogFailureTest(unittest.TestCase):
    def test_claim_failure_records_stage_and_preserves_stock(self):
        release = fixture.DecisionAnswerLaunchTest()
        self.addCleanup(release.doCleanups)
        release.setUp()
        ssd = os.environ.get("SRE55_TEST_SSD")
        with TemporaryDirectory(dir=ssd) as destination:
            path = Path(destination)
            # On Pi, exercise the actual SSD mount check against a private disposable directory.
            mount = Path("/srv/ssd") if ssd else path
            target = path / log._NAME
            with (
                patch.object(log, "_SSD", mount),
                patch.object(log, "_DIRECTORY", path.relative_to(mount)),
                patch.dict(os.environ, {"TASKBOARD_ATTENDED_LAUNCH_LOG": "1", "INVOCATION_ID": "2" * 32}),
                patch.object(DecisionAnswerLaunch, "claim", side_effect=PermissionError(errno.EACCES, "fictional-private-value")),
                release.authenticate_peer(),
            ):
                if ssd:
                    result = release.fixture.release()
                else:
                    with patch.object(Path, "is_mount", return_value=True):
                        result = release.fixture.release()
            self.assertEqual((result["status"], result["active"]), ("rejected", release.fixture.base))
            self.assertEqual(result["decision_answer_launch"], {"decision_event": release.grant.decision_event,
                                                                 "status": "claim_unavailable"})
            self.assertEqual(release.fixture.slots.selected(), fixture.PRIOR)
            self.assertEqual(release.executed.read_text(), "off")
            self.assertFalse(release.receipt.exists())
            self.assertFalse(release.broker_address.parent.exists())
            row = json.loads(target.read_bytes())
            row.pop("at")
            self.assertEqual(row, {"invocation": "2" * 32, "slot_invocation": fixture.INVOCATION,
                                   "stage": "save_claim", "outcome": "claim_unavailable", "errno": errno.EACCES})
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
