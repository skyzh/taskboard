"""Exercise criterion parking against the Review configured in Goal setup."""

from unittest import TestCase
from unittest.mock import patch

import test_tasks_service as fixtures


def replay_goal_criterion_review(test, board, app):
    owner, _ = board.login(app, "Avery")
    review = {"local_time": "03:00", "time_zone": "Asia/Tokyo"}

    with patch("tasks_core.timestamp", return_value="2030-04-01T16:30:00Z"):
        goal = board.action(owner, "save-goal", {
            "kind": "standing", "summary": "Compare source links on two samples.",
            "keep_exploring": True, "stopping_criterion": "Both samples have a verified source link.",
        })
        ticket = goal["ticket"]
        board.action(owner, "set-goal-review-time", {"id": ticket, "time": "09:00"})
        saved = board.call(owner, f"/api/v1/tasks/{ticket}/goal/work-setup", method="PUT", json={
            "advance_owner": "agent", "advance_mode": "idle", "review": review,
        }).json["goal"]
        configured, = [schedule for schedule in saved["schedules"]
                       if schedule["action"] == "review" and not schedule.get("superseded")]
        schedule_path = f"/api/v1/goals/{saved['goal_id']}/schedules/{configured['schedule_id']}"
        board.action(owner, "advance-task", {
            "id": ticket, "transition": "start", "note": "Compare both source links.",
        })
        park = {"id": ticket, "transition": "park", "standing_pass": "criterion-met",
                "note": "Both samples have a verified source link."}
        board.call(owner, schedule_path, method="PATCH", json={
            **review, "action": "review", "cadence": "daily", "state": "paused",
        })
        rejected = board.action(owner, "advance-task", park, status=409)
        test.assertIn("Set an active goal Review schedule", str(rejected))
        board.call(owner, schedule_path, method="PATCH", json={
            **review, "action": "review", "cadence": "daily", "state": "active",
        })
        board.action(owner, "advance-task", park)
        detail = board.action(owner, "task", query_string={"id": ticket})["goal"]
        test.assertEqual(detail["resume_review_time"], "03:00")
        test.assertEqual(detail["resume_review_time_zone"], "Asia/Tokyo")

    def explore_at(instant):
        with patch("tasks_core.timestamp", return_value=instant):
            return [item for item in board.action(owner, "my-goal-occurrences")["items"]
                    if item["kind"] == "explore"]

    # The earlier same-day Tokyo Review and next-day legacy Pacific Review neither lift the gate.
    for instant in ("2030-04-01T18:00:00Z", "2030-04-02T16:00:00Z", "2030-04-02T17:59:59Z"):
        test.assertEqual(explore_at(instant), [])
    resumed, = explore_at("2030-04-02T18:00:00Z")
    test.assertEqual(resumed["ticket"], ticket)
    test.assertEqual(resumed["stopping_criterion"], "Both samples have a verified source link.")

    def edit_review(**options):
        return board.action(owner, "save-goal-schedule", {
            **review, "action": "review", "cadence": "daily", "state": "active",
            "goal_id": saved["goal_id"], "schedule_id": configured["schedule_id"], **options,
        })["schedule"]

    with patch("tasks_core.timestamp", return_value="2030-04-02T16:30:00Z"):
        expired = edit_review(stop_after="2030-04-02T17:00:00Z")
        test.assertIsNone(expired["next_at"])
    test.assertEqual(explore_at("2030-04-02T18:00:00Z"), [])
    with patch("tasks_core.timestamp", return_value="2030-04-02T16:30:00Z"):
        detail = board.action(owner, "task", query_string={"id": ticket})["goal"]
        test.assertIsNone(detail["resume_review_time"])
        edit_review(stop_after="2030-04-02T18:00:00Z")
    test.assertEqual(explore_at("2030-04-02T18:00:00Z"), [])
    with patch("tasks_core.timestamp", return_value="2030-04-02T16:30:00Z"):
        edit_review(state="paused")
    with patch("tasks_core.timestamp", return_value="2030-04-02T18:00:00Z"):
        restarted = edit_review()
        test.assertEqual(restarted["next_at"], "2030-04-03T18:00:00Z")
    test.assertEqual(explore_at("2030-04-02T18:00:00Z"), [])
    test.assertEqual(explore_at("2030-04-03T17:59:59Z"), [])
    test.assertEqual([item["ticket"] for item in explore_at("2030-04-03T18:00:00Z")], [ticket])

    # A different Advance mode must keep the condition available for a later idle setup
    # without applying it to a manual Start or Park.
    setup_path = f"/api/v1/tasks/{ticket}/goal/work-setup"
    with patch("tasks_core.timestamp", return_value="2030-04-03T17:59:59Z"):
        board.call(owner, setup_path, method="PUT", json={
            "advance_owner": "agent", "advance_mode": "with_review", "review": review,
        })
        detail = board.action(owner, "task", query_string={"id": ticket})["goal"]
        test.assertNotIn("stopping_criterion", detail)
        board.action(owner, "advance-task", {
            "id": ticket, "transition": "start", "note": "Manually advance the Goal.",
        })
        board.action(owner, "advance-task", {
            "id": ticket, "transition": "park", "note": "Save the next action.",
        })
        board.call(owner, setup_path, method="PUT", json={
            "advance_owner": "agent", "advance_mode": "idle", "review": review,
        })
        detail = board.action(owner, "task", query_string={"id": ticket})["goal"]
        test.assertEqual(detail["stopping_criterion"], "Both samples have a verified source link.")


class GoalCriterionReviewTest(TestCase):
    backend_matrix = True
    postgres_dsn = None

    def test_criterion_park_uses_the_configured_review_in_its_local_zone(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        replay_goal_criterion_review(self, board, board.app(portal_reader=True))
