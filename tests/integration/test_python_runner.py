"""Exercise the checkout runner in a child, including its actual exit status."""

import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from tools.checkout import ROOT


FIXTURE = """
import unittest
import weakref

class Example(unittest.TestCase):
    def test_first(self):
        Example.first = weakref.ref(self)

    def test_second(self):
        self.assertIsNone(Example.first())

    def test_failure(self):
        self.fail("expected failure sentinel")

    def test_skip(self):
        self.skipTest("fixture skip")

    def test_interrupt(self):
        raise KeyboardInterrupt
"""


class PythonRunnerTest(unittest.TestCase):
    def run_cases(self, *args):
        with TemporaryDirectory() as tmp:
            Path(tmp, "runner_fixture.py").write_text(FIXTURE)
            return subprocess.run(
                [sys.executable, "-B", str(ROOT / "tools/test_python.py"), *args],
                cwd=ROOT, env={**os.environ, "PYTHONPATH": tmp}, capture_output=True, text=True, timeout=30,
            )

    def test_releases_successes_and_counts_skips(self):
        result = self.run_cases("runner_fixture.Example.test_first", "runner_fixture.Example.test_second",
                                "runner_fixture.Example.test_skip", "--matrix-summary", os.devnull)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Discovered 3, selected 3, ran 3, passed 2, failed 0, errors 0, skipped 1", result.stdout)

    def test_failure_skip_policy_and_interruption(self):
        for name, options, reason in (
            ("failure", [], "expected failure sentinel"),
            ("skip", ["--require-no-skips"], "skipped=1"),
            ("interrupt", [], "KeyboardInterrupt"),
        ):
            with self.subTest(name=name):
                result = self.run_cases(f"runner_fixture.Example.test_{name}", *options)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(reason, result.stderr)
