"""Populated requester review upgrades on both supported databases."""

from snapshot_fixture import restore
from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import patch

import legacy_creates
import test_tasks_service as fixture
import tasks_goal_review_receipts
from taskboard_server import migrate
from taskboard_server.migrations import requester_reviews
from tasks_queries import BoardQueries
from tasks_storage import SCHEMA_REVISION_TABLE, has_table, write


class RequesterReviewMigrationTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.restart()
        self.engine = (migrate.postgres_engine(self.board.postgres_dsn) if self.postgres_dsn
                       else migrate.sqlite_engine(self.board.database))
        self.addCleanup(self.engine.dispose)

    def restart(self, **options):
        self.board.provider = fixture.FixtureRaft()
        return self.board.app(portal_reader=True, **options)

    def test_legacy_requests_receive_one_shared_deadline_once(self):
        self.deadlines(migrate.SUMMARY_OWNER)

    def test_app_upgrade_backfills_from_0024_once(self):
        self.deadlines(migrate.REQUEST_TAGS)

    def deadlines(self, source):
        with closing(self.board.connect()) as db, write(db):
            db.execute("DROP TABLE requester_reviews")
            if source == migrate.REQUEST_TAGS:
                if not self.postgres_dsn:
                    db.execute("DROP INDEX events_summary_owner")
            else:
                db.execute(legacy_creates.TABLE)
            db.execute(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = ?", (source,))
            for number in range(1, 5):
                db.execute("INSERT INTO tasks (id, title, dri, brief) VALUES (?, 'Review', 'Avery', '')", (number,))
            db.execute("UPDATE tasks SET project_number = id")
            for number, task, action, state, context in (
                (1, 1, 'assign-human', 'human_review', '{}'),
                (2, 1, 'log', 'human_review', '{}'),
                (3, 2, 'assign-human', 'human_review', '{}'),
                (4, 2, 'decide', 'ready', '{"request_event_id":3}'),
                (5, 3, 'assign-human', 'human_review', '{"human_wait":true}'),
                (6, 4, 'assign-human', 'human_review', '{}'),
                (7, 4, 'redirect-decision', 'human_review', '{}'),
            ):
                db.execute("""INSERT INTO events (id, task_id, action, actor, at, state, note, links, context)
                              VALUES (?, ?, ?, 'Avery', '2030-04-01T00:00:00Z', ?, '', '[]', ?)""",
                           (number, task, action, state, context))
            db.execute("INSERT INTO decision_reminders VALUES (1, '2030-04-12')")
            for number, recipient, intent, question in (
                (1, 'Sam', 'ask', '{}'), (2, 'Sam', None, '{}'), (3, 'Sam', 'fyi', None),
                (4, 'Sam', 'ask', '{}'), (5, 'Sam', 'ask', '{}'),
                (6, '', None, '{"sender_recheck_on":"2030-04-17T00:00:00Z"}'),
            ):
                db.execute("""INSERT INTO attention_requests
                           (id, task_id, sender, recipient, reason, links, raised_at, intent, question, remind_on)
                           VALUES (?, 1, 'Avery', ?, 'Review', '[]', '2030-04-01T00:00:00Z', ?, ?, '2030-04-12')""",
                           (number, recipient, intent, question))
            db.execute("UPDATE attention_requests SET handled_at='2030-04-01T00:05:00Z', answer='yes' WHERE id=4")
            db.execute("UPDATE attention_requests SET canceled_at='2030-04-01T00:06:00Z' WHERE id=5")

            tasks_goal_review_receipts.upgrade(db)

        def preserved():
            with closing(self.board.connect()) as db:
                return [[tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY 1")]
                        for table in ("tasks", "events", "attention_requests", "decision_reminders", "board_settings")]

        self.restart(schema_startup="validate-only")
        before = preserved()
        options = {} if source == migrate.REQUEST_TAGS else {"schema_operation": "upgrade"}
        backfill = requester_reviews.backfill

        def interrupt(driver, *, postgres):
            backfill(driver, postgres=postgres)
            with closing(driver.cursor()) as cursor:
                cursor.execute("SELECT COUNT(*) FROM requester_reviews")
                self.assertEqual(cursor.fetchone()[0], 5)
            raise RuntimeError("abort after deadlines")

        with patch.object(requester_reviews, "backfill", interrupt):
            with self.assertRaisesRegex(RuntimeError, "abort after deadlines"):
                self.restart(**options)
        with closing(self.board.connect()) as db:
            self.assertFalse(has_table(db, "requester_reviews"))
        self.assertEqual(migrate.migrate(self.engine)["recorded_revision"], source)
        self.assertEqual(before, preserved())
        with patch.object(requester_reviews, "datetime") as clock:
            clock.now.return_value = datetime(2030, 4, 1, 23, 45, tzinfo=timezone.utc)
            self.restart(**options)
            expected = migrate.REQUESTER_REVIEWS if options else migrate.application_head()
            self.assertEqual(self.restart(schema_operation="check")["recorded_revision"], expected)
            self.restart(schema_operation="upgrade")
            self.restart()
            clock.now.assert_called_once_with(timezone.utc)
        self.assertEqual(before, preserved())
        with closing(self.board.connect()) as db:
            self.assertEqual({(kind, key): due for kind, key, due in db.execute(
                "SELECT kind, request_id, due_at FROM requester_reviews"
            )}, {
                ("attention", 1): "2030-04-02T00:45:00Z", ("attention", 2): "2030-04-02T00:45:00Z",
                ("attention", 6): "2030-04-17T00:00:00Z", ("decision", 1): "2030-04-02T00:45:00Z",
                ("decision", 7): "2030-04-02T00:45:00Z",
            })

            board = BoardQueries(db, "https://example.test/tasks")

            def cues(at):
                return [item["cue_key"] for item in board.requested_asks(
                    "Avery", project="T", today="2030-04-01", now=at, due_only=True, all_due=True,
                )]

            self.assertEqual(cues("2030-04-02T00:44:59Z"), [])
            due = cues("2030-04-02T00:45:00Z")
            self.assertCountEqual(due, [
                f"{kind}:{key}:2030-04-02T00:45:00Z"
                for kind, key in (("question_review", 1), ("question_review", 2),
                                  ("decision_review", 1), ("decision_review", 7))
            ])
            self.assertEqual(cues("2030-04-02T01:45:00Z"), due)

    def test_existing_deadline_preserved_and_missing_current_table_rejected(self):
        with closing(self.board.connect()) as db, write(db):
            db.execute(legacy_creates.TABLE)
            db.execute(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = ?", (migrate.SUMMARY_OWNER,))
            db.execute("INSERT INTO tasks (id, title, dri, brief) VALUES (1, 'Review', 'Avery', '')")
            db.execute("""INSERT INTO attention_requests
                       (id, task_id, sender, recipient, reason, links, raised_at, intent)
                       VALUES (1, 1, 'Avery', 'Sam', 'Open', '[]', '2030-04-01T00:00:00Z', 'ask')""")
            db.execute("INSERT INTO requester_reviews VALUES ('attention', 1, '2030-04-03T22:00:00Z', 'Reason')")
        self.restart(schema_operation="upgrade")
        with closing(self.board.connect()) as db, write(db):
            self.assertEqual(tuple(db.execute("SELECT due_at, evidence FROM requester_reviews").fetchone()),
                             ("2030-04-03T22:00:00Z", "Reason"))
            db.execute("DROP TABLE requester_reviews")
        for mode in ("validate-only", "auto"):
            with self.assertRaisesRegex(ValueError, "requester_reviews"):
                self.restart(schema_startup=mode)

    def test_import_preserves_deadlines_or_backfills_legacy_snapshot(self):

        for revision in (migrate.SUMMARY_OWNER, migrate.REQUESTER_REVIEWS, migrate.DROP_CREATE_RECEIPTS):
            legacy = revision == migrate.SUMMARY_OWNER
            source = fixture.TasksServiceTest()
            source.setUp()
            self.addCleanup(source.doCleanups)
            source.app()
            target = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
            target.setUp()
            self.addCleanup(target.doCleanups)
            with closing(source.connect()) as db, write(db):
                db.execute("""INSERT INTO tasks (id, title, dri, brief, project_number)
                              VALUES (1, 'Review', 'Avery', '', 1)""")
                db.execute("""INSERT INTO attention_requests
                           (id, task_id, sender, recipient, reason, links, raised_at, intent)
                           VALUES (1, 1, 'Avery', 'Sam', 'Open', '[]', '2030-04-01T00:00:00Z', 'ask')""")
                if legacy:
                    db.execute("DROP TABLE requester_reviews")
                if revision != migrate.DROP_CREATE_RECEIPTS:
                    db.execute(legacy_creates.TABLE)
                    db.execute("INSERT INTO ticket_create_receipts VALUES ('a','k','p',1,'T-1','original')")
                else:
                    db.execute("DROP TABLE ticket_create_receipts")
                db.execute(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = ?", (revision,))
                if not legacy:
                    db.execute("INSERT INTO requester_reviews VALUES ('attention', 1, '2030-04-09T02:00:00Z', 'Keep')")
            with patch.object(requester_reviews, "datetime") as clock:
                clock.now.return_value = datetime(2030, 4, 1, 23, 45, tzinfo=timezone.utc)
                restore(source.database, target)
            if revision != migrate.DROP_CREATE_RECEIPTS:
                with closing(source.connect()) as db:
                    self.assertEqual(db.execute("SELECT receipt FROM ticket_create_receipts").fetchone()[0], "original")
            with closing(target.connect()) as db:
                self.assertTrue(has_table(db, "ticket_create_receipts"))
                expected = [] if revision == migrate.DROP_CREATE_RECEIPTS else ["original"]
                self.assertEqual([row[0] for row in db.execute("SELECT receipt FROM ticket_create_receipts")], expected)
                rows = [tuple(row) for row in db.execute("SELECT due_at, evidence FROM requester_reviews")]
                self.assertEqual(rows, [("2030-04-02T00:45:00Z", None) if legacy else ("2030-04-09T02:00:00Z", "Keep")])

    def test_mixed_legacy_import_fills_only_missing_open_reviews(self):
        from pathlib import Path
        from tasks_storage import Postgres

        source = fixture.TasksServiceTest()
        source.setUp()
        self.addCleanup(source.doCleanups)
        source.app()
        at = "2030-04-01T00:00:00Z"
        saved = "2030-04-09T02:00:00Z"
        with closing(source.connect()) as db, write(db):
            db.execute(legacy_creates.TABLE)
            db.execute(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = ?", (migrate.SUMMARY_OWNER,))
            for key in (1, 2, 3):
                db.execute("""INSERT INTO tasks (id, title, dri, brief, project_number)
                              VALUES (?, 'Review', 'Avery', '', ?)""", (key, key))
                db.execute("""INSERT INTO attention_requests
                           (id, task_id, sender, recipient, reason, links, raised_at, intent)
                           VALUES (?, ?, 'Avery', 'Sam', 'Open', '[]', ?, 'ask')""", (key, key, at))
                db.execute("""INSERT INTO events (id, task_id, action, actor, at, state, note, links, context)
                              VALUES (?, ?, 'assign-human', 'Avery', ?, 'human_review', 'Choose', '[]', '{}')""",
                           (key, key, at))
            db.execute("UPDATE attention_requests SET canceled_at = ? WHERE id = 3", (at,))
            db.execute("""INSERT INTO events (id, task_id, action, actor, at, state, note, links, context)
                          VALUES (4, 3, 'decide', 'Sam', ?, 'ready', 'Answered', '[]', '{"request_event_id":3}')""",
                       (at,))
            for kind in ("attention", "decision"):
                db.execute("INSERT INTO requester_reviews VALUES (?, 1, ?, ?)", (kind, saved, kind))

        path = Path(source.database)
        before = path.read_bytes()
        target = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        target.setUp()
        self.addCleanup(target.doCleanups)
        if self.postgres_dsn:
            with patch("tasks_storage_import.verify_notifications", side_effect=ValueError("abort after copy")):
                with self.assertRaisesRegex(ValueError, "abort after copy"):
                    restore(path, target)
            with closing(Postgres(target.postgres_dsn)) as db:
                self.assertFalse(db.has_table("events"))
        else:
            def abort(counts):
                self.assertEqual(counts["requester_reviews"], 2)
                raise ValueError("abort after copy")

            with self.assertRaisesRegex(ValueError, "abort after copy"):
                restore(path, target, after_copy=abort)
            self.assertFalse(target.database.exists())
        self.assertTrue(path.read_bytes() == before)

        with patch.object(requester_reviews, "datetime") as clock:
            clock.now.return_value = datetime(2030, 4, 1, 23, 45, tzinfo=timezone.utc)
            restore(path, target)
        self.assertTrue(path.read_bytes() == before)
        for repeat in (False, True):
            if repeat:
                target.app(schema_operation="upgrade")
            with closing(target.connect()) as db:
                self.assertTrue(has_table(db, "ticket_create_receipts"))
                rows = [tuple(row) for row in db.execute(
                    "SELECT kind, request_id, due_at, evidence FROM requester_reviews"
                )]
                self.assertCountEqual(rows, [
                    ("attention", 1, saved, "attention"), ("decision", 1, saved, "decision"),
                    ("attention", 2, "2030-04-02T00:45:00Z", None),
                    ("decision", 2, "2030-04-02T00:45:00Z", None),
                ])
