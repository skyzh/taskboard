"""Verify signed goal notice pauses and timed exploration deferrals independently."""

import unittest
from unittest.mock import patch

import test_tasks_service as fixtures


class GoalPauseGuidanceTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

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
