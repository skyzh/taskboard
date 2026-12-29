"""First audit writes install storage inside the caller's transaction."""

from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch

import tasks_audit
from taskboard_server.migrations import audit_storage


class AuditStorageTest(unittest.TestCase):
    def test_record_installs_in_transaction_and_retries_after_rollback(self):
        db = self.enterContext(closing(sqlite3.connect(":memory:")))
        install = audit_storage.install

        def check_install(connection):
            self.assertIs(connection, db)
            self.assertTrue(db.in_transaction)
            install(connection)

        def record():
            tasks_audit.record(db, scope="private", actor="Avery", operation="accept-app-wake",
                               record_type="app-wake:board", record_id="42", at="2026-01-01")

        with patch.object(audit_storage, "install", side_effect=check_install) as installer:
            record()
            installer.assert_called_once_with(db)
            db.rollback()
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='audit_events'").fetchone())
            db.execute("BEGIN")
            record()
            self.assertEqual(installer.call_count, 2)
            self.assertTrue(db.in_transaction)
            db.commit()
        self.assertEqual(db.execute("SELECT id, actor FROM audit_events").fetchall(), [(1, "Avery")])
        self.assertIs(tasks_audit.SCHEMA, audit_storage.SCHEMA)
