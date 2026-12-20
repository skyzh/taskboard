"""Reports tab state must survive adoption, including departed visits."""

from contextlib import closing
import sqlite3
from unittest.mock import patch

from taskboard_server import migrate, reports_presence
from taskboard_server.migrations import presence_storage
from tasks_storage import SCHEMA_REVISION_TABLE, has_table, write
from tasks_storage_import import import_snapshot
import test_tasks_service as fixtures


class PresenceStorageTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)

    def start(self, **options):
        self.board.provider = fixtures.FixtureRaft()
        return self.board.app(portal_reader=True, **options)

    def change(self, *statements):
        with closing(self.board.connect()) as db, write(db):
            for statement in statements:
                db.execute(statement)

    def test_fresh_install_rolls_back_with_indexes(self):
        def fail(connection, statements):
            connection.exec_driver_sql(next(s for s in statements if "reports_presence_expiry" in s))
            raise RuntimeError("after expiry index")

        with patch.object(migrate, "install_ledger_indexes", fail), self.assertRaisesRegex(RuntimeError, "after expiry"):
            self.start()
        with closing(self.board.connect()) as db:
            self.assertFalse(has_table(db, "reports_presence"))
        self.start()
        self.start(schema_operation="check")

    def test_populated_adoption_keeps_departures_and_settings(self):
        _, viewer = self.board.login(self.start(), "Sam")
        with closing(self.board.connect()) as db, write(db), patch.object(reports_presence, "time", return_value=1000):
            for tab in ("a", "b"):
                reports_presence.update(db, viewer, tab, 2**33, "T", leave=tab == "b")
        self.change("INSERT INTO board_settings VALUES ('fixture', 'keep')",
                    "DROP INDEX reports_presence_expiry", "DROP INDEX reports_presence_project",
                    f"DELETE FROM {SCHEMA_REVISION_TABLE}")

        def state():
            with closing(self.board.connect()) as db:
                self.assertEqual(db.execute("SELECT value FROM board_settings WHERE key='fixture'").fetchone()[0], "keep")
                return [tuple(row) for row in db.execute("SELECT * FROM reports_presence ORDER BY view_id")]

        before = state()
        self.assertEqual(len(before), 2)
        for mode in ("upgrade", "check", "upgrade", "check"):
            self.start(schema_operation=mode)
            self.assertEqual(state(), before)
        with closing(self.board.connect()) as db, write(db), patch.object(reports_presence, "time", return_value=1010):
            self.assertEqual(reports_presence.update(db, viewer, "b", 2**33, "T", leave=False)["count"], 1)
        self.assertEqual(state(), before)

    def refused(self):
        if not self.postgres_dsn:
            with closing(sqlite3.connect(self.board.database)) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
            before = self.board.database.read_bytes()
            with patch("tasks_storage_import.prepare_postgres") as prepare:
                with self.assertRaisesRegex(ValueError, "reports_presence"):
                    import_snapshot(self.board.database, "unused")
                prepare.assert_not_called()
        for mode in ({}, {"schema_operation": "check"}, {"schema_operation": "check-upgrade"},
                     {"schema_operation": "upgrade"}):
            with self.subTest(mode=mode), patch.object(migrate, "bootstrap_writer") as writer:
                with self.assertRaisesRegex(ValueError, "reports_presence"):
                    self.start(**mode)
                writer.assert_not_called()
        if not self.postgres_dsn:
            self.assertTrue(before == self.board.database.read_bytes())

    def test_missing_or_weakened_tab_storage_stops_before_preparation(self):
        self.start()
        self.change("DROP TABLE reports_presence")
        self.refused()
        table = presence_storage.TABLE
        for ddl in (table.replace(" REFERENCES board_principals (ledger_key)", ""),
                    table.replace("PRIMARY KEY (viewer, view_id)", "PRIMARY KEY (viewer)"),
                    table.replace("visit BIGINT", "visit TEXT"),
                    table.replace("active BOOLEAN NOT NULL", "active BOOLEAN")):
            self.change(ddl)
            self.refused()
            self.change("DROP TABLE reports_presence")
        self.change(table, "CREATE UNIQUE INDEX one_tab ON reports_presence (viewer)")
        self.refused()
        if self.postgres_dsn:
            self.change("DROP INDEX one_tab", "ALTER TABLE reports_presence SET UNLOGGED")
            self.refused()
