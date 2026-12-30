"""Signed scheduled work parks only after the last outstanding result."""

from contextlib import closing
from unittest.mock import patch

import tasks_core as ledger
import tasks_goal_outcomes as outcomes
import tasks_storage
import test_tasks_service as fixtures


class BetweenRunsTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.board.doCleanups)
        self.board.setUp()
        self.restart()

    def restart(self):
        self.board.provider = fixtures.FixtureRaft()
        self.client, self.owner = self.board.login(self.board.app(portal_reader=True), "Avery")

    def action(self, name, **data):
        return self.board.action(self.client, name, data)

    def task(self):
        return self.board.action(self.client, "task", query_string={"id": self.ticket})["task"]

    def setup_goal(self):
        with patch("tasks_core.timestamp", return_value="2030-04-01T15:00:00Z"):
            self.ticket = self.action("save-goal", kind="dated", summary="Monitor releases.",
                                      deadline="2030-04-08", initial_advance="review_only")["ticket"]
            for action, time in (("advance", "08:30"), ("review", "09:00")):
                self.action("save-goal-schedule", ticket=self.ticket, action=action, state="active",
                            cadence="daily", time_zone="America/Los_Angeles", local_time=time)

    def tick(self):
        at = ledger.timestamp()
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            return outcomes.record_due(db, at, recorded_at=at, project="T")

    def test_two_due_runs_park_once_and_wake_next_day(self):
        self.setup_goal()
        with patch("tasks_core.timestamp", return_value="2030-04-01T16:10:00Z"):
            advance, review = sorted(row["key"] for row in self.tick())
            self.action("advance-task", id=self.ticket, transition="start", note="Check both runs.")
            for key in (review, advance):
                self.action("start-goal-run", ticket=self.ticket, key=key)
            self.action("complete-goal-run", ticket=self.ticket, key=advance, note="Measured delays.")
            self.assertEqual(self.task()["state"], "in_progress")
            result = dict(ticket=self.ticket, key=review, note="Reviewed the release.",
                          assessment=dict(status="on_track", reason="Healthy.", next_action="Repeat tomorrow."))
            receipt = self.action("complete-goal-run", **result)
            parked = self.task()
            self.assertEqual(parked["state"], "parked")
        self.restart()
        with patch("tasks_core.timestamp", return_value="2030-04-01T16:11:00Z"):
            self.assertEqual(self.action("complete-goal-run", **result), receipt)
            self.assertEqual(self.task()["event_id"], parked["event_id"])
            self.assertEqual(self.tick(), [])
        with patch("tasks_core.timestamp", return_value="2030-04-02T15:30:00Z"):
            next_run, = self.tick()
            self.assertEqual(self.tick(), [])
            wake = self.board.action(self.client, "my-inbox-wake", query_string={"include_occurrences": "true"})
            self.assertEqual(wake["goal_candidates"], [{"ticket": self.ticket, "key": next_run["key"]}])
            self.assertEqual(self.board.action(self.client, "my-next")["work"]["goal_run"]["key"], next_run["key"])
            self.assertEqual(self.action("complete-goal-run", **result), receipt)
            self.action("advance-task", id=self.ticket, transition="start", note="Check delays.")
            self.action("start-goal-run", ticket=self.ticket, key=next_run["key"])
            self.action("advance-task", id=self.ticket, transition="update", note="Investigate a separate incident.")
            self.action("complete-goal-run", ticket=self.ticket, key=next_run["key"], note="Measured delays.")
            self.assertEqual(self.task()["state"], "in_progress")
            self.assertEqual(self.task()["note"], "Investigate a separate incident.")

    def test_advance_keeps_later_review_and_its_explicit_deferral(self):
        self.setup_goal()
        with patch("tasks_core.timestamp", return_value="2030-04-01T15:30:00Z"):
            run, = self.tick()
            self.action("advance-task", id=self.ticket, transition="start", note="Check today's release.")
            self.action("start-goal-run", ticket=self.ticket, key=run["key"])
            self.action("complete-goal-run", ticket=self.ticket, key=run["key"], note="Measured.")
            self.assertEqual(self.task()["state"], "parked")
        with patch("tasks_core.timestamp", return_value="2030-04-01T16:00:00Z"):
            review, = self.tick()
            self.assertEqual(self.board.action(self.client, "my-inbox-wake")["goal_run"]["key"], review["key"])
            self.action("start-goal-run", ticket=self.ticket, key=review["key"])
            self.action("advance-task", id=self.ticket, transition="start", note="Check activation.")
            self.action("advance-task", id=self.ticket, transition="park", note="Check the next release.",
                        defer_until="2030-04-01T16:30:00Z")
            deferred = self.task()
            self.action("complete-goal-run", ticket=self.ticket, key=review["key"], note="Checked.",
                        assessment=dict(status="on_track", reason="Healthy.", next_action="Check again."))
            self.assertEqual(self.task()["event_id"], deferred["event_id"])

    def test_earlier_independent_start_is_preserved(self):
        self.setup_goal()
        with patch("tasks_core.timestamp", return_value="2030-04-01T15:10:00Z"):
            self.action("advance-task", id=self.ticket, transition="start", note="Investigate a separate incident.")
            previous = self.task()
        with patch("tasks_core.timestamp", return_value="2030-04-01T15:30:00Z"):
            run, = self.tick()
            self.action("start-goal-run", ticket=self.ticket, key=run["key"])
            self.action("complete-goal-run", ticket=self.ticket, key=run["key"], note="Checked.")
            self.assertEqual(self.task()["event_id"], previous["event_id"])

    def test_timed_owner_pause_keeps_the_active_step(self):
        self.setup_goal()
        with patch("tasks_core.timestamp", return_value="2030-04-01T15:30:00Z"):
            run, = self.tick()
            self.action("advance-task", id=self.ticket, transition="start", note="Track the rollout.")
            self.action("set-cue-pause", id=self.ticket, kind="stalled", minutes="10", reason="Waiting for CI.")
            self.action("start-goal-run", ticket=self.ticket, key=run["key"])
            self.action("complete-goal-run", ticket=self.ticket, key=run["key"], note="Checked.")
            self.assertEqual(self.task()["state"], "in_progress")

    def test_active_checklist_survives_advance(self):
        self.setup_goal()
        with patch("tasks_core.timestamp", return_value="2030-04-01T15:30:00Z"):
            run, = self.tick()
            self.action("advance-task", id=self.ticket, transition="start", note="Investigate.",
                        steps='["Follow the rollout."]', started="[1]")
            self.action("start-goal-run", ticket=self.ticket, key=run["key"])
            self.action("complete-goal-run", ticket=self.ticket, key=run["key"], note="Checked.")
            self.assertEqual(self.task()["state"], "in_progress")

    def setup_legacy_goal(self):
        with patch("tasks_core.timestamp", return_value="2030-04-01T15:00:00Z"):
            self.action("save-goal", kind="standing", summary="Check the sample.")
            self.ticket = self.board.action(self.client, "my-goals")["standing_goal"]["ticket"]
            self.action("set-goal-review-time", id=self.ticket, time="09:00")

    def check_previous_start(self, order):
        self.setup_legacy_goal()
        # Already April 2 in UTC, still April 1 in Pacific time.
        with patch("tasks_core.timestamp", return_value="2030-04-02T06:55:00Z"):
            self.action("advance-task", id=self.ticket, transition="start", note="Investigate a separate incident.")
            previous = self.task()
        with patch("tasks_core.timestamp", return_value="2030-04-02T16:10:00Z"):
            offers = self.board.action(self.client, "my-goal-occurrences")["items"]
            keys = {item["kind"]: item["key"] for item in offers}
            for kind in order:
                data = dict(id=self.ticket, occurrence_key=keys[kind], note="Checked.")
                if kind == "review":
                    data["assessment"] = dict(status="on_track", reason="OK.", next_action="Repeat.")
                self.action("complete-goal-occurrence", **data)
                self.assertEqual(self.task()["event_id"], previous["event_id"])

    def test_previous_start_survives_explore_last(self):
        self.check_previous_start(("review", "explore"))

    def test_previous_start_survives_review_last(self):
        self.check_previous_start(("explore", "review"))

    def test_legacy_review_and_explore_keep_separate_receipts(self):
        self.setup_legacy_goal()
        with patch("tasks_core.timestamp", return_value="2030-04-01T16:00:00Z"):
            self.action("advance-task", id=self.ticket, transition="start", note="Check both.")
            offers = self.board.action(self.client, "my-goal-occurrences")["items"]
            keys = {item["kind"]: item["key"] for item in offers}
            self.action("complete-goal-occurrence", id=self.ticket, occurrence_key=keys["review"],
                        note="Reviewed.", assessment=dict(status="on_track", reason="OK.", next_action="Repeat."))
            self.assertEqual(self.task()["state"], "in_progress")
            result = dict(id=self.ticket, occurrence_key=keys["explore"], note="Checked.")
            receipt = self.action("complete-goal-occurrence", **result)
            self.assertEqual(self.task()["state"], "parked")
            self.assertEqual(self.action("complete-goal-occurrence", **result), receipt)
            self.assertEqual(self.board.action(self.client, "my-goal-occurrences")["items"], [])

    def test_reusable_review_restarts_parked_until_next_tick(self):
        self.board.cli("register-project", "T", "Taskboard", "--dri", self.owner)
        with patch("tasks_core.timestamp", return_value="2030-04-01T15:00:00Z"):
            self.ticket = self.action("recurring-add", project="T", key="sample", title="Check sample",
                                      step="Review.", cadence_hours=4, next_at="2030-04-01T16:00:00Z")["ticket"]
        with patch("tasks_core.timestamp", return_value="2030-04-01T16:00:00Z"):
            self.assertEqual(self.action("recurring-tick", project="T")["issued"], 1)
            ready = self.task()["event_id"]
            self.action("advance-task", id=self.ticket, transition="start", note="Review sample.")
            result = dict(ticket=self.ticket, note="Checked.", review_ready_event_id=ready)
            self.action("complete-recurring-review", **result)
            parked = self.task()
            self.assertEqual(parked["state"], "parked")
        self.restart()
        with patch("tasks_core.timestamp", return_value="2030-04-01T20:00:00Z"):
            self.action("complete-recurring-review", **result)
            self.assertEqual(self.task()["event_id"], parked["event_id"])
            self.assertEqual(self.action("recurring-tick", project="T")["issued"], 1)
            self.assertEqual(self.action("recurring-tick", project="T")["issued"], 0)
            self.assertEqual(self.task()["state"], "ready")
