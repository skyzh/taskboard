"""Exercise migration and import with fictional device state and no delivery."""

from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch

import tasks_browser_push as push
from tasks_storage import table_columns, write
from tasks_storage_import import import_snapshot
from taskboard_server.migrations import browser_push as storage
import test_tasks_service as fixture


class BrowserPushStorageTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.config = push.Configuration("fixture", self.fail)
        self.start(False)

    def start(self, enabled=True, **options):
        self.board.provider = fixture.FixtureRaft()
        return self.board.app(portal_reader=True, browser_push_config=self.config if enabled else None, **options)

    def columns(self):
        with closing(self.board.connect()) as db:
            return table_columns(db, storage.SUBSCRIPTIONS)

    def test_upgrade_preserves_enrollment_and_receipts(self):
        self.assertFalse(self.columns())
        with closing(self.board.connect()) as db, write(db):
            db.execute(storage.subscriptions(1))
            db.execute(storage.CREATE_INDEX)
            db.execute(storage.CREATE_RECEIPTS)
            db.execute("""INSERT INTO browser_push_subscriptions
                          VALUES ('device', 'reader', 'session', 'stub', 'stub', NULL, 'current', 'current')""")
            db.execute("INSERT INTO browser_push_receipts VALUES ('device', 'question', 1)")
        legacy = self.columns()
        self.start(False)
        self.start(schema_operation="check-upgrade")
        self.assertEqual(self.columns(), legacy)
        with self.assertRaisesRegex(ValueError, "category_preferences"):
            self.start(schema_startup="validate-only")

        install = storage.install

        def interrupt(db, width):
            install(db, width)
            raise RuntimeError("stop after upgrade")

        with patch.object(storage, "install", interrupt), self.assertRaisesRegex(RuntimeError, "stop after upgrade"):
            self.start()
        self.assertEqual(self.columns(), legacy)
        self.start(schema_operation="upgrade")
        self.start()
        self.start(schema_startup="validate-only")
        with closing(self.board.connect()) as db, write(db):
            row = db.execute("SELECT * FROM browser_push_subscriptions").fetchone()
            self.assertTrue(push.includes_details(row))
            self.assertEqual(push.categories(row), push.DEFAULT_CATEGORIES)
            self.assertEqual(db.execute("""INSERT INTO browser_push_receipts VALUES ('device', 'question', 1)
                                           ON CONFLICT DO NOTHING""").rowcount, 0)
            db.execute("DELETE FROM browser_push_subscriptions")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM browser_push_receipts").fetchone()[0], 0)

    def test_no_automatic_replacement_of_missing_receipts(self):
        self.start()
        with closing(self.board.connect()) as db, write(db):
            db.execute("DROP TABLE browser_push_receipts")
        for enabled in (False, True):
            for policy in ("validate-only", "auto"):
                with self.assertRaisesRegex(ValueError, "Restore a verified backup"):
                    self.start(enabled, schema_startup=policy)
        with closing(self.board.connect()) as db:
            self.assertFalse(table_columns(db, storage.RECEIPTS))

    def test_disabled_storage_still_requires_receipt_keys_and_recipient_index(self):
        for subscriptions, index, receipts in (
            (storage.subscriptions(0).replace(" UNIQUE", ""), storage.CREATE_INDEX, storage.CREATE_RECEIPTS),
            (storage.subscriptions(0), storage.CREATE_INDEX.replace("(recipient)", "(session)"), storage.CREATE_RECEIPTS),
            (storage.subscriptions(0), storage.CREATE_INDEX, storage.CREATE_RECEIPTS.replace(" ON DELETE CASCADE", "")),
            (storage.subscriptions(0), storage.CREATE_INDEX,
             storage.CREATE_RECEIPTS.replace(", PRIMARY KEY (endpoint, kind, ask_id)", "")),
        ):
            with self.subTest(index=index, receipts=receipts):
                with closing(self.board.connect()) as db, write(db):
                    db.execute("DROP TABLE IF EXISTS browser_push_receipts")
                    db.execute("DROP TABLE IF EXISTS browser_push_subscriptions")
                    for statement in (subscriptions, index, receipts):
                        db.execute(statement)
                with self.assertRaisesRegex(ValueError, "Restore a verified backup"):
                    self.start(False)
                with self.assertRaisesRegex(ValueError, "Restore a verified backup"):
                    self.start(schema_operation="upgrade")
                self.assertNotIn("detailed_enrollment", self.columns())


class BrowserPushImportTest(unittest.TestCase):
    def test_even_empty_or_partial_push_storage_stops_before_destination(self):
        board = fixture.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        board.app(browser_push_config=push.Configuration("fixture", self.fail))
        for missing in (None, storage.SUBSCRIPTIONS, storage.RECEIPTS):
            with self.subTest(missing=missing):
                path = board.scratch / f"snapshot-{missing}.sqlite"
                with closing(sqlite3.connect(board.database)) as src, closing(sqlite3.connect(path)) as dest:
                    src.backup(dest)
                    if missing:
                        dest.execute(f"DROP TABLE {missing}")
                before = path.read_bytes()
                with patch("tasks_storage_import.prepare_postgres") as prepare:
                    with self.assertRaisesRegex(ValueError, "private browser push storage"):
                        import_snapshot(path, "unused")
                    prepare.assert_not_called()
                self.assertEqual(path.read_bytes(), before)
