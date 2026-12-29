"""Check operator reads against a disposable board through its shared runtime."""

from contextlib import closing
import json
import sys
from types import SimpleNamespace
from unittest.mock import patch

import tasks_extensions
import tasks_storage
import test_tasks_service as fixture
from tools.checkout import ROOT
import watches


class ReleaseStorageTest(fixture.BackendTestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(ROOT / "tools/release"), *sys.path]))
        import release_storage
        import reporting_hold

        self.storage = release_storage
        self.hold = reporting_hold
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.board.doCleanups)
        self.board.setUp()
        _, self.owner = self.board.login(self.board.app(portal_reader=True), "Avery")
        ledger = (tasks_storage.ScheduleBoard(self.board.scratch / "plan", self.board.postgres_dsn)
                  if self.postgres_dsn else self.board.database)
        runtime = self.enterContext(closing(tasks_storage.worker_runtime(ledger)))
        self.layout = SimpleNamespace(database=ledger, runtime=runtime)

    def test_schema_and_nonblocking_writer_use_owner(self):
        from taskboard_server.migrate import application_head

        identity, revision = self.storage.schema(self.layout)
        self.assertEqual(revision, application_head())
        self.assertEqual(self.storage.writer_revision(self.layout), revision)
        self.assertTrue(self.storage.before_conversion(self.layout, dict(identity=identity, revision=revision)))
        self.assertFalse(self.storage.before_conversion(self.layout, dict(identity="other", revision=revision)))
        with self.layout.runtime.connection() as db, tasks_storage.write(db):
            with self.assertRaises(tasks_storage.ledger_errors()):
                self.storage.writer_revision(self.layout)
        self.assertEqual(self.storage.writer_revision(self.layout), revision)

    def test_inventory_remains_stable_through_conversion_and_detects_drift(self):
        old = {"reporting-lines:hidden": json.dumps({"agent": "manager"})}
        with self.layout.runtime.connection() as db, tasks_storage.write(db):
            for kind, key in (("agent", "agent"), ("human", "manager")):
                db.execute("INSERT INTO board_principals (server_id,kind,subject,ledger_key) VALUES (?,?,?,?)",
                           (fixture.SERVER, kind, key, key))
            db.execute("INSERT INTO board_settings VALUES (?,?)", next(iter(old.items())))
        with self.layout.runtime.connection() as db, tasks_storage.read(db):
            original = self.hold.reporting_snapshot(db)
        self.assertFalse(original["converted"])
        runtime = self.layout.runtime
        with patch.object(runtime, "connection", wraps=runtime.connection) as lease:
            self.assertEqual(self.storage.reporting_state(self.layout, None), original)
            lease.assert_called_once_with()
        with self.layout.runtime.connection() as db, tasks_storage.write(db):
            db.execute("DELETE FROM board_settings WHERE key='reporting-lines:hidden'")
            db.execute("INSERT INTO board_settings VALUES ('reporting-lines-before-cutover',?)", (json.dumps(old),))
            db.execute("INSERT INTO board_settings VALUES ('reporting-lines',?)", (old["reporting-lines:hidden"],))
        self.assertEqual(self.storage.reporting_state(self.layout, None), dict(original, converted=True))
        self.assertEqual(self.hold.inventory(self.layout, converted=True), original["inventory"])
        with self.layout.runtime.connection() as db, tasks_storage.write(db):
            db.execute("UPDATE board_settings SET value='{}' WHERE key='reporting-lines'")
        with self.assertRaisesRegex(ValueError, "assignments differ"):
            self.storage.reporting_state(self.layout, True)

    def test_deployment_receipt_requires_exact_task_source_and_key(self):
        self.board.seed_ticket("Check release", dri=self.owner, step="Verify the receipt.")
        key = "release:1:deployed:fixture:release-main-fixture"
        with self.layout.runtime.connection() as db, tasks_storage.write(db):
            source = watches.link_source(db, 1, "github", "sample/board#9", "https://github.com/sample/board/pull/9")
            self.assertTrue(tasks_extensions.accept_delivery(db, 1, source, key))
        runtime = self.layout.runtime
        with patch.object(runtime, "connection", wraps=runtime.connection) as lease:
            self.assertTrue(self.storage.deployment_recorded(self.layout, 1, source, key))
            lease.assert_called_once_with()
        for args in ((2, source, key), (1, source + 1, key), (1, source, key + "-other")):
            self.assertFalse(self.storage.deployment_recorded(self.layout, *args))
