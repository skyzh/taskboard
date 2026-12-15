"""Replay pre-retirement completion Parks through normal service preparation."""

from contextlib import closing
import json
from unittest.mock import patch

import tasks_core as ledger
import tasks_projects as projects
import tasks_storage
from legacy_parking import seed_legacy_park
from test_tasks_goal_outcomes import set_up_board
from test_tasks_service import BackendTestCase


NOW = "2030-04-01T23:59:30Z"
DUE = "2030-04-02T00:00:30Z"


class ParkUpgradeTest(BackendTestCase):
    def setUp(self):
        self.board = set_up_board(self)
        app = self.board.app(portal_reader=True)
        owner, self.actor = self.board.login(app, "Avery")
        for title in ("Source", "First", "Second", "Date edit", "Already resumed", "Timer", "Waiting"):
            self.board.action(owner, "create-task", {"title": title, "step": "Check the source."})
        goal = self.board.action(owner, "save-goal", {
            "kind": "standing", "summary": "Check the scheduled release.", "project": "T",
        })["ticket"]
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            self.goal = projects.resolve(db, goal)
            ledger.record(db, 2, "start", self.actor, "working", "Check.", None, [["Source", "https://example.org"]])
            for key in ("T-2", "T-3", "T-5", goal):
                seed_legacy_park(db, key, "T-1", "Follow up.", "Verify rollout.", feature_deferred=True)
            seed_legacy_park(db, "T-4", "T-1", "Keep date.", "Check.", review_after="2031-01-01")
            ledger.record(db, 2, "log", self.actor, "parked", "Later note.", None, [])
            ledger.record(db, 5, "unpark", self.actor, "ready", "Already handled.", None, [])
            ledger.record(db, 6, "park", self.actor, "parked", "Keep.", None, [], ledger.defer_time("2031-01-01T00:00Z"))
            ledger.record(db, 7, "wait", self.actor, "waiting", "Keep.", "T-1", [], {"blocked_by": 1})

    def snapshot(self):
        with closing(self.board.connect()) as db, tasks_storage.read(db):
            return [dict(row) for row in db.execute("SELECT * FROM events ORDER BY id")]

    def test_conversion_replay_and_release(self):
        before = self.snapshot()
        with patch.object(ledger, "timestamp", return_value=NOW):
            self.board.app(portal_reader=True)
        after = self.snapshot()
        self.assertEqual(after[:len(before)], before)
        converted = after[len(before):]
        self.assertCountEqual([row["task_id"] for row in converted], [2, 3, 4, self.goal])
        for row in converted:
            self.assertEqual((row["state"], row["action"], row["actor"], row["at"]), ("parked", "park", "Taskboard", NOW))
            context = json.loads(row["context"])
            previous_id = context.pop("replaced_readiness_event")
            prior = next(old for old in before if old["id"] == previous_id)
            self.assertIn("readiness", json.loads(prior["context"]))
            for field in ("task_id", "links", "note"):
                self.assertEqual(row[field], prior[field])
            self.assertEqual(context, {"review_after": "2031-01-01"} if row["task_id"] == 4 else ledger.defer_time(DUE))
        self.board.app(portal_reader=True)
        self.assertEqual(self.snapshot(), after)
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            self.assertEqual(ledger.get_task(db, 2)["dri"], self.actor)
            self.assertEqual(ledger.release_due_deferrals(db, "2030-04-02T00:00:29Z"), [])
            self.assertEqual(ledger.release_due_deferrals(db, DUE), ["T-2", "T-3"])
            self.assertEqual(ledger.release_due_deferrals(db, DUE), [])
            self.assertEqual(ledger.get_task(db, self.goal)["state"], "parked")

    def test_failed_preparation_rolls_back_every_successor(self):
        before = self.snapshot()
        with patch.object(ledger, "bump_revision", side_effect=RuntimeError("abort after inserts")):
            with self.assertRaisesRegex(RuntimeError, "abort after inserts"):
                self.board.app(portal_reader=True)
        self.assertEqual(self.snapshot(), before)
