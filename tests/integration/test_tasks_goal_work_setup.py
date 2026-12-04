"""Exercise the signed Goal work setup and linked Review guidance."""

from contextlib import closing
import json
from unittest import TestCase
from unittest.mock import patch

import tasks_core as ledger
import tasks_goal_outcomes as outcomes
import tasks_goals as goals
import tasks_projects as projects
import tasks_storage
import test_tasks_service as fixtures


def replay_goal_work_setup(test, board, app, connect):
    owner, owner_id = board.login(app, "Avery")
    other, _ = board.login(app, "Blake")
    setup_at = "2030-04-01T15:00:00Z"
    with patch("tasks_core.timestamp", return_value=setup_at):
        tickets = [
            board.action(owner, "create-task", {"title": title, "step": "Check measured progress."})["receipt"].split()[0]
            for title in ("Contributing work", "Unrelated work")
        ]
        saved = board.action(owner, "save-goal", {
            "kind": "dated", "summary": "Confirm the linked delivery.", "deadline": "2030-04-06",
            "tickets": json.dumps([tickets[0]]),
        })
        test.assertIn("Choose who advances", saved["next_step"])
        ticket = saved["ticket"]
        shown = board.action(owner, "goal-outcome", query_string={"ticket": ticket})
        test.assertEqual(shown["work_setup"]["advisory"]["message"], "Make sure this goal is advanced by other agents.")
        goal_id = shown["goal_id"]
        board.action(owner, "set-goal-review-time", {"id": ticket, "time": "08:30"})

    previous_at = "2030-04-01T16:00:00Z"
    with patch("tasks_core.timestamp", return_value=previous_at):
        prior_key = f"review:{ticket}:2030-04-01"
        prior = board.action(owner, "complete-goal-occurrence", {
            "id": ticket, "occurrence_key": prior_key, "note": "Recorded the previous Review.",
            "force_without_assessment": True,
        })
        for work in tickets:
            board.action(owner, "advance-task", {"id": work, "transition": "start", "note": "Work is active."})

    path = f"/api/v1/goals/{goal_id}/work-setup"
    review_clock = {"local_time": "18:00", "time_zone": "UTC"}
    with patch("tasks_core.timestamp", return_value="2030-04-01T16:30:00Z"):
        review_only = {"advance_owner": "others", "advance_mode": None, "review": review_clock}
        board.call(other, path, method="PUT", json=review_only, status=403)
        rejected = {**review_only, "advance_mode": "idle"}
        board.call(owner, path, method="PUT", json=rejected, status=400)
        unscheduled = board.call(owner, path, method="PUT", json=review_only).json
        test.assertTrue(unscheduled["changed"])
        test.assertIsNone(unscheduled["goal"]["work_setup"]["advance_mode"])
        test.assertEqual(unscheduled["goal"]["work_setup"]["review"], review_clock)
        combined = {**review_only, "advance_owner": "agent", "advance_mode": "with_review"}
        persisted = board.action(owner, "save-goal-work-setup", {"ticket": ticket, **combined})
        test.assertTrue(persisted["changed"])
        test.assertIsNone(persisted["goal"]["work_setup"]["advisory"])
        test.assertFalse(board.call(owner, path, method="PUT", json=combined).json["changed"])

    activity_at = "2030-04-01T17:00:00Z"
    with patch("tasks_core.timestamp", return_value=activity_at):
        board.action(owner, "record-checkpoint", {"id": tickets[0], "note": "The linked result is verified."})
        linked = board.action(owner, "task-activity", query_string={"id": tickets[0], "limit": 1})["items"][0]
        board.action(owner, "record-checkpoint", {"id": tickets[1], "note": "This unrelated result is excluded."})
    due = "2030-04-01T18:00:00Z"
    with closing(connect()) as db, tasks_storage.write(db):
        issued, = outcomes.record_due(db, due, recorded_at=due, project="T")
    with patch("tasks_core.timestamp", return_value=due):
        work = board.call(owner, "/api/v1/notifications/work", query_string={"project": "T"}).json
        run, = work["goal_runs"]
        test.assertEqual(run["key"], issued["key"])
        test.assertTrue(run["includes_advance"])
        test.assertEqual(run["review_progress"]["from"], previous_at)
        test.assertEqual(run["review_progress"]["events"], [
            {"ticket": tickets[0], "event_id": linked["id"], "at": activity_at},
        ])
        test.assertEqual(work.get("goal_occurrences", []), [])
        test.assertTrue(any(item["kind"] == "in_progress" for item in work["items"]))
        opened = board.action(owner, "my-next", query_string={"project": "T"})
        test.assertEqual(opened["goal_runs"][0]["review_progress"], run["review_progress"])
        test.assertEqual(board.action(owner, "complete-goal-occurrence", {
            "id": ticket, "occurrence_key": prior_key, "note": "Recorded the previous Review.",
        }), prior)

        interval = {**combined, "advance_mode": "interval", "advance_schedule": {
            "cadence_hours": 4, "anchor_at": "2030-04-01T12:30:00-07:00",
        }}
        scheduled = board.call(owner, path, method="PUT", json=interval).json
        test.assertEqual(scheduled["goal"]["work_setup"]["advance_schedule"]["anchor_at"], "2030-04-01T19:30:00Z")
        idle = {**combined, "advance_mode": "idle"}
        resumed = board.call(owner, path, method="PUT", json=idle).json
        test.assertEqual(resumed["goal"]["work_setup"]["advance_mode"], "idle")
        readback = board.action(owner, "goal-outcome", query_string={"goal_id": goal_id})
        test.assertEqual(readback["work_setup"], resumed["goal"]["work_setup"])
        test.assertTrue(any(schedule["action"] == "advance" and schedule["state"] == "paused"
                            for schedule in readback["schedules"]))
        test.assertIsNone(readback["work_setup"]["stopping_criterion"])
        condition = "Verify the two linked receipts."
        bounded = board.action(owner, "save-goal-work-setup", {"ticket": ticket, **idle,
                                                               "stopping_criterion": f" {condition} "})
        test.assertTrue(bounded["changed"])
        test.assertEqual(bounded["goal"]["work_setup"]["stopping_criterion"], condition)
        test.assertFalse(board.call(owner, path, method="PUT", json={**idle, "stopping_criterion": condition}).json["changed"])
        test.assertEqual(board.call(owner, path, method="PUT", json=idle).json["goal"]["work_setup"]["stopping_criterion"],
                         condition)
        test.assertIsNone(board.call(owner, path, method="PUT", json=interval).json["goal"]["work_setup"]["stopping_criterion"])
        test.assertEqual(board.call(owner, path, method="PUT", json=idle).json["goal"]["work_setup"]["stopping_criterion"],
                         condition)
        for malformed in ("", "   ", "one\ntwo", "x" * 501, 1):
            board.call(owner, path, method="PUT", status=400, json={**idle, "stopping_criterion": malformed})
        board.call(owner, path, method="PUT", status=400, json={**interval, "stopping_criterion": condition})
        test.assertEqual(board.action(owner, "goal-outcome", query_string={"ticket": ticket})["work_setup"]["stopping_criterion"],
                         condition)
        unbounded = board.call(owner, path, method="PUT", json={**idle, "stopping_criterion": None}).json
        test.assertTrue(unbounded["changed"])
        test.assertIsNone(unbounded["goal"]["work_setup"]["stopping_criterion"])
        test.assertTrue(unbounded["goal"]["idle_advance"]["enabled"])
        test.assertFalse(board.call(owner, path, method="PUT", json={**idle, "stopping_criterion": None}).json["changed"])


    with patch("tasks_core.timestamp", return_value=due), closing(connect()) as db, tasks_storage.write(db):
        legacy_id = goals.create_goal_ticket(db, "T", owner_id, "standing", "A virtual legacy Goal", None, "[]")
        legacy = projects.row_reference(ledger.find_task(db, legacy_id))
        db.execute("INSERT INTO board_settings (key, value) VALUES (?, ?)",
                   (f"{goals.EXPLORATION_SETTING}{legacy_id}", "Stop when the linked sample is checked."))
    path = f"/api/v1/tasks/{legacy}/goal"
    owner_read = board.call(owner, path).json
    test.assertFalse(owner_read["can_edit"])
    test.assertTrue(owner_read["can_edit_work_setup"])
    test.assertEqual(owner_read["work_setup"]["advance_owner"], "agent")
    test.assertEqual(owner_read["work_setup"]["advance_mode"], "idle")
    test.assertEqual(owner_read["work_setup"]["stopping_criterion"], "Stop when the linked sample is checked.")
    test.assertIsNone(owner_read["work_setup"]["advisory"])
    test.assertFalse(board.call(other, path).json["can_edit_work_setup"])
    board.call(other, path + "/work-setup", method="PUT", status=403, json=review_only)
    test.assertEqual(board.call(owner, path).json["goal_id"], owner_read["goal_id"])
    with patch("tasks_core.timestamp", return_value="2030-04-01T18:10:00Z"):
        board.action(owner, "set-goal-review-time", {"id": legacy, "time": "09:00"})
        migrated = board.call(owner, path + "/work-setup", method="PUT", json=review_only).json
    test.assertTrue(migrated["goal"]["can_edit_work_setup"])
    test.assertFalse(migrated["goal"]["idle_advance"]["enabled"])
    test.assertEqual(migrated["goal"]["work_setup"]["advance_owner"], "others")
    test.assertEqual(board.call(owner, path).json["work_setup"], migrated["goal"]["work_setup"])

    def assert_review_summary(state):
        goal = board.action(owner, "goal-outcome", query_string={"ticket": legacy})
        native, = [row for row in goal["schedules"] if row["action"] == "review" and not row.get("superseded")]
        test.assertEqual(native["state"], state)
        old, = [row for row in goal["schedules"] if row.get("superseded")]
        test.assertIsNone(old["next_at"])
        detail = board.action(owner, "task", query_string={"id": legacy})["goal"]
        test.assertEqual(detail["review_schedule"], {
            "cadence": "daily", "review_time": native["local_time"], "time_zone": native["time_zone"],
            "next_at": native["next_at"], "state": state,
        })
        signed_goals = board.action(owner, "my-goals")
        test.assertEqual(signed_goals["review_schedules"][legacy], detail["review_schedule"])
        test.assertEqual(signed_goals.get("review_times", {}).get(legacy),
                         native["local_time"] if state == "active" else None)
        test.assertFalse(detail["schedule_editable"])
        test.assertTrue(detail["date_reminder_superseded"])

    observed_at = "2030-04-02T17:00:00Z"
    with patch("tasks_core.timestamp", return_value=observed_at):
        native, = [row for row in migrated["goal"]["schedules"] if not row.get("superseded")]
        update = {"ticket": legacy, "schedule_id": native["schedule_id"], "action": "review",
                  "cadence": "daily", **review_clock}
        board.action(owner, "save-goal-schedule", {**update, "state": "paused"})
        assert_review_summary("paused")
        with closing(connect()) as db, tasks_storage.write(db):
            issued = outcomes.record_due(db, observed_at, recorded_at=observed_at, project="T")
        test.assertFalse(any(run["goal_id"] == migrated["goal"]["goal_id"] for run in issued))
        visible = board.action(owner, "my-goal-occurrences", query_string={"project": "T"})["items"]
        test.assertFalse(any(item["ticket"] == legacy and item["kind"] == "review" for item in visible))
        board.action(owner, "save-goal-schedule", {**update, "state": "active"})
        assert_review_summary("active")


class GoalWorkSetupTest(TestCase):
    backend_matrix = True
    postgres_dsn = None

    def test_signed_work_setup_and_prior_progress(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        replay_goal_work_setup(self, board, board.app(portal_reader=True),
                               board.connect)
