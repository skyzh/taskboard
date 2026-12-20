"""Exercise receipt migration with fictional state, without scheduling a wake."""

from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch

from taskboard_server.migrate import AGENT_API_USAGE, WATCHED_FYI
from taskboard_server.migrations import goal_wake_receipts as storage
import tasks_goal_wake_receipts as receipts
from tasks_storage import SCHEMA_REVISION_TABLE, write
from tasks_storage_import import import_snapshot
import test_tasks_service as fixture


class GoalWakeStorageTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.start()

    def start(self, **options):
        self.board.provider = fixture.FixtureRaft()
        return self.board.app(portal_reader=True, **options)

    def change(self, *statements):
        with closing(self.board.connect()) as db, write(db):
            for statement in statements:
                db.execute(statement)

    def test_repair_only_the_index_and_preserve_real_upserts(self):
        client, owner = self.board.login(self.start(), "Avery")
        self.board.action(client, "create-task", dict(title="Fixture", step="Inspect receipt."))
        with closing(self.board.connect()) as db:
            task = db.execute("SELECT id FROM tasks LIMIT 1").fetchone()[0]
            receipts.record(db, owner, "fixture", task, acceptance="pending", attempts=1, first_attempt=12.25,
                            retry_at=22.5, renewed=False, observed_at="2026-01-01T00:00:00Z")
            previous = dict(receipts.receipt(db, owner, "fixture"))
        self.change(f"DROP INDEX {storage.INDEX}")
        self.start(schema_operation="check-upgrade")
        with self.assertRaisesRegex(ValueError, "goal_wake_receipts"):
            self.start(schema_operation="check")
        with patch("taskboard_server.startup_schema.validate_connection", side_effect=RuntimeError("interrupt")):
            with self.assertRaisesRegex(RuntimeError, "interrupt"):
                self.start(schema_operation="upgrade")
        with self.assertRaisesRegex(ValueError, "goal_wake_receipts"):
            self.start(schema_operation="check")
        for mode in ("upgrade", "upgrade", "check"):
            self.start(schema_operation=mode)
        with closing(self.board.connect()) as db:
            self.assertEqual(dict(receipts.receipt(db, owner, "fixture")), previous)
            receipts.record(db, owner, "fixture", task, acceptance="accepted", attempts=2, first_attempt=12.25,
                            retry_at=33.5, renewed=True, observed_at="2026-01-01T00:00:01Z")
            self.assertEqual(receipts.receipt(db, owner, "fixture")["attempts"], 2)
            receipts.restore(db, owner, "fixture", previous)
            self.assertEqual(dict(receipts.receipt(db, owner, "fixture")), previous)

    def test_reject_invalid_attempts_before_index_repair(self):
        client, owner = self.board.login(self.start(), "Avery")
        self.board.action(client, "create-task", dict(title="Fixture", step="Inspect receipt."))
        with closing(self.board.connect()) as db, write(db):
            task = db.execute("SELECT id FROM tasks LIMIT 1").fetchone()[0]
            db.execute("INSERT INTO goal_wake_receipts VALUES (?, 'case', ?, 'pending', -1, 1, 1, 0, 'fixture')",
                       (owner, task))
            db.execute(f"DROP INDEX {storage.INDEX}")
        with self.assertRaisesRegex(ValueError, "Invalid goal_wake_receipts"):
            self.start(schema_operation="upgrade")
        self.change(storage.CREATE_INDEX)

    def test_pre_0005_requires_the_earlier_layout(self):
        self.change("DROP TABLE goal_wake_receipts",
                    f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = '{AGENT_API_USAGE}'")
        with self.assertRaisesRegex(ValueError, "pre-receipt provenance"):
            self.start(schema_operation="upgrade")
        self.change("DROP TABLE watched_fyi_receipts", "DROP TABLE watched_fyi_preferences",
                    "DROP INDEX events_task_current")
        self.start(schema_operation="upgrade")
        self.start(schema_operation="check")
        with closing(self.board.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM goal_wake_receipts").fetchone()[0], 0)

    def test_missing_receipts_require_provenance(self):
        self.change("DROP TABLE goal_wake_receipts")
        for statement in (None, f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = '{WATCHED_FYI}'",
                          f"DROP TABLE {SCHEMA_REVISION_TABLE}"):
            if statement:
                self.change(statement)
            with self.assertRaisesRegex(ValueError, "pre-receipt provenance"):
                self.start(schema_operation="upgrade")

    def test_no_replacement_of_weak_definitions(self):
        for clause in (",\n        PRIMARY KEY (recipient, occurrence_key)", " REFERENCES tasks (id)",
                       " REFERENCES board_principals (ledger_key)", " CHECK (renewed IN (0, 1))"):
            with self.subTest(clause=clause):
                self.change("DROP TABLE goal_wake_receipts", storage.SCHEMA.replace(clause, ""), storage.CREATE_INDEX)
                with self.assertRaisesRegex(ValueError, "Invalid goal_wake_receipts"):
                    self.start(schema_operation="upgrade")
        self.change("DROP TABLE goal_wake_receipts", storage.SCHEMA,
                    storage.CREATE_INDEX.replace("task_id, occurrence_key", "occurrence_key, task_id"))
        with self.assertRaisesRegex(ValueError, storage.INDEX):
            self.start()


class GoalWakeImportTest(unittest.TestCase):
    def test_refuse_damaged_snapshot_before_preparing_destination(self):
        board = fixture.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        board.app()
        for i, damage in enumerate((
            "DROP TABLE goal_wake_receipts",
            "ALTER TABLE goal_wake_receipts DROP COLUMN renewed",
            f"DROP INDEX {storage.INDEX}; CREATE INDEX {storage.INDEX} ON goal_wake_receipts(occurrence_key, task_id)",
        )):
            with self.subTest(damage=damage):
                path = board.scratch / f"snapshot-{i}.sqlite"
                with closing(sqlite3.connect(board.database)) as src, closing(sqlite3.connect(path)) as dest:
                    src.backup(dest)
                    dest.executescript(damage)
                before = path.read_bytes()
                with patch("tasks_storage_import.prepare_postgres") as prepare:
                    with self.assertRaisesRegex(ValueError, "goal_wake_receipts"):
                        import_snapshot(path, "unused")
                    prepare.assert_not_called()
                self.assertEqual(path.read_bytes(), before)
