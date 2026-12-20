"""Preserve explicit Pacific times and reject incomplete review history."""

from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch

from taskboard_server.migrations import goal_review_times as storage
from tasks_storage import SCHEMA_REVISION_TABLE, postgres_ddl, write
import test_tasks_service as fixture


class ReviewTimeStorageTest(fixture.BackendTestCase):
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

    def test_owner_schedule_and_conversion_after_repeated_upgrade(self):
        from datetime import date
        import tasks_goal_cadence as cadence
        from tasks_goals import review_slot

        board = self.board
        owner, _ = board.login(self.app, "Avery")
        peer, other = board.login(self.app, "Blake")
        for client in (owner, peer):
            board.action(client, "save-goal", dict(kind="standing", summary="Review sample."))
        action = "set-goal-review-time"
        fields = dict(id="T-1", time="09:00")
        board.action(peer, action, fields, status=403)
        response = self.app.test_client().post("/api/v1/schedules/goals/T-1/review-time", json={"time": "09:00"})
        self.assertEqual(response.status_code, 403)
        for invalid in ("9:00", "24:00", "12:60", "09:00:00"):
            board.action(owner, action, dict(id="T-1", time=invalid), status=400)
        with closing(board.connect()) as db:
            self.assertEqual(cadence.schedule_times(db, 1), (None, None))
        for day, value, expected in (("2026-03-08", "02:30", "10:00"), ("2026-11-01", "01:30", "08:30")):
            board.action(owner, action, dict(id="T-1", time=value))
            with closing(board.connect()) as db:
                saved, _ = cadence.schedule_times(db, 1)
                self.assertEqual(review_slot(date.fromisoformat(day), saved).strftime("%H:%M"), expected)
        board.action(owner, action, fields)
        board.action(peer, action, dict(id="T-2", time="09:15"))
        with closing(board.connect()) as db, write(db):
            cadence.change_schedule(db, other, 2, "pause")
        for mode in ("upgrade", "upgrade", "check"):
            self.start(schema_operation=mode)
            with closing(board.connect()) as db:
                self.assertEqual(cadence.schedule_times(db, 1), ("09:00", None))
                self.assertEqual(cadence.schedule_times(db, 2), (None, "09:15"))
        board.action(owner, "change-ticket-goal", dict(ticket="T-1", change="disable"))
        with closing(board.connect()) as db, write(db):
            self.assertEqual(cadence.schedule_times(db, 1), (None, None))
            cadence.change_schedule(db, other, 2, "resume")
            self.assertEqual(cadence.schedule_times(db, 2), ("09:15", None))

    def test_missing_on_stamped_and_unstamped_ledger(self):
        for statement in ("DROP TABLE goal_review_times", f"DROP TABLE {SCHEMA_REVISION_TABLE}"):
            self.change(statement)
            with self.assertRaisesRegex(ValueError, "Missing goal_review_times"):
                self.start(schema_operation="upgrade")

    def test_reject_damaged_shape_and_invalid_time(self):
        owner, _ = self.board.login(self.app, "Avery")
        self.board.action(owner, "save-goal", dict(kind="standing", summary="Review sample."))
        self.change("INSERT INTO goal_review_times VALUES (1, '25:60')")
        with self.assertRaisesRegex(ValueError, "Invalid goal_review_times"):
            self.start()
        ddl = postgres_ddl(storage.SCHEMA) if self.postgres_dsn else storage.SCHEMA
        for clause in (" PRIMARY KEY", " REFERENCES task_goals (task_id)", " NOT NULL"):
            with self.subTest(clause=clause):
                self.change("DROP TABLE goal_review_times", ddl.replace(clause, ""))
                with self.assertRaisesRegex(ValueError, "Invalid goal_review_times"):
                    self.start(schema_operation="upgrade")


class ClosedReviewTimeTest(unittest.TestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest()
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)

    def start(self, **options):
        self.board.provider = fixture.FixtureRaft()
        return self.board.app(**options)

    def test_refusal_precedes_journal_change(self):
        owner, _ = self.board.login(self.start(portal_reader=True), "Avery")
        self.board.action(owner, "save-goal", dict(kind="standing", summary="Review sample."))
        path = self.board.database
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
        snapshot = path.read_bytes()
        for damage in ("DROP TABLE goal_review_times", "INSERT INTO goal_review_times VALUES (999, '09:00')",
                       "INSERT INTO goal_review_times VALUES (1, '9:00')", "INSERT INTO goal_review_times VALUES (1, x'01')"):
            with self.subTest(damage=damage):
                path.write_bytes(snapshot)
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("PRAGMA foreign_keys=OFF")
                    db.execute(damage)
                before = path.read_bytes()
                for mode in ("auto", "upgrade", "check", "check-upgrade"):
                    with self.assertRaisesRegex(ValueError, "goal_review_times"):
                        self.start(**({} if mode == "auto" else {"schema_operation": mode}))
                    self.assertTrue(before == path.read_bytes())

    def test_first_install_rollback_retry_and_concurrent_reader(self):
        install = storage.install

        def interrupt(connection):
            install(connection)
            raise RuntimeError("after review times")

        with patch.object(storage, "install", interrupt), self.assertRaisesRegex(RuntimeError, "after review times"):
            self.start()
        path = self.board.database
        with closing(sqlite3.connect(path)) as db:
            self.assertFalse(db.execute("SELECT name FROM sqlite_schema WHERE type='table'").fetchall())
        owner, _ = self.board.login(self.start(portal_reader=True), "Avery")
        self.board.action(owner, "save-goal", dict(kind="standing", summary="Review sample."))
        with closing(sqlite3.connect(path)) as reader, closing(sqlite3.connect(path, timeout=1)) as writer:
            self.assertEqual(reader.execute("PRAGMA journal_mode").fetchone(), ("wal",))
            reader.execute("BEGIN")
            query = "SELECT review_time FROM goal_review_times"
            self.assertIsNone(reader.execute(query).fetchone())
            with writer:
                writer.execute("INSERT INTO goal_review_times VALUES (1, '23:59')")
            self.assertIsNone(reader.execute(query).fetchone())
            reader.rollback()
            self.assertEqual(reader.execute(query).fetchone(), ("23:59",))
