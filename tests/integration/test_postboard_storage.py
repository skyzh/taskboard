"""Postboards must survive adoption without separating owners from their history."""

from contextlib import closing
import sqlite3
from unittest.mock import patch

from sqlalchemy import event

from taskboard_server.migrate import AGENT_API_USAGE, WATCHED_FYI
from taskboard_server.migrations import postboard_storage as storage
from tasks_storage import SCHEMA_REVISION_TABLE, has_table, write
from tasks_storage_import import import_snapshot
from test_tasks_postboards import replay_postboards
import test_tasks_service as fixtures


class PostboardStorageTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.app = self.start()

    def start(self, **options):
        self.board.provider = fixtures.FixtureRaft()
        return self.board.app(portal_reader=True, project_admin_subject=self.board.provider.people["Sam"]["sub"],
                              **options)

    def change(self, *statements):
        with closing(self.board.connect()) as db, write(db):
            for statement in statements:
                db.execute(statement)

    def refused(self):
        for mode in ({}, {"schema_operation": "check"}, {"schema_operation": "check-upgrade"},
                     {"schema_operation": "upgrade"}):
            with self.subTest(mode=mode), patch("taskboard_server.migrate.bootstrap_writer") as writer:
                with self.assertRaisesRegex(ValueError, "dri_postboard"):
                    self.start(**mode)
                writer.assert_not_called()
        if not self.postgres_dsn:
            with closing(sqlite3.connect(self.board.database)) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
            before = self.board.database.read_bytes()
            with patch("tasks_storage_import.prepare_postgres") as prepare:
                with self.assertRaisesRegex(ValueError, "dri_postboard"):
                    import_snapshot(self.board.database, "unused")
                prepare.assert_not_called()
            self.assertTrue(before == self.board.database.read_bytes())

    def test_populated_adoption_and_repeat(self):
        # Recreate both tables through the predecessor adapter, which
        # widens SQLite INTEGER to BIGINT on PostgreSQL.
        self.change("DROP TABLE dri_postboard_revisions", "DROP TABLE dri_postboards", *storage.SCHEMA)
        data = replay_postboards(self, self.board, self.app)
        self.change("UPDATE dri_postboards SET autonomous_enabled=1 WHERE project='LAB'",
                    "INSERT INTO board_settings VALUES ('fixture', 'keep')")

        def snapshot():
            with closing(self.board.connect()) as db:
                return [[tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY {order}")]
                        for table, order in (("dri_postboards", "project, dri"),
                                             ("dri_postboard_revisions", "project, dri, revision_id"),
                                             ("board_settings", "key"), (SCHEMA_REVISION_TABLE, "version_num"))]

        before = snapshot()
        self.assertEqual([len(rows) for rows in before[:2]], [3, 4])
        for mode in ("check", "check-upgrade", "upgrade", "upgrade"):
            self.start(schema_operation=mode)
            after = snapshot()
            self.assertEqual(after[:2], before[:2])
            self.assertEqual(after[3], before[3])
            self.assertLessEqual(set(before[2]), set(after[2]))
        app = self.start(schema_startup="validate-only")
        path = f"/api/v1/projects/T/postboards/{data['owner']}/revisions"
        owner, _ = self.board.login(app, "Avery")
        other, _ = self.board.login(app, "Blake")
        request = {"content": "Next revision", "expected_revision_id": 1, "source_ticket_ids": []}
        self.board.call(other, path, method="POST", json=request, status=403)
        self.board.call(owner, path, method="POST", json=request)
        self.assertEqual([row["revision_id"] for row in self.board.call(app.test_client(), path).json["items"]], [2, 1])

    def test_partial_and_ambiguous_pair(self):
        self.change("DROP TABLE dri_postboard_revisions")
        self.refused()
        self.change("DROP TABLE dri_postboards")
        self.refused()
        self.change("DROP INDEX events_task_current", f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num='{WATCHED_FYI}'")
        self.refused()

    def test_earlier_pair_installs_atomically(self):
        self.change("INSERT INTO board_settings VALUES ('fixture', 'keep')",
                    "DROP TABLE dri_postboard_revisions", "DROP TABLE dri_postboards",
                    "DROP INDEX events_task_current", "DROP TABLE watched_fyi_receipts",
                    "DROP TABLE watched_fyi_preferences",
                    f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num='{AGENT_API_USAGE}'")

        install = storage.install

        def fail(connection):
            @event.listens_for(connection, "before_cursor_execute")
            def stop(conn, cursor, statement, parameters, context, many):
                if statement.startswith("CREATE TABLE dri_postboard_revisions"):
                    raise RuntimeError("after parent")

            install(connection)

        with patch.object(storage, "install", fail), self.assertRaisesRegex(RuntimeError, "after parent"):
            self.start(schema_operation="upgrade")
        with closing(self.board.connect()) as db:
            for table in storage.TABLES:
                self.assertFalse(has_table(db, table))
            self.assertEqual(db.execute(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").fetchone()[0], AGENT_API_USAGE)
        self.start(schema_operation="upgrade")
        self.start(schema_operation="upgrade")
        self.start(schema_operation="check")
        with closing(self.board.connect()) as db:
            self.assertEqual(db.execute("SELECT value FROM board_settings WHERE key='fixture'").fetchone()[0], "keep")
        replay_postboards(self, self.board, self.start())

    def test_missing_check_or_composite_reference(self):
        parent, history = storage.SCHEMA
        self.change("DROP TABLE dri_postboard_revisions", "DROP TABLE dri_postboards",
                    parent.replace(" CHECK (autonomous_enabled IN (0, 1))", ""), history)
        self.refused()
        self.change("DROP TABLE dri_postboard_revisions", "DROP TABLE dri_postboards", parent,
                    history.split(",\n        FOREIGN KEY")[0] + ")")
        self.refused()

    def test_parent_key_order_and_revision_width(self):
        parent, history = storage.SCHEMA
        self.change("DROP TABLE dri_postboard_revisions", "DROP TABLE dri_postboards",
                    parent.replace("PRIMARY KEY (project, dri)", "PRIMARY KEY (dri, project)"), history)
        self.refused()
        self.change("DROP TABLE dri_postboard_revisions", "DROP TABLE dri_postboards", parent,
                    history.replace("revision_id BIGINT", "revision_id TEXT"))
        self.refused()

    def test_extra_unique_index_would_block_revision_two(self):
        self.change("CREATE UNIQUE INDEX one_revision ON dri_postboard_revisions (project, dri)")
        self.refused()

    def test_populated_legacy_pair_survives_unstamped_adoption(self):
        replay_postboards(self, self.board, self.app)
        self.change("UPDATE dri_postboards SET autonomous_enabled=1",
                    f"DELETE FROM {SCHEMA_REVISION_TABLE}")

        def rows():
            with closing(self.board.connect()) as db:
                return [[tuple(row) for row in db.execute(f"SELECT * FROM {name} ORDER BY 1,2,3")]
                        for name in storage.TABLES]

        before = rows()
        self.start(schema_operation="upgrade")
        self.assertEqual(rows(), before)
        self.start(schema_operation="check")
        self.assertEqual(rows(), before)
