"""Wake subscription storage survives the shared service migration on either engine."""

from contextlib import closing
from unittest.mock import patch

from taskboard_server import migrate
from tasks_storage import has_table, write
import tasks_storage_import
import tasks_wake_subscriptions as wake
import test_tasks_service as fixture


class WakeStorageTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)

    def rows(self):
        with closing(self.board.connect()) as db:
            return [tuple(row) for row in db.execute("SELECT * FROM wake_subscriptions ORDER BY project, owner, event_type")]

    def test_preferences_and_cutoffs_survive_restarts(self):
        board = self.board
        app = board.app(portal_reader=True)
        self.assertEqual(self.rows(), [])
        client, owner = board.login(app, "Avery")
        _, other = board.login(app, "Blake")
        board.cli("register-project", "OTHER", "Other", "--dri", other)
        board.action(client, "set-wake-subscription", {"event_type": wake.OWNED_READY, "enabled": "true"})
        with closing(board.connect()) as db, write(db):
            wake.set_subscription(db, "OTHER", other, wake.OWNED_READY, True)
            wake.set_subscription(db, "T", other, wake.GOAL_OCCURRENCES, True)
            wake.set_subscription(db, "T", other, wake.OWNED_READY, True)
            wake.set_subscription(db, "T", other, wake.OWNED_READY, False)
            wake.set_subscription(db, "T", owner, "pull-conflict:T-1:42", True)
        before = self.rows()
        self.assertEqual(len(before), 4)
        for _ in range(2):
            board.app(schema_operation="upgrade")
            board.app()
            board.app(schema_startup="validate-only")
            with closing(board.connect()) as db, write(db):
                self.assertFalse(wake.set_conflict(db, "T", owner, "T-1", True))
            self.assertEqual(self.rows(), before)

    def assert_rejected(self, message):
        for options in ({"schema_startup": "validate-only"}, {"schema_operation": "upgrade"}, {}):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, message):
                self.board.app(**options)
        if not self.postgres_dsn:
            with patch.object(tasks_storage_import, "prepare_postgres") as prepare:
                with self.assertRaisesRegex(ValueError, message):
                    tasks_storage_import.import_snapshot(self.board.database, "unused")
                prepare.assert_not_called()

    def test_unique_expression_cannot_suppress_a_second_subscription(self):
        board = self.board
        client, _ = board.login(board.app(portal_reader=True), "Avery")
        board.action(client, "set-wake-subscription", {"event_type": wake.OWNED_READY, "enabled": "true"})
        before = self.rows()
        with closing(board.connect()) as db, write(db):
            db.execute("CREATE UNIQUE INDEX more ON wake_subscriptions(lower(owner))")
        self.assert_rejected("Incompatible wake_subscriptions")
        self.assertEqual(self.rows(), before)
        with closing(board.connect()) as db, write(db):
            db.execute("DROP INDEX more")
            db.execute("CREATE INDEX lookup_owner ON wake_subscriptions(lower(owner))")
        board.app(schema_operation="upgrade")
        board.action(client, "set-wake-subscription", {"event_type": wake.GOAL_OCCURRENCES, "enabled": "true"})
        self.assertEqual(sorted(row[2] for row in self.rows()), [wake.GOAL_OCCURRENCES, wake.OWNED_READY])

    def test_missing_table_with_audited_changes_stops_upgrade(self):
        board = self.board
        client, _ = board.login(board.app(portal_reader=True), "Avery")
        board.action(client, "set-wake-subscription", {"event_type": wake.OWNED_READY, "enabled": "true"})
        with closing(board.connect()) as db, write(db):
            db.execute("DROP TABLE wake_subscriptions")
            audit_id = db.execute("SELECT id FROM audit_events WHERE operation = 'set-wake-subscription'").fetchone()[0]
        for operation, kind in (("set-wake-subscription", "wake_subscription"),
                                ("set-wake-subscription", "unknown"), ("unknown", "wake_subscription")):
            with closing(board.connect()) as db, write(db):
                db.execute("UPDATE audit_events SET operation = ?, record_type = ? WHERE id = ?",
                           (operation, kind, audit_id))
            self.assert_rejected("Missing wake_subscriptions")
            with closing(board.connect()) as db:
                self.assertFalse(has_table(db, "wake_subscriptions"))

    def test_absent_legacy_table_and_rollback(self):
        board = self.board
        board.app()
        with closing(board.connect()) as db, write(db):
            db.execute("DROP TABLE wake_subscriptions")
            stamp = tuple(db.execute("SELECT * FROM taskboard_schema_revision").fetchone())
        for options in ({"schema_startup": "validate-only"}, {"schema_operation": "check"}):
            with self.assertRaisesRegex(ValueError, "missing wake_subscriptions"):
                board.app(**options)

        def fail(connection, *args, **kwargs):
            self.assertFalse(migrate.missing_wake_subscriptions(connection))
            raise RuntimeError("after subscription install")

        with patch.object(migrate, "schema_report", fail), self.assertRaisesRegex(RuntimeError, "after subscription"):
            board.app(schema_operation="upgrade")
        with closing(board.connect()) as db:
            self.assertFalse(has_table(db, "wake_subscriptions"))
            self.assertEqual(tuple(db.execute("SELECT * FROM taskboard_schema_revision").fetchone()), stamp)
        board.app(schema_operation="upgrade")
        board.app(schema_startup="validate-only")
        self.assertEqual(self.rows(), [])

    def test_invalid_storage_rejected_before_preparation(self):
        board = self.board
        board.app()
        for sql in (wake.SCHEMA.replace("event_type TEXT NOT NULL,", "").replace("owner, event_type)", "owner)"),
                    wake.SCHEMA.replace("project, owner, event_type", "owner, project, event_type"),
                    wake.SCHEMA.replace(" REFERENCES projects (prefix)", ""),
                    wake.SCHEMA.replace("event_type TEXT NOT NULL", "event_type TEXT NOT NULL UNIQUE")):
            with closing(board.connect()) as db, write(db):
                db.execute("DROP TABLE wake_subscriptions")
                db.execute(sql)
            for options in ({"schema_operation": "upgrade"}, {"schema_startup": "validate-only"}, {}):
                with self.assertRaisesRegex(ValueError, "Incompatible wake_subscriptions"):
                    board.app(**options)
