"""Offline fixtures for the POSIX checkout runner. No package installation."""

from argparse import Namespace
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from tools import local_test as runner


@unittest.skipUnless(os.name == "posix", "POSIX local runner")
class LocalTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.shared = self.root / "shared"
        self.shared.mkdir()
        self.addCleanup(self.clean_shared)

    def clean_shared(self):
        if self.shared.exists():
            runner.remove_owned(self.shared)

    def test_match_requires_all_inputs_and_read_only_publication(self):
        for name in runner.INPUTS:
            p = self.root / name
            p.parent.mkdir(exist_ok=True)
            p.write_text(name)
        with (patch.object(runner.platform, "platform", return_value="system"),
              patch.object(subprocess, "check_output", return_value="v1")):
            key = runner.signature(self.root, [])
            (self.shared / "file").touch()
            runner.prepare(self.shared, key)
            self.assertEqual((self.shared / "file").stat().st_mode & 0o222, 0)
            self.assertTrue(runner.matches(self.shared, key))
            for name in key:
                self.assertFalse(runner.matches(self.shared, {**key, name: "different"}))
            self.assertFalse(runner.matches(self.shared, runner.signature(self.root, ["--extra", "postgres"])))
            for name in runner.INPUTS:
                (self.root / name).write_text("other")
                self.assertFalse(runner.matches(self.shared, runner.signature(self.root, [])))
                (self.root / name).write_text(name)
            (self.shared / "file").chmod(0o600)
            self.assertFalse(runner.matches(self.shared, key))
            self.shared.chmod(0o700)
            self.assertFalse(runner.matches(self.shared, key))

    def test_failed_install_removes_only_its_own_directory(self):
        args = Namespace(extra=[], shared=self.shared, prepare=True, command=[])
        marker = self.shared / "keep"
        marker.touch()
        with (patch.object(runner, "snapshot"), patch.object(runner, "signature"),
              patch.object(runner, "install", side_effect=SystemExit(19))):
            with self.assertRaises(FileExistsError):
                runner.execute(self.root, self.root, args)
            self.assertTrue(marker.exists())
            args.shared = self.root / "new"
            with self.assertRaises(SystemExit):
                runner.execute(self.root, self.root, args)
            self.assertFalse(args.shared.exists())
            self.assertTrue(marker.exists())

    def test_cancel_at_launch_reaps_before_removing_install_or_command_directory(self):
        original = subprocess.Popen
        remove = runner.shutil.rmtree

        def snapshot(_, source):
            for name in runner.INPUTS:
                path = source / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()

        def launch(command, **options):
            if not options.get("start_new_session"):
                return original(command, **options)
            child = original([sys.executable, "-c", "import time; time.sleep(30)"], **options)
            children.append(child)
            os.kill(os.getpid(), signal.SIGTERM)
            return child

        def cleanup(path):
            self.assertIsNotNone(children[0].returncode, "cleanup started before child was reaped")
            remove(path)

        for install in (True, False):
            with self.subTest(install=install):
                children = []
                scratch = self.root / str(install)
                scratch.mkdir()
                handlers = {sig: signal.getsignal(sig) for sig in runner.SIGNALS}
                try:
                    with (patch.object(sys, "argv", ["local_test", "--", "test"]),
                          patch.object(runner.tempfile, "mkdtemp", return_value=str(scratch)),
                          patch.object(runner, "snapshot", snapshot), patch.object(runner, "signature"),
                          patch.object(subprocess, "Popen", launch), patch.object(runner.shutil, "rmtree", cleanup),
                          patch.object(runner, "install", runner.install if install else self.fake_install),
                          self.assertRaises(SystemExit) as stopped):
                        runner.main()
                    self.assertEqual(stopped.exception.code, 143)
                    self.assertFalse(scratch.exists())
                finally:
                    for sig, handler in handlers.items():
                        signal.signal(sig, handler)
                    for child in children:
                        if child.poll() is None:
                            child.kill()
                        child.wait()

    @staticmethod
    def fake_install(source, directory, extras, env):
        (directory / "web/node_modules").mkdir(parents=True)

    def test_command_exit_and_cancellation_stop_children_and_remove_scratch(self):
        for status in (0, 7, 143):
            receipt = self.root / str(status)
            command = (
                "import os, pathlib, subprocess, sys, time\n"
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                "pathlib.Path(sys.argv[1]).write_text(str(child.pid) + ' ' + os.getcwd())\n"
                "if int(sys.argv[2]) == 143: time.sleep(60)\n"
                "sys.exit(int(sys.argv[2]))"
            )
            wrapper = (
                "import sys\nfrom tools import local_test as r\n"
                "r.execute = lambda root, scratch, args: r.run(args.command, scratch, r.os.environ)\n"
                "r.main()"
            )
            with subprocess.Popen([sys.executable, "-B", "-c", wrapper, "--", sys.executable, "-c",
                                   command, str(receipt), str(status)], cwd=runner.ROOT) as proc:
                try:
                    deadline = time.monotonic() + 10
                    while not (receipt.exists() and receipt.stat().st_size) and time.monotonic() < deadline:
                        time.sleep(0.02)
                    pid, scratch = receipt.read_text().split(" ", 1)
                    if status == 143:
                        proc.send_signal(signal.SIGTERM)
                    self.assertEqual(proc.wait(timeout=10), status)
                    self.assertFalse(Path(scratch).exists())
                    # A container init can leave an exited orphan in zombie state.
                    rows = subprocess.check_output(["ps", "-ax", "-o", "pid=,stat="], text=True)
                    states = dict(line.split() for line in rows.splitlines() if line.strip())
                    self.assertTrue(pid not in states or states[pid].startswith("Z"))
                finally:
                    if proc.poll() is None:
                        proc.terminate()
