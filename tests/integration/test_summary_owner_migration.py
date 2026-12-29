"""Exercise explicit Summary index adoption and retained readers."""

from contextlib import closing
import sqlite3
from unittest.mock import patch

import legacy_creates
import test_tasks_service as fixture

from taskboard_server import migrate
from tasks_storage import SCHEMA_REVISION_TABLE, write
from tasks_storage_import import import_snapshot


class SummaryOwnerMigrationTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.restart()
        self.engine = (migrate.postgres_engine(self.board.postgres_dsn) if self.postgres_dsn
                       else migrate.sqlite_engine(self.board.database))
        self.addCleanup(self.engine.dispose)

    def restart(self, **options):
        self.board.provider = fixture.FixtureRaft()
        return self.board.app(portal_reader=True, **options)

    def indexed(self):
        with self.engine.connect() as connection:
            return migrate.index_definition(connection, "events", "events_summary_owner") is not None

    def test_explicit_upgrade_rollback_and_restart(self):
        self.assertEqual(self.indexed(), not self.postgres_dsn)
        with closing(self.board.connect()) as db, write(db):
            if not self.postgres_dsn:
                db.execute("DROP INDEX events_summary_owner")
            db.execute(legacy_creates.TABLE)
            db.execute(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = ?", (migrate.TICKET_CREATES,))
            db.execute("INSERT INTO tasks (id, title, dri, brief) VALUES (1, 'Review', 'Avery', 'Read')")
            for number, context in enumerate(('{}', '{"goal_occurrence":"review"}',
                                              '{"goal_run":{"stage":"complete"}}'), 1):
                db.execute("""INSERT INTO events (id, task_id, action, actor, at, state, note, links, context)
                              VALUES (?, 1, 'log', 'Avery', '2030-04-01T00:00:00Z', 'ready', '', '[]', ?)""",
                           (number, context))
        self.restart(schema_startup="validate-only")
        self.assertFalse(self.indexed())
        with self.assertRaisesRegex(RuntimeError, "abort after index"):
            with migrate.migration(self.engine, apply=True, explicit_upgrade=True) as (connection, report):
                self.assertEqual(report["applied_revision"], migrate.SUMMARY_OWNER)
                definition = migrate.index_definition(connection, "events", "events_summary_owner")
                self.assertEqual(definition is not None, not self.postgres_dsn)
                raise RuntimeError("abort after index")
        self.assertFalse(self.indexed())
        self.assertEqual(migrate.migrate(self.engine)["recorded_revision"], migrate.TICKET_CREATES)
        self.assertEqual(self.restart(schema_operation="upgrade")["applied_revision"], migrate.SUMMARY_OWNER)
        self.restart(schema_startup="validate-only")
        self.assertEqual(self.indexed(), not self.postgres_dsn)
        with closing(self.board.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE task_id=1").fetchone()[0], 3)
            if not self.postgres_dsn:
                rows = db.execute("""SELECT id FROM events INDEXED BY events_summary_owner
                                     WHERE task_id=1 AND action='log' AND
                                     (json_extract(context, '$.goal_occurrence') IS NOT NULL OR
                                      json_extract(context, '$.goal_run.stage')='complete') ORDER BY id""")
                self.assertEqual([row[0] for row in rows], [2, 3])

    def test_sqlite_damaged_index_or_missing_tags_rejected_before_import(self):
        source_board = self.board.predecessor()
        if self.postgres_dsn:
            source_board.app(portal_reader=True)
        engine = migrate.sqlite_engine(source_board.database)
        self.addCleanup(engine.dispose)
        snapshot = source_board.database.with_name("broken-owner.sqlite3")
        for ddl, error in (
            ("DROP INDEX events_summary_owner", "events_summary_owner"),
            ("CREATE INDEX events_summary_owner ON events(id)", "events_summary_owner"),
            ("ALTER TABLE attention_requests DROP COLUMN tags", "attention_requests.tags"),
        ):
            with closing(source_board.connect()) as db, write(db):
                db.execute(ddl)
            with self.assertRaisesRegex(ValueError, error):
                source_board.app(portal_reader=True, schema_startup="validate-only")
            with closing(source_board.connect()) as source, closing(sqlite3.connect(snapshot)) as target:
                source.backup(target)
            with patch("tasks_storage_import.prepare_postgres") as prepare:
                with self.assertRaisesRegex(ValueError, error):
                    import_snapshot(snapshot, self.board.postgres_dsn or "unused")
                prepare.assert_not_called()
            if self.postgres_dsn:
                self.restart(schema_startup="validate-only")
            if ddl.startswith("CREATE"):
                with engine.begin() as connection:
                    connection.exec_driver_sql("DROP INDEX events_summary_owner")
                    connection.exec_driver_sql("CREATE INDEX " + migrate.summary_owner.INDEX)
