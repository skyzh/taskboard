"""Keep project creation grants intact across service upgrades and snapshot import."""

from snapshot_fixture import restore
from contextlib import closing
from unittest.mock import patch

from alembic.script import ScriptDirectory

from taskboard_server import project_admin
from taskboard_server.migrations import admin_grants
import tasks_storage
import tasks_storage_import
import test_tasks_service as fixtures


class ProjectAdminGrantUpgradeTest(fixtures.BackendTestCase):
    def board(self, dsn=None):
        board = fixtures.TasksServiceTest(postgres_dsn=dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        return board

    def populate(self, board):
        app = board.app(portal_reader=True)
        _, principal = board.login(app, "Avery")
        with closing(board.connect()) as db, tasks_storage.write(db):
            self.assertTrue(project_admin.set_grant(db, principal, True))
        return principal

    def grants(self, board):
        with closing(board.connect()) as db:
            return [row[0] for row in db.execute("SELECT principal FROM project_admin_grants ORDER BY principal")]

    def test_retained_grant_survives_interruption_upgrade_and_reopen(self):
        board = self.board(self.postgres_dsn)
        with patch.object(ScriptDirectory, "get_current_head", return_value="0025_ticket_creates"):
            principal = self.populate(board)

        install = admin_grants.install

        def interrupt(connection):
            install(connection)
            # Skip the empty in-memory reference built before service preparation.
            row = connection.execute("SELECT principal FROM project_admin_grants").fetchone()
            if row is None:
                return
            self.assertEqual(row[0], principal)
            self.assertEqual(connection.execute("DELETE FROM project_admin_grants").rowcount, 1)
            self.assertIsNone(connection.execute("SELECT principal FROM project_admin_grants").fetchone())
            raise RuntimeError("interrupt grant preparation")

        with patch.object(admin_grants, "install", side_effect=interrupt):
            with self.assertRaisesRegex(RuntimeError, "interrupt grant preparation"):
                board.app(schema_operation="upgrade")
        self.assertEqual(self.grants(board), [principal])
        with closing(board.connect()) as db:
            self.assertEqual(db.execute("SELECT version_num FROM taskboard_schema_revision").fetchone()[0],
                             "0025_ticket_creates")

        board.app(schema_operation="upgrade")
        with closing(board.connect()) as db:
            self.assertEqual(db.execute("SELECT version_num FROM taskboard_schema_revision").fetchone()[0],
                             "0026_summary_owner")
        board.app(schema_operation="upgrade")
        with closing(board.connect()) as db:
            self.assertEqual(db.execute("SELECT version_num FROM taskboard_schema_revision").fetchone()[0],
                             "0027_requester_reviews")
        board.app(schema_operation="upgrade")
        with closing(board.connect()) as db:
            self.assertEqual(db.execute("SELECT version_num FROM taskboard_schema_revision").fetchone()[0],
                             "0030_legacy_create_receipts")
            self.assertTrue(tasks_storage.has_table(db, "ticket_create_receipts"))
        board.app(schema_startup="validate-only")
        self.assertEqual(self.grants(board), [principal])

    def test_read_only_validation_rejects_missing_grants(self):
        board = self.board(self.postgres_dsn)
        self.populate(board)
        with closing(board.connect()) as db, tasks_storage.write(db):
            db.execute("DROP TABLE project_admin_grants")
        with self.assertRaisesRegex(ValueError, "project_admin_grants"):
            board.app(schema_startup="validate-only")
        with closing(board.connect()) as db:
            self.assertFalse(tasks_storage.has_table(db, "project_admin_grants"))

    def test_snapshot_preserves_grants_before_first_startup(self):
        source = self.board()
        principal = self.populate(source)
        target = self.board(self.postgres_dsn)
        copy = tasks_storage_import.copy_table

        def interrupt(snapshot, destination, table):
            count = copy(snapshot, destination, table)
            if table == "project_admin_grants":
                self.assertEqual(count, 1)
                raise RuntimeError("interrupt grant import")
            return count

        if self.postgres_dsn:
            with patch.object(tasks_storage_import, "copy_table", side_effect=interrupt):
                with self.assertRaisesRegex(RuntimeError, "interrupt grant import"):
                    restore(source.database, target)
            with closing(target.connect()) as db:
                self.assertFalse(tasks_storage.has_table(db, "project_admin_grants"))
        else:
            def abort(counts):
                self.assertEqual(counts["project_admin_grants"], 1)
                raise RuntimeError("interrupt grant import")

            with self.assertRaisesRegex(RuntimeError, "interrupt grant import"):
                restore(source.database, target, after_copy=abort)
            self.assertFalse(target.database.exists())
        self.assertEqual(self.grants(source), [principal])

        copied = restore(source.database, target)
        self.assertEqual(copied["project_admin_grants"], 1)
        self.assertEqual(self.grants(target), [principal])
        self.assertEqual(self.grants(source), [principal])

        # Model a known legacy source without grant storage, never a damaged grant ledger.
        legacy = self.board()
        legacy.app()
        with closing(legacy.connect()) as db, tasks_storage.write(db):
            db.execute("DROP TABLE project_admin_grants")
        empty = self.board(self.postgres_dsn)
        copied = restore(legacy.database, empty)
        self.assertNotIn("project_admin_grants", copied)
        self.assertEqual(self.grants(empty), [])
