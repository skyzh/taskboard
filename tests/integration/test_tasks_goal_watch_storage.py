"""Verify Goal Watch preferences and retained Ticket Watch storage on both engines."""

from contextlib import closing

from unittest.mock import patch

from taskboard_server import migrate
import tasks_core as ledger
from tasks_projects import resolve
from tasks_storage import write
import watches
import test_tasks_service as fixture


class GoalWatchStorageTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)

    def test_upgrade_keeps_legacy_ticket_settings_and_acknowledged_history(self):
        board = self.board
        app = board.app(portal_reader=True)
        owner, owner_id = board.login(app, "Avery")
        viewer, viewer_id = board.login(app, "Sam")
        ticket = board.action(owner, "save-goal", {"kind": "standing", "summary": "Sample Goal"})["ticket"]
        with closing(board.connect()) as db, write(db):
            task = resolve(db, ticket)
            watches.set_watch_mode(db, task, viewer_id, watches.SUMMARY_AND_INBOX)
            seen = ledger.record(db, task, "log", owner_id, "parked", "Read this fixture.", None, [])
        board.call(viewer, f"/api/v1/notifications/watched/{seen}/acknowledge?view=unified", method="POST")

        with closing(board.connect()) as db, write(db):
            watches.set_watch_mode(db, task, viewer_id, watches.SUMMARY_ONLY)
            resume_after = ledger.record(db, task, "log", owner_id, "parked", "Inbox is paused.", None, [])
            watches.set_watch_mode(db, task, viewer_id, watches.SUMMARY_AND_INBOX)
            legacy_watch = tuple(db.execute("SELECT * FROM task_watches").fetchone())
            legacy_ack = tuple(db.execute("SELECT * FROM watched_fyi_receipts").fetchone())
            self.assertEqual(db.execute("SELECT inbox_after_event FROM task_watches").fetchone()[0], resume_after)
            db.execute("DROP TABLE goal_watches")

        with self.assertRaisesRegex(ValueError, "Taskboard schema is missing goal_watches"):
            board.app(schema_operation="check")
        receipt = board.app(schema_operation="upgrade")
        self.assertEqual(receipt["applied_revision"], receipt["target_revision"])
        self.assertEqual(board.app(schema_operation="upgrade")["applied_revision"], receipt["applied_revision"])

        board.provider.issued.discard("Sam")
        reopened = board.app(portal_reader=True, schema_startup="validate-only")
        viewer, _ = board.login(reopened, "Sam")
        history = board.call(viewer, "/api/v1/notifications/inbox", query_string={
            "view": "unified", "state": "history", "type": "watched", "scope": "all",
        }).json["items"]
        self.assertEqual([item["id"] for item in history], [seen])
        with closing(board.connect()) as db, write(db):
            self.assertEqual(watches.watch_mode(db, viewer_id, task, scope="goal"), watches.WATCH_OFF)
            self.assertFalse(watches.watches_task(db, viewer_id, task, scope="goal"))
            self.assertTrue(watches.set_watch_mode(db, task, viewer_id, watches.INBOX_ONLY, scope="goal"))
            self.assertEqual(tuple(db.execute("SELECT * FROM task_watches").fetchone()), legacy_watch)
            self.assertEqual(tuple(db.execute("SELECT * FROM watched_fyi_receipts").fetchone()), legacy_ack)

    def test_goal_watch_install_rolls_back_with_its_index(self):
        board = self.board
        board.app()
        with closing(board.connect()) as db, write(db):
            db.execute("DROP TABLE goal_watches")
        install = migrate.install_ledger_indexes

        def fail(connection, statements):
            install(connection, statements)
            self.assertEqual(migrate.missing_ledger_indexes(connection), [])
            raise RuntimeError("after Goal watch installation")

        with patch.object(migrate, "install_ledger_indexes", fail), self.assertRaisesRegex(RuntimeError, "after Goal"):
            board.app(schema_operation="upgrade")
        with closing(board.connect()) as db:
            self.assertFalse(watches.has_table(db, "goal_watches"))
        board.app()
        board.app(schema_operation="check")

    def test_goal_modes_reset_only_the_cursor_for_a_reenabled_destination(self):
        board = self.board
        app = board.app(portal_reader=True)
        owner, owner_id = board.login(app, "Avery")
        _, viewer_id = board.login(app, "Sam")
        ticket = board.action(owner, "save-goal", {"kind": "standing", "summary": "Sample Goal"})["ticket"]
        with closing(board.connect()) as db, write(db):
            task = resolve(db, ticket)

            def event(note):
                return ledger.record(db, task, "log", owner_id, "parked", note, None, [])

            def set_goal_mode(mode):
                return watches.set_watch_mode(db, task, viewer_id, mode, scope="goal")

            def goal_preference():
                row = db.execute(f"""
                    SELECT {watches.GOAL_PROJECTED_WATCH_MODE_SQL},
                           after_event, {watches.GOAL_INBOX_CUTOFF_SQL}
                    FROM goal_watches
                    WHERE task_id = ? AND watcher = ?
                    """, (task, viewer_id)).fetchone()
                return tuple(row)

            watches.set_watch_mode(db, task, viewer_id, watches.SUMMARY_ONLY)
            before_goal = event("Before subscribing to the Goal.")
            self.assertTrue(set_goal_mode(watches.INBOX_ONLY))
            self.assertEqual(goal_preference(), (watches.INBOX_ONLY, before_goal, before_goal))

            before_summary = event("Before enabling Goal Summary.")
            self.assertTrue(set_goal_mode(watches.SUMMARY_AND_INBOX))
            self.assertEqual(goal_preference(), (watches.SUMMARY_AND_INBOX, before_summary, before_goal))
            event("A retry must keep both cutoffs.")
            self.assertFalse(set_goal_mode(watches.SUMMARY_AND_INBOX))
            self.assertEqual(goal_preference(), (watches.SUMMARY_AND_INBOX, before_summary, before_goal))

            self.assertTrue(set_goal_mode(watches.SUMMARY_ONLY))
            before_inbox = event("Before restoring Goal Inbox.")
            self.assertTrue(set_goal_mode(watches.SUMMARY_AND_INBOX))
            self.assertEqual(goal_preference(), (watches.SUMMARY_AND_INBOX, before_summary, before_inbox))

            self.assertTrue(watches.unwatch(db, task, viewer_id, scope="goal"))
            self.assertFalse(watches.unwatch(db, task, viewer_id, scope="goal"))
            self.assertEqual(watches.watch_mode(db, viewer_id, task, scope="goal"), watches.WATCH_OFF)
            self.assertEqual(watches.watch_mode(db, viewer_id, task), watches.SUMMARY_ONLY)
