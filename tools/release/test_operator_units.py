"""Rehearse installed Taskboard unit updates with a disposable user manager."""

from pathlib import Path
import json
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import operator_units as units
from release_plan import ReleaseRejected, file_hash


WATCHER = "taskboard-notifications.service"
TIMER = "taskboard-deploy.timer"
EXTERNAL = "hourly-ci.timer"


class OperatorUnitsTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.directory = root / "user"
        self.directory.mkdir()
        self.release = root / "checked"
        self.source = self.release / "tools/release/systemd"
        self.source.mkdir(parents=True)
        self.original = b"[Service]\r\nExecStart=/old\r\n"
        self.updated = b"[Service]\nExecStart=/new\n"
        self.timer = b"[Unit]\nDescription=Old\n[Timer]\nOnBootSec=3min\nOnUnitInactiveSec=3min\n"
        (self.directory / WATCHER).write_bytes(self.original)
        (self.directory / WATCHER).chmod(0o640)
        (self.source / WATCHER).write_bytes(self.updated)
        (self.directory / TIMER).write_bytes(self.timer)
        (self.source / TIMER).write_bytes(self.timer.replace(b"Old", b"New"))
        (self.directory / EXTERNAL).write_bytes(b"[Timer]\nOnCalendar=hourly\n")
        self.reloads = 0
        self.next_hour = "01:00"
        self.run = Mock(side_effect=self.systemctl)

    def systemctl(self, argv, **kwargs):
        if argv[-1] == "--property=LoadState,NeedDaemonReload,FragmentPath":
            text = f"LoadState=loaded\nNeedDaemonReload=no\nFragmentPath={self.directory / argv[3]}"
            return subprocess.CompletedProcess(argv, 0, stdout=text)
        self.assertEqual(argv[:2], ["systemctl", "--user"])
        self.assertTrue(kwargs["check"])
        if argv[2:] == ["daemon-reload"]:
            self.reloads += 1
            return
        self.assertEqual(argv[2:5], ["show", EXTERNAL, TIMER])
        return subprocess.CompletedProcess(argv, 0, stdout="\n\n".join(
            f"Id={name}\nLastTriggerUSec=00:00\nNextElapseUSecRealtime={deadline}\nNextElapseUSecMonotonic=0"
            for name, deadline in ((EXTERNAL, self.next_hour), (TIMER, "00:03"))
        ))

    def digest(self):
        manifest = self.release / "SHA256SUMS"
        manifest.write_text("".join(f"{file_hash(path)}  {path.relative_to(self.release)}\n"
                                    for path in sorted(self.source.iterdir())))
        return file_hash(manifest)

    def install(self, names=None):
        return units.install(self.release, self.digest(), self.directory,
                             [WATCHER, TIMER] if names is None else names, run=self.run)

    def test_only_changed_units_reload_and_settings_survive(self):
        paths = [self.directory / (WATCHER + ".d") / "binding.conf",
                 self.directory / "taskboard-slot-b.service", self.directory / EXTERNAL]
        for path in paths:
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"preserve")
        self.assertTrue(self.install())
        self.assertEqual((self.directory / WATCHER).read_bytes(), self.updated)
        self.assertEqual((self.directory / WATCHER).stat().st_mode & 0o777, 0o640)
        units.finish(self.directory)
        self.assertFalse(self.install())
        units.restore(self.directory, run=self.run)
        self.assertEqual(self.reloads, 1)
        self.assertTrue(all(path.read_bytes() == b"preserve" for path in paths))

    def test_failed_reload_can_reverse_bytes_and_retry_failed_reverse(self):
        def failed(argv, **kwargs):
            if "daemon-reload" in argv:
                raise subprocess.CalledProcessError(1, argv)
            return self.systemctl(argv, **kwargs)

        self.run.side_effect = failed
        with self.assertRaises(subprocess.CalledProcessError):
            self.install()
        with self.assertRaises(subprocess.CalledProcessError):
            units.restore(self.directory, run=self.run)
        self.assertTrue((self.directory / units.JOURNAL).exists())
        self.run.side_effect = self.systemctl
        units.restore(self.directory, run=self.run)
        self.assertEqual((self.directory / WATCHER).read_bytes(), self.original)
        self.assertEqual((self.directory / WATCHER).stat().st_mode & 0o777, 0o640)
        self.assertEqual((self.directory / TIMER).read_bytes(), self.timer)
        self.assertFalse((self.directory / units.JOURNAL).exists())
        self.assertEqual(self.reloads, 1)

    def test_interruption_between_files_preserves_the_first_backup(self):
        def interrupt(path, text, mode):
            replace(path, text, mode)
            raise KeyboardInterrupt()

        replace = units._replace
        with patch.object(units, "_replace", interrupt), self.assertRaises(KeyboardInterrupt):
            self.install()
        self.assertEqual((self.directory / WATCHER).read_bytes(), self.updated)
        self.assertEqual((self.directory / TIMER).read_bytes(), self.timer)
        self.assertTrue(self.install())
        units.restore(self.directory, run=self.run)
        self.assertEqual((self.directory / WATCHER).read_bytes(), self.original)
        self.assertEqual((self.directory / TIMER).read_bytes(), self.timer)
        self.assertEqual(self.reloads, 2)

    def test_tampering_unmanaged_paths_and_timer_changes_fail_before_install(self):
        digest = self.digest()
        (self.source / TIMER).write_bytes(b"[Timer]\nOnBootSec=1min\n")
        with self.assertRaises(ReleaseRejected):
            units.install(self.release, digest, self.directory, [WATCHER], run=self.run)
        for selection in ([WATCHER, TIMER], [EXTERNAL], ["../" + WATCHER], [WATCHER, WATCHER]):
            with self.subTest(selection=selection), self.assertRaises(ReleaseRejected):
                self.install(selection)
        self.assertEqual((self.directory / WATCHER).read_bytes(), self.original)
        (self.directory / WATCHER).unlink()
        (self.directory / WATCHER).symlink_to(self.directory / EXTERNAL)
        with self.assertRaises(ReleaseRejected):
            self.install([WATCHER])
        self.run.assert_not_called()

    def test_pending_journal_requires_private_mode_and_packaged_names(self):
        self.assertIsNone(units.pending(self.directory))
        self.install()
        self.assertEqual(units.pending(self.directory), self.digest())
        journal = self.directory / units.JOURNAL
        journal.chmod(0o644)
        with self.assertRaisesRegex(ReleaseRejected, "private operator file"):
            units.restore(self.directory, run=self.run)
        journal.chmod(0o600)
        saved = json.loads(journal.read_text())
        saved["units"].append(EXTERNAL)
        saved["prior"][EXTERNAL] = saved["prior"].pop(TIMER)
        journal.write_text(json.dumps(saved))
        with self.assertRaisesRegex(ReleaseRejected, "Invalid Taskboard unit"):
            units.restore(self.directory, run=self.run)
        self.assertEqual((self.directory / WATCHER).read_bytes(), self.updated)
        self.assertEqual(self.reloads, 1)

    def test_operator_timer_override_requires_separate_review(self):
        override = self.timer.replace(b"OnUnitInactiveSec=3min", b"OnUnitInactiveSec=30min")
        (self.directory / TIMER).write_bytes(override)
        with self.assertRaisesRegex(ReleaseRejected, "schedule changes"):
            self.install()
        self.assertEqual((self.directory / TIMER).read_bytes(), override)
        self.assertIsNone(units.pending(self.directory))
        self.run.assert_not_called()

    def test_unexpected_hourly_deadline_shift_requires_recovery(self):
        def shift(argv, **kwargs):
            if "daemon-reload" in argv:
                self.next_hour = "02:00" if self.reloads == 0 else "01:00"
            return self.systemctl(argv, **kwargs)

        self.run.side_effect = shift
        with self.assertRaisesRegex(ReleaseRejected, "deadline"):
            self.install()
        units.restore(self.directory, run=self.run)
        self.assertEqual((self.directory / WATCHER).read_bytes(), self.original)
        self.assertEqual(self.reloads, 2)

    def test_successful_reload_with_bad_unit_requires_rollback(self):
        def invalid(argv, **kwargs):
            if "LoadState" in argv[-1] and self.reloads == 1:
                return subprocess.CompletedProcess(argv, 0, stdout="LoadState=bad-setting")
            return self.systemctl(argv, **kwargs)

        self.run.side_effect = invalid
        with self.assertRaisesRegex(ReleaseRejected, "did not load"):
            self.install()
        units.restore(self.directory, run=self.run)
        self.assertEqual((self.directory / WATCHER).read_bytes(), self.original)
        self.assertEqual(self.reloads, 2)
