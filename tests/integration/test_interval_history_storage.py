"""Keep interrupted reviews out of missed history across upgrades and imports."""

from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch

from taskboard_server.migrate import AGENT_API_USAGE, PROFILE_SHORT_ROLE, RECURRING_REVIEW_TICKETS, WATCHED_FYI
from taskboard_server.migrations import interval_history
import tasks_goal_wake_receipts as wakes
from tasks_storage import SCHEMA_REVISION_TABLE, has_table, write
from tasks_storage_import import import_snapshot
import test_tasks_service as fixture


def at(hour):
    return f"2030-04-01T{hour}:00:00Z"


def seed(board, app):
    owner, principal = board.login(app, "Avery")
    board.action(owner, "save-goal", {"kind": "standing", "summary": "Review the hourly sample"})

    def enable(hour, anchor):
        with patch("tasks_core.timestamp", return_value=at(hour)):
            board.call(owner, "/api/v1/tasks/T-1/recurrence", method="POST", json={
                "change": "enable", "cadence_hours": 1, "next_at": at(anchor),
            })

    def accept(hour):
        with closing(board.connect()) as db, write(db):
            wakes.record_in_transaction(
                db, principal, f"review:T-1:{at(hour)}", 1, acceptance="accepted", attempts=1,
                first_attempt=1, retry_at=1, renewed=False, observed_at=at(hour),
            )

    enable(17, 17)
    accept(17)
    enable(18, 20)
    accept(18)  # A late receipt for an interrupted slot.
    enable(20, 21)
    enable(20, 20)
    accept(20)
    assert_reviews(board, owner)


def assert_reviews(board, owner):
    with patch("tasks_core.timestamp", return_value=at(20)):
        items = board.action(owner, "goal-reviews", query_string={"ticket": "T-1"})["items"]
        board.assertEqual([(r["key"], r["state"]) for r in items], [(f"review:T-1:{at(17)}", "missed")])


