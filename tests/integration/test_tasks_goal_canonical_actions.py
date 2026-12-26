"""Exercise canonical Goal action references and historical retries on a signed fixture."""

from contextlib import closing
import json
from unittest import TestCase
from unittest.mock import patch

import tasks_core as ledger
import tasks_goal_outcomes as outcomes
import tasks_projects as projects
import tasks_storage as storage
import test_tasks_review_clock_handoff as review_clock
import test_tasks_service as service


NOW = "2030-04-01T17:00:00Z"
DUE = "2030-04-01T18:00:00Z"


class CanonicalGoalActionsTest(TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.app = self.fixture.app(portal_reader=True)
        clock = patch("tasks_core.timestamp", return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def connect(self):
        return self.fixture.connect()

    def seed_goal(self):
        owner, owner_id = self.fixture.login(self.app, "Avery")
        peer, _ = self.fixture.login(self.app, "Blake")
        goal = self.fixture.action(owner, "save-goal", {"kind": "standing", "summary": "Verify the sample exports"})
        ticket = goal["ticket"]
        goal_id = self.fixture.action(owner, "goal-outcome", query_string={"ticket": ticket})["goal_id"]
        return owner, peer, owner_id, ticket, goal_id

    def cli(self, actor, *args):
        code, output, error = self.fixture.shared_cli(actor, *args)
        self.assertEqual((code, error), (0, ""))
        return json.loads(output)

    def assert_reference_required(self, owner, action, fields, canonical, legacy):
        self.fixture.action(owner, action, fields, status=400)
        self.fixture.action(owner, action, {**fields, **canonical, **legacy}, status=400)

    def tick(self, instant):
        with closing(self.connect()) as db, storage.write(db):
            return outcomes.record_due(db, instant, recorded_at=instant, project="T")

    def test_edit_daily_review_consumes_its_saved_local_date(self):
        owner, _, _, ticket, _ = self.seed_goal()
        action = self.fixture.action
        # Tokyo April 3 spans two UTC dates. Editing the time must not issue two Reviews.
        clock = {"ticket": ticket, "action": "review", "cadence": "daily", "state": "active",
                 "time_zone": "Asia/Tokyo", "local_time": "00:10"}
        with patch("tasks_core.timestamp", return_value="2030-04-02T15:01:00Z"):
            saved = action(owner, "save-goal-schedule", clock)
        first = "2030-04-02T15:10:00Z"
        issued, = self.tick(first)
        key = issued["key"]
        with patch("tasks_core.timestamp", return_value=first):
            self.assertIn(f"./tasks --shared start-goal-run --ticket {ticket} {key}", action(owner, "my-next")["next_step"])
            self.cli(owner, "start-goal-run", "--ticket", ticket, key)
            self.assertIn(f"./tasks --shared complete-goal-run --ticket {ticket} {key}", action(owner, "my-next")["next_step"])
            completed = self.cli(owner, "complete-goal-run", "--ticket", ticket, key, "Verified totals.",
                                 "--assessment", "on_track", "Totals match.", "Check the next sample.")
        next_due = "2030-04-04T01:15:00Z"
        with patch("tasks_core.timestamp", return_value="2030-04-03T00:00:00Z"):
            edit = {**clock, "schedule_id": saved["schedule_id"], "local_time": "10:15"}
            changed = action(owner, "save-goal-schedule", edit)
            self.assertEqual(changed["schedule"]["next_at"], next_due)
            self.assertFalse(action(owner, "save-goal-schedule", edit)["changed"])
            action(owner, "ticket-recurrence", {"id": ticket, "change": "move", "schedule_id": saved["schedule_id"],
                                                "next_at": "2030-04-03T03:00:00Z"}, status=409)
            goal = action(owner, "goal-outcome", query_string={"ticket": ticket})
            self.assertEqual(goal["work_setup"]["review"], {"time_zone": "Asia/Tokyo", "local_time": "10:15"})
            self.assertEqual([(r["key"], r["completed_event_id"]) for r in goal["runs"]],
                             [(key, completed["event_id"])])
        self.assertFalse(self.tick("2030-04-03T01:15:00Z"))
        following, = self.tick(next_due)
        self.assertTrue(following["key"].endswith(next_due))
        self.assertFalse(self.tick(next_due))

    def test_move_daily_review_before_fold_consumes_local_day(self):
        owner, _, _, ticket, _ = self.seed_goal()
        saved = self.fixture.action(owner, "save-goal-schedule", {
            "ticket": ticket, "action": "review", "state": "active", "cadence": "daily",
            "local_time": "01:30", "time_zone": "America/New_York",
        })
        target = "2030-11-03T05:00:00Z"
        following = "2030-11-04T06:30:00Z"
        moved = self.fixture.action(owner, "ticket-recurrence", {
            "id": ticket, "change": "move", "schedule_id": saved["schedule_id"], "next_at": target,
        })
        self.assertEqual(moved["following_at"], following)
        self.assertEqual(len(self.tick(target)), 1)
        with patch("tasks_core.timestamp", return_value=target):
            schedule, = self.fixture.action(owner, "goal-outcome", query_string={"ticket": ticket})["schedules"]
            self.assertEqual(schedule["next_at"], following)
        for hour in ("05", "06"):
            self.assertFalse(self.tick(f"2030-11-03T{hour}:30:00Z"))
        self.assertEqual(len(self.tick(following)), 1)

    def test_goal_wait_recheck_is_independent_of_review(self):
        owner, peer, _, ticket, _ = self.seed_goal()
        action = self.fixture.action
        other = action(peer, "save-goal", {"kind": "standing", "summary": "Check another sample."})["ticket"]
        action(owner, "save-goal-schedule", {"ticket": ticket, "action": "review", "state": "active",
                                             "cadence": "daily", "time_zone": "UTC", "local_time": "17:15"})
        first = "2030-04-01T17:15:00Z"
        issued, = self.tick(first)
        clock = patch("tasks_core.timestamp", return_value=first)
        clock.start()
        self.addCleanup(clock.stop)
        self.cli(owner, "start-goal-run", "--ticket", ticket, issued["key"])
        completed = self.cli(owner, "complete-goal-run", "--ticket", ticket, issued["key"], "Verified totals.",
                             "--assessment", "on_track", "Totals match.", "Confirm delivery.")
        inputs = [(owner, ticket), (peer, other)]
        for actor, ref in inputs:
            action(actor, "advance-task", {"id": ref, "transition": "start", "note": "Check the sample."})
            action(actor, "advance-task", {
                "id": ref, "transition": "wait", "note": "Confirm the delivery.", "on": "Vendor support",
                "force": True, "force_reason": "The vendor has no ticket.", "recheck_at": DUE,
            })

        def reviews():
            goals = [action(actor, "goal-outcome", query_string={"ticket": ref}) for actor, ref in inputs]
            return [(goal["schedules"], goal["runs"]) for goal in goals]

        before = reviews()
        self.assertEqual(before[0][0][0]["next_at"], "2030-04-02T17:15:00Z")
        self.assertEqual(before[0][1][0]["completed_event_id"], completed["event_id"])
        self.assertEqual(before[1], ([], []))
        with closing(self.connect()) as db, storage.write(db):
            self.assertFalse(ledger.release_due_deferrals(db, "2030-04-01T17:59:59Z"))
            self.assertEqual(ledger.release_due_deferrals(db, DUE), [ticket, other])
            self.assertFalse(ledger.release_due_deferrals(db, DUE))
        with patch("tasks_core.timestamp", return_value=DUE):
            self.assertEqual(reviews(), before)
            for actor, ref in inputs:
                task = action(actor, "task", query_string={"id": ref})["task"]
                self.assertEqual(task["state"], "ready")
                self.assertTrue(task["context"]["wait_recheck"])
                work = action(actor, "my-next")["work"]
                self.assertEqual((work["key"], work["kind"]), (ref, "ready"))

    def test_move_typed_run_preserves_anchor_stop_history_and_single_issue(self):
        owner, peer, _, ticket, _ = self.seed_goal()
        for action in ("review", "advance"):
            saved = self.fixture.action(owner, "save-goal-schedule", {
                "ticket": ticket, "action": action, "state": "active", "cadence": "interval",
                "cadence_hours": 1, "anchor_at": DUE, "time_zone": "UTC", "stop_after": "2030-04-03T00:00:00Z",
            })
            fields = {"id": ticket, "change": "move", "schedule_id": saved["schedule_id"]}
            early = "2030-04-01T17:30:00Z"
            self.fixture.action(peer, "ticket-recurrence", {**fields, "next_at": early}, status=403)
            for invalid in (NOW, "2030-04-03T00:00:00Z"):
                self.fixture.action(owner, "ticket-recurrence", {**fields, "next_at": invalid}, status=409)
            result = self.fixture.action(owner, "ticket-recurrence", {**fields, "next_at": early})
            self.assertEqual(result["following_at"], "2030-04-01T19:00:00Z")
        with closing(self.connect()) as db, storage.write(db):
            self.assertEqual(len(outcomes.record_due(db, early, recorded_at=early)), 2)
            self.assertFalse(outcomes.record_due(db, DUE, recorded_at=DUE))
        later = "2030-04-02T18:10:00Z"
        with patch("tasks_core.timestamp", return_value=DUE):
            for schedule in self.fixture.action(owner, "goal-outcome", query_string={"ticket": ticket})["schedules"]:
                self.assertEqual(schedule["next_at"], "2030-04-01T19:00:00Z")
                for _ in range(2):
                    self.fixture.action(owner, "ticket-recurrence", {**fields, "schedule_id": schedule["schedule_id"],
                                                                    "next_at": later})
        with closing(self.connect()) as db, storage.write(db):
            self.assertEqual(len(outcomes.record_due(db, later, recorded_at=later)), 2)
            self.assertFalse(outcomes.record_due(db, later, recorded_at=later))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM goal_outcome_runs").fetchone()[0], 4)

    def test_move_daily_review_restores_local_time_across_dst(self):
        owner, _, _, ticket, _ = self.seed_goal()
        saved = self.fixture.action(owner, "save-goal-schedule", {
            "ticket": ticket, "action": "review", "state": "active", "cadence": "daily",
            "local_time": "09:00", "time_zone": "America/Los_Angeles",
        })
        target = "2030-11-03T03:03:00Z"
        fields = {"id": ticket, "change": "move", "schedule_id": saved["schedule_id"], "next_at": target}
        self.fixture.action(owner, "ticket-recurrence", fields)
        schedule, = self.fixture.action(owner, "goal-outcome", query_string={"ticket": ticket})["schedules"]
        self.assertEqual(schedule["next_at"], target)
        with closing(self.connect()) as db, storage.write(db):
            self.assertFalse(outcomes.record_due(db, DUE, recorded_at=DUE))
            self.assertEqual(len(outcomes.record_due(db, target, recorded_at=target)), 1)
        with patch("tasks_core.timestamp", return_value=target):
            schedule, = self.fixture.action(owner, "goal-outcome", query_string={"ticket": ticket})["schedules"]
            self.assertEqual(schedule["next_at"], "2030-11-03T17:00:00Z")

    def test_legacy_move_before_daily_clock_consumes_the_local_day(self):
        owner, _, _, ticket, _ = self.seed_goal()
        action = self.fixture.action
        action(owner, "ticket-recurrence", {"id": ticket, "change": "enable", "review_time": "12:00"})

        def schedule():
            return action(owner, "goal-outcome", query_string={"ticket": ticket})["schedules"][0]

        def reviews():
            return [row for row in action(owner, "my-goal-occurrences")["items"] if row["kind"] == "review"]

        def wake_keys():
            result = action(owner, "my-inbox-wake", query_string={"include_occurrences": "true"})
            return [row["key"] for row in result["goal_candidates"]]

        target = "2030-04-05T18:30:00Z"
        following = "2030-04-06T19:00:00Z"
        moved = action(owner, "ticket-recurrence", {
            "id": ticket, "change": "move", "schedule_id": schedule()["schedule_id"], "next_at": target,
        })
        with patch("tasks_core.timestamp", return_value=target):
            review, = reviews()
            self.assertIn(review["key"], wake_keys())
            action(owner, "complete-goal-occurrence", {
                "id": ticket, "occurrence_key": review["key"], "note": "Reviewed the sample.",
                "force_without_assessment": True, "force_without_assessment_reason": "Test an isolated daily Review.",
            })
            self.assertEqual((moved["following_at"], schedule()["next_at"]), (following, following))
        with patch("tasks_core.timestamp", return_value="2030-04-05T19:00:00Z"):
            self.assertFalse(reviews())
            self.assertNotIn(review["key"], wake_keys())
            self.assertEqual(schedule()["next_at"], following)
        with patch("tasks_core.timestamp", return_value=following):
            successor, = reviews()
            self.assertEqual(successor["due_at"], following)
            self.assertIn(successor["key"], wake_keys())

    def test_move_daily_legacy_review_suppresses_intervening_cues(self):
        import tasks_goal_cadence as cadence
        from datetime import datetime
        from zoneinfo import ZoneInfo

        owner, _, principal, ticket, _ = self.seed_goal()
        self.fixture.action(owner, "ticket-recurrence", {"id": ticket, "change": "enable", "review_time": "12:00"})

        def read():
            return self.fixture.action(owner, "goal-outcome", query_string={"ticket": ticket})["schedules"][0]

        target = "2030-04-06T03:03:00Z"
        code, output, error = self.fixture.shared_cli(owner, "ticket-recurrence", ticket, "move", "--schedule-id",
                                                       read()["schedule_id"], "--next-at", target)
        self.assertEqual((code, error), (0, ""), output)
        self.assertEqual((read()["next_at"], read()["local_time"]), (target, "12:00"))
        with closing(self.connect()) as db:
            def reviews(at):
                now = datetime.fromisoformat(at).astimezone(ZoneInfo("America/Los_Angeles"))
                return [row["due_at"] for row in cadence.occurrences(db, principal, "T", now) if row["kind"] == "review"]
            self.assertFalse(reviews("2030-04-04T20:00:00Z"))
            self.assertEqual(reviews(target), [target])
            self.assertEqual(reviews("2030-04-06T19:00:00Z"), ["2030-04-06T19:00:00Z"])

    def test_move_recurring_retains_original_phase(self):
        import tasks_recurring as recurring

        owner, _ = self.fixture.login(self.app, "Avery")
        saved = self.fixture.action(owner, "recurring-add", {
            "project": "T", "key": "example", "title": "Check outputs", "step": "Read the report.",
            "cadence_hours": 4, "next_at": DUE,
        })
        target = "2030-04-04T19:30:00Z"
        for when in ("2030-04-01T17:10:00Z", target, target):
            self.fixture.action(owner, "ticket-recurrence", {"id": saved["ticket"], "change": "move", "next_at": when})
        with closing(self.connect()) as db, storage.write(db):
            row = db.execute("SELECT * FROM recurring_definitions WHERE schedule_key = 'example'").fetchone()
            self.assertEqual(recurring.record_due(db, row, recurring.utc(target))["expected"], 1)
            row = db.execute("SELECT * FROM recurring_definitions WHERE schedule_key = 'example'").fetchone()
            self.assertEqual(row["next_at"], "2030-04-04T22:00:00Z")
            self.assertEqual(recurring.record_due(db, row, recurring.utc(target))["expected"], 0)

    def test_link_work_distinguishes_destination_goal_from_contributing_ticket(self):
        owner, peer, owner_id, ticket, goal_id = self.seed_goal()
        with closing(self.connect()) as db, storage.write(db):
            projects.register(db, "LAB", "Fixture lab", owner_id)
        work = self.fixture.action(peer, "create-task", {"title": "Check a sample", "step": "Read the sample."})
        another = self.fixture.action(owner, "create-task", {
            "project": "LAB", "title": "Check another sample", "step": "Read its results.",
        })
        work_ticket, other_project = (receipt["receipt"].split()[0] for receipt in (work, another))
        action = "change-goal-work"
        fields = {"ticket": work_ticket, "change": "link"}
        canonical, historical = {"goal_ticket": ticket}, {"goal_id": goal_id}
        self.assert_reference_required(owner, action, fields, canonical, historical)
        self.fixture.action(peer, action, {**canonical, **fields}, status=403)
        self.fixture.action(owner, action, {**canonical, **fields, "ticket": other_project}, status=409)
        self.fixture.action(owner, action, {**canonical, **fields, "ticket": ticket}, status=409)

        linked = self.cli(owner, action, "--goal-ticket", ticket, "link", work_ticket)
        self.assertEqual((linked["goal_id"], linked["goal_ticket"], linked["ticket"], linked["changed"]),
                         (goal_id, ticket, work_ticket, True))
        historical_retry = self.fixture.action(owner, action, {**historical, **fields})
        self.assertEqual(historical_retry, {**{key: value for key, value in linked.items() if key != "goal_ticket"},
                                           "changed": False})
        removed = self.fixture.call(owner, f"/api/v1/tasks/{ticket}/goal/work", method="POST",
                                    json={**fields, "change": "unlink"}).json
        self.assertEqual((removed["goal_ticket"], removed["linked"], removed["changed"], removed["linked_work"]),
                         (ticket, False, True, []))

    def test_schedule_and_run_allow_canonical_cli_writes_and_exact_historical_retries(self):
        owner, peer, _, ticket, goal_id = self.seed_goal()
        canonical, historical = {"ticket": ticket}, {"goal_id": goal_id}
        schedule = {"action": "review", "state": "active", "cadence": "interval", "time_zone": "UTC",
                    "cadence_hours": 1, "anchor_at": DUE}
        self.assert_reference_required(owner, "save-goal-schedule", schedule, canonical, historical)
        self.fixture.action(peer, "save-goal-schedule", {**schedule, **canonical}, status=403)
        options = ("--action", "review", "--state", "active", "--cadence", "interval", "--time-zone", "UTC",
                   "--cadence-hours", "1", "--anchor-at", DUE)
        saved = self.cli(owner, "save-goal-schedule", "--ticket", ticket, *options)
        self.assertEqual((saved["goal_id"], saved["ticket"], saved["changed"]), (goal_id, ticket, True))
        recovered = self.cli(owner, "save-goal-schedule", "--ticket", ticket, *options)
        self.assertEqual(recovered, {**saved, "changed": False, "reused": True})
        retry = self.fixture.action(owner, "save-goal-schedule", {
            **schedule, **historical, "schedule_id": saved["schedule_id"],
        })
        self.assertEqual(retry, {**{key: value for key, value in saved.items() if key != "ticket"}, "changed": False})

        with closing(self.connect()) as db, storage.write(db):
            run, = outcomes.record_due(db, DUE, recorded_at=DUE, project="T")
        key = run["key"]
        start, finish = "start-goal-run", "complete-goal-run"
        started_fields = {"key": key}
        finished_fields = {"key": key, "note": "Reviewed the fixture output.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path."}
        with patch("tasks_core.timestamp", return_value=DUE):
            self.assert_reference_required(owner, start, started_fields, canonical, historical)
            self.assert_reference_required(owner, finish, finished_fields, canonical, historical)
            self.fixture.action(peer, start, {**started_fields, **canonical}, status=403)
            started = self.cli(owner, start, "--ticket", ticket, key)
            legacy_started = self.fixture.action(owner, start, {**historical, **started_fields})
            self.assertEqual(started, {**legacy_started, **canonical})
            self.fixture.action(peer, finish, {**finished_fields, **canonical}, status=403)
            finished = self.cli(owner, finish, "--ticket", ticket, key, finished_fields["note"], "--force-without-assessment", "--force-without-assessment-reason", "This fixture verifies the incomplete Review path.")
            browser_retry = self.fixture.call(owner, f"/api/v1/tasks/{ticket}/goal/runs/complete", method="POST",
                                              json=finished_fields).json
            self.assertEqual(browser_retry, {key: value for key, value in finished.items() if key != "next_step"})
            legacy_finished = self.fixture.action(owner, finish, {**historical, **finished_fields})
            self.assertEqual(finished, {**legacy_finished, **canonical})
        goal = self.fixture.action(owner, "goal-outcome", query_string=canonical)
        completed_run, = goal["runs"]
        self.assertEqual(completed_run["completed_event_id"], finished["event_id"])

    def test_final_report_can_be_requested_and_answered_by_goal_ticket(self):
        owner, peer, _, ticket, goal_id = self.seed_goal()
        selected, selected_id = self.fixture.login(self.app, "Sam")
        self.fixture.action(owner, "save-goal-schedule", {
            "ticket": ticket, "action": "review", "state": "active", "cadence": "interval", "time_zone": "UTC",
            "cadence_hours": 1, "anchor_at": "2030-04-01T19:00:00Z", "stop_after": DUE,
        })
        with closing(self.connect()) as db, storage.write(db):
            final, = outcomes.record_due(db, DUE, recorded_at=DUE, project="T")
        canonical, historical = {"ticket": ticket}, {"goal_id": goal_id}
        key = final["key"]
        action = "request-goal-final-decision"
        with patch("tasks_core.timestamp", return_value=DUE):
            self.fixture.action(owner, "start-goal-run", {**canonical, "key": key})
            completed = self.fixture.action(owner, "complete-goal-run", {
                **canonical, "key": key, "note": "Recorded final fixture count.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
            })
            fields = {"key": key, "completed_event_id": completed["event_id"], "recipient": selected_id}
            self.assert_reference_required(owner, action, fields, canonical, historical)
            self.fixture.action(peer, action, {**fields, **canonical}, status=403)
            proposal = self.fixture.action(owner, action, {**fields, **canonical})
            original = self.fixture.action(owner, action, {**fields, **historical})
            self.assertEqual(proposal, {**original, **canonical})
            answer = {"key": key, "request_id": proposal["final_report_decision"]["requested_event_id"], "choice": "Stop"}
            path = f"/api/v1/tasks/{ticket}/goal/runs/final-decision"
            self.fixture.call(peer, path, method="POST", json=answer, status=403)
            result = self.fixture.call(selected, path, method="POST", json=answer).json
            legacy_path = f"/api/v1/goals/{goal_id}/runs/final-decision"
            self.assertEqual(result, {**self.fixture.call(selected, legacy_path, method="POST", json=answer).json,
                                      **canonical})
            self.assertEqual(result["final_report_decision"]["choice"], "Stop")

    def test_review_clock_uses_the_same_plan_digest_for_goal_ticket_and_historical_id(self):
        owner, peer, _, _, _, _, _, legacy_fields = review_clock.seed(self.fixture, self.app, self.connect, reusable=True)
        historical = {"goal_id": legacy_fields["goal_id"]}
        goal = self.fixture.action(owner, "goal-outcome", query_string=historical)
        canonical = {"ticket": goal["ticket"]}
        fields = {key: value for key, value in legacy_fields.items() if key != "goal_id"}
        action = review_clock.ACTION
        with patch("tasks_core.timestamp", return_value=review_clock.HANDOFF):
            self.assert_reference_required(owner, action, fields, canonical, historical)
            self.fixture.action(peer, action, {**fields, **canonical}, status=403)
            preview = self.fixture.action(owner, action, {**fields, **canonical})
            self.assertEqual(preview, {**self.fixture.action(owner, action, legacy_fields), **canonical})
            confirmed = self.fixture.action(owner, action, {**fields, **canonical, "digest": preview["digest"]})
            self.assertEqual(confirmed["disposition"], "superseded")
        with patch("tasks_core.timestamp", return_value=review_clock.NEXT):
            legacy_retry = self.fixture.action(owner, action, {**legacy_fields, "digest": preview["digest"]})
            self.assertEqual(confirmed, {**legacy_retry, **canonical})
