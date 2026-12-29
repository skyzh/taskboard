"""Schema reuse cannot outlive one sender read or cross ledger connections."""

from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch

from postgres_fixture import disposable_schema
from tasks_storage import Postgres, has_table, read_with_schema_cache, table_columns


class SenderSchemaTest(unittest.TestCase):
    postgres_dsn = None

    def connection(self):
        db = Postgres(disposable_schema(self.postgres_dsn, self.addCleanup)) if self.postgres_dsn else sqlite3.connect(":memory:")
        return self.enterContext(closing(db))

    def test_scope_and_cleanup_after_failure(self):
        db = self.connection()
        other = self.connection()
        db.execute("CREATE TABLE sample (id INTEGER)")
        statements = []
        if self.postgres_dsn:
            execute = self.enterContext(patch.object(db, "execute", wraps=db.execute))
        else:
            db.set_trace_callback(statements.append)
        with self.assertRaisesRegex(ValueError, "retry"), read_with_schema_cache(db):
            self.assertTrue(has_table(db, "sample"))
            self.assertFalse(has_table(other, "sample"))
            self.assertEqual(table_columns(other, "sample"), set())
            table_columns(db, "sample").clear()
            self.assertEqual(table_columns(db, "sample"), {"id"})
            self.assertTrue(has_table(db, "sample"))
            self.assertFalse(has_table(db, "later"))
            if self.postgres_dsn:
                statements = [call.args[0] for call in execute.call_args_list]
            self.assertEqual(sum(s.startswith("SELECT") for s in statements), 3)
            raise ValueError("retry")
        db.execute("ALTER TABLE sample ADD COLUMN revision INTEGER")
        db.execute("CREATE TABLE later (id INTEGER)")
        self.assertTrue(has_table(db, "later"))
        with read_with_schema_cache(db):
            self.assertEqual(table_columns(db, "sample"), {"id", "revision"})
