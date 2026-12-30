"""Exercise the staged application upgrade without launching workers."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
import os
from unittest.mock import patch

import legacy_creates
import test_tasks_service as fixture
from taskboard_server import migrate
from taskboard_server.migrations import requester_reviews, secondary_stores
from tasks_storage import SCHEMA_REVISION_TABLE, has_table, write


class ApplicationUpgradeTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.head = migrate.application_head()
        self.assertEqual(self.upgrade("fresh")["applied_revision"], self.head)

    def app(self, **options):
        self.board.provider = fixture.FixtureRaft()
        return self.board.app(portal_reader=True, **options)

    def upgrade(self, revision):
        return self.app(schema_operation="upgrade", app_from=revision)

    def source(self, revision, *, seed_ticket=True):
        with closing(self.board.connect()) as db, write(db):
            db.execute("DROP TABLE ticket_create_receipts")
            if revision < migrate.SECONDARY_STORES:
                for table in reversed(secondary_stores.TABLES):
                    db.execute(f"DROP TABLE {table}")
            if revision < migrate.REQUESTER_REVIEWS:
                db.execute("DROP TABLE requester_reviews")
            if revision < migrate.SUMMARY_OWNER and not self.postgres_dsn:
                db.execute("DROP INDEX events_summary_owner")
            if seed_ticket:
                db.execute("INSERT INTO tasks (id, title, dri, brief) VALUES (1, 'Keep', 'Avery', '')")
                db.execute("UPDATE tasks SET project_number = id")
            if migrate.TICKET_CREATES <= revision < migrate.DROP_CREATE_RECEIPTS:
                db.execute(legacy_creates.TABLE)
                db.execute("INSERT INTO ticket_create_receipts VALUES ('a','k','p',1,'T-1','original')")
            db.execute(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = ?", (revision,))

    def check(self, revision):
        self.assertEqual(self.app(schema_operation="check")["recorded_revision"], revision)

    def test_fresh_and_current(self):
        self.check(self.head)
        with patch.object(migrate.command, "upgrade", side_effect=AssertionError):
            self.upgrade(self.head)
            self.app(schema_startup="validate-only")

    def test_missing_sender_slot_constraint_stops_upgrade(self):
        with closing(self.board.connect()) as db, write(db):
            db.execute("DROP TABLE ticket_create_receipts")
            db.execute("DROP TABLE sender_journal")
            statement = next(sql for sql in secondary_stores.SCHEMA if "CREATE TABLE sender_journal (" in sql)
            db.execute(statement.replace(",\n        UNIQUE (scope, slot)", ""))
            db.execute(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = ?", (migrate.DROP_CREATE_RECEIPTS,))
        with self.assertRaisesRegex(ValueError, "uniqueness for sender_journal"):
            self.upgrade(migrate.DROP_CREATE_RECEIPTS)
        self.check(migrate.DROP_CREATE_RECEIPTS)

    def test_missing_worker_column_stops_startup(self):
        with closing(self.board.connect()) as db, write(db):
            db.execute("ALTER TABLE sender_journal RENAME COLUMN members TO other")
        with self.assertRaisesRegex(ValueError, "columns for sender_journal"):
            self.check(self.head)

    def test_replacement_validates_without_upgrade(self):
        with patch.dict(os.environ, {"TASKS_REQUIRE_CURRENT_SCHEMA": "1"}):
            with patch.object(migrate, "migration", side_effect=AssertionError):
                app = self.app()
                check = app.extensions["current_schema_check"]
                check()
                self.source(migrate.REQUEST_TAGS)
                with self.assertRaisesRegex(ValueError, "before starting workers"):
                    check()
                with self.assertRaisesRegex(ValueError, "before starting workers"):
                    self.app()
        self.check(migrate.REQUEST_TAGS)

    def test_0024(self):
        self.chain(migrate.REQUEST_TAGS)

    def test_0025(self):
        self.chain(migrate.TICKET_CREATES)

    def test_0026(self):
        self.chain(migrate.SUMMARY_OWNER)

    def test_0027(self):
        self.chain(migrate.REQUESTER_REVIEWS)

    def test_0028(self):
        self.chain(migrate.DROP_CREATE_RECEIPTS)

    def test_0029(self):
        self.chain(migrate.SECONDARY_STORES)

    def chain(self, revision):
        self.source(revision)
        self.check(revision)
        with patch.object(migrate.command, "upgrade", wraps=migrate.command.upgrade) as upgrade:
            self.app()
            self.check(self.head)
            with closing(self.board.connect()) as db:
                expected = ["original"] if migrate.TICKET_CREATES <= revision < migrate.DROP_CREATE_RECEIPTS else []
                self.assertEqual([r[0] for r in db.execute("SELECT receipt FROM ticket_create_receipts")], expected)
                self.assertEqual(db.execute("SELECT title FROM tasks WHERE id=1").fetchone()[0], "Keep")
            self.app()
            self.app(schema_startup="validate-only")
            self.check(self.head)
            upgrade.assert_called_once()
            self.assertEqual(upgrade.call_args.args[1], self.head)

    def test_concurrent_app_upgrades_take_the_same_lock(self):
        self.source(migrate.REQUEST_TAGS)
        lock = migrate.prepare_connection
        contenders = Barrier(2, timeout=20)

        def compete(connection, **options):
            contenders.wait()
            lock(connection, **options)

        def attempt():
            try:
                return self.upgrade(migrate.REQUEST_TAGS)["applied_revision"]
            except ValueError as error:
                if "source changed" not in str(error):
                    raise
                return "stale"

        with patch.object(migrate, "prepare_connection", compete), ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(attempt) for _ in range(2)]
            self.assertCountEqual([future.result() for future in results], [self.head, "stale"])
        self.check(self.head)

    def test_interruption_and_source_drift(self):
        self.source(migrate.REQUEST_TAGS)
        with self.assertRaisesRegex(ValueError, "source changed"):
            self.upgrade(migrate.TICKET_CREATES)
        with patch.object(requester_reviews, "backfill", side_effect=RuntimeError("interrupt")):
            with self.assertRaisesRegex(RuntimeError, "interrupt"):
                self.upgrade(migrate.REQUEST_TAGS)
        self.check(migrate.REQUEST_TAGS)
        with closing(self.board.connect()) as db:
            self.assertFalse(has_table(db, "ticket_create_receipts"))
            self.assertFalse(has_table(db, "requester_reviews"))
        self.upgrade(migrate.REQUEST_TAGS)
        self.check(self.head)
