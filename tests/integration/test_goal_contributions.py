"""A Goal and its contributor share a directed relationship across signed and public reads."""

from contextlib import closing
import json
from unittest.mock import patch

import tasks_goal_outcomes as outcomes
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage
from test_tasks_goal_outcomes import set_up_board
from test_tasks_service import BackendTestCase


class GoalContributionTest(BackendTestCase):
    def setUp(self):
        self.board = set_up_board(self)
        self.app = self.board.app(portal_reader=True)
        self.owner, self.owner_id = self.board.login(self.app, "Avery")
        self.peer, _ = self.board.login(self.app, "Blake")

    def work(self, client):
        return self.board.action(client, "create-task", {
            "title": "Reduce sender CPU", "step": "Compare the next sample.",
        })["key"]

    @patch("tasks_core.timestamp", return_value="2030-04-01T17:00:00Z")
    def test_dated_goal_setup_exposes_one_edge_in_ticket_goal_reverse_and_graph(self, _clock):
        work = self.work(self.owner)
        data = {"kind": "dated", "summary": "Keep CPU low", "deadline": "2030-04-02", "tickets": json.dumps([work])}
        goal = self.board.action(self.owner, "save-goal", data)["ticket"]
        self.board.action(self.owner, "set-goal-review-time", {"id": goal, "time": "09:00"})
        self.assertEqual(self.board.action(self.owner, "save-goal", data)["ticket"], goal)
        detail = self.board.action(self.owner, "goal-outcome", query_string={"ticket": goal})
        self.assertEqual([row["ticket"] for row in detail["linked_work"]], [work])
        self.assertEqual(len(detail["relationships"]), 1)
        incoming = detail["relationships"][0]
        self.assertEqual((incoming["direction"], incoming["kind"], incoming["target"]["key"]),
                         ("incoming", "contributes_to", work))
        entry = self.board.action(self.owner, "create-knowledge", {
            "project": "T", "title": "Sender profile", "brief": "Record both endpoints.",
        })["id"]
        for key in (goal, work):
            self.board.action(self.owner, "save-relationship", {
                "id": key, "target_id": entry, "kind": "supported_by",
            })
        for reader in (self.peer, self.app.test_client()):
            for path in (f"/tasks/{goal}", f"/tasks/{goal}/goal", "/goals/G-2"):
                rows = self.board.call(reader, "/api/v1" + path).json["relationships"]
                self.assertEqual([row for row in rows if row["kind"] == "contributes_to"], [incoming])
            reverse = self.board.call(reader, f"/api/v1/tasks/{work}").json
            self.assertEqual([row["ticket"] for row in reverse["linked_goals"]], [goal])
            outgoing, = [row for row in reverse["relationships"] if row["kind"] == "contributes_to"]
            self.assertEqual((outgoing["id"], outgoing["direction"], outgoing["target"]["key"]),
                             (incoming["id"], "outgoing", goal))
            graph = self.board.call(reader, "/api/v1/knowledge/graph").json
            self.assertEqual([edge for edge in graph["edges"] if edge["type"] == "contributes_to"],
                             [{"from": work, "to": goal, "type": "contributes_to"}])

    def test_work_owner_cannot_edit_goal_contribution_and_unlink_preserves_schedule(self):
        work = self.work(self.peer)
        goal = self.board.action(self.owner, "save-goal", {"kind": "standing", "summary": "Verify CPU"})["ticket"]
        self.board.action(self.owner, "set-goal-review-time", {"id": goal, "time": "09:00"})

        def listed():
            item, = self.board.call(self.peer, "/api/v1/goals?project=T").json["items"]
            return item["schedules"], [row["ticket"] for row in item["linked_work"]]

        schedule, original = listed()
        self.assertEqual(original, [])
        self.assertEqual([row["local_time"] for row in schedule], ["09:00"])
        data = {"goal_ticket": goal, "ticket": work, "change": "link"}
        self.board.action(self.peer, "change-goal-work", data, status=403)
        self.board.action(self.peer, "save-relationship", {
            "id": work, "target_id": goal, "kind": "contributes_to",
        }, status=400)
        self.assertTrue(self.board.action(self.owner, "change-goal-work", data)["changed"])
        self.assertFalse(self.board.action(self.owner, "change-goal-work", data)["changed"])
        rows = self.board.action(self.peer, "task", query_string={"id": work})["relationships"]
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["can_edit"])
        ref = {"id": work, "relationship_id": rows[0]["id"]}
        self.board.action(self.peer, "save-relationship", {**ref, "kind": "related_to"}, status=400)
        self.board.action(self.peer, "remove-relationship", ref, status=400)
        self.board.action(self.peer, "change-goal-work", {**data, "change": "unlink"}, status=403)
        self.assertEqual(listed(), (schedule, [work]))
        for changed in (True, False):
            result = self.board.call(self.owner, "/api/v1/goals/G-2/work", method="POST", json={
                "ticket": work, "change": "unlink",
            }).json
            self.assertEqual(result["changed"], changed)
        self.assertEqual(listed(), (schedule, []))
        for key in (work, goal):
            task = self.board.action(self.owner, "task", query_string={"id": key})
            self.assertEqual(task["relationships"], [])
            self.assertNotIn("linked_goals", task)

    def test_private_goal_stays_hidden_on_a_previously_linked_public_ticket(self):
        work = self.work(self.owner)
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            projects.register(db, "LAB", "Private project", self.owner_id)
        self.board.action(self.owner, "save-goal", {
            "project": "LAB", "kind": "standing", "summary": "Private target",
        })
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            # A retained link can predate project visibility changes.
            self.assertTrue(outcomes.change_link(db, "G-2", projects.resolve(db, work), "link"))
            ring1.mark_private(db, "LAB", [self.owner_id])
        for reader in (self.peer, self.app.test_client()):
            ticket = self.board.call(reader, f"/api/v1/tasks/{work}").json
            self.assertEqual(ticket["relationships"], [])
            self.assertNotIn("linked_goals", ticket)
            self.board.call(reader, "/api/v1/goals/G-2", status=404)

    @patch("tasks_core.timestamp", return_value="2030-04-01T17:00:00Z")
    def test_unlink_then_reselect_and_preserve_peer_work(self, _clock):
        work = self.work(self.owner)
        data = {"kind": "dated", "summary": "Reduce load", "deadline": "2030-04-02", "tickets": json.dumps([work])}
        goal = self.board.action(self.owner, "save-goal", data)["ticket"]

        def change(ticket, action):
            self.board.action(self.owner, "change-goal-work", {"goal_ticket": goal, "ticket": ticket, "change": action})

        def check(expected):
            detail = self.board.call(self.owner, f"/api/v1/tasks/{goal}").json
            self.assertEqual([item["key"] for item in detail["goal"]["tickets"]], expected)
            self.assertEqual("Review the linked tickets" in detail["task"]["note"], bool(expected))
            outcome = self.board.action(self.owner, "goal-outcome", query_string={"ticket": goal})
            self.assertEqual([item["ticket"] for item in outcome["linked_work"]], expected)

        change(work, "unlink")
        check([])
        data["milestone"] = data["summary"]
        self.board.action(self.owner, "save-goal", data)
        check([work])
        peer = self.work(self.peer)
        change(peer, "link")
        check([work, peer])
        self.board.action(self.owner, "save-goal", {**data, "tickets": "[]"})
        check([peer])
        self.board.action(self.owner, "change-ticket-goal", {"ticket": goal, "change": "disable"})
        reverse = self.board.call(self.peer, f"/api/v1/tasks/{peer}").json
        self.assertEqual(reverse["linked_goals"][0]["legacy_ticket"], goal)
        self.assertEqual(reverse["relationships"][0]["target"]["key"], goal)

    @patch("tasks_core.timestamp", return_value="2030-04-01T17:00:00Z")
    def test_legacy_selection_yields_to_materialized_work_even_when_empty(self, _clock):
        work = self.work(self.owner)
        data = {"kind": "dated", "summary": "Review load", "deadline": "2030-04-02", "tickets": json.dumps([work])}
        with patch.object(outcomes, "materialize_created_goal"):
            goal = self.board.action(self.owner, "save-goal", data)["ticket"]

        def check(expected):
            for key in (work, goal, goal + "/goal"):
                result = self.board.call(self.peer, "/api/v1/tasks/" + key).json
                self.assertEqual([row["id"] for row in result["relationships"]], expected)
                if key == goal:
                    self.assertEqual([row["key"] for row in result["goal"]["tickets"]], [work] if expected else [])
                if key.endswith("/goal"):
                    self.assertEqual([row["ticket"] for row in result["linked_work"]], [work] if expected else [])

        pair = ["contribution:task:1:task:2"]
        check(pair)
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            outcomes.materialize_created_goal(db, "T", 2)
        check(pair)
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            # The previous server unlinks without updating the saved editor selection.
            db.execute("DELETE FROM goal_outcome_work WHERE goal_id = 'G-2' AND task_id = 1")
        check([])
        self.board.action(self.owner, "save-goal", data)
        check([])
        self.board.action(self.owner, "save-goal", {**data, "milestone": data["summary"]})
        check(pair)
