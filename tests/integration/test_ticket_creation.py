"""Signed action and HTTP retries share one ordinary ticket creation."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
from threading import Barrier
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
        self.data = dict(title="Follow the sample", step="Read the evidence.", project="T", request_key="retry-1")

    def create(self, client, data, status=200):
        return self.board.action(client, "create-task", data, status=status)

    def post(self, client, data, status=200):
        return self.board.call(client, "/api/v1/tasks", method="POST", json=data, status=status).json

    def test_concurrent_delivery_then_lost_reply(self):
        origin = self.create(self.owner, {"title": "Source", "step": "Review."})["key"]
        data = dict(self.data, origin_ticket=origin)
        self.board.call(self.reader, "/api/v1/notifications/preferences", method="POST", json={"task_creations": True})
        second = self.app.test_client()
        for cookie in self.owner._cookies.values():
            second.set_cookie(cookie.key, cookie.value, domain=cookie.domain, path=cookie.path)
        barrier = Barrier(2)

        def submit(pair):
            send, client = pair
            barrier.wait(timeout=10)
            return send(client, data)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, retry = pool.map(submit, [(self.create, self.owner), (self.post, second)])
        self.assertEqual(first["key"], retry["key"])
        self.assertEqual(first["receipt"], retry["receipt"])
        self.assertEqual(self.create(self.owner, data), first)
        self.assertEqual(self.post(second, data), retry)
        self.assertNotIn(data["request_key"], str(first))
        with closing(self.board.connect()) as db:
            for table, count in (("tasks", 2), ("events", 2), ("task_relationships", 1), ("ticket_create_receipts", 1)):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], count, table)
            self.assertNotEqual(db.execute("SELECT key_digest FROM ticket_create_receipts").fetchone()[0],
                                data["request_key"])
        rows = self.board.call(self.reader, "/api/v1/notifications/created").json["items"]
        self.assertCountEqual([row["task_id"] for row in rows], [1, 2])

    def test_intent_scope_and_conflicts(self):
        original = self.create(self.owner, self.data)
        for field in ("title", "step", "brief"):
            self.post(self.owner, {**self.data, field: "Different"}, 409)
        self.create(self.owner, dict(self.data, url="https://example.org/other"), 409)
        self.post(self.owner, dict(self.data, request_key="bad key"), 400)
        unkeyed = {k: v for k, v in self.data.items() if k != "request_key"}
        results = [original, self.post(self.reader, self.data),
                   self.create(self.owner, dict(self.data, request_key="another")),
                   self.post(self.owner, unkeyed), self.post(self.owner, unkeyed)]
        self.assertEqual(len({result["key"] for result in results}), 5)

    def test_recheck_project_access(self):
        with closing(self.board.connect()) as db, write(db):
            projects.register(db, "LAB", "Lab", self.person)
            ring1.mark_private(db, "LAB", [self.person, self.actor])
        data = dict(self.data, project="LAB")
        self.create(self.owner, data)
        self.create(self.owner, self.data, 409)
        with closing(self.board.connect()) as db, write(db):
            ring1.set_member(db, "LAB", self.actor, False)
        self.create(self.owner, data, 404)
        self.post(self.owner, data, 404)

    def test_moved_ticket_does_not_expose_receipt_or_recreate(self):
        self.create(self.owner, self.data)
        with closing(self.board.connect()) as db, write(db):
            projects.register(db, "LAB", "Lab", self.person)
            projects.move(db, db.execute("SELECT * FROM tasks").fetchone(), "LAB")
            ring1.mark_private(db, "LAB", [self.person])
        error = self.create(self.owner, self.data, 409)
        self.assertNotIn("receipt", error)
        self.assertNotIn("LAB", str(error))

    def test_failed_receipt_rolls_back_creation(self):
        with patch("taskboard_server.ticket_creates.Intent.save", side_effect=ValueError("Simulated interruption")):
            self.create(self.owner, self.data, 409)
        with closing(self.board.connect()) as db:
            for table in ("tasks", "events", "ticket_create_receipts"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
        # PostgreSQL sequences may advance across a rolled-back insert.
        created = self.create(self.owner, self.data)
        self.assertEqual(self.post(self.owner, self.data)["key"], created["key"])
        with closing(self.board.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)

    def test_retained_board_requires_upgrade_before_keyed_create(self):
        with closing(self.board.connect()) as db, write(db):
            db.execute("DROP TABLE ticket_create_receipts")
            db.execute(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = ?", (migrate.REQUEST_TAGS,))
        self.assertIn("0025", str(self.create(self.owner, self.data, 409)))
        self.post(self.owner, dict(title="Before", step="Read."))
        self.board.provider = fixture.FixtureRaft()
        self.assertEqual(self.board.app(schema_operation="upgrade")["applied_revision"], migrate.TICKET_CREATES)
        self.assertEqual(self.create(self.owner, self.data)["key"], "T-2")

    def test_receipts_on_retained_revision_do_not_enable_keyed_creation(self):
        with closing(self.board.connect()) as db, write(db):
            db.execute(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = ?", (migrate.REQUEST_TAGS,))
        for send in (self.create, self.post):
            self.assertIn("0025", str(send(self.owner, self.data, 409)))
        self.board.provider = fixture.FixtureRaft()
        self.assertEqual(self.board.app(schema_operation="upgrade")["applied_revision"], migrate.TICKET_CREATES)
        self.assertEqual(self.create(self.owner, self.data)["key"], "T-1")

    def test_partial_receipt_table_blocks_upgrade_without_losing_evidence(self):
        with closing(self.board.connect()) as db, write(db):
            db.execute(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = ?", (migrate.REQUEST_TAGS,))
            db.execute("DROP TABLE ticket_create_receipts")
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
                db.execute("DROP TABLE ticket_create_receipts")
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

    def test_distinct_creates(self):
        data = dict(self.data)
        data.pop("request_key")
        tickets = [send(self.owner, data)["key"] for send in (self.create, self.post, self.create)]
        self.assertEqual(len(set(tickets)), 3)
        with closing(self.board.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 3)

    def test_preserve_receipts_across_upgrades(self):
        from tasks_storage import has_table
        from taskboard_server.migrations import secondary_stores
        data = dict(self.data)
        data.pop("request_key")
        key = self.create(self.owner, data)["key"]
        with closing(self.board.connect()) as db, write(db):
            db.execute("DROP TABLE ticket_create_receipts")
            db.execute("DROP TABLE requester_reviews")
            for table in reversed(secondary_stores.TABLES):
                db.execute(f"DROP TABLE {table}")
            db.execute(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = ?", (migrate.REQUEST_TAGS,))
            events = [tuple(r) for r in db.execute("SELECT * FROM events ORDER BY id")]
        for rev in (migrate.REQUEST_TAGS, migrate.TICKET_CREATES, migrate.SUMMARY_OWNER,
                    migrate.REQUESTER_REVIEWS, migrate.LEGACY_CREATES, migrate.LEGACY_CREATES):
            if rev != migrate.REQUEST_TAGS:
                self.board.provider = fixture.FixtureRaft()
                self.assertEqual(self.board.app(schema_operation="upgrade")["applied_revision"], rev)
            self.board.provider = fixture.FixtureRaft()
            self.app = self.board.app(portal_reader=True, schema_startup="validate-only")
            self.owner, _ = self.board.login(self.app, "Avery")
            with closing(self.board.connect()) as db, write(db):
                if rev == migrate.TICKET_CREATES:
                    db.execute("INSERT INTO ticket_create_receipts VALUES ('a','k','p',1,?,'original')", (key,))
                if rev in (migrate.TICKET_CREATES, migrate.SUMMARY_OWNER, migrate.REQUESTER_REVIEWS, migrate.LEGACY_CREATES):
                    self.assertEqual(db.execute("SELECT receipt FROM ticket_create_receipts").fetchone()[0], "original")
                else:
                    self.assertFalse(has_table(db, "ticket_create_receipts"))
                self.assertEqual(db.execute("SELECT title FROM tasks").fetchone()[0], data["title"])
                self.assertEqual([tuple(r) for r in db.execute("SELECT * FROM events ORDER BY id")], events)

            if rev == migrate.REQUESTER_REVIEWS:
                engine = (migrate.postgres_engine(self.board.postgres_dsn) if self.postgres_dsn
                          else migrate.sqlite_engine(self.board.database))
                self.addCleanup(engine.dispose)
                with self.assertRaisesRegex(RuntimeError, "abort after drop"):
                    with migrate.migration(engine, apply=True, explicit_upgrade=True) as (_, report):
                        self.assertEqual(report["applied_revision"], migrate.LEGACY_CREATES)
                        raise RuntimeError("abort after drop")
                with closing(self.board.connect()) as db:
                    self.assertEqual(db.execute("SELECT receipt FROM ticket_create_receipts").fetchone()[0], "original")
                self.assertEqual(migrate.migrate(engine)["recorded_revision"], migrate.REQUESTER_REVIEWS)
