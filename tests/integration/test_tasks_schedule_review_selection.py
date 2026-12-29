"""Check receipt selection and both query plans on disposable boards."""

from contextlib import closing
from postgres_plan import query_plan
import json
from unittest.mock import patch

import tasks_goal_cadence as cadence
import tasks_goal_outcomes as outcomes
import tasks_projects as projects
import tasks_storage as storage
from test_tasks_goal_outcomes import set_up_board
from test_tasks_service import BackendTestCase


NOW = "2030-04-01T17:00:00Z"


class ScheduleReviewSelectionTest(BackendTestCase):
    def setUp(self):
        board = set_up_board(self)
        app = board.app(portal_reader=True)
        client, self.owner = board.login(app, "Avery")
        _, self.peer = board.login(app, "Blake")
        self.keys = []
        with patch("tasks_core.timestamp", return_value=NOW):
            for title in ("First", "Second", "Other"):
                key = board.action(client, "save-goal", {
                    "project": "T", "kind": "dated", "summary": title, "deadline": "2030-04-02",
                })["ticket"]
                board.action(client, "set-goal-review-time", {"id": key, "time": "09:00"})
                self.keys.append(key)
        self.db = self.enterContext(closing(board.connect()))
        self.enterContext(storage.write(self.db))
        self.ids = [projects.resolve(self.db, key) for key in self.keys]

    def log(self, index=0, *, actor=None, **context):
        return self.db.execute("""
            INSERT INTO events(task_id, actor, context, at, state, note, action, links)
            VALUES (?, ?, ?, ?, 'parked', 'Sample', 'log', '[]') RETURNING id
        """, (self.ids[index], actor or self.owner, json.dumps(context), NOW)).fetchone()[0]

    def hide(self, event):
        self.db.execute("INSERT INTO activity_deletions(event_id, actor, at) VALUES (?, ?, ?)",
                        (event, self.owner, NOW))

    def test_original_receipt_before_visibility_and_per_ticket_limit(self):
        number, second, _ = self.ids
        goal = outcomes.bound_to_ticket(self.db, number)["goal_id"]
        prefix = f"review:{self.keys[0]}:"
        other = self.log(1, goal_occurrence=f"review:{self.keys[1]}:other")
        self.log(2, goal_occurrence=f"review:{self.keys[2]}:excluded")
        first = self.log(goal_occurrence=prefix + "repeat")
        self.hide(first)
        self.log(goal_occurrence=prefix + "repeat")
        former = self.log(actor=self.peer, goal_occurrence=prefix + "former")
        self.log(goal_owner_transfer={"previous_owner": self.peer, "goal_id": goal})
        self.log(actor=self.peer, goal_occurrence=prefix + "late")
        linked = self.log(actor=self.peer, goal_occurrence=prefix + "linked")
        self.db.execute("""
            INSERT INTO goal_review_receipts(event_id, task_id, goal_id, occurrence_key)
            VALUES (?, ?, ?, ?)
        """, (linked, number, goal, prefix + "linked"))
        self.db.execute("""
            INSERT INTO goal_outcome_schedules(schedule_id, goal_id, action, state, cadence, time_zone, local_time)
            VALUES (?, ?, 'review', 'active', 'daily', 'UTC', '08:00')
        """, (goal, goal))
        runs = {}
        for key in ("typed", "dual", "hidden", "wrong"):
            run = {"key": key, "goal_id": goal if key != "wrong" else "other",
                   "action": "review", "stage": "complete"}
            legacy = {"goal_occurrence": prefix + key} if key == "dual" else {}
            runs[key] = self.log(goal_run=run, **legacy)
            self.db.execute("""
                INSERT INTO goal_outcome_runs(goal_id, key, schedule_id, action, due_at, completed_at, completed_event_id)
                VALUES (?, ?, ?, 'review', ?, ?, ?)
            """, (goal, key, goal, NOW, NOW, runs[key]))
        self.hide(runs["hidden"])
        visible = [runs["dual"], runs["typed"], linked, former]
        for only, expected in ((True, visible), (False, [runs["hidden"], *visible, first])):
            for limit in (1, 2, 10):
                rows = cadence.completed_schedule_reviews(
                    self.db, [second, number, number], limit=limit, visible_only=only,
                )
                self.assertEqual([row["id"] for row in rows], expected[:limit] + [other])

    def test_selected_plan_and_dense_histories(self):
        for _ in range(1000):
            self.log(2)
        repeated = self.log(goal_occurrence=f"review:{self.keys[0]}:same")
        for _ in range(300):
            self.log(goal_occurrence=f"review:{self.keys[0]}:same")
        distinct = [self.log(1, goal_occurrence=f"review:{self.keys[1]}:{n}") for n in range(300)]
        # The original planner switched from events_task to the broad
        # events_action lookup at 13 IDs, even with only two matching goals.
        selected = self.ids[:2]
        missing = list(range(max(self.ids) + 1, max(self.ids) + 12))
        for task_ids in (selected, selected + missing):
            with self.subTest(selected_count=len(task_ids)):
                self.assert_selected_plan(task_ids, [repeated, *distinct[:-4:-1]])

    def assert_selected_plan(self, task_ids, expected):
        if self.postgres_dsn:
            self.db.execute("ANALYZE events")
            rows, plan = query_plan(self.db, lambda: cadence.completed_schedule_reviews(
                self.db, task_ids, limit=3), "receipt_position")
            self.assertEqual([row["id"] for row in rows], expected)
            scans = [node for node in plan if node.get("Alias") == "event"]
            self.assertTrue(scans, plan)
            # A hash join can scan a dense table once. Never rescan unrelated
            # history for each selected ticket.
            for node in scans:
                visits = node["Actual Rows"] + node.get("Rows Removed by Filter", 0)
                self.assertLessEqual(visits * node["Actual Loops"], 1604, plan)
            return
        statements = []
        self.db.set_trace_callback(statements.append)
        try:
            rows = cadence.completed_schedule_reviews(self.db, task_ids, limit=3)
        finally:
            self.db.set_trace_callback(None)
        self.assertEqual([row["id"] for row in rows], expected)
        sql = next(s for s in statements if "receipt_position" in s)
        plan = [row[3] for row in self.db.execute("EXPLAIN QUERY PLAN " + sql)]
        for name in ("legacy", "bound", "typed", "event"):
            self.assertTrue(any(line.startswith(f"SEARCH {name} ") for line in plan), plan)
        self.assertTrue(any("events_goal_occurrence" in line for line in plan), plan)
        self.assertFalse(any("USING INDEX events_action " in line for line in plan), plan)
