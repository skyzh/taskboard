"""Real lease, fork, subprocess and SQLite. Disposable app and manager."""
import os
import sqlite3
from contextlib import closing
from pathlib import Path
import managed_start
import subprocess
import unittest
from unittest.mock import Mock, patch

import test_release_slots as fixture
from managed_start import identity, require_generation
from notification_worker import exec_notification_worker
from operator_deploy import wire_writer_fence
from release_plan import file_hash
from release_slots import ReleaseSlots
from writer_fence import Admission, digest, publish


APP = """
import atexit, os, sqlite3, sys
assert os.environ['TASKS_REQUIRE_CURRENT_SCHEMA'] == '1'
db = sqlite3.connect(sys.argv[1])
print('opened', flush=True)
def finish():
    db.close()
    print('closed', flush=True)
    sys.stdin.readline()
atexit.register(finish)
def main(args):
    for action in sys.stdin:
        if action.strip() == 'survive':
            if os.fork():
                os._exit(9)
            print('survived', flush=True)
        elif action.strip() in ('fork', 'drift'):
            if action.strip() == 'drift':
                os.environ.pop('TASKS_REQUIRE_CURRENT_SCHEMA')
            pid = os.fork()
            if not pid:
                os._exit(0)
            print(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), flush=True)
        elif action.strip() == 'commit':
            db.execute("INSERT INTO changes VALUES ('late')")
            db.commit()
            print('committed', flush=True)
        else:
            return 0
"""


