"""Compare current ticket and Goal evidence with the append-only event stream."""

from contextlib import closing
from postgres_plan import query_plan
import json

import tasks_core as ledger
import tasks_goal_list_evidence as evidence
import tasks_goal_outcomes as outcomes
import tasks_queries
import tasks_ring1 as ring1
import tasks_storage as storage
from test_tasks_goal_outcomes import set_up_board
from test_tasks_service import BackendTestCase


class CurrentEvidenceIndexTest(BackendTestCase):
    def setUp(self):
        board = set_up_board(self)
        app = board.app(portal_reader=True)
        client, self.owner = board.login(app, "Avery")
        _, self.viewer = board.login(app, "Blake")
        board.action(client, "save-goal", {
            "project": "T", "kind": "dated", "summary": "Check the release", "deadline": "2031-06-15",
        })
        self.db = self.enterContext(closing(board.connect()))
        self.enterContext(storage.write(self.db))
        self.goal = outcomes.bound_to_ticket(self.db, 1)

    def log(self, **context):
        return ledger.record(self.db, 1, "log", self.owner, "parked", "Sample", None, [], context,
                             at="2031-06-14T12:00:00Z")

    def read(self, principal):
        board = tasks_queries.BoardQueries(self.db, "", principal=principal)
        sql, args = board.current_visible_tasks()
        tickets = [(r["event_id"], r["state"], r["note"]) for r in self.db.execute(sql, args)]
        health = evidence.goal_health(self.db, self.goal, principal, "2031-06-14")
        reviews = evidence.latest_reviews(self.db, "T", principal, event_evidence=lambda rows: {
            r["id"]: r["id"] for r in rows
        })
        return tickets, health.get("assessment"), reviews.get(self.goal["goal_id"])

    def replay(self):
        # This fixture has one owner and all Review logs share an instant.
        review, assessment = None, None
        seen = set()
        for row in self.db.execute("SELECT * FROM events WHERE task_id = 1 ORDER BY id"):
            if row["action"] not in ("source-event", "log"):
                ticket = row["id"], row["state"], row["note"]
            if row["action"] != "log":
                continue
            context = json.loads(row["context"])
            key = context.get("goal_occurrence", "")
            if key.startswith("review:T-1:") and key not in seen:
                review = row["id"]
                seen.add(key)
            if "goal_assessment" in context:
                assessment = {**context["goal_assessment"], "event_id": row["id"], "at": row["at"]}
        return [ticket], assessment, review

    def test_event_replay_after_updates_and_rebuild(self):
        self.assertEqual(self.read(self.viewer), self.replay())
        for state, label in (("waiting", "First"), ("parked", "Second")):
            ledger.record(self.db, 1, "update", self.owner, state, label, None, [])
            self.log(goal_occurrence="review:T-1:" + label, goal_assessment={
                "status": "on_track", "reason": label, "next_action": "Recheck.",
            })
            self.log(goal_occurrence="review:T-1:First")
            ledger.record(self.db, 1, "source-event", self.owner, "ready", "Source only", None, [])
            self.assertEqual(self.read(self.viewer), self.replay())
        ring1.mark_private(self.db, "T", [self.owner])
        for name in ("events_task_current", "events_goal_occurrence", "events_goal_assessment"):
            self.db.execute(f"REINDEX INDEX {name}" if self.postgres_dsn else f"REINDEX {name}")
            self.assertEqual(self.read(self.owner), self.replay())
            self.assertEqual(self.read(self.viewer), ([], None, None))

    def test_native_assessment_preserves_anchor_visibility(self):
        self.db.execute("UPDATE goal_outcomes SET legacy_task_id = NULL")
        key = self.goal["goal_id"]
        for label in ("First", "Second"):
            assessment = {"status": "on_track", "reason": label, "next_action": "Recheck."}
            selected = self.log(goal_assessment=assessment, goal_assessment_submission={"subject": "goal:" + key})
            self.log(goal_assessment=assessment, goal_assessment_submission={"subject": "goal:other"})
            self.assertEqual(evidence.native_assessments(self.db, "T", self.viewer), {
                key: {**assessment, "event_id": selected, "at": "2031-06-14T12:00:00Z", "source": "on_demand"},
            })
        ring1.mark_private(self.db, "T", [self.owner])
        self.assertEqual(evidence.native_assessments(self.db, "T", self.viewer), {})

    def test_indexed_candidates_with_growing_history(self):
        self.log(goal_occurrence="review:T-1:sample", goal_assessment={
            "status": "on_track", "reason": "Sample", "next_action": "Recheck.",
        })
        if self.postgres_dsn:
            for size in (0, 100, 1000):
                for _ in range(size):
                    self.log()
                self.db.execute("ANALYZE events")
                for marker, index in (("SELECT MAX(id) FROM events WHERE ", "events_task_current"),
                                      ("WHERE review.task_id = ", "events_goal_assessment"),
                                      ("SELECT * FROM ranked WHERE position = 1", None)):
                    actual, plan = query_plan(self.db, lambda: self.read(self.owner), marker)
                    self.assertEqual(actual, self.replay())
                    scans = [node for node in plan if node.get("Relation Name") == "events"]
                    self.assertTrue(scans, plan)
                    for node in scans:
                        if node["Node Type"] == "Seq Scan" and size == 1000:
                            self.assertLessEqual(node["Actual Loops"], 1, plan)
                    if size == 1000 and index:
                        self.assertTrue(any(node.get("Index Name") == index and node["Actual Rows"] == 1
                                            for node in scans), plan)
            self.db.execute("DROP INDEX events_goal_assessment")
            self.db.execute("DROP INDEX events_goal_occurrence")
            self.assertEqual(self.read(self.owner), self.replay())
            return
        statements = []
        self.db.set_trace_callback(statements.append)
        try:
            self.read(self.owner)
        finally:
            self.db.set_trace_callback(None)
        probes = (
            ("events_task_current", "SELECT MAX(id) FROM events WHERE ", "id"),
            ("events_goal_assessment", "WHERE review.task_id = ", "review.id"),
            ("events_goal_occurrence", "WHERE task_id = anchor.id AND action = 'log'", "id"),
        )
        for size in (0, 100, 1000):
            for _ in range(size):
                self.log()
            for index, predicate, column in probes:
                with self.subTest(index=index, added=size):
                    sql = next(statement for statement in statements if predicate in statement)
                    # Count visits inside the index lookup, checking that the counter
                    # does not change the plan. The final result alone is always one row.
                    visits = []
                    self.db.create_function("visit", 1, lambda value: visits.append(value) or 1)
                    counted = sql.replace(predicate, predicate.replace("WHERE ", f"WHERE visit({column}) AND "), 1)
                    plan = [r[3] for r in self.db.execute("EXPLAIN QUERY PLAN " + sql)]
                    self.assertTrue(any("SEARCH " in line and index in line for line in plan), plan)
                    self.assertEqual([r[3] for r in self.db.execute("EXPLAIN QUERY PLAN " + counted)], plan)
                    self.assertEqual(self.db.execute(counted).fetchall(), self.db.execute(sql).fetchall())
                    self.assertEqual(len(visits), 1)
        # The same reads remain available to pre-0015 SQLite operators.
        self.db.execute("DROP INDEX events_goal_assessment")
        self.db.execute("DROP INDEX events_goal_occurrence")
        self.assertEqual(self.read(self.owner), self.replay())
