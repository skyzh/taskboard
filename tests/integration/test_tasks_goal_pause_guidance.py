"""Verify signed goal notice pauses and timed exploration deferrals independently."""

import unittest
from unittest.mock import patch

import test_tasks_service as fixtures


class GoalPauseGuidanceTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def test_explore_pause_is_scoped_and_keeps_exact_scheduled_work(self):
        fixture = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        app = fixture.app(portal_reader=True)
        owner, _ = fixture.login(app, "Avery")
        other, _ = fixture.login(app, "Blake")

        def action(name, data=None, **options):
            return fixture.action(owner, name, data, **options)

        def keys():
            return {item["key"] for item in action("my-goal-occurrences")["items"]}

        expiry = "2030-04-01T16:30:00Z"
        with patch("tasks_core.timestamp", return_value="2030-04-01T16:00:00Z"):
            ticket = action("save-goal", {"kind": "standing", "summary": "Check source receipts.",
                                         "keep_exploring": True, "stopping_criterion": "Both receipts verified."})["ticket"]
            active = action("save-goal", {"kind": "dated", "summary": "Check the next sample.",
                                         "deadline": "2030-04-04"})["ticket"]
            action("set-goal-review-time", {"id": ticket, "time": "09:00"})
            before = action("goal-outcome", query_string={"ticket": ticket})
            explore = f"explore:{ticket}:2030-04-01"
            expected = {f"review:{ticket}:2030-04-01", f"explore:{active}:2030-04-01"}
            self.assertEqual(keys(), expected | {explore})
            pause = {"id": ticket, "kind": "explore", "until": expiry, "reason": "Wait for receipts."}
            fixture.action(other, "set-cue-pause", pause, status=403)
            action("set-cue-pause", pause)
            self.assertEqual(keys(), expected)
            self.assertEqual({item["key"] for item in action("my-next")["goal_occurrences"]}, expected)
            self.assertEqual({item["key"] for item in action("my-inbox-wake", query_string={
                "include_occurrences": "true"})["goal_candidates"]}, expected)
            self.assertFalse(action("my-next")["standing_goals"])
            self.assertEqual(action("my-cue-pauses")["items"][0]["kind"], "explore")
            after = action("goal-outcome", query_string={"ticket": ticket})
            for field in ("schedules", "runs", "work_setup"):
                self.assertEqual(before[field], after[field])
            action("complete-goal-occurrence", {"id": ticket, "occurrence_key": explore,
                                                 "note": "This offer is stale."}, status=409)
            code, _, error = fixture.shared_cli(owner, "cue-pause", ticket, "explore", "--clear")
            self.assertEqual((code, error), (0, ""))
            self.assertEqual(keys(), expected | {explore})
            action("set-cue-pause", pause)
        with patch("tasks_core.timestamp", return_value=expiry):
            self.assertEqual(keys(), expected | {explore})
            self.assertFalse(action("my-cue-pauses")["items"])

            action("advance-task", {"id": ticket, "transition": "start", "note": "Check receipts."})
            handoff = {"project": "T", "handoff_id": "00000000-0000-0000-0000-000000000017"}
            self.assertEqual(action("idle-goal-offer", handoff)["offer"]["task"], ticket)
            self.assertIn(ticket, {row["ticket"] for row in action("my-ticket-cues")["items"]})
            action("set-cue-pause", {**pause, "until": "2030-04-01T17:00:00Z"})
            action("idle-goal-offer", handoff, status=409)
            self.assertNotIn(ticket, {row["ticket"] for row in action("my-ticket-cues")["items"]})
            self.assertFalse(any(row["kind"] == "in_progress" and row["key"] == ticket
                                 for row in action("my-next")["ranked_items"]))
            self.assertTrue(action("task", query_string={"id": ticket})["routine_explore_paused"])
            self.assertFalse(action("task", query_string={"id": active})["routine_explore_paused"])

    def test_one_pass_after_exact_explore_does_not_consume_scheduled_review(self):
        fixture = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        owner, _ = fixture.login(fixture.app(portal_reader=True), "Avery")
        ticket = "T-1"
        due = "2030-04-01T16:00:00Z"
        following_review = "2030-04-02T16:00:00Z"

        def action(name, data=None, **options):
            return fixture.action(owner, name, data, **options)

        def next_reviews():
            listed = action("my-goals")["review_schedules"][ticket]
            detail = action("task", query_string={"id": ticket})["goal"]["review_schedule"]
            outcome = action("goal-outcome", query_string={"ticket": ticket})
            effective, = [row for row in outcome["schedules"] if row["action"] == "review"]
            records = fixture.call(owner, "/api/v1/goals", query_string={"project": "T"}).json["items"]
            goal, = [row for row in records if row["ticket"] == ticket]
            self.assertEqual(goal["schedules"], outcome["schedules"])
            return listed["next_at"], detail["next_at"], effective["next_at"]

        with patch("tasks_core.timestamp", return_value="2030-04-01T15:00:00Z"):
            action("save-goal", {"kind": "standing", "summary": "Review the fixture handoffs."})
            action("set-goal-review-time", {"id": ticket, "time": "09:00"})
            explore, = action("my-goal-occurrences")["items"]
            explore_receipt = action("complete-goal-occurrence", {
                "id": ticket, "occurrence_key": explore["key"], "note": "Verified the first handoff.",
            })

        with patch("tasks_core.timestamp", return_value="2030-04-01T15:15:00Z"):
            self.assertEqual(next_reviews(), (due, due, due))
            action("advance-task", {"id": ticket, "transition": "start", "note": "Examine another handoff."})
            action("record-checkpoint", {"id": ticket, "note": "Verified another handoff."})
            action("advance-task", {"id": ticket, "transition": "park", "note": "The bounded pass is complete."})
            self.assertEqual(next_reviews(), (due, due, due))

        with patch("tasks_core.timestamp", return_value=due):
            review, = action("my-goal-occurrences")["items"]
            self.assertEqual((review["kind"], review["due_at"]), ("review", due))
            self.assertEqual(next_reviews(), (due, due, due))

        with patch("tasks_core.timestamp", return_value="2030-04-01T16:10:00Z"):
            self.assertEqual(action("my-goal-occurrences")["items"], [review])
            self.assertEqual(next_reviews(), (due, due, due))
            result = {"id": ticket, "occurrence_key": review["key"], "note": "Verified the daily Review.",
                      "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path."}
            saved = action("complete-goal-occurrence", result)
            self.assertEqual(action("complete-goal-occurrence", result), saved)
            self.assertEqual(next_reviews(), (following_review, following_review, following_review))
            outcome = action("goal-outcome", query_string={"ticket": ticket})
            self.assertEqual({run["completed_event_id"] for run in outcome["runs"]},
                             {explore_receipt["event_id"], saved["event_id"]})

    def test_notice_pause_and_timed_park_preserve_the_review_schedule(self):
        fixture = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        app = fixture.app(portal_reader=True)
        owner, _ = fixture.login(app, "Avery")
        other, _ = fixture.login(app, "Blake")
        scope = {"project": "T"}
        at, expiry = "2030-04-01T16:00:00Z", "2030-04-01T16:30:00Z"
        ticket = "T-1"

        def next_item():
            return fixture.action(owner, "my-next", query_string=scope)

        def wake():
            return fixture.action(owner, "my-inbox-wake", query_string={
                **scope, "include_occurrences": "true",
            })["goal_candidates"]

        def schedule():
            return fixture.action(owner, "my-goals", query_string=scope)["review_schedules"][ticket]

        def cli(*args):
            code, output, error = fixture.shared_cli(owner, *args)
            self.assertEqual((code, error), (0, ""))
            return output

        with patch("tasks_core.timestamp", return_value=at):
            goal = {
                **scope, "kind": "standing", "summary": "Check release handoffs.",
                "keep_exploring": True, "stopping_criterion": "Check the remaining samples.",
            }
            fixture.action(owner, "save-goal", goal)
            fixture.action(owner, "set-goal-review-time", {"id": ticket, "time": "09:00"})
            original_schedule = schedule()
            first, review = next_item()["goal_occurrences"]
            overview = cli("goal-complete", ticket, first["key"], "Wait for the next sample.")
            self.assertIn("cue-pause TICKET goal --until UTC --reason REASON", overview)
            self.assertIn("remind TICKET --until DATETIME", overview)
            explore, _ = next_item()["goal_occurrences"]
            self.assertNotEqual(first["key"], explore["key"])
            self.assertEqual([item["key"] for item in wake()], [review["key"], explore["key"]])

            reason = "Waiting for the next sample."
            self.assertIn(expiry, cli("cue-pause", ticket, "goal", "--until", expiry, "--reason", reason))
            paused = next_item()["goal_occurrences"]
            self.assertEqual([item["key"] for item in paused], [explore["key"], review["key"]])
            self.assertEqual(wake(), [])
            for item in paused:
                self.assertEqual(item["watcher_pause"], {"ticket": ticket, "kind": "goal", "until": expiry,
                                                         "reason": reason})
            output = cli("goal-occurrences", "--project", "T")
            self.assertIn(f"Automatic goal notices paused until {expiry}", output)
            browser = fixture.call(owner, "/api/v1/notifications/work", query_string=scope).json
            self.assertEqual(browser["goal_occurrences"], paused)
            other_board = fixture.call(other, "/api/v1/notifications/work", query_string=scope).json
            self.assertNotIn("goal_occurrences", other_board)
            self.assertEqual(schedule(), original_schedule)

            cli("cue-pause", ticket, "goal", "--clear")
            self.assertTrue(all("watcher_pause" not in item for item in next_item()["goal_occurrences"]))
            self.assertEqual([item["key"] for item in wake()], [review["key"], explore["key"]])
            code, _, error = fixture.shared_cli(owner, "park", ticket, reason, "--until", expiry)
            self.assertEqual(code, 1)
            self.assertIn("stopping criterion as met", error)
            cli("remind", ticket, "--until", expiry)
            self.assertEqual(next_item()["goal_occurrences"], [review])
            self.assertNotIn("cue-pause", next_item()["next_step"])
            self.assertEqual([item["key"] for item in wake()], [review["key"]])
            self.assertEqual(schedule(), original_schedule)

        with patch("tasks_core.timestamp", return_value=expiry):
            self.assertEqual(next_item()["goal_occurrences"], [explore, review])
            self.assertEqual(schedule(), original_schedule)
            self.assertIn("Check the remaining samples.", cli("goals", "--project", "T"))
