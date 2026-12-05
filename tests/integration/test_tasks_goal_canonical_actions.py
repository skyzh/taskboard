"""Exercise canonical Goal action references and historical retries on a signed fixture."""

from contextlib import closing
import json
from unittest import TestCase
from unittest.mock import patch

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
