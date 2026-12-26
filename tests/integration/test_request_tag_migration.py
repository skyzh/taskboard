"""Retained readers and explicit adoption of per-request tags."""

from contextlib import closing

import test_tasks_service as fixture
from taskboard_server import migrate as migrations
from tasks_storage import SCHEMA_REVISION_TABLE, write


class RequestTagMigrationTest(fixture.BackendTestCase):
    def test_populated_upgrade_and_transactional_rollback(self):
        board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        board.setUp()
        self.addCleanup(board.doCleanups)

        def restart(**kwargs):
            board.provider = fixture.FixtureRaft()
            return board.app(portal_reader=True, **kwargs)

        restart()
        engine = (migrations.postgres_engine(board.postgres_dsn) if board.postgres_dsn
                  else migrations.sqlite_engine(board.database))
        self.addCleanup(engine.dispose)
        tables = ("attention_requests", "attention_fyi_revisions")
        with closing(board.connect()) as db, write(db):
            for table in tables:
                db.execute(f"ALTER TABLE {table} DROP COLUMN tags")
            db.execute(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = ?", (migrations.WAKE_AUDIT,))
            db.execute("DROP INDEX release_tasks_by_task")
            db.execute("INSERT INTO tasks (id, title, dri, brief) VALUES (1, 'Review', 'Avery', 'Read')")
            db.execute("""INSERT INTO attention_requests
                       (id, task_id, sender, recipient, reason, links, raised_at, intent)
                       VALUES (1, 1, 'Avery', 'Sam', 'Current', '[]', '2030-04-01T00:00:00Z', 'fyi')""")
            db.execute("""INSERT INTO attention_fyi_revisions
                       (request_id, revision, reason, links, superseded_at)
                       VALUES (1, 0, 'Previous', '[]', '2030-04-01T00:01:00Z')""")

        for revision in (migrations.WAKE_AUDIT, migrations.RELEASE_LOOKUP):
            restart()
            restart(schema_startup="validate-only")
            self.assertEqual(restart(schema_operation="check")["recorded_revision"], revision)
            if revision == migrations.WAKE_AUDIT:
                self.assertEqual(restart(schema_operation="upgrade")["applied_revision"], migrations.RELEASE_LOOKUP)

        with self.assertRaisesRegex(RuntimeError, "abort after tags"):
            with migrations.migration(engine, apply=True, explicit_upgrade=True) as (connection, report):
                self.assertEqual(report["applied_revision"], migrations.REQUEST_TAGS)
                migrations.require_request_tags(connection)
                raise RuntimeError("abort after tags")
        self.assertEqual(migrations.migrate(engine)["recorded_revision"], migrations.RELEASE_LOOKUP)
        with engine.connect() as connection:
            for table in tables:
                self.assertNotIn("tags", connection.exec_driver_sql(f"SELECT * FROM {table}").keys())

        for target in (migrations.REQUEST_TAGS, migrations.TICKET_CREATES, migrations.SUMMARY_OWNER):
            self.assertEqual(restart(schema_operation="upgrade")["applied_revision"], target)
            restart(schema_startup="validate-only")
            restart()
            with engine.connect() as connection:
                for table, label in zip(tables, ("Current", "Previous")):
                    self.assertEqual(connection.exec_driver_sql(f"SELECT reason, tags FROM {table}").one(),
                                     (label, "[]"))
        with engine.begin() as connection:
            connection.exec_driver_sql("ALTER TABLE attention_fyi_revisions DROP COLUMN tags")
        for mode in ("auto", "validate-only"):
            with self.assertRaisesRegex(ValueError, "attention_fyi_revisions.tags"):
                restart(schema_startup=mode)
