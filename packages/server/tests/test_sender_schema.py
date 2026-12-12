"""Schema reuse cannot outlive one sender read or cross ledger connections."""

from contextlib import closing
import sqlite3
import unittest

from tasks_storage import has_table, read_with_schema_cache, table_columns


class SenderSchemaTest(unittest.TestCase):
    def test_scope_and_cleanup_after_failure(self):
        db = self.enterContext(closing(sqlite3.connect(":memory:")))
        other = self.enterContext(closing(sqlite3.connect(":memory:")))
        db.execute("CREATE TABLE sample (id INTEGER)")
        statements = []
        db.set_trace_callback(statements.append)
        with self.assertRaisesRegex(ValueError, "retry"), read_with_schema_cache(db):
            self.assertTrue(has_table(db, "sample"))
            self.assertFalse(has_table(other, "sample"))
            self.assertEqual(table_columns(other, "sample"), set())
            table_columns(db, "sample").clear()
            self.assertEqual(table_columns(db, "sample"), {"id"})
            self.assertTrue(has_table(db, "sample"))
            self.assertFalse(has_table(db, "later"))
            self.assertEqual(sum(s.startswith("SELECT") for s in statements), 3)
            raise ValueError("retry")
        db.execute("ALTER TABLE sample ADD COLUMN revision INTEGER")
        db.execute("CREATE TABLE later (id INTEGER)")
        self.assertTrue(has_table(db, "later"))
        with read_with_schema_cache(db):
            self.assertEqual(table_columns(db, "sample"), {"id", "revision"})
