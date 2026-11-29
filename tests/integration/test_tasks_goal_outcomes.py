"""Verify the additive outcome model and legacy inventory with signed fixtures."""

from contextlib import closing
import json
from unittest import TestCase
from unittest.mock import patch

from taskboard_server.inbox_wake import inbox_wake_items
import tasks_goal_outcomes as outcomes
import tasks_projects as projects
from tasks_queries import BoardQueries
import tasks_ring1 as ring1
import tasks_storage
import test_tasks_service as service_fixtures


class GoalOutcomeTest(TestCase):
    def setUp(self):
        self.fixture = service_fixtures.TasksServiceTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        app = self.fixture.app(portal_reader=True)
        self.owner, self.owner_id = self.fixture.login(app, "Avery")
        self.peer, self.peer_id = self.fixture.login(app, "Blake")
        clock = patch("tasks_core.timestamp", return_value="2030-04-01T17:00:00Z")
        clock.start()
        self.addCleanup(clock.stop)

    def action(self, name, fields):
        return self.fixture.action(self.owner, name, fields)

    def migrate_goal(self):
        self.action("save-goal", {"kind": "standing", "summary": "Verify additive goal outcomes"})
        self.action("set-goal-review-time", {"id": "T-1", "time": "09:00"})
        exact = "review:T-1:2030-04-01"
        completed = self.action("complete-goal-occurrence", {
            "id": "T-1", "occurrence_key": exact, "note": "Check the signed fixture.",
        })
        with closing(tasks_storage.open_sqlite(self.fixture.database)) as db:
            changes = db.total_changes
            plan = outcomes.migration_plan(db, "T")
            self.assertEqual(plan, outcomes.migration_plan(db, "T"))
            self.assertEqual(db.total_changes, changes)
            self.assertEqual(plan["counts"]["goals"], 1)
            with tasks_storage.write(db):
                with self.assertRaisesRegex(ValueError, "inventory changed"):
                    outcomes.migrate(db, "T", "wrong digest")
                outcomes.migrate(db, "T", plan["digest"])
                changes = db.total_changes
                outcomes.migrate(db, "T", plan["digest"])
                self.assertEqual(db.total_changes, changes)
        return exact, completed["event_id"]

    def test_new_goal_view_keeps_legacy_alias_and_exact_signed_history(self):
        exact, event_id = self.migrate_goal()
        path = "/api/v1/goals/G-1"
        goal = self.fixture.call(self.owner, path).json
        self.assertEqual(goal["legacy_ticket"], "T-1")
        self.assertTrue(goal["can_edit"])
        self.assertFalse(self.fixture.call(self.peer, path).json["can_edit"])
        self.assertEqual(self.fixture.call(self.owner, "/api/v1/goals?project=T").json["items"][0]["goal_id"], "G-1")
        self.assertEqual(self.fixture.call(self.owner, "/api/v1/tasks/T-1").json["task"]["key"], "T-1")
        run, = goal["runs"]
        self.assertEqual((run["key"], run["completed_event_id"]), (exact, event_id))
        self.assertIsNone(run["delivered_at"])
        self.assertIsNone(run["started_at"])

    def test_goal_index_defaults_to_all_visible_projects_and_omits_private_profiles(self):
        self.migrate_goal()
        with closing(tasks_storage.open_sqlite(self.fixture.database)) as db, tasks_storage.write(db):
            projects.register(db, "OPS", "Visible fixture", self.owner_id)
            projects.register(db, "LAB", "Restricted fixture", self.owner_id)
            ring1.mark_private(db, "LAB", [self.owner_id])
        for project in ("OPS", "LAB"):
            self.action("save-goal", {"project": project, "kind": "standing", "summary": f"{project} goal fixture"})
            with closing(tasks_storage.open_sqlite(self.fixture.database)) as db, tasks_storage.write(db):
                outcomes.migrate(db, project, outcomes.migration_plan(db, project)["digest"])
        self.action("set-profile", {"description": "A profile detail outside this display contract."})
        path = "/api/v1/goals"
        visible = self.fixture.call(self.peer, path).json
        self.assertIsNone(visible["project"])
        self.assertEqual([goal["project"] for goal in visible["items"]], ["OPS", "T"])
        self.assertEqual(self.fixture.call(self.peer, path, query_string={"scope": "all"}).json, visible)
        self.assertEqual(
            [goal["project"] for goal in self.fixture.call(self.owner, path).json["items"]],
            ["LAB", "OPS", "T"],
        )
        selected = self.fixture.call(self.peer, path, query_string={"project": "OPS"}).json
        self.assertEqual((selected["project"], len(selected["items"])), ("OPS", 1))
        profile = selected["items"][0]["owner_profile"]
        self.assertEqual(set(profile), {"name", "username", "kind", "avatar_url"})
        self.assertEqual((profile["name"], profile["kind"]), ("Avery", "agent"))
        self.assertNotIn(self.owner_id, profile.values())
        self.fixture.call(self.peer, path, query_string={"project": "LAB"}, status=404)
        self.fixture.call(self.peer, path, query_string={"project": "T", "scope": "all"}, status=400)
        hidden = next(goal for goal in self.fixture.call(self.owner, path).json["items"] if goal["project"] == "LAB")
        self.fixture.action(self.peer, "goal-outcome", query_string={"goal_id": hidden["goal_id"]}, status=404)

    def test_signed_schedule_setup_keeps_permissions_and_pause_separate(self):
        self.migrate_goal()
        path = "/api/v1/goals/G-1/schedules"
        schedule = {"action": "advance", "state": "active", "cadence": "daily",
                    "time_zone": "America/Los_Angeles", "local_time": "11:30"}
        self.fixture.call(self.peer, path, method="POST", json=schedule, status=403)
        created = self.fixture.call(self.owner, path, method="POST", json=schedule).json["goal"]
        advance = next(row for row in created["schedules"] if row["action"] == "advance")
        self.assertEqual(advance["next_at"], "2030-04-01T18:30:00Z")
        paused = self.fixture.call(self.owner, f"{path}/{advance['schedule_id']}", method="PATCH",
                                   json={**schedule, "state": "paused"}).json["goal"]
        self.assertIsNone(next(row for row in paused["schedules"] if row["action"] == "advance")["next_at"])
        self.assertEqual(paused["state"], "open")

    def test_recurring_tick_records_due_missed_and_final_review_once(self):
        self.migrate_goal()
        self.fixture.call(self.owner, "/api/v1/goals/G-1/schedules", method="POST", json={
            "action": "advance", "state": "active", "cadence": "daily", "time_zone": "America/Los_Angeles",
            "local_time": "10:30", "stop_after": "2030-04-03T18:30:00Z",
        })
        first, cutoff = "2030-04-02T18:00:00Z", "2030-04-03T18:30:00Z"
        with closing(tasks_storage.open_sqlite(self.fixture.database)) as db, tasks_storage.write(db):
            self.assertEqual(len(outcomes.record_due(db, first, recorded_at=first, project="T")), 2)
            self.assertEqual(outcomes.record_due(db, first, recorded_at=first, project="T"), [])
            self.assertEqual(len(outcomes.record_due(db, cutoff, recorded_at=cutoff, project="T")), 2)
            self.assertEqual(outcomes.record_due(db, cutoff, recorded_at=cutoff, project="T"), [])
        goal = self.fixture.call(self.owner, "/api/v1/goals/G-1").json
        self.assertEqual(goal["state"], "open")
        final = goal["runs"][0]
        self.assertTrue(final["key"].startswith("final-review:"))
        self.assertEqual((final["action"], final["due_at"], final["missed_at"]), ("review", cutoff, None))
        self.assertEqual([run["missed_at"] for run in goal["runs"][1:4]], [cutoff, cutoff, first])

    def test_signed_goal_work_links_other_owners_without_editing_their_tickets(self):
        self.migrate_goal()
        with closing(tasks_storage.open_sqlite(self.fixture.database)) as db, tasks_storage.write(db):
            projects.register(db, "OPS", "Visible fixture", self.owner_id)
            projects.register(db, "LAB", "Restricted fixture", self.peer_id)
            ring1.mark_private(db, "LAB", [self.peer_id])

        def create(actor, title, project="T"):
            return self.fixture.action(actor, "create-task", {
                "title": title, "project": project, "step": "Verify the result.",
            })["receipt"].split()[0]

        def change(actor, ticket, operation="link", status=200):
            return self.fixture.action(actor, "change-goal-work", {
                "goal_id": "G-1", "ticket": ticket, "change": operation,
            }, status=status)

        own = create(self.owner, "Goal owner's ticket")
        peer = create(self.peer, "Other owner's ticket")
        cross_project = create(self.owner, "Other project's ticket", "OPS")
        hidden = create(self.peer, "Hidden fixture", "LAB")
        change(self.peer, own, status=403)
        change(self.owner, cross_project, status=409)
        change(self.owner, hidden, status=404)
        change(self.owner, "T-1", status=409)
        self.assertTrue(change(self.owner, peer)["changed"])
        self.assertFalse(change(self.owner, peer)["changed"])
        with closing(tasks_storage.open_sqlite(self.fixture.database)) as db, tasks_storage.write(db):
            projects.set_owner(db, "T", self.peer_id, True)
        self.assertTrue(change(self.peer, own)["changed"])
        goal = self.fixture.action(self.owner, "goal-outcome", query_string={"goal_id": "G-1"})
        self.assertEqual({link["ticket"]: link["owner"] for link in goal["linked_work"]},
                         {own: self.owner_id, peer: self.peer_id})
        self.assertEqual({link["ticket"]: link["owner_profile"]["name"] for link in goal["linked_work"]},
                         {own: "Avery", peer: "Blake"})
        path = "/api/v1/goals/G-1/work"
        unlinked = self.fixture.call(self.owner, path, method="POST", json={"ticket": peer, "change": "unlink"}).json
        self.assertTrue(unlinked["changed"])
        self.assertFalse(change(self.owner, peer, "unlink")["changed"])
        self.assertEqual(self.fixture.call(self.owner, f"/api/v1/tasks/{peer}").json["task"]["dri"], self.peer_id)
        with closing(tasks_storage.open_sqlite(self.fixture.database)) as db:
            self.assertEqual([tuple(row) for row in db.execute("""
                SELECT actor, operation FROM audit_events WHERE record_type = 'goal_work' ORDER BY id
            """)], [(self.owner_id, "link-goal-work"), (self.peer_id, "link-goal-work"),
                    (self.owner_id, "unlink-goal-work")])

    def test_exact_typed_run_start_and_completion_are_signed_and_idempotent(self):
        legacy, legacy_event = self.migrate_goal()
        schedule_path = "/api/v1/goals/G-1/schedules"
        start_path = "/api/v1/goals/G-1/runs/start"
        first, second, third = ("2030-04-01T18:00:00Z", "2030-04-01T19:00:00Z", "2030-04-01T20:00:00Z")
        self.fixture.call(self.owner, schedule_path, method="POST", json={
            "action": "advance", "state": "active", "cadence": "interval", "time_zone": "UTC",
            "cadence_hours": 1, "anchor_at": first,
        })
        with closing(tasks_storage.open_sqlite(self.fixture.database)) as db, tasks_storage.write(db):
            run, = outcomes.record_due(db, first, recorded_at=first, project="T")
            projects.set_owner(db, "T", self.peer_id, True)
        params = {"goal_id": "G-1", "key": run["key"]}
        self.fixture.call(self.owner, start_path, method="POST", json={"key": run["key"]}, status=409)
        with patch("tasks_core.timestamp", return_value=first):
            self.fixture.action(self.peer, "start-goal-run", params, status=403)
            self.fixture.action(self.owner, "start-goal-run", {**params, "key": " " + run["key"]}, status=404)
            done = {**params, "note": "Verified the first run.", "details": "The checked samples agreed."}
            self.fixture.action(self.owner, "complete-goal-run", done, status=409)
            self.fixture.action(self.owner, "complete-goal-run", {**done, "key": legacy}, status=404)
            started = self.fixture.call(self.owner, start_path, method="POST", json={"key": run["key"]}).json
            self.assertEqual(self.action("start-goal-run", params)["event_id"], started["event_id"])
            self.fixture.action(self.peer, "complete-goal-run", done, status=403)
        finished_at = "2030-04-01T18:05:00Z"
        with patch("tasks_core.timestamp", return_value=finished_at):
            completed = self.action("complete-goal-run", done)
        with closing(tasks_storage.open_sqlite(self.fixture.database)) as db, tasks_storage.write(db):
            stale, = outcomes.record_due(db, second, recorded_at=second, project="T")
            latest, = outcomes.record_due(db, third, recorded_at=third, project="T")
        with patch("tasks_core.timestamp", return_value=third):
            self.fixture.action(self.owner, "start-goal-run", {**params, "key": stale["key"]}, status=409)
            self.assertEqual(self.action("complete-goal-run", {**done, "note": "Retry only."}), completed)
        goal = self.fixture.action(self.owner, "goal-outcome", query_string={"goal_id": "G-1"})
        runs = {run["key"]: run for run in goal["runs"]}
        finished = runs[run["key"]]
        self.assertEqual((finished["started_at"], finished["completed_at"]), (first, finished_at))
        self.assertIsNone(finished["delivered_at"])
        self.assertIsNone(runs[latest["key"]]["started_at"])
        self.assertEqual(runs[legacy]["completed_event_id"], legacy_event)
        self.assertEqual((goal["state"], self.fixture.call(self.owner, "/api/v1/tasks/T-1").json["task"]["state"]),
                         ("open", "parked"))
        with closing(tasks_storage.open_sqlite(self.fixture.database)) as db:
            events = db.execute("SELECT * FROM events WHERE id IN (?, ?) ORDER BY id",
                                (started["event_id"], completed["event_id"])).fetchall()
            self.assertEqual([(event["action"], event["actor"], event["task_id"]) for event in events],
                             [("log", self.owner_id, 1)] * 2)
            contexts = [json.loads(event["context"]) for event in events]
            self.assertEqual([context["goal_run"]["stage"] for context in contexts], ["start", "complete"])
            self.assertEqual(contexts[1]["activity_details"], done["details"])
            self.assertFalse(any("goal_occurrence" in context for context in contexts))

    def test_private_typed_runs_follow_membership_and_existing_goal_wake_pause(self):
        project = "LAB"
        with closing(tasks_storage.open_sqlite(self.fixture.database)) as db, tasks_storage.write(db):
            projects.register(db, project, "Restricted fixture", self.owner_id)
            ring1.mark_private(db, project, [self.owner_id])
        self.action("save-goal", {"project": project, "kind": "standing", "summary": "Restricted goal work"})
        with closing(tasks_storage.open_sqlite(self.fixture.database)) as db, tasks_storage.write(db):
            plan = outcomes.migration_plan(db, project)
            item, = plan["items"]
            outcomes.migrate(db, project, plan["digest"])
        due = "2030-04-01T18:00:00Z"
        self.fixture.call(self.owner, f"/api/v1/goals/{item['goal_id']}/schedules", method="POST", json={
            "action": "advance", "state": "active", "cadence": "interval", "time_zone": "UTC",
            "cadence_hours": 1, "anchor_at": due,
        })
        with closing(tasks_storage.open_sqlite(self.fixture.database)) as db, tasks_storage.write(db):
            run, = outcomes.record_due(db, due, recorded_at=due, project=project)
        key = run["key"]

        def app_keys():
            with closing(tasks_storage.open_sqlite(self.fixture.database)) as db, tasks_storage.read(db):
                board = BoardQueries(db, service_fixtures.ORIGIN + service_fixtures.BASE, principal=self.owner_id)
                return [work.key for work in inbox_wake_items(board, self.owner_id, project=None, wake_at=due)]

        def inbox():
            return self.fixture.action(self.owner, "my-next", query_string={"scope": "all"})

        with patch("tasks_core.timestamp", return_value=due):
            self.assertIn(key, app_keys())
            self.assertEqual([item["key"] for item in inbox()["goal_runs"]], [key])
            self.assertNotIn("goal_runs", self.fixture.action(self.peer, "my-next", query_string={"scope": "all"}))
            self.action("set-cue-pause", {
                "id": item["legacy_ticket"], "kind": "goal", "reason": "Check the existing work.",
                "until": "2030-04-01T19:00:00Z",
            })
            self.assertNotIn(key, app_keys())
            self.assertEqual([item["key"] for item in inbox()["goal_runs"]], [key])
            with closing(tasks_storage.open_sqlite(self.fixture.database)) as db, tasks_storage.write(db):
                ring1.set_member(db, project, self.owner_id, False)
            self.assertNotIn("goal_runs", inbox())
            self.assertNotIn(key, app_keys())
