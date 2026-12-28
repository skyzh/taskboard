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


class ClosedOfferLedgerTest(unittest.TestCase):
    def test_invalid_offers_do_not_enable_wal_before_refusal(self):
        for damage in (
            "DROP TABLE goal_idle_offers",
            "DROP INDEX goal_idle_offers_task; CREATE INDEX goal_idle_offers_task ON goal_idle_offers(owner, task_id)",
            "UPDATE goal_idle_offers SET offered_at='invalid'",
        ):
            with self.subTest(damage=damage):
                board = fixture.TasksServiceTest()
                board.setUp()
                self.addCleanup(board.doCleanups)
                client, _ = board.login(board.app(portal_reader=True), "Avery")
                board.action(client, "save-goal", {"kind": "standing", "summary": "Check a closed ledger."})
                board.action(client, "idle-goal-offer", {"handoff_id": str(uuid4())})
                with closing(sqlite3.connect(board.database)) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM goal_idle_offers").fetchone()[0], 1)
                    db.executescript(damage)
                    self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
                original = board.database.read_bytes()
                for mode in ("check", "check-upgrade", "upgrade", "auto"):
                    board.provider = fixture.FixtureRaft()
                    options = {} if mode == "auto" else {"schema_operation": mode}
                    with self.assertRaisesRegex(ValueError, "goal_idle_offers"):
                        board.app(portal_reader=True, **options)
                    self.assertTrue(board.database.read_bytes() == original, mode)

    def test_missing_goal_history_refuses_before_writer_in_every_mode(self):
        offers, work = "goal_idle_offers", "goal_outcome_work"
        for missing in ((offers, work), (offers,), (work,)):
            board = fixture.TasksServiceTest()
            board.setUp()
            self.addCleanup(board.doCleanups)
            board.app(portal_reader=True)
            with closing(sqlite3.connect(board.database)) as db:
                for table in missing:
                    db.execute(f"DROP TABLE {table}")
                self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
            original = board.database.read_bytes()
            for mode in ("check", "check-upgrade", "validate-only", "auto", "upgrade"):
                with self.subTest(missing=missing, mode=mode):
                    board.provider = fixture.FixtureRaft()
                    options = ({"schema_startup": mode} if mode in ("validate-only", "auto")
                               else {"schema_operation": mode})
                    with patch("taskboard_server.migrate.bootstrap_writer") as writer:
                        with self.assertRaisesRegex(ValueError, f"Missing {missing[0]}[.]"):
                            board.app(portal_reader=True, **options)
                        writer.assert_not_called()
                    self.assertTrue(board.database.read_bytes() == original)

    def test_cli_seed_with_goal_storage_preserves_delete_mode_on_refusal(self):
        from taskboard_server.migrations.settings import CREATE_SETTINGS
        import tasks_core

        board = fixture.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        with closing(sqlite3.connect(board.database)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute(CREATE_SETTINGS)
            tasks_core.ensure_schema(db)
            db.execute("CREATE TABLE task_goals (task_id INTEGER PRIMARY KEY)")
        original = board.database.read_bytes()
        with self.assertRaisesRegex(ValueError, "Missing goal_idle_offers"):
            board.app()
        self.assertTrue(board.database.read_bytes() == original)
