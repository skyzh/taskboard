"""Check review clock history using synthetic signed handoffs."""

from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch

from taskboard_server.migrate import AGENT_API_USAGE, WATCHED_FYI
from taskboard_server.migrations import review_clock_handoffs as storage
from tasks_storage import SCHEMA_REVISION_TABLE, postgres_ddl, write
from tasks_storage_import import import_snapshot
import test_tasks_review_clock_handoff as clock
import test_tasks_service as fixture


def transfer(board, app, *, reusable=True):
    owner, peer, _, _, _, _, _, fields = clock.seed(board, app, board.connect, reusable=reusable)
    with patch("tasks_core.timestamp", return_value=clock.HANDOFF):
        board.action(peer, clock.ACTION, fields, status=403)
        plan = board.action(owner, clock.ACTION, fields)
        request = dict(fields, digest=plan["digest"])
        return request, board.action(owner, clock.ACTION, request)


class ReviewClockStorageTest(fixture.BackendTestCase):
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

    def test_replay_after_later_edits_and_repeated_upgrade(self):
        request, receipt = transfer(self.board, self.app)
        self.change("UPDATE goal_outcome_schedules SET prompt='New prompt', state='paused'")
        for mode in ("upgrade", "upgrade", "check"):
            self.start(schema_operation=mode)
        owner, _ = self.board.login(self.start(), "Avery")
        with patch("tasks_core.timestamp", return_value=clock.NEXT):
            self.assertEqual(self.board.action(owner, clock.ACTION, request), receipt)
            self.board.action(owner, clock.ACTION, dict(request, due_at=clock.MISSED), status=409)
            self.board.action(owner, "recurring-state", {
                "id": request["definition_id"], "change": "resume", "next_at": clock.NEXT,
            }, status=409)
        with closing(self.board.connect()) as db:
            self.assertEqual(db.execute("SELECT prompt FROM goal_outcome_schedules").fetchone()[0], "New prompt")

    def test_correction_stays_on_issued_ticket(self):
        _, receipt = transfer(self.board, self.app)
        self.change(f"UPDATE events SET task_id=1 WHERE id={receipt['event_id']}")
        with self.assertRaisesRegex(ValueError, "Invalid review_clock_handoffs"):
            self.start(schema_operation="upgrade")

    def test_saved_ticket_reference_needs_the_original_task_or_its_alias(self):
        transfer(self.board, self.app)
        self.change("UPDATE tasks SET project_number=42 WHERE id=2")
        with self.assertRaisesRegex(ValueError, "Invalid review_clock_handoffs"):
            self.start()
        self.change("INSERT INTO task_project_aliases (project_prefix, project_number, task_id) VALUES ('T', 2, 2)")
        self.start()

    def test_parked_correction_for_single_use_ticket(self):
        _, receipt = transfer(self.board, self.app, reusable=False)
        self.start(schema_operation="upgrade")
        self.change(f"UPDATE events SET state='ready' WHERE id={receipt['event_id']}")
        with self.assertRaisesRegex(ValueError, "Invalid review_clock_handoffs"):
            self.start()

    def test_superseded_definition_can_be_canceled_but_cannot_be_active(self):
        transfer(self.board, self.app)
        self.change("UPDATE recurring_definitions SET state='canceled'")
        self.start(schema_operation="upgrade")
        self.change("UPDATE recurring_definitions SET state='active'")
        with self.assertRaisesRegex(ValueError, "Invalid review_clock_handoffs"):
            self.start()

    def test_receipt_requires_the_original_plan_and_occurrence(self):
        request, receipt = transfer(self.board, self.app)
        for assignment in ("request_digest='wrong'", f"due_at='{clock.PERFORMED}'", "event_id=1"):
            with self.subTest(assignment=assignment):
                self.change("UPDATE review_clock_handoffs SET " + assignment)
                with self.assertRaisesRegex(ValueError, "Invalid review_clock_handoffs"):
                    self.start(schema_operation="upgrade")
                with closing(self.board.connect()) as db, write(db):
                    db.execute("UPDATE review_clock_handoffs SET request_digest=?, due_at=?, event_id=?",
                               (request["digest"], request["due_at"], receipt["event_id"]))
        self.change("DELETE FROM review_clock_handoffs")
        with self.assertRaisesRegex(ValueError, "Invalid review_clock_handoffs"):
            self.start()
        self.change("DROP TABLE review_clock_handoffs")
        with self.assertRaisesRegex(ValueError, "Invalid review_clock_handoffs"):
            self.start(schema_operation="upgrade")

    def test_only_proven_earlier_layout_can_install(self):
        self.change("DROP TABLE review_clock_handoffs")
        with self.assertRaisesRegex(ValueError, "Missing review_clock_handoffs"):
            self.start()
        self.change("DROP INDEX events_task_current",
                    f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num='{WATCHED_FYI}'")
        with self.assertRaisesRegex(ValueError, "Missing review_clock_handoffs"):
            self.start(schema_operation="upgrade")
        self.change("DROP TABLE watched_fyi_receipts", "DROP TABLE watched_fyi_preferences",
                    f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num='{AGENT_API_USAGE}'")
        install = storage.install

        def interrupt(connection):
            install(connection)
            raise RuntimeError("after handoff setup")

        with patch.object(storage, "install", interrupt), self.assertRaisesRegex(RuntimeError, "after handoff setup"):
            self.start(schema_operation="upgrade")
        with closing(self.board.connect()) as db:
            self.assertEqual(db.execute(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").fetchone()[0], AGENT_API_USAGE)
        with patch.object(storage, "install", wraps=install) as retry:
            self.start(schema_operation="upgrade")
            retry.assert_called_once()
        self.start(schema_operation="check")

    def test_missing_unstamped_and_weak_constraints(self):
        ddl = postgres_ddl(storage.SCHEMA) if self.postgres_dsn else storage.SCHEMA
        for clause in ("UNIQUE REFERENCES events", "UNIQUE REFERENCES goal_outcome_schedules"):
            self.change("DROP TABLE review_clock_handoffs", ddl.replace(clause, clause.removeprefix("UNIQUE ")))
            with self.assertRaisesRegex(ValueError, "Invalid review_clock_handoffs"):
                self.start(schema_operation="upgrade")
        self.change("DROP TABLE review_clock_handoffs", f"DROP TABLE {SCHEMA_REVISION_TABLE}")
        with self.assertRaisesRegex(ValueError, "Missing review_clock_handoffs"):
            self.start(schema_operation="upgrade")


class ClosedClockTest(unittest.TestCase):
    def test_missing_snapshot_with_ambiguous_history_never_opens_destination(self):
        board = fixture.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        board.app()
        with closing(sqlite3.connect(board.database)) as db:
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("DROP TABLE review_clock_handoffs")
            db.execute("DROP INDEX events_task_current")
            for statement in (f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num='{WATCHED_FYI}'",
                              f"DROP TABLE {SCHEMA_REVISION_TABLE}"):
                with db:
                    db.execute(statement)
                before = board.database.read_bytes()
                with patch("tasks_storage_import.prepare_postgres") as prepare, self.assertRaisesRegex(ValueError, "Missing review_clock_handoffs"):
                    import_snapshot(board.database, "unused")
                prepare.assert_not_called()
                self.assertTrue(board.database.read_bytes() == before)

    def test_closed_file_and_import_preflight_then_concurrent_reader(self):
        board = fixture.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        _, receipt = transfer(board, board.app(portal_reader=True))
        path = board.database
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
        before = path.read_bytes()
        for damage in (f"UPDATE events SET task_id=1 WHERE id={receipt['event_id']}",
                       f"UPDATE events SET state='ready' WHERE id={receipt['event_id']}",
                       "UPDATE recurring_definitions SET state='active'",
                       "DROP TABLE review_clock_handoffs", "DELETE FROM review_clock_handoffs",
                       "UPDATE review_clock_handoffs SET request_digest='wrong'",
                       f"UPDATE review_clock_handoffs SET due_at='{clock.PERFORMED}'",
                       f"UPDATE events SET context='{{}}' WHERE id={receipt['event_id']}"):
            with self.subTest(damage=damage):
                path.write_bytes(before)
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute(damage)
                damaged = path.read_bytes()
                with patch("tasks_storage_import.prepare_postgres") as prepare, self.assertRaisesRegex(ValueError, "review_clock_handoffs"):
                    import_snapshot(path, "unused")
                prepare.assert_not_called()
                for mode in ("auto", "check", "check-upgrade", "upgrade"):
                    board.provider = fixture.FixtureRaft()
                    with self.assertRaisesRegex(ValueError, "review_clock_handoffs"):
                        board.app(**({} if mode == "auto" else {"schema_operation": mode}))
                    self.assertTrue(path.read_bytes() == damaged)
        path.write_bytes(before)
        board.provider = fixture.FixtureRaft()
        board.app()
        with closing(sqlite3.connect(path)) as reader, closing(sqlite3.connect(path, timeout=1)) as writer:
            self.assertEqual(reader.execute("PRAGMA journal_mode").fetchone(), ("wal",))
            reader.execute("BEGIN")
            query = "SELECT state FROM goal_outcome_schedules"
            self.assertEqual(reader.execute(query).fetchone(), ("active",))
            with writer:
                writer.execute("UPDATE goal_outcome_schedules SET state='paused'")
            self.assertEqual(reader.execute(query).fetchone(), ("active",))
            reader.rollback()
            self.assertEqual(reader.execute(query).fetchone(), ("paused",))
