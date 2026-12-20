"""Verify idle handoff history on synthetic ledgers without running a worker."""

from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch
from uuid import uuid4

from taskboard_server.migrations import goal_idle_offers as storage
import tasks_goal_offers as offers
from tasks_storage import SCHEMA_REVISION_TABLE, write
from tasks_storage_import import import_snapshot
import test_tasks_service as fixture


class IdleOfferStorageTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.app = self.start()

    def start(self, **options):
        self.board.provider = fixture.FixtureRaft()
        return self.board.app(portal_reader=True, **options)

    def change(self, *statements):
        with closing(self.board.connect()) as db, write(db):
            for statement in statements:
                db.execute(statement)

    def seed(self):
        client, owner = self.board.login(self.app, "Avery")
        ticket = self.board.action(client, "save-goal", {"kind": "standing", "summary": "Review sample."})["ticket"]
        handoff = {"handoff_id": str(uuid4())}
        first = self.board.action(client, "idle-goal-offer", handoff)["offer"]
        self.assertEqual(first["task"], ticket)
        self.assertEqual(self.board.action(client, "idle-goal-offer", handoff)["offer"], first)
        return client, owner, ticket, handoff, first

    def test_preserve_stale_offers_during_index_repair(self):
        client, owner, ticket, handoff, first = self.seed()
        _, successor = self.board.login(self.app, "Blake")
        self.board.action(client, "transfer-goal-owner", {
            "ticket": ticket, "owner": successor, "expected_owner": owner, "note": "Transfer the sample.",
        })
        self.board.action(client, "idle-goal-offer", handoff, status=409)
        key = handoff["handoff_id"]
        with closing(self.board.connect()) as db, write(db):
            task = db.execute("SELECT task_id FROM goal_idle_offers").fetchone()[0]
            self.assertEqual(offers.idle_offer_counts(db, [task]), {})
            offers.record(db, successor, key, task, "2024-02-29T23:59:59Z")
        self.change("DROP INDEX goal_idle_offers_task")
        self.start(schema_operation="check-upgrade")
        with patch("taskboard_server.startup_schema.validate_connection", side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                self.start(schema_operation="upgrade")
        with self.assertRaisesRegex(ValueError, "goal_idle_offers"):
            self.start(schema_operation="check")
        for mode in ("upgrade", "upgrade", "check"):
            self.start(schema_operation=mode)
        with closing(self.board.connect()) as db:
            with self.assertRaisesRegex(ValueError, "owner changed"):
                offers.read_offer(db, owner, key)
            self.assertEqual(offers.idle_offer_counts(db, [task]), {task: 1})
            self.assertEqual(offers.read_offer(db, successor, key)["offered_at"], "2024-02-29T23:59:59Z")
            self.assertEqual(db.execute("SELECT offered_at FROM goal_idle_offers WHERE owner = ?",
                                        (owner,)).fetchone()[0], first["offered_at"])

    def test_no_empty_replacement_even_without_a_stamp(self):
        self.change("DROP TABLE goal_idle_offers")
        with self.assertRaisesRegex(ValueError, "Missing goal_idle_offers"):
            self.start()
        self.change(f"DROP TABLE {SCHEMA_REVISION_TABLE}")
        with self.assertRaisesRegex(ValueError, "Missing goal_idle_offers"):
            self.start(schema_operation="upgrade")

    def test_reject_invalid_rows_before_repair(self):
        self.seed()
        self.change("DROP INDEX goal_idle_offers_task")
        for field in ("offered_at = '2026-02-29T01:02:03Z'", "offered_at = '2026-02-28T01:02:03Z', handoff_id = 'bad'"):
            self.change(f"UPDATE goal_idle_offers SET {field}")
            with self.assertRaisesRegex(ValueError, "Invalid goal_idle_offers"):
                self.start(schema_operation="upgrade")
        self.change(storage.INDEX)

    def test_reject_weakened_constraints_and_reversed_index(self):
        for clause in (",\n        PRIMARY KEY (owner, handoff_id)", " REFERENCES task_goals (task_id)",
                       " REFERENCES board_principals (ledger_key)", "offered_at TEXT NOT NULL"):
            with self.subTest(clause=clause):
                replacement = "offered_at TEXT" if clause.startswith("offered_at") else ""
                self.change("DROP TABLE goal_idle_offers", storage.SCHEMA.replace(clause, replacement), storage.INDEX)
                with self.assertRaisesRegex(ValueError, "Invalid goal_idle_offers"):
                    self.start(schema_operation="upgrade")
        self.change("DROP TABLE goal_idle_offers", storage.SCHEMA, storage.INDEX.replace("task_id, owner", "owner, task_id"))
        with self.assertRaisesRegex(ValueError, "goal_idle_offers_task"):
            self.start()


class IdleOfferImportTest(unittest.TestCase):
    def test_refuse_damaged_snapshot_before_destination_setup(self):
        board = fixture.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        board.app()
        for i, damage in enumerate((
            "DROP TABLE goal_idle_offers",
            "ALTER TABLE goal_idle_offers DROP COLUMN offered_at",
            "DROP INDEX goal_idle_offers_task; CREATE INDEX goal_idle_offers_task ON goal_idle_offers(owner, task_id)",
        )):
            with self.subTest(damage=damage):
                path = board.scratch / f"snapshot-{i}.sqlite"
                with closing(sqlite3.connect(board.database)) as src, closing(sqlite3.connect(path)) as dest:
                    src.backup(dest)
                    dest.executescript(damage)
                before = path.read_bytes()
                with patch("tasks_storage_import.prepare_postgres") as prepare:
                    with self.assertRaisesRegex(ValueError, "goal_idle_offers"):
                        import_snapshot(path, "unused")
                    prepare.assert_not_called()
                self.assertEqual(path.read_bytes(), before)