class ManagedStart(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {managed_start.MODE: "1"}))
        self.coverage = self.enterContext(patch("managed_start.excluded", return_value=True))
        f = self.f = fixture.ReleaseSlotsTest()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.db = f.layout.database
        self.scope = self.db.parent / "scope"
        publish(self.scope, {"ledger": str(self.db)})
        self.gate = Admission(f.layout)
        self.gate.lock.touch()
        files = {"tasks": "", "tasks_managed_ready.py": "", "tools/migrate_database.py": "",
                 "tools/checkout.py": "def add_packages(*args): pass",
                 "taskboard_cli.py": APP, "taskboard_server/__init__.py": "",
                 "taskboard_server/managed_ready_operator.py": APP}
        manifest = f.previous / "SHA256SUMS"
        with manifest.open("w") as target:
            for name, body in files.items():
                path = f.previous / name
                path.parent.mkdir(exist_ok=True)
                path.write_text(body)
                target.write(f"{file_hash(path)}  {name}\n")
        self.release = f.previous.rename(f.layout.releases / file_hash(manifest))
        f.layout.current.unlink()
        f.layout.current.symlink_to(self.release)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE taskboard_schema_revision(version_num TEXT)")
            db.execute("INSERT INTO taskboard_schema_revision VALUES ('fixture')")
        self.binding = dict(schema="fixture", launcher=file_hash(Path(managed_start.__file__)),
                            ledger=identity(self.db.stat()), database=str(self.db),
                            lease=identity(self.gate.lock.stat()), scope=file_hash(self.scope),
                            roles={key: str(self.release) for key in ("4397", "4398", "sender")})
        self.open("one")

    def open(self, epoch):
        self.binding["epoch"] = epoch
        publish(self.gate.state, {"open": self.binding})
        self.settings = dict(self.f.settings, writer_generation=digest(self.binding), development_fix_forward=True)
        self.slots = ReleaseSlots(self.settings, self.db, run=Mock())
        self.slots._systemctl = Mock(return_value=Mock(stdout="not-found"))
        self.slots.verify = Mock()

    def slot(self, port=4397, boot=False):
        if boot:
            self.slots.restore_selected(self.f.layout)
        else:
            self.slots._launch(port, self.release)
        cmd = self.slots.run.call_args.args[0]
        self.assertIn("--setenv=TASKS_REQUIRE_CURRENT_SCHEMA=1", cmd)
        return list(map(str, cmd[cmd.index("-B") - 1:]))

    def sender(self):
        launch = Mock()
        exec_notification_worker({"slots": self.settings}, self.f.layout, self.scope,
                                 self.db.parent / "status", exec_worker=launch)
        return launch.call_args.args[1]

    def deny(self, command):
        result = subprocess.run(command, input="", text=True, capture_output=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")

    def start(self, command):
        child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(child.__exit__, None, None, None)
        self.addCleanup(child.kill)
        self.assertEqual(child.stdout.readline().strip(), "opened")
        return child

    def exchange(self, child, action, expected):
        child.stdin.write(action + "\n")
        child.stdin.flush()
        self.assertEqual(child.stdout.readline().strip(), expected)
        with self.assertRaises(BlockingIOError):
            self.gate.drained()

    def test_old_handle_commit_atexit_close_and_replacement(self):
        for command in (self.slot(), self.sender()):
            child = self.start(command)
            self.exchange(child, "fork", "0")
            publish(self.gate.state, {"closed": "upgrade"})
            self.exchange(child, "fork", "3")
            self.exchange(child, "commit", "committed")
            self.exchange(child, "exit", "closed")
            child.communicate(timeout=10)
            self.assertEqual(child.returncode, 0)
            self.assertTrue(self.gate.drained())
            self.open("one")

    def test_orphan_keeps_lease_after_master_exit(self):
        child = self.start(self.slot())
        self.exchange(child, "survive", "survived")
        self.assertEqual(child.wait(timeout=10), 9)
        publish(self.gate.state, {"closed": "upgrade"})
        self.exchange(child, "commit", "committed")
        self.exchange(child, "exit", "closed")
        child.stdin.close()
        self.assertEqual(child.stdout.read(), "")
        self.assertTrue(self.gate.drained())

    def test_closed_queued_restart_stale_and_new_generation(self):
        queued = [self.slot(boot=True), self.slot(4398), self.sender()]
        publish(self.gate.state, {"closed": "upgrade"})
        for command in queued:
            self.deny(command)
        self.open("two")
        for command in queued:
            self.deny(command)
        for command in (self.slot(boot=True), self.slot(4398), self.sender()):
            for _ in range(2):
                child = self.start(command)
                child.kill()
                child.wait(timeout=10)
                self.assertTrue(self.gate.drained())

    def test_boot_check_under_lease_and_no_active_adoption(self):
        def check(*args, **kwargs):
            with self.assertRaises(BlockingIOError):
                self.gate.drained()
        with patch("release_slots.check_activation", side_effect=check) as activation:
            self.slot(boot=True)
            self.slots._systemctl.return_value.stdout = "active"
            with self.assertRaisesRegex(ValueError, "adopt"):
                self.slot(boot=True)
            self.gate.hold.touch()
            with self.assertRaises(RuntimeError):
                self.slot(boot=True)
            self.assertEqual(activation.call_count, 2)

    def test_unenrolled_legacy_commands_cannot_start_candidate(self):
        legacy = ReleaseSlots(self.f.settings, self.db, run=Mock())
        with self.assertRaisesRegex(ValueError, "legacy"):
            legacy.prepare(4398, self.release, self.release)
        with self.assertRaisesRegex(ValueError, "legacy"):
            legacy.restore_selected(self.f.layout)
        with self.assertRaisesRegex(ValueError, "legacy"):
            legacy._launch(4397, self.release)
        launch = Mock()
        with self.assertRaisesRegex(ValueError, "legacy"):
            exec_notification_worker({"slots": self.f.settings}, self.f.layout, self.scope,
                                     self.db.parent / "status", exec_worker=launch)
        launch.assert_not_called()
        legacy.run.assert_not_called()

    def test_unproven_old_paths_block_before_dispatch(self):
        for gap in managed_start.ROUTES:
            self.coverage.side_effect = lambda database, generation, route: route != gap
            with self.assertRaisesRegex(ValueError, "Old launch"):
                self.slots.prepare(4398, self.release, self.release)
            with self.assertRaisesRegex(ValueError, "Old launch"):
                self.slot(boot=True)
            with self.assertRaisesRegex(ValueError, "Old launch"):
                self.sender()
        self.f.pair_check.assert_not_called()
        self.slots.run.assert_not_called()

    def test_effective_mode_before_open_dispatch_and_fork(self):
        queued = [self.slot(boot=True), self.slot(4398), self.sender()]
        for value in ("0", "true", None):
            with patch.dict(os.environ):
                if value is None:
                    del os.environ[managed_start.MODE]
                else:
                    os.environ[managed_start.MODE] = value
                for command in queued:
                    self.deny(command)
                with patch("release_slots.check_activation") as check:
                    with self.assertRaisesRegex(ValueError, "validation-only"):
                        self.slot(boot=True)
                    check.assert_not_called()
                with self.assertRaisesRegex(ValueError, "validation-only"):
                    self.sender()
        child = self.start(queued[0])
        self.exchange(child, "drift", "3")
        child.communicate("exit\n", timeout=10)

    def test_literal_and_migration_refusal(self):
        for value in (None, "@WRITER_GENERATION@", "0" * 64):
            with self.assertRaises(ValueError):
                require_generation(self.settings, value)
        require_generation(self.settings, digest(self.binding))
        with self.assertRaisesRegex(ValueError, "Partial"):
            wire_writer_fence(self.f.layout, self.slots, object(), True, False)

    def test_scope_release_ledger_lock_and_hold_drift(self):
        slot, sender = self.slot(), self.sender()
        self.gate.hold.touch()
        self.deny(slot)
        self.gate.hold.unlink()
        self.scope.write_text("{}")
        self.deny(sender)
        for path in (self.gate.lock, self.db):
            moved = path.rename(path.with_suffix(".moved"))
            path.touch()
            self.deny(slot)
            moved.replace(path)
        (self.release / "tasks").write_text("changed")
        self.deny(slot)
        self.gate.state.unlink()
        self.deny(slot)
