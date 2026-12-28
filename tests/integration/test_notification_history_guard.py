"""Configured notification history checks on disposable boards."""
from contextlib import closing
import os
from unittest.mock import Mock, call, patch

import test_tasks_service as fixture
from taskboard_server import known_history, migrate, notification_history
from tasks_storage import PostgresUnavailable, has_table, write


OPTION = "TASKS_REQUIRE_NOTIFICATION_SCHEMA"
INDEX = "extension_notifications_recipient"


class NotificationHistoryGuard(fixture.BackendTestCase):
    def board_and_schema(self):
        board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        board.setUp()
        self.addCleanup(board.doCleanups)
        os.environ.pop(known_history.REQUIRE, None)
        if self.postgres_dsn:
            with closing(board.connect()) as db:
                return board, db.execute("SELECT current_schema()").fetchone()[0]
        return board, "main"

    @patch.dict(os.environ)
    def test_required_history(self):
        board, expected = self.board_and_schema()

        def refuse(**options):
            with (patch("tasks_service.RaftAuth") as login,
                  patch.object(migrate, "enable_sqlite_wal") as wal,
                  patch.object(migrate, "bootstrap_settings") as bootstrap):
                with self.assertRaisesRegex(notification_history.Refused, OPTION):
                    board.app(**options)
                login.assert_not_called()
                wal.assert_not_called()
                bootstrap.assert_not_called()

        os.environ[OPTION] = expected
        refuse()
        refuse(schema_operation="upgrade")
        if not self.postgres_dsn:
            self.assertFalse(board.database.exists())
        del os.environ[OPTION]
        board.app(schema_operation="upgrade")
        for invalid in ("", " " + expected, expected.upper()):
            os.environ[OPTION] = invalid
            refuse()
        os.environ[OPTION] = expected
        for options in (dict(local_readonly=True), dict(marketplace_root=board.scratch), dict(validate_retained=True)):
            with self.assertRaisesRegex(notification_history.Refused, "unsupported service mode"):
                board.app(**options)

        with closing(board.connect()) as db, write(db):
            db.execute("ALTER TABLE extension_notifications ADD COLUMN extra TEXT")
        refuse()
        with closing(board.connect()) as db, write(db):
            db.execute("ALTER TABLE extension_notifications DROP COLUMN extra")
        board.app(schema_operation="check")
        os.environ[known_history.REQUIRE] = expected
        board.app(schema_startup="validate-only")
        with closing(board.connect()) as db, write(db):
            db.execute("DROP TABLE extension_notifications")
        refuse()
        refuse(schema_operation="upgrade")
        with closing(board.connect()) as db:
            self.assertFalse(has_table(db, "extension_notifications"))
        del os.environ[OPTION]
        board.app()
        with closing(board.connect()) as db, write(db):
            self.assertEqual(db.execute("SELECT count(*) FROM extension_notifications").fetchone()[0], 0)
            db.execute("DROP TABLE inbox_wake_members" + (" CASCADE" if self.postgres_dsn else ""))
        os.environ[OPTION] = expected
        with self.assertRaisesRegex(ValueError, known_history.REQUIRE):
            board.app()

    @patch.dict(os.environ)
    def test_index_repair_preserves_recipient(self):
        board, expected = self.board_and_schema()
        os.environ.pop(OPTION, None)
        board.app(schema_operation="upgrade")
        os.environ[OPTION] = expected
        os.environ[known_history.REQUIRE] = expected
        with closing(board.connect()) as db, write(db):
            db.execute("INSERT INTO board_principals(server_id,kind,subject,ledger_key) "
                       "VALUES('fixture','agent','Alpha','Alpha')")
            db.execute("INSERT INTO tasks(title,dri,brief) VALUES('Example','Alpha','')")
            db.execute("INSERT INTO events(task_id,action,actor,at,state,note,links) "
                       "VALUES(1,'add','Alpha','2026-01-01T00:00:00Z','ready','Test','[]')")
            db.execute("INSERT INTO extension_notifications VALUES(1,'Alpha')")
            db.execute("DROP INDEX " + INDEX)
        for options in (dict(schema_operation="check"), dict(schema_startup="validate-only")):
            with self.assertRaisesRegex(ValueError, INDEX):
                board.app(**options)
        board.app(schema_operation="check-upgrade")
        with self.assertRaisesRegex(ValueError, INDEX):
            board.app(schema_operation="check")
        board.app(schema_operation="upgrade")
        board.app(schema_operation="check")
        with closing(board.connect()) as db, write(db):
            rows = db.execute("SELECT event_id, recipient FROM extension_notifications")
            self.assertEqual([tuple(row) for row in rows.fetchall()], [(1, "Alpha")])

    @patch.dict(os.environ)
    def test_retry_diagnostic(self):
        if not self.postgres_dsn:
            self.skipTest("PostgreSQL startup retry requires the PostgreSQL backend")
        from taskboard_server.postgres_runtime import PostgresRuntime

        os.environ[OPTION] = "public"
        refusal = notification_history.Refused("synthetic payload")
        fixed = call.error(
            "TASKS_REQUIRE_NOTIFICATION_SCHEMA could not verify extension_notifications. "
            "Stop setup and verify the ledger, schema and known history before retrying."
        )
        generic = call.error("Taskboard PostgreSQL startup requires operator attention (%s).", "ValueError")
        success = call.info("Taskboard PostgreSQL startup finished.")

        def retry(outcomes, expected):
            runtime = PostgresRuntime("dbname=fixture")
            logger = Mock()
            with (patch.object(runtime, "attempt", side_effect=outcomes) as attempt,
                  patch.object(runtime.stopping, "wait", side_effect=[False] * len(outcomes) + [True]) as wait):
                runtime.retry_startup(Mock(), logger)
            self.assertEqual(attempt.call_count, len(outcomes))
            self.assertEqual(wait.call_args_list, [call(1), call(2)][:len(outcomes)])
            self.assertEqual(logger.mock_calls, [expected])

        retry([refusal], fixed)
        retry([PostgresUnavailable(), refusal], fixed)
        for configured in (True, False):
            if not configured:
                del os.environ[OPTION]
            retry([ValueError("synthetic payload")], generic)
            retry([PostgresUnavailable(), None], success)
