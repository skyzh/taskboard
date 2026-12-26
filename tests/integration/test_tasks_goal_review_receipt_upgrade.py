"""Replay older signed Review receipts through the ordinary database upgrade."""

from contextlib import closing
import json
from unittest.mock import patch

import tasks_core as ledger
import tasks_goal_cadence as cadence
import tasks_goal_outcomes as outcomes
import tasks_goal_review_receipts as receipts
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage
import test_tasks_service as fixtures
from tasks_storage_import import import_snapshot
from test_tasks_goal_outcomes import set_up_board
from test_tasks_goal_owner_transfer import ASSESSMENT
from test_tasks_service import BackendTestCase


FIRST = "2030-04-01T17:00:00Z"
NEXT = "2030-04-02T17:00:00Z"


class GoalReviewReceiptUpgradeTest(BackendTestCase):
    def setUp(self):
        self.board = set_up_board(self)

    def start(self, **options):
        return self.board.app(portal_reader=True, **options)

    def login(self, app, name):
        self.board.provider.issued.discard(name)
        return self.board.login(app, name)

    def complete(self, owner, ticket, day):
        return self.board.action(owner, "complete-goal-occurrence", {
            "id": ticket, "occurrence_key": f"review:{ticket}:{day}",
            "note": "Keep the original signed assessment.", "assessment": ASSESSMENT,
            "url": "https://example.test/review", "label": "Evidence",
        })

    def create_goal(self, owner, *, interval=False, project="T"):
        fields = {"kind": "standing", "summary": "Check the hourly Review"} if interval else {
            "kind": "dated", "summary": "Check the historical Review",
            "deadline": "2030-04-08", "tickets": json.dumps(["T-1"]),
        }
        saved = self.board.action(owner, "save-goal", {**fields, "project": project})
        ticket = saved["ticket"]
        if interval:
            self.board.call(owner, f"/api/v1/tasks/{ticket}/recurrence", method="POST", json={
                "change": "enable", "cadence_hours": 1, "next_at": FIRST,
            })
        else:
            self.board.action(owner, "set-goal-review-time", {"id": ticket, "time": "09:00"})
        return ticket

    def snapshot(self, table, sort):
        with closing(self.board.connect()) as db, tasks_storage.read(db):
            return [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY {sort}")]

    def progress(self):
        with closing(self.board.connect()) as db, tasks_storage.read(db):
            saved = db.execute("SELECT value FROM board_settings WHERE key = ?", (receipts.PROGRESS,)).fetchone()
            return json.loads(saved["value"])

    def old_ledger(self, *, exceptions=False):
        app = self.start()
        owner, owner_id = self.board.login(app, "Avery")
        peer, peer_id = self.board.login(app, "Blake")
        _, manager_id = self.board.login(app, "Sam")
        with patch("tasks_core.timestamp", return_value=FIRST), patch.object(receipts, "record"):
            self.board.action(owner, "create-task", {"title": "Linked work", "step": "Check the storage upgrade."})
            with patch.object(outcomes, "materialize_created_goal"):
                original = self.create_goal(owner, interval=True)
                old_review = self.complete(owner, original, FIRST)
                transferred = self.create_goal(owner)
                owner_review = self.complete(owner, transferred, "2030-04-01")
                with closing(self.board.connect()) as db, tasks_storage.write(db):
                    projects.register(db, "LAB", "Restricted Review fixture", owner_id)
                    ring1.mark_private(db, "LAB", [owner_id])
                private = self.create_goal(owner, interval=True, project="LAB")
                private_review = self.complete(owner, private, FIRST)
            with closing(self.board.connect()) as db, tasks_storage.write(db):
                original_id = projects.resolve(db, original)
                transferred_id = projects.resolve(db, transferred)
                private_id = projects.resolve(db, private)
                outcome = outcomes.read_for_ticket(db, transferred_id, owner_id)
                transfer = outcomes.transfer_owner(
                    db, outcome, manager_id, peer_id, expected_owner=owner_id,
                    note="Hand over the Review.", at="2030-04-01T18:00:00Z",
                )
                if exceptions:
                    for task_id, actor, key in (
                        (transferred_id, owner_id, f"review:{transferred}:2030-04-03"),
                        (transferred_id, peer_id, f"review:{transferred}:2030-04-04"),
                        (transferred_id, peer_id, f"review:{transferred}:2030-04-04"),
                        (transferred_id, peer_id, "review:T-900:2030-04-02"),
                        (projects.resolve(db, "T-1"), owner_id, "review:T-1:2030-04-02"),
                    ):
                        ledger.record(db, task_id, "log", actor, "parked", "Historical fixture.", None, [],
                                      {"goal_occurrence": key}, at=NEXT)
        return (app, original, transferred, transfer["goal_id"],
                [(old_review["event_id"], original_id, None, old_review["occurrence_key"]),
                 (owner_review["event_id"], transferred_id, transfer["goal_id"], owner_review["occurrence_key"]),
                 (private_review["event_id"], private_id, None, private_review["occurrence_key"])])

    def reads(self, app, original, transferred, goal_id):
        viewer, _ = self.login(app, "Blake")
        paths = [f"/api/v1/tasks/{original}/goal/reviews", f"/api/v1/tasks/{transferred}/goal/reviews",
                 f"/api/v1/goals/{goal_id}/reviews"]
        with patch("tasks_core.timestamp", return_value=NEXT):
            report = self.board.call(viewer, "/api/v1/reports/goal-activity", query_string={
                "scope": "all", "include_recent": "true",
            }).json
            self.board.call(viewer, "/api/v1/tasks/LAB-1/goal/reviews", status=404)
            self.assertNotIn("LAB-1", json.dumps(report))
            history = [self.board.call(viewer, path).json for path in paths]
            with closing(self.board.connect()) as db, tasks_storage.read(db):
                task_ids = tuple(projects.resolve(db, key) for key in (original, transferred))
                scheduled = [tuple(row) for row in cadence.completed_schedule_reviews(db, task_ids, limit=10)]
        return report, history, scheduled

    def test_restart_links_exact_legacy_reviews_and_preserves_reads_and_activity(self):
        app, original, transferred, goal_id, expected = self.old_ledger(exceptions=True)
        reads = self.reads(app, original, transferred, goal_id)
        source = self.snapshot("events", "id")
        runs = self.snapshot("goal_outcome_runs", "goal_id, key")
        self.assertEqual(self.snapshot("goal_review_receipts", "event_id"), [])
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            db.execute("DROP TABLE goal_review_receipts")
        with self.assertRaisesRegex(ValueError, "goal_review_receipts"):
            self.start(schema_startup="validate-only")

        app = self.start()
        counts = {"link_legacy_receipt": 2, "link_existing_run": 1, "unmatched_author": 1,
                  "ambiguous_occurrence": 2, "invalid_receipt": 1, "missing_goal": 1}
        progress = {"through_event": source[-1][0], "counts": counts}
        self.assertEqual(self.progress(), progress)
        for current in (app, self.start(), self.start(schema_startup="validate-only")):
            self.assertEqual(self.snapshot("goal_review_receipts", "event_id"), expected)
            self.assertEqual(self.snapshot("events", "id"), source)
            self.assertEqual(self.snapshot("goal_outcome_runs", "goal_id, key"), runs)
            self.assertEqual(self.reads(current, original, transferred, goal_id), reads)
            self.assertEqual(self.progress(), progress)

        peer, _ = self.login(app, "Blake")
        with patch("tasks_core.timestamp", return_value=NEXT):
            completion = self.complete(peer, transferred, "2030-04-02")
            self.assertEqual(self.complete(peer, transferred, "2030-04-02"), completion)
        expected.append((completion["event_id"], expected[1][1], goal_id, completion["occurrence_key"]))
        self.assertEqual(self.snapshot("goal_review_receipts", "event_id"), expected)
        self.assertEqual(self.progress(), progress)
        for _ in range(2):
            self.start(schema_operation="upgrade")
            self.assertEqual(self.snapshot("goal_review_receipts", "event_id"), expected)
            self.assertEqual(self.progress(), {
                "through_event": completion["event_id"], "counts": {**counts, "already_linked": 1},
            })

    def test_sqlite_import_preserves_or_derives_the_same_review_links(self):
        if not self.postgres_dsn:
            self.skipTest("Snapshot import requires a PostgreSQL destination.")
        source = fixtures.TasksServiceTest()
        self.addCleanup(source.doCleanups)
        source.setUp()
        with patch.object(self, "board", source):
            *_, expected = self.old_ledger(exceptions=True)
            with closing(source.connect()) as db, tasks_storage.write(db):
                db.execute("DROP TABLE goal_review_receipts")

        # A legacy snapshot must inventory the copied events on the destination.
        copied = import_snapshot(source.database, self.board.postgres_dsn)
        self.assertNotIn("goal_review_receipts", copied)
        self.assertEqual(self.snapshot("goal_review_receipts", "event_id"), expected)
        progress = self.progress()

        # Upgrade the same source, then copy its links and marker to a fresh destination.
        with patch.object(self, "board", source):
            self.start()
            self.assertEqual(self.snapshot("goal_review_receipts", "event_id"), expected)
            self.assertEqual(self.progress(), progress)
        with patch.object(self, "board", set_up_board(self)):
            copied = import_snapshot(source.database, self.board.postgres_dsn)
            self.assertEqual(copied["goal_review_receipts"], len(expected))
            self.assertEqual(self.snapshot("goal_review_receipts", "event_id"), expected)
            self.assertEqual(self.progress(), progress)
            self.start()
            self.assertEqual(self.snapshot("goal_review_receipts", "event_id"), expected)
            self.assertEqual(self.progress(), progress)

    def test_interrupted_configured_upgrade_retries_cleanly(self):
        _, _, _, _, expected = self.old_ledger()
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            db.execute("DROP TABLE goal_review_receipts")
            db.execute("DROP INDEX events_task")
            db.execute("UPDATE taskboard_schema_revision SET version_num = '0010_review_recipient'")
        before = self.snapshot("events", "id")
        settings = self.snapshot("board_settings", "key")
        insert = receipts.record

        def interrupted(*args):
            insert(*args)
            raise RuntimeError("interrupt after the first link")

        with patch.object(receipts, "record", side_effect=interrupted):
            with self.assertRaisesRegex(RuntimeError, "interrupt after the first link"):
                self.start(schema_startup="validate-only", schema_operation="upgrade")
        with closing(self.board.connect()) as db:
            self.assertFalse(tasks_storage.has_table(db, "goal_review_receipts"))
            self.assertEqual(db.execute("SELECT version_num FROM taskboard_schema_revision").fetchone()[0],
                             "0010_review_recipient")
        self.assertEqual(self.snapshot("board_settings", "key"), settings)
        self.assertEqual(self.snapshot("events", "id"), before)

        for _ in range(2):
            self.start(schema_startup="validate-only", schema_operation="upgrade")
            self.start(schema_startup="validate-only")
            self.assertEqual(self.snapshot("goal_review_receipts", "event_id"), expected)
            self.assertEqual(self.snapshot("events", "id"), before)
            self.assertEqual(self.progress(), {
                "through_event": before[-1][0], "counts": {"link_legacy_receipt": 2, "link_existing_run": 1},
            })
