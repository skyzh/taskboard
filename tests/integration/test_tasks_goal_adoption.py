"""Keep a due Review actionable while a Goal adopts a native schedule."""

from contextlib import closing
from unittest import TestCase
from unittest.mock import patch

import tasks_goal_outcomes as outcomes
import tasks_storage as storage
import test_tasks_service as service


DAILY = {"local_time": "08:30", "time_zone": "America/Los_Angeles"}
DUE = "2030-04-01T15:30:00Z"
LATER = "2030-04-02T12:00:00Z"
ASSESSMENT = {"status": "on_track", "reason": "Delivery verified.", "next_action": "Check the next delivery."}


class GoalAdoptionTest(TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.board.doCleanups)
        self.board.setUp()
        app = self.board.app(portal_reader=True)
        self.owner, _ = self.board.login(app, "Avery")
        self.peer, _ = self.board.login(app, "Blake")
        clock = patch("tasks_core.timestamp", return_value="2030-04-01T17:00:00Z")
        clock.start()
        self.addCleanup(clock.stop)

    def seed(self, *, interval=False):
        with patch("tasks_core.timestamp", return_value="2030-04-01T15:00:00Z"):
            goal = self.board.action(self.owner, "save-goal", {
                "kind": "dated", "summary": "Verify delivery.", "deadline": "2030-04-06",
                "initial_advance": "review_only",
            })
            self.ticket = goal["ticket"]
            timing = {"cadence_hours": 3, "next_at": DUE} if interval else {"review_time": DAILY["local_time"]}
            self.board.action(self.owner, "ticket-recurrence", {"id": self.ticket, "change": "enable", **timing})
        review, = self.pending()
        self.assertEqual(review["due_at"], DUE)
        return review["key"]

    def pending(self, actor=None):
        items = self.board.action(actor or self.owner, "my-goal-occurrences", query_string={"project": "T"})["items"]
        return [row for row in items if row["kind"] == "review" and row["ticket"] == self.ticket]

    def wake_keys(self):
        wake = self.board.action(self.owner, "my-inbox-wake", query_string={"include_occurrences": "true"})
        return [item["key"] for item in wake["goal_candidates"]]

    def goal(self):
        return self.board.action(self.owner, "goal-outcome", query_string={"ticket": self.ticket})

    def save(self, *, schedule_id=None, state="active"):
        return self.board.action(self.owner, "save-goal-schedule", {
            "ticket": self.ticket, "action": "review", "state": state, "cadence": "daily", **DAILY,
            **({"schedule_id": schedule_id} if schedule_id else {}),
        })

    def finish(self, key):
        payload = {"id": self.ticket, "occurrence_key": key, "note": "Verified once.", "assessment": ASSESSMENT}
        self.board.action(self.peer, "complete-goal-occurrence", payload, status=404)
        receipt = self.board.action(self.owner, "complete-goal-occurrence", payload)
        self.assertEqual(self.board.action(self.owner, "complete-goal-occurrence", payload), receipt)
        return receipt["event_id"]

    def test_adopt_daily_and_resume_after_midnight(self):
        key = self.seed()
        data = {"ticket": self.ticket, "advance_owner": "others", "review": DAILY}
        self.board.action(self.peer, "save-goal-work-setup", data, status=403)
        self.assertTrue(self.board.action(self.owner, "save-goal-work-setup", data)["changed"])
        self.assertFalse(self.board.action(self.owner, "save-goal-work-setup", data)["changed"])
        with patch("tasks_core.timestamp", return_value=LATER):
            self.assertEqual([(row["key"], row["due_at"]) for row in self.pending()], [(key, DUE)])
            self.assertEqual(self.wake_keys().count(key), 1)
            inbox = self.board.action(self.owner, "my-next", query_string={"project": "T"})
            self.assertIn(key, [item["key"] for item in inbox["goal_occurrences"]])
            self.assertEqual(self.pending(self.peer), [])
            event = self.finish(key)
            self.assertEqual(self.pending(), [])
            self.assertNotIn(key, self.wake_keys())
            self.assertFalse(self.board.action(self.owner, "save-goal-work-setup", data)["changed"])
            goal = self.goal()
            self.assertEqual(goal["deadline"], "2030-04-06")
            self.assertEqual([row["completed_event_id"] for row in goal["reviews"]["items"]], [event])

    def test_adopt_interval_pause_resume_and_change_cadence_during_start(self):
        key = self.seed(interval=True)
        schedule_id = self.save()["schedule_id"]
        self.save(schedule_id=schedule_id, state="paused")
        self.assertEqual(self.pending(), [])
        self.assertNotIn(key, self.wake_keys())
        with patch("tasks_core.timestamp", return_value=LATER):
            self.save(schedule_id=schedule_id)
            self.assertEqual([row["key"] for row in self.pending()], [key])
            prior = self.finish(key)
        due = "2030-04-02T15:30:00Z"
        with patch("tasks_core.timestamp", return_value=due):
            with closing(self.board.connect()) as db, storage.write(db):
                run, = outcomes.record_due(db, due, recorded_at=due, project="T")
            exact = {"ticket": self.ticket, "key": run["key"]}
            started = self.board.action(self.owner, "start-goal-run", exact)
            changed = self.board.action(self.owner, "save-goal-schedule", {
                "ticket": self.ticket, "schedule_id": schedule_id, "action": "review", "state": "active",
                "cadence": "interval", "time_zone": "UTC", "cadence_hours": 72, "anchor_at": due,
            })
            self.assertEqual(changed["schedule_id"], schedule_id)
            self.assertEqual(self.board.action(self.owner, "start-goal-run", exact), started)
            payload = {**exact, "note": "Verified the next delivery.", "assessment": ASSESSMENT}
            receipt = self.board.action(self.owner, "complete-goal-run", payload)
            self.assertEqual(self.board.action(self.owner, "complete-goal-run", payload), receipt)
            goal = self.goal()
            self.assertEqual(goal["deadline"], "2030-04-06")
            events = [row["completed_event_id"] for row in goal["reviews"]["items"]]
            self.assertEqual(events, [receipt["event_id"], prior])

    def test_completed_review_is_not_offered_again(self):
        key = self.seed()
        event = self.finish(key)
        self.save()
        self.assertEqual(self.pending(), [])
        self.assertEqual(self.finish(key), event)
        self.assertEqual([row["completed_event_id"] for row in self.goal()["reviews"]["items"]], [event])
