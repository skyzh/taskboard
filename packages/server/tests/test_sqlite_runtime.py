"""Check fixed-board leases using local SQLite files and worker threads."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase

from taskboard_server.sqlite_runtime import SQLiteRuntime
from tasks_storage import read, write


class SQLiteRuntimeTest(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "board"
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE items (name TEXT)")
        self.runtime = SQLiteRuntime(self.path, max_idle=1)
        self.addCleanup(self.runtime.close)

    def test_reuse_preserves_commits_and_rolls_back_unfinished_requests(self):
        with self.assertRaisesRegex(ValueError, "request failed"):
            with self.runtime.connection() as first:
                self.assertIsInstance(first, sqlite3.Connection)
                with write(first):
                    first.execute("INSERT INTO items VALUES ('saved')")
                first.execute("INSERT INTO items VALUES ('uncommitted')")
                raise ValueError("request failed")
        with self.runtime.connection() as second:
            self.assertIs(first, second)
            self.assertFalse(second.in_transaction)
            with read(second):
                self.assertEqual([row["name"] for row in second.execute("SELECT * FROM items")], ["saved"])

    def test_request_settings_and_callbacks_do_not_leak(self):
        calls = []
        with self.runtime.connection() as db:
            db.execute("PRAGMA busy_timeout = 15")
            db.execute("PRAGMA foreign_keys = OFF")
            db.row_factory = None
            db.text_factory = bytes
            db.isolation_level = None
            db.set_trace_callback(calls.append)
            db.set_progress_handler(lambda: calls.append("progress"), 1)
            db.set_authorizer(lambda *args: calls.append("auth") or sqlite3.SQLITE_OK)
            db.create_function("request_match", 1, lambda value: calls.append(value) or 1, deterministic=True)
            self.assertEqual(db.execute("SELECT request_match('first')").fetchone()[0], 1)
        calls.clear()
        with self.runtime.connection() as other:
            self.assertIs(db, other)
            self.assertIs(other.row_factory, sqlite3.Row)
            self.assertEqual(other.isolation_level, "")
            self.assertEqual(other.execute("SELECT 'value' AS name").fetchone()["name"], "value")
            self.assertEqual(other.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
            self.assertEqual(other.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            with self.assertRaises(sqlite3.OperationalError):
                other.execute("SELECT request_match('second')")
            self.assertEqual(calls, [])

    def test_exclusive_checkout_and_cross_thread_reuse(self):
        def borrow():
            with self.runtime.connection() as db:
                self.assertEqual(db.execute("SELECT 1").fetchone()[0], 1)
                return db

        with ThreadPoolExecutor(max_workers=1) as executor:
            first = self.runtime.acquire()
            with self.assertRaises(sqlite3.ProgrammingError):
                executor.submit(first.close).result()
            second = executor.submit(borrow).result()
            self.assertIsNot(first, second)
            self.assertIs(first.writer_lock, second.writer_lock)
            first.close()
            with self.assertRaises(sqlite3.ProgrammingError):
                first.execute("SELECT 1")
            self.assertIs(borrow(), second)

    def test_shutdown_drains_idle_handles_and_retires_active_leases_on_return(self):
        active = self.runtime.acquire()
        idle = self.runtime.acquire()
        idle.close()
        idle.close()
        self.runtime.close()
        self.runtime.close()
        with self.assertRaises(sqlite3.ProgrammingError):
            idle.execute("SELECT 1")
        with self.assertRaises(RuntimeError):
            self.runtime.acquire()
        self.assertEqual(active.execute("SELECT 1").fetchone()[0], 1)
        active.close()
        with self.assertRaises(sqlite3.ProgrammingError):
            active.execute("SELECT 1")

    def test_unfinished_function_query_retires_handle_and_frees_capacity(self):
        with closing(SQLiteRuntime(self.path, max_active=1, timeout=0)) as runtime:
            with runtime.connection() as first:
                first.create_function("request_match", 1, lambda n: n)
                pending = first.execute("SELECT request_match(1) UNION ALL SELECT request_match(2)")
            with runtime.connection() as second:
                self.assertIsNot(first, second)
                with self.assertRaises(sqlite3.ProgrammingError):
                    pending.fetchone()
                self.assertEqual(second.execute("SELECT 1").fetchone()[0], 1)

    def test_bounded_leases_timeout_and_recover(self):
        with closing(SQLiteRuntime(self.path, max_active=1, timeout=0.01)) as runtime:
            with runtime.connection() as first:
                with self.assertRaisesRegex(sqlite3.OperationalError, "exhausted"):
                    runtime.acquire()
            with runtime.connection() as second:
                self.assertIs(first, second)

    def test_failed_open_returns_the_slot_without_creating_a_ledger(self):
        self.path.unlink()
        with closing(SQLiteRuntime(self.path, max_active=1, timeout=0)) as runtime:
            with self.assertRaises(sqlite3.OperationalError):
                runtime.acquire()
            self.assertFalse(self.path.exists())
            self.path.touch()
            with runtime.connection() as db:
                self.assertEqual(db.execute("SELECT 1").fetchone()[0], 1)
