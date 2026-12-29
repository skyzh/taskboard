"""Ensure a passing shard cannot silently lose new tests or worker coverage."""

from unittest import TestCase

from tools.ci.check_backend_boundary import additions, release_test_registered


class BackendBoundaryTest(TestCase):
    def test_new_bypasses_and_driver_aliases(self):
        for path, source in (
            ("tests/test_case.py", "backend_matrix = False"),
            ("tests/testcase.py", "def test_does_nothing(self):\n    if self.postgres_dsn: return"),
            ("tests/test_case.py", "sqlite_only = {'test_sample': 'local'}"),
            ("tests/test_case.py", "self.skipTest('no driver')"),
            ("tests/test_case.py", "from unittest import skipIf as omit\nomit(flag, 'local')"),
            ("tests/test_case.py", "@unittest.expectedFailure\ndef test_unsupported(): pass"),
            ("tests/test_case.py", "def load_tests(loader, tests, pattern): return []"),
            ("packages/server/src/foo.py", "import sqlite3 as db\ndb.connect(path)"),
            ("packages/server/src/bar.py", "from sqlite3 import connect as start\nstart(path)"),
            ("packages/server/src/workers.py", "from tasks_storage import open_sqlite as op\nop(path)"),
            ("packages/server/src/foo_worker.py", "import psycopg as db\ndb.connect(dsn)"),
            ("packages/server/src/foo.py", "if postgres_dsn and feature: raise ValueError('unsupported')"),
            ("packages/server/src/foo.py", "raise ValueError('PostgreSQL is not supported here')"),
        ):
            with self.subTest(source=source):
                self.assertTrue(list(additions(path, "", source)))

    def test_removal_allowed_but_replacement_and_duplicates_fail(self):
        path = "tests/test_sample.py"
        old = "sqlite_only = {'test_a': 'local', 'test_b': 'local'}"
        self.assertFalse(list(additions(path, old, "sqlite_only = {'test_a': 'local'}")))
        self.assertTrue(list(additions(path, old, "sqlite_only = {'test_c': 'local'}")))
        call = "self.skipTest('local')\n"
        self.assertEqual(len(list(additions(path, call, call * 2))), 1)
        self.assertFalse(list(additions("packages/server/src/tasks_storage.py", "", "sqlite3.connect(path)")))
        self.assertFalse(list(additions("packages/server/src/workers.py", "", "runtime.connection()")))

    def test_offline_inputs_do_not_authorize_another_database_open(self):
        path = "packages/server/src/raft_sessions.py"
        source = "def import_legacy():\n    sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)\n"
        self.assertFalse(list(additions(path, "", source)))
        self.assertTrue(list(additions(path, "", source.replace("mode=ro", "mode=rw"))))
        self.assertTrue(list(additions(path, "", source.replace("import_legacy", "deliver"))))
        self.assertTrue(list(additions(path, "", source + source)))
        private = "packages/server/src/taskboard_server/private_runtime.py"
        self.assertTrue(list(additions(private, "", "def private_store(): sqlite3.connect(ledger)")))
        self.assertTrue(list(additions(private, "", "if postgres_dsn: raise ValueError('unsupported')")))

    def test_new_operator_suite_requires_explicit_ci_registration(self):
        path = "tools/release/test_example.py"
        self.assertTrue(release_test_registered(path, "run: python -m unittest discover -s tools/release -p test_example.py"))
        self.assertFalse(release_test_registered(path, "# test_example.py"))
        self.assertFalse(release_test_registered(path, "run: test -f tools/release/test_example.py"))
        self.assertTrue(release_test_registered(path, "run: >-\n  python -m unittest\n  test_example"))
        self.assertFalse(release_test_registered(path, "run: python -m unittest test_example_extra"))
        self.assertFalse(release_test_registered("tests/other/test_example.py", "test_example.py"))

    def test_retained_operator_needs_its_own_linux_job(self):
        from tools.checkout import RETAINED_OPERATOR
        workflow = """  retained-operator:
    runs-on: ubuntu-24.04
    steps:
      - env:
          PYTHONPATH: tests/fixtures/retained_operator:tools/release
        run: |
          set -eo pipefail
          .venv/bin/python tools/test_python.py --backend sqlite --require-no-skips --matrix-summary file test_retained_operator |
            tee output
  unrelated:
    runs-on: ubuntu-24.04
"""
        self.assertTrue(release_test_registered(RETAINED_OPERATOR, workflow))
        for token in ("ubuntu-24.04", "--require-no-skips", "--backend sqlite", "pipefail", "test_retained_operator |"):
            self.assertFalse(release_test_registered(RETAINED_OPERATOR, workflow.replace(token, "", 1)))
        self.assertFalse(release_test_registered(RETAINED_OPERATOR.replace("operator.py", "other.py"), workflow))
        decorator = "@unittest.skipUnless(sys.platform == 'linux', 'requires disposable Linux')\ndef test_worker(): pass"
        self.assertFalse(list(additions(RETAINED_OPERATOR, "", decorator)))
        self.assertTrue(list(additions(RETAINED_OPERATOR, "", decorator.replace("linux", "darwin"))))
        self.assertTrue(list(additions(RETAINED_OPERATOR, "", "self.skipTest('no driver')")))