class IntervalHistoryTest(fixture.BackendTestCase):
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

    def snapshot(self):
        with closing(self.board.connect()) as db:
            return [
                [tuple(row) for row in db.execute(query).fetchall()]
                for query in (
                    "SELECT * FROM goal_interval_review_history ORDER BY occurrence_key",
                    # The existing receipt upgrade writes its own one-time marker.
                    "SELECT * FROM board_settings WHERE key <> 'goal_review_receipt_upgrade_v1' ORDER BY key",
                    f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}",
                )
            ]

    def test_empty_and_populated_history_survive_repeated_upgrade(self):
        before = self.snapshot()
        self.assertEqual(before[0], [])
        self.start(schema_operation="upgrade")
        self.assertEqual(self.snapshot(), before)
        seed(self.board, self.app)
        before = self.snapshot()
        self.assertEqual([row[-1] for row in before[0]], ["expired", "interrupted", "reopened"])
        for mode in ("check", "check-upgrade", "upgrade", "upgrade"):
            self.start(schema_operation=mode)
            self.assertEqual(self.snapshot(), before)
        owner, _ = self.board.login(self.start(), "Avery")
        assert_reviews(self.board, owner)

    def test_loss_does_not_turn_an_interruption_into_a_miss(self):
        seed(self.board, self.app)
        self.change("DROP TABLE goal_interval_review_history")
        for options in ({}, {"schema_operation": "check"}, {"schema_operation": "check-upgrade"},
                        {"schema_operation": "upgrade"}):
            with patch("taskboard_server.migrate.bootstrap_writer") as writer, self.assertRaisesRegex(
                ValueError, "Missing goal_interval_review_history"
            ):
                self.start(**options)
            writer.assert_not_called()
            with closing(self.board.connect()) as db:
                self.assertFalse(has_table(db, "goal_interval_review_history"))

    def test_predecessor_requires_catalog_evidence_and_rolls_back(self):
        self.change("DROP TABLE goal_interval_review_history", "DROP INDEX events_task_current",
                    f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num='{WATCHED_FYI}'")
        with self.assertRaisesRegex(ValueError, "Missing goal_interval_review_history"):
            self.start(schema_operation="upgrade")
        self.change("DROP TABLE watched_fyi_receipts", "DROP TABLE watched_fyi_preferences",
                    f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num='{AGENT_API_USAGE}'")
        self.change("INSERT INTO board_settings (key, value) VALUES ('goal-review-interval-cutoff:1:Avery', 'sample')")
        with self.assertRaisesRegex(ValueError, "Missing goal_interval_review_history"):
            self.start(schema_operation="upgrade")
        self.change("DELETE FROM board_settings WHERE key='goal-review-interval-cutoff:1:Avery'")
        install = interval_history.install

        def fail(connection):
            install(connection)
            raise RuntimeError("after interval history")

        with patch.object(interval_history, "install", fail), self.assertRaisesRegex(RuntimeError, "after interval history"):
            self.start(schema_operation="upgrade")
        with closing(self.board.connect()) as db:
            self.assertEqual(db.execute(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").fetchone()[0], AGENT_API_USAGE)
            self.assertFalse(has_table(db, "goal_interval_review_history"))
        self.start(schema_operation="upgrade")
        self.start(schema_operation="check")

    def test_pre_history_claim_requires_matching_catalog(self):
        self.change("DROP TABLE goal_interval_review_history",
                    f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num='{AGENT_API_USAGE}'")
        with self.assertRaisesRegex(ValueError, "Missing goal_interval_review_history"):
            self.start(schema_operation="upgrade")
        self.change("DROP INDEX events_task_current")
        with self.assertRaisesRegex(ValueError, "Missing goal_interval_review_history"):
            self.start(schema_operation="upgrade")

    def test_stale_stamp_rejected_before_writer_but_legacy_startup_pair_supported(self):
        self.change("DROP TABLE goal_interval_review_history", "DROP INDEX events_task_current",
                    "DROP TABLE watched_fyi_receipts", "DROP TABLE watched_fyi_preferences",
                    f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num='{RECURRING_REVIEW_TICKETS}'")
        with patch("taskboard_server.migrate.bootstrap_writer") as writer, self.assertRaisesRegex(
            ValueError, "Missing goal_interval_review_history"
        ):
            self.start(schema_operation="upgrade")
        writer.assert_not_called()
        self.change("DROP TABLE agent_api_usage",
                    f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num='{PROFILE_SHORT_ROLE}'")
        self.start(schema_operation="upgrade")
        self.assertEqual(self.snapshot()[0], [])

    def test_weak_disposition_check_rejected(self):
        self.change("DROP TABLE goal_interval_review_history", interval_history.SCHEMA.replace(
            "'interrupted'", "'interrupted', 'unknown'"))
        with self.assertRaisesRegex(ValueError, "Invalid goal_interval_review_history"):
            self.start(schema_operation="upgrade")


class ClosedIntervalHistoryTest(unittest.TestCase):
    def test_0003_stamp_on_0004_layout_refused_before_import_or_wal(self):
        board = fixture.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        board.app()
        with closing(sqlite3.connect(board.database)) as db, db:
            self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone(), ("delete",))
            db.execute("DROP TABLE goal_interval_review_history")
            db.execute("DROP INDEX events_task_current")
            db.execute("DROP TABLE watched_fyi_receipts")
            db.execute("DROP TABLE watched_fyi_preferences")
            db.execute(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num='{RECURRING_REVIEW_TICKETS}'")
        before = board.database.read_bytes()
        with self.subTest(path="import"), patch("tasks_storage_import.prepare_postgres") as prepare:
            with self.assertRaisesRegex(ValueError, "Missing goal_interval_review_history"):
                import_snapshot(board.database, "unused")
            prepare.assert_not_called()
        board.provider = fixture.FixtureRaft()
        with self.subTest(path="upgrade"), self.assertRaisesRegex(ValueError, "Missing goal_interval_review_history"):
            board.app(schema_operation="upgrade")
        self.assertTrue(before == board.database.read_bytes())

    def test_refuse_before_journal_change_or_destination_preparation(self):
        board = fixture.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        seed(board, board.app(portal_reader=True))
        with closing(sqlite3.connect(board.database)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone(), ("delete",))
            db.execute("DROP TABLE goal_interval_review_history")
            db.execute("DROP INDEX events_task_current")
        for statement in (f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num='{WATCHED_FYI}'",
                          f"DROP TABLE {SCHEMA_REVISION_TABLE}"):
            with closing(sqlite3.connect(board.database)) as db, db:
                db.execute(statement)
            before = board.database.read_bytes()
            with patch("tasks_storage_import.prepare_postgres") as prepare, self.assertRaisesRegex(
                ValueError, "Missing goal_interval_review_history"
            ):
                import_snapshot(board.database, "unused")
            prepare.assert_not_called()
            board.provider = fixture.FixtureRaft()
            with self.assertRaisesRegex(ValueError, "Missing goal_interval_review_history"):
                board.app(schema_operation="upgrade")
            self.assertTrue(before == board.database.read_bytes())
