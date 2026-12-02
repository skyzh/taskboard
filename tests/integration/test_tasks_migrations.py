"""Exercise the supported Taskboard migration against populated ledgers."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from threading import Event
from time import sleep
import unittest
from unittest.mock import patch

from alembic import command
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.pool import NullPool

import test_tasks_service as fixture
import tasks_service
from taskboard_server import migrate as migrations
from taskboard_server.migrate import PROFILE_BASELINE, WATCHED_FYI, migrate
from tasks_storage import SCHEMA_REVISION_TABLE, open_sqlite


def replay_versioned_profiles(test, board, app, restart, engine):
    owner, owner_id = board.login(app, "Avery")
    board.action(owner, "set-profile", {"role": "Fixture release tester"})
    board.action(owner, "create-task", {"title": "Keep the existing ticket", "step": "Verify the upgrade."})
    test.assertEqual(migrate(engine)["recorded_revision"], WATCHED_FYI)

    with engine.begin() as connection:
        connection.exec_driver_sql(f"DROP TABLE {SCHEMA_REVISION_TABLE}")
        connection.exec_driver_sql("DROP TABLE watched_fyi_receipts")
        connection.exec_driver_sql("DROP TABLE watched_fyi_preferences")
        connection.exec_driver_sql("DROP TABLE agent_api_usage")
        connection.exec_driver_sql("DROP TABLE recurring_review_runs")
        connection.exec_driver_sql("DROP TABLE recurring_review_tickets")
        connection.exec_driver_sql("ALTER TABLE board_principals DROP COLUMN short_role")
    test.assertEqual(migrate(engine)["recognized_revision"], PROFILE_BASELINE)

    upgrade = command.upgrade

    def interrupt_startup(config, revision):
        upgrade(config, revision)
        raise RuntimeError("Fictional startup migration failure")

    with patch.object(command, "upgrade", side_effect=interrupt_startup):
        with test.assertRaisesRegex(RuntimeError, "Fictional startup migration failure"):
            restart()
    test.assertFalse(inspect(engine).has_table(SCHEMA_REVISION_TABLE))
    test.assertEqual(migrate(engine)["recognized_revision"], PROFILE_BASELINE)

    def interrupt_version_write(connection, cursor, statement, parameters, context, executemany):
        if statement.startswith(f"UPDATE {SCHEMA_REVISION_TABLE}"):
            raise RuntimeError("Fictional version-write failure")

    event.listen(engine, "before_cursor_execute", interrupt_version_write)
    try:
        with test.assertRaisesRegex(RuntimeError, "Fictional version-write failure"):
            migrate(engine, apply=True)
    finally:
        event.remove(engine, "before_cursor_execute", interrupt_version_write)

    test.assertFalse(inspect(engine).has_table(SCHEMA_REVISION_TABLE))
    test.assertEqual(migrate(engine)["recognized_revision"], PROFILE_BASELINE)

    owner, signed_id = board.login(restart(), "Avery")
    test.assertEqual(migrate(engine, apply=True)["recorded_revision"], WATCHED_FYI)
    profile = board.call(owner, "/api/v1/session").json["actor"]
    task = board.action(owner, "task", query_string={"id": "T-1"})["task"]
    test.assertEqual((signed_id, profile["role"]), (owner_id, "Fixture release tester"))
    test.assertEqual((task["title"], task["dri"]), ("Keep the existing ticket", owner_id))


def replay_additive_rollback(test, board, restart, engine):
    owner, owner_id = board.login(restart(), "Avery")
    test.assertEqual(migrate(engine)["recorded_revision"], WATCHED_FYI)
    board.action(owner, "create-task", {"title": "Read after rollback", "step": "Review the signed write."})
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX events_task_current")
        connection.exec_driver_sql("INSERT INTO agent_api_usage VALUES ('2026-11-26', 'Avery', 'GET task', 'T', 1, 1)")
    owner, signed_id = board.login(restart(), "Avery")
    task = board.action(owner, "task", query_string={"id": "T-1"})["task"]
    test.assertEqual((task["title"], task["dri"], signed_id), ("Read after rollback", owner_id, owner_id))
    with engine.begin() as connection:
        test.assertIn("events_task_current", {index["name"] for index in inspect(connection).get_indexes("events")})
        test.assertEqual(connection.exec_driver_sql(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").scalar(),
                         "0005_watched_fyi")
        test.assertEqual(connection.exec_driver_sql("SELECT calls FROM agent_api_usage").scalar(), 1)
        connection.exec_driver_sql("ALTER TABLE agent_api_usage DROP COLUMN calls")
        connection.exec_driver_sql("ALTER TABLE agent_api_usage ADD COLUMN "
                                   "calls BIGINT GENERATED ALWAYS AS (1) " +
                                   ("VIRTUAL" if connection.dialect.name == "sqlite" else "STORED") + " NOT NULL")
    with test.assertRaisesRegex(ValueError, "request usage table has an unsupported layout"):
        restart()


def reject_incompatible_profile_definition(test, engine, definition):
    with engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE board_principals DROP COLUMN role")
        connection.exec_driver_sql(f"ALTER TABLE board_principals ADD COLUMN role {definition}")

    def profile_shape():
        return [
            (column["name"], str(column["type"]), column["nullable"], column["default"], column.get("computed"))
            for column in inspect(engine).get_columns("board_principals")
        ]

    before = profile_shape()
    for apply in (False, True):
        with test.assertRaisesRegex(ValueError, "unsupported.*role"):
            migrate(engine, apply=apply)
    with engine.connect() as connection:
        test.assertEqual(connection.exec_driver_sql(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").scalar(),
                         WATCHED_FYI)
    test.assertEqual(profile_shape(), before)


class VersionedProfileMigrationTest(unittest.TestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest()
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.engine = create_engine(
            "sqlite+pysqlite://", creator=lambda: open_sqlite(self.board.database), poolclass=NullPool,
        )
        self.addCleanup(self.engine.dispose)

    def test_sqlite_startup_reports_lock_wait_and_locked_phases(self):
        self.board.app()
        ready = Event()
        attempting = Event()
        prepare_connection = migrations.prepare_connection
        migrate_records = tasks_service.knowledge_records.migrate_records

        def hold_writer():
            with closing(open_sqlite(self.board.database)) as incumbent:
                incumbent.execute("BEGIN IMMEDIATE")
                ready.set()
                self.assertTrue(attempting.wait(5))
                sleep(0.06)
                incumbent.commit()

        def begin(connection, *, initialize):
            attempting.set()
            prepare_connection(connection, initialize=initialize)

        def delayed_knowledge(db):
            sleep(0.03)
            migrate_records(db)

        with ThreadPoolExecutor(max_workers=1) as worker:
            incumbent = worker.submit(hold_writer)
            try:
                self.assertTrue(ready.wait(5))
                with patch.object(migrations, "prepare_connection", side_effect=begin), patch.object(
                    tasks_service.knowledge_records, "migrate_records", side_effect=delayed_knowledge,
                ), self.assertLogs("tasks_service", level="WARNING") as logs:
                    self.board.app()
            finally:
                attempting.set()
            incumbent.result()

        record = self.startup_record(logs)
        self.assertEqual(record.pop("outcome"), "committed")
        self.assertEqual(set(record), {
            "open_ms", "begin_wait_ms", "prepare_ms", "ledger_schema_ms", "goal_migration_ms",
            "knowledge_migration_ms", "peer_title_refresh_ms", "revision_ms", "alembic_ms", "commit_ms", "locked_ms",
        })
        self.assertGreaterEqual(record["begin_wait_ms"], 55)
        self.assertGreaterEqual(record["knowledge_migration_ms"], 25)
        self.assertGreaterEqual(record["prepare_ms"], record["knowledge_migration_ms"])
        self.assertGreaterEqual(record["locked_ms"], record["prepare_ms"])
        for duration in record.values():
            self.assertGreaterEqual(duration, 0)

    def test_sqlite_startup_reports_failed_preparation_after_rollback(self):
        self.board.app()
        sentinel = "private fixture data"

        def fail_knowledge(db):
            db.execute("INSERT INTO board_settings (key, value) VALUES ('fixture_failure', ?)", (sentinel,))
            raise RuntimeError(sentinel)

        with patch.object(tasks_service.knowledge_records, "migrate_records", side_effect=fail_knowledge), \
             self.assertLogs("tasks_service", level="WARNING") as logs, self.assertRaisesRegex(RuntimeError, sentinel):
            self.board.app()

        record = self.startup_record(logs)
        self.assertEqual(record.pop("outcome"), "failed")
        self.assertEqual(set(record), {
            "open_ms", "begin_wait_ms", "ledger_schema_ms", "goal_migration_ms", "knowledge_migration_ms",
            "prepare_ms", "rollback_close_ms", "locked_ms",
        })
        self.assertGreaterEqual(record["locked_ms"], record["rollback_close_ms"])
        self.assertNotIn(sentinel, logs.output[0])
        self.assertNotIn(str(self.board.database), logs.output[0])
        with closing(open_sqlite(self.board.database)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            self.assertIsNone(writer.execute("SELECT value FROM board_settings WHERE key = 'fixture_failure'").fetchone())

    def startup_record(self, logs):
        self.assertEqual(len(logs.records), 1)
        marker, payload = logs.records[0].getMessage().split(" ", 1)
        self.assertEqual(marker, "TASKBOARD_SQLITE_STARTUP")
        return json.loads(payload)

    def test_sqlite_upgrade_and_failed_revision_preserve_existing_records(self):
        def restart():
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True)

        replay_versioned_profiles(self, self.board, restart(), restart, self.engine)

    def test_sqlite_rollback_accepts_only_the_known_additive_schema(self):
        def restart():
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True)

        replay_additive_rollback(self, self.board, restart, self.engine)

    def test_unrecognized_profile_layout_is_rejected_before_recording_baseline(self):
        self.board.app(portal_reader=True)
        with self.engine.begin() as connection:
            connection.exec_driver_sql("ALTER TABLE board_principals ADD COLUMN short_role_extra TEXT")
        with self.assertRaisesRegex(ValueError, "unsupported layout"):
            migrate(self.engine, apply=True)
        with self.engine.connect() as connection:
            self.assertEqual(connection.exec_driver_sql(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").scalar(),
                             WATCHED_FYI)

    def test_sqlite_rejects_wrong_profile_column_type_without_changes(self):
        self.board.app(portal_reader=True)
        reject_incompatible_profile_definition(self, self.engine, "INTEGER")

    def test_sqlite_rejects_generated_profile_column_without_changes(self):
        self.board.app(portal_reader=True)
        reject_incompatible_profile_definition(self, self.engine, "TEXT GENERATED ALWAYS AS ('Fictional role') VIRTUAL")
