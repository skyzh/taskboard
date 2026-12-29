"""Creation is independent of the historical receipt table."""

from contextlib import closing
import sqlite3
from unittest.mock import patch

import test_tasks_service as fixture
import tasks_ring1 as ring1
import tasks_projects as projects
from tasks_storage import write, SCHEMA_REVISION_TABLE
from taskboard_server import migrate


class TicketCreationTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.app = self.board.app(portal_reader=True)
        self.owner, self.actor = self.board.login(self.app, "Avery")
        self.reader, self.person = self.board.login(self.app, "Sam")
        self.data = dict(title="Follow the sample", step="Read the evidence.", project="T")

    def create(self, client, data, status=200):
        return self.board.action(client, "create-task", data, status=status)

    def post(self, client, data, status=200):
        return self.board.call(client, "/api/v1/tasks", method="POST", json=data, status=status).json

    def test_distinct_creates_and_unsupported_keys(self):
        def snapshot():
            with closing(self.board.connect()) as db:
                return [[tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY id")]
                        for table in ("tasks", "events")]

        first = self.create(self.owner, self.data)["key"]
        before = snapshot()
        keyed = dict(self.data, request_key="pairing-create-1")
        self.assertEqual(self.create(self.owner, keyed, 400)["error"], "UNKNOWN_PARAMETER")
        self.assertEqual(snapshot(), before)
        self.post(self.owner, keyed, 400)
        self.assertEqual(snapshot(), before)
        tickets = [first, self.post(self.owner, self.data)["key"], self.create(self.owner, self.data)["key"]]
        self.assertEqual(len(set(tickets)), 3)
        with closing(self.board.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 3)

    def test_retire_receipts_across_upgrades(self):
        from tasks_storage import has_table
        from taskboard_server.migrations import secondary_stores
        key = self.create(self.owner, self.data)["key"]
        with closing(self.board.connect()) as db, write(db):
            self.assertFalse(has_table(db, "ticket_create_receipts"))
            db.execute("DROP TABLE requester_reviews")
            for table in reversed(secondary_stores.TABLES):
                db.execute(f"DROP TABLE {table}")
            db.execute(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = ?", (migrate.REQUEST_TAGS,))
            events = [tuple(r) for r in db.execute("SELECT * FROM events ORDER BY id")]
        for rev in (migrate.REQUEST_TAGS, migrate.TICKET_CREATES, migrate.SUMMARY_OWNER,
                    migrate.REQUESTER_REVIEWS, migrate.DROP_CREATE_RECEIPTS, migrate.SECONDARY_STORES, migrate.SECONDARY_STORES):
            if rev != migrate.REQUEST_TAGS:
                self.board.provider = fixture.FixtureRaft()
                self.assertEqual(self.board.app(schema_operation="upgrade")["applied_revision"], rev)
            self.board.provider = fixture.FixtureRaft()
            self.app = self.board.app(portal_reader=True, schema_startup="validate-only")
            self.owner, _ = self.board.login(self.app, "Avery")
            for send in (self.create, self.post):
                send(self.owner, dict(self.data, request_key="retired"), 400)
            with closing(self.board.connect()) as db, write(db):
                if rev == migrate.TICKET_CREATES:
                    db.execute("INSERT INTO ticket_create_receipts VALUES ('a','k','p',1,?,'original')", (key,))
                if rev in (migrate.TICKET_CREATES, migrate.SUMMARY_OWNER, migrate.REQUESTER_REVIEWS):
                    self.assertEqual(db.execute("SELECT receipt FROM ticket_create_receipts").fetchone()[0], "original")
                else:
                    self.assertFalse(has_table(db, "ticket_create_receipts"))
                self.assertEqual(db.execute("SELECT title FROM tasks").fetchone()[0], self.data["title"])
                self.assertEqual([tuple(r) for r in db.execute("SELECT * FROM events ORDER BY id")], events)

            if rev == migrate.REQUESTER_REVIEWS:
                engine = (migrate.postgres_engine(self.board.postgres_dsn) if self.postgres_dsn
                          else migrate.sqlite_engine(self.board.database))
                self.addCleanup(engine.dispose)
                with self.assertRaisesRegex(RuntimeError, "abort after drop"):
                    with migrate.migration(engine, apply=True, explicit_upgrade=True) as (_, report):
                        self.assertEqual(report["applied_revision"], migrate.DROP_CREATE_RECEIPTS)
                        raise RuntimeError("abort after drop")
                with closing(self.board.connect()) as db:
                    self.assertEqual(db.execute("SELECT receipt FROM ticket_create_receipts").fetchone()[0], "original")
                self.assertEqual(migrate.migrate(engine)["recorded_revision"], migrate.REQUESTER_REVIEWS)

    def test_recheck_project_access(self):
        with closing(self.board.connect()) as db, write(db):
            projects.register(db, "LAB", "Lab", self.person)
            ring1.mark_private(db, "LAB", [self.person, self.actor])
        data = dict(self.data, project="LAB")
        self.create(self.owner, data)
        with closing(self.board.connect()) as db, write(db):
            ring1.set_member(db, "LAB", self.actor, False)
        self.create(self.owner, data, 404)
        self.post(self.owner, data, 404)

    def test_partial_receipt_table_blocks_upgrade_without_losing_evidence(self):
        with closing(self.board.connect()) as db, write(db):
            db.execute(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = ?", (migrate.REQUEST_TAGS,))
            db.execute("DROP TABLE IF EXISTS ticket_create_receipts")
            db.execute("CREATE TABLE ticket_create_receipts (actor TEXT)")
            db.execute("INSERT INTO ticket_create_receipts VALUES ('sample')")
        self.board.provider = fixture.FixtureRaft()
        with self.assertRaisesRegex(ValueError, "ticket_create_receipts"):
            self.board.app(schema_operation="upgrade")
        with closing(self.board.connect()) as db:
            self.assertEqual(db.execute(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").fetchone()[0],
                             migrate.REQUEST_TAGS)
            self.assertEqual(db.execute("SELECT actor FROM ticket_create_receipts").fetchone()[0], "sample")

    def test_invalid_receipt_constraints_block_reopen_and_import(self):
        for primary, reference in (("actor", " REFERENCES tasks(id)"), ("actor, key_digest", "")):
            with closing(self.board.connect()) as db, write(db):
                db.execute("DROP TABLE IF EXISTS ticket_create_receipts")
                db.execute(f"""CREATE TABLE ticket_create_receipts (
                    actor TEXT NOT NULL, key_digest TEXT NOT NULL, payload_digest TEXT NOT NULL,
                    task_id BIGINT NOT NULL{reference}, ticket_key TEXT NOT NULL, receipt TEXT NOT NULL,
                    PRIMARY KEY ({primary}))""")
            self.board.provider = fixture.FixtureRaft()
            with self.assertRaisesRegex(ValueError, "ticket_create_receipts"):
                self.board.app(schema_startup="validate-only")
            if not self.postgres_dsn:
                from tasks_storage_import import import_snapshot
                snapshot = self.board.database.with_name("invalid-receipts.sqlite3")
                with closing(self.board.connect()) as source, closing(sqlite3.connect(snapshot)) as target:
                    source.backup(target)
                with patch("tasks_storage_import.prepare_postgres") as prepare:
                    with self.assertRaisesRegex(ValueError, "ticket_create_receipts"):
                        import_snapshot(snapshot, "unused")
                    prepare.assert_not_called()
