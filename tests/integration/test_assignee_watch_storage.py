"""Assignee watches must remain independent of ticket and goal watches."""

from contextlib import closing
import sqlite3
from unittest.mock import patch

from taskboard_server import migrate
from taskboard_server.migrations import assignee_watches as storage
from tasks_storage import SCHEMA_REVISION_TABLE, has_table, write
from tasks_storage_import import import_snapshot
import test_tasks_service as fixtures


class AssigneeWatchStorageTest(fixtures.BackendTestCase):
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

    def state(self):
        with closing(self.board.connect()) as db:
            tables = ("assignee_watches", "task_watches", "goal_watches", "board_settings", SCHEMA_REVISION_TABLE)
            return {name: sorted(tuple(row) for row in db.execute("SELECT * FROM " + name))
                    for name in tables if has_table(db, name)}

    def test_fresh_creation_rolls_back_before_indexes(self):
        def interrupt(connection, statements):
            self.assertTrue(storage.present(connection))
            raise RuntimeError("before indexes")

        with patch.object(migrate, "install_ledger_indexes", interrupt), self.assertRaisesRegex(RuntimeError, "before indexes"):
            self.start()
        self.assertEqual(self.state(), {})
        self.start()
        self.assertEqual(self.state()["assignee_watches"], [])

    def test_adopt_pairs_without_replacing_or_reducing_them(self):
        self.start()
        self.change("INSERT INTO assignee_watches VALUES ('x','a'), ('x','b'), ('y','a')",
                    "INSERT INTO board_settings VALUES ('fixture', 'keep')")
        before = self.state()
        self.assertEqual(len(before["assignee_watches"]), 3)
        self.change(f"DELETE FROM {SCHEMA_REVISION_TABLE}")
        for mode in ("upgrade", "check", "upgrade"):
            self.start(schema_operation=mode)
            self.assertEqual(self.state(), before)

    def test_missing_only_installed_on_write_and_rolled_back_with_finish(self):
        self.start()
        self.change("DROP TABLE assignee_watches")
        before = self.state()
        for mode in (dict(schema_operation="check"), dict(schema_operation="check-upgrade"),
                     dict(schema_startup="validate-only")):
            with self.assertRaisesRegex(ValueError, "assignee_watches"):
                self.start(**mode)
            self.assertEqual(self.state(), before)
        with patch("taskboard_server.startup_schema.validate_connection", side_effect=RuntimeError("finish")):
            with self.assertRaisesRegex(RuntimeError, "finish"):
                self.start(schema_operation="upgrade")
        self.assertEqual(self.state(), before)
        with self.assertLogs(storage.__name__, level="WARNING") as warnings:
            self.start()
        self.assertIn(storage.REVIEW, warnings.output[0])
        self.assertEqual(self.state(), dict(before, assignee_watches=[]))

    def test_recheck_after_lock(self):
        self.start()
        original = migrate.prepare_connection

        def changed(connection, **options):
            original(connection, **options)
            connection.exec_driver_sql("CREATE UNIQUE INDEX one_owner ON assignee_watches (watcher)")

        with patch.object(migrate, "prepare_connection", changed), patch.object(migrate, "bootstrap_writer") as writer:
            with self.assertRaisesRegex(ValueError, "assignee_watches"):
                self.start()
            writer.assert_not_called()
        self.start(schema_operation="check")

    def test_refuse_before_wal_writer_and_import(self):
        self.start()
        table = storage.TABLE
        cases = [(table.replace("watcher, owner", "owner, watcher"),),
                 (table.replace("owner TEXT", "owner INTEGER"),),
                 (table.replace("PRIMARY KEY", "UNIQUE"),),
                 (table, "CREATE UNIQUE INDEX one_owner ON assignee_watches (watcher)")]
        if self.postgres_dsn:
            cases.append((table.replace("CREATE TABLE", "CREATE UNLOGGED TABLE"),))
        else:
            # PostgreSQL implicitly marks both primary key columns NOT NULL.
            cases.append((table.replace("watcher TEXT NOT NULL", "watcher TEXT"),))
        for statements in cases:
            self.change("DROP TABLE assignee_watches", *statements)
            if not self.postgres_dsn:
                with closing(sqlite3.connect(self.board.database)) as db:
                    self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
                before = self.board.database.read_bytes()
                with patch("tasks_storage_import.prepare_postgres") as prepare:
                    with self.assertRaisesRegex(ValueError, "assignee_watches"):
                        import_snapshot(self.board.database, "unused")
                    prepare.assert_not_called()
            for mode in ({}, {"schema_operation": "upgrade"}, {"schema_operation": "check"}):
                with self.subTest(statements=statements, mode=mode), patch.object(migrate, "bootstrap_writer") as writer:
                    with self.assertRaisesRegex(ValueError, "assignee_watches"):
                        self.start(**mode)
                    writer.assert_not_called()
            if not self.postgres_dsn:
                self.assertTrue(before == self.board.database.read_bytes())
