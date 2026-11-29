"""Verify the additive outcome model and legacy inventory with signed fixtures."""

from contextlib import closing
from unittest import TestCase
from unittest.mock import patch

import tasks_goal_outcomes as outcomes
import tasks_storage
import test_tasks_service as service_fixtures


class GoalOutcomeTest(TestCase):
    def setUp(self):
        self.fixture = service_fixtures.TasksServiceTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        app = self.fixture.app(portal_reader=True)
        self.owner, _ = self.fixture.login(app, "Avery")
        self.peer, _ = self.fixture.login(app, "Blake")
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
