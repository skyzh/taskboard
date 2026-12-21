"""Ticket watch adoption preserves separate Summary and Inbox cutoffs."""

from contextlib import closing
import sqlite3
from unittest.mock import patch

from taskboard_server import migrate
from tasks_storage import SCHEMA_REVISION_TABLE, has_table, write
from tasks_storage_import import import_snapshot
import test_tasks_service as fixtures
import watches


class TicketWatchStorageTest(fixtures.BackendTestCase):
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

    def seed(self):
        author, _ = self.board.login(self.start(), "Avery")
        self.board.action(author, "create-task", {"title": "Sample", "step": "Check."})
        self.change("INSERT INTO board_settings VALUES ('fixture','keep')",
                    "INSERT INTO task_watches VALUES (1,'a',7,'summary_and_inbox',NULL,1),"
                    "(1,'b',0,'summary_only',0,1), (1,'c',2,'summary_and_inbox',8,0)")

        self.start()  # Settle the existing goal review receipt marker before comparing settings.

    def state(self):
        with closing(self.board.connect()) as db:
            tables = ("task_watches", "goal_watches", "assignee_watches", "board_settings", SCHEMA_REVISION_TABLE)
            return {name: sorted(tuple(row) for row in db.execute("SELECT * FROM " + name))
                    for name in tables if has_table(db, name)}

    def test_missing_columns_preserve_existing_cursors_and_rollback(self):
        self.seed()
        before = self.state()
        self.change("ALTER TABLE task_watches DROP COLUMN summary_enabled")
        legacy = self.state()
        for mode in ("check", "check-upgrade"):
            with self.assertRaisesRegex(ValueError, r"task_watches\.summary_enabled"):
                self.start(schema_operation=mode)
        with patch("taskboard_server.startup_schema.validate_connection", side_effect=RuntimeError("finish")):
            with self.assertRaisesRegex(RuntimeError, "finish"):
                self.start(schema_operation="upgrade")
        self.assertEqual(self.state(), legacy)
        before["task_watches"] = [row + (1,) for row in legacy["task_watches"]]
        for mode in ("upgrade", "check", "upgrade"):
            self.start(schema_operation=mode)
            self.assertEqual(self.state(), before)

    def test_unstamped_partial_upgrade_does_not_reset_inbox(self):
        self.seed()
        self.change(f"DELETE FROM {SCHEMA_REVISION_TABLE}", "ALTER TABLE task_watches DROP COLUMN watch_mode")
        self.start()
        self.start(schema_startup="validate-only")
        with closing(self.board.connect()) as db:
            rows = db.execute("SELECT watcher, after_event, inbox_after_event, summary_enabled, watch_mode "
                              "FROM task_watches ORDER BY watcher")
            self.assertEqual([tuple(r) for r in rows], [
                ("a", 7, None, 1, "summary_and_inbox"), ("b", 0, 0, 1, "summary_and_inbox"),
                ("c", 2, 8, 0, "summary_and_inbox")])

    def test_rollback_after_each_addition(self):
        from sqlalchemy.engine import Connection

        self.seed()
        for name in watches.TICKET_ADDITIONS:
            self.change(f"ALTER TABLE task_watches DROP COLUMN {name}")
        before = self.state()
        execute = Connection.exec_driver_sql
        for name in watches.TICKET_ADDITIONS:
            def interrupt(connection, statement, *args, **options):
                result = execute(connection, statement, *args, **options)
                if statement.startswith(f"ALTER TABLE task_watches ADD COLUMN {name} "):
                    raise RuntimeError("after addition")
                return result

            with patch.object(Connection, "exec_driver_sql", interrupt), self.assertRaisesRegex(RuntimeError, "after addition"):
                self.start(schema_operation="upgrade")
            self.assertEqual(self.state(), before)
        self.start(schema_operation="upgrade")
        self.assertEqual(self.state()["task_watches"], [
            row + ("summary_and_inbox", None, 1) for row in before["task_watches"]])

    def test_recheck_after_lock(self):
        self.seed()
        original = migrate.prepare_connection

        def changed(connection, **options):
            original(connection, **options)
            connection.exec_driver_sql("DROP TABLE task_watches")

        with patch.object(migrate, "prepare_connection", changed), patch.object(migrate, "bootstrap_writer") as writer:
            with self.assertRaisesRegex(ValueError, "Missing task_watches"):
                self.start()
            writer.assert_not_called()
        self.start(schema_operation="check")

    def refused(self):
        if not self.postgres_dsn:
            with closing(sqlite3.connect(self.board.database)) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
            before = self.board.database.read_bytes()
            with patch("tasks_storage_import.prepare_postgres") as prepare:
                with self.assertRaisesRegex(ValueError, "task_watches"):
                    import_snapshot(self.board.database, "unused")
                prepare.assert_not_called()
        for mode in ({}, {"schema_operation": "upgrade"}, {"schema_operation": "check"}):
            with self.subTest(mode=mode), patch.object(migrate, "bootstrap_writer") as writer:
                with self.assertRaisesRegex(ValueError, "task_watches"):
                    self.start(**mode)
                writer.assert_not_called()
        if not self.postgres_dsn:
            self.assertTrue(before == self.board.database.read_bytes())

    def test_missing_or_damaged_storage_never_replaced(self):
        self.seed()
        self.change("UPDATE task_watches SET inbox_after_event = -1 WHERE watcher = 'b'")
        self.refused()
        self.change("UPDATE task_watches SET inbox_after_event = 0 WHERE watcher = 'b'",
                    "DROP INDEX task_watches_watcher",
                    "CREATE INDEX task_watches_watcher ON task_watches (task_id, watcher)")
        self.refused()
        self.change("DROP TABLE task_watches")
        self.refused()
        table = watches.TICKET_TABLE
        for ddl in (table.replace("REFERENCES tasks (id)", ""), table.replace("task_id, watcher", "watcher, task_id"),
                    table.replace("DEFAULT 1", "DEFAULT 0"), table.replace("inbox_after_event INTEGER", "inbox_after_event TEXT")):
            self.change(ddl)
            self.refused()
            self.change("DROP TABLE task_watches")
        self.change(table, "CREATE UNIQUE INDEX one_watch ON task_watches (watcher)")
        self.refused()
        self.change("DROP TABLE task_watches", f"DELETE FROM {SCHEMA_REVISION_TABLE}")
        self.refused()
