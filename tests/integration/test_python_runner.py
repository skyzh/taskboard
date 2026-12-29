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

class Unregistered(unittest.TestCase):
    def test_new(self):
        print("ran backend", "postgres" if getattr(self, "postgres_dsn", None) else "sqlite")

    def test_accidental_sqlite(self):
        import sqlite3
        sqlite3.connect(":memory:").close()

    def test_one_side_fails(self):
        self.assertIsNotNone(getattr(self, "postgres_dsn", None))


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
    def run_cases(self, *args, backend="sqlite"):
        with TemporaryDirectory() as tmp:
            Path(tmp, "runner_fixture.py").write_text(FIXTURE)
            return subprocess.run(
                [sys.executable, "-B", str(ROOT / "tools/test_python.py"), *(["--backend", backend] if backend else []), *args],
                cwd=ROOT, env={**os.environ, "PYTHONPATH": tmp, "TASKBOARD_TEST_POSTGRES_DSN": "unused-fixture"}, capture_output=True, text=True, timeout=30,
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

    def test_default_runs_a_new_plain_case_once_per_engine(self):
        result = self.run_cases("runner_fixture.Unregistered.test_new", backend=None)
        self.assertEqual(result.returncode, 0, result.stderr)
        for engine in ("sqlite", "postgres"):
            self.assertEqual(result.stdout.count("ran backend " + engine), 1)
            self.assertIn(engine + ": Discovered 1, selected 1, ran 1, passed 1", result.stdout)

    def test_failure_does_not_hide_second_engine(self):
        result = self.run_cases("runner_fixture.Unregistered.test_one_side_fails", backend=None)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("sqlite: Discovered 1, selected 1, ran 1, passed 0", result.stdout)
        self.assertIn("postgres: Discovered 1, selected 1, ran 1, passed 1", result.stdout)

    def test_missing_duplicate_and_empty_cases_fail_closed(self):
        name = "runner_fixture.Unregistered.test_new"
        for args in ((name, name), ("runner_fixture.NoSuchClass",), (name, "--shard", "2/2")):
            with self.subTest(args=args):
                result = self.run_cases(*args, backend="postgres")
                self.assertNotEqual(result.returncode, 0)

    def test_disjoint_shards_preserve_the_full_inventory(self):
        from tools.backend_suite import execution_errors, select

        cases = list(range(11))
        selected = [case for shard in (1, 2, 3) for case in select(cases, None, (shard, 3))]
        self.assertCountEqual(cases, selected)
        self.assertFalse(execution_errors(cases, selected))
        self.assertTrue(execution_errors(cases, selected[:-1] + [selected[0]]))

    def test_accidental_sqlite_is_visible_in_the_postgres_report(self):
        with TemporaryDirectory() as tmp:
            summary = Path(tmp, "summary")
            name = "runner_fixture.Unregistered.test_accidental_sqlite"
            result = self.run_cases(name, "--matrix-summary", str(summary), backend="postgres")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("PostgreSQL test process (1)", summary.read_text())
            self.assertIn(name, summary.read_text())
