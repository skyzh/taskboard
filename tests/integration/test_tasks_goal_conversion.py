"""Exercise in-place Goal conversion through the signed Taskboard actions."""

from contextlib import closing
from unittest import TestCase
from unittest.mock import patch

import tasks_goal_outcomes as outcomes
import tasks_goal_wake_receipts as wake_receipts
import tasks_projects as projects
import tasks_storage
import test_tasks_service as service_fixtures


NOW = "2030-04-01T17:00:00Z"
FIRST_REVIEW = "2030-04-01T18:00:00Z"
NEXT_RUNS = "2030-04-01T19:00:00Z"
REVERSED_AT = "2030-04-01T19:10:00Z"
TICKET = "T-1"
ACTION = "change-ticket-goal"


def replay_goal_conversion(test, board, owner):
    with patch("tasks_core.timestamp", return_value=NOW):
        board.action(owner, "save-goal", {"kind": "standing", "summary": "Review the sample"})
        board.action(owner, "set-goal-review-time", {"id": TICKET, "time": "09:00"})
        review = board.action(owner, "complete-goal-occurrence", {
            "id": TICKET, "occurrence_key": f"review:{TICKET}:2030-04-01", "note": "Sample reviewed.",
            "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        })
        disabled = board.action(owner, ACTION, {"ticket": TICKET, "change": "disable"})
        board.action(owner, "goal-outcome", query_string={"ticket": TICKET}, status=404)
        archived = board.action(owner, "goal-outcome", query_string={"goal_id": disabled["goal_id"]})
        test.assertEqual((archived["state"], archived["ticket"], archived["legacy_ticket"]), ("stopped", None, TICKET))
        matching = [goal for goal in board.call(owner, "/api/v1/goals", query_string={"project": "T"}).json["items"]
                    if goal["legacy_ticket"] == TICKET]
        test.assertEqual([(goal["state"], goal["ticket"]) for goal in matching], [("stopped", None)])
        enabled = board.action(owner, ACTION, {"ticket": TICKET, "change": "enable"})
        test.assertEqual(enabled["goal_id"], disabled["goal_id"])
        history = board.action(owner, "goal-reviews", query_string={"ticket": TICKET})["items"]
        test.assertEqual([item["completed_event_id"] for item in history], [review["event_id"]])


class GoalConversionTest(TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.board = service_fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.board.doCleanups)
        self.board.setUp()
        self.app = self.board.app(portal_reader=True)
        self.owner, self.owner_id = self.board.login(self.app, "Avery")
        self.peer, self.peer_id = self.board.login(self.app, "Blake")
        clock = patch("tasks_core.timestamp", return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def action(self, name, payload=None, **options):
        return self.board.action(self.owner, name, payload, **options)

    def convert(self, change, *, actor=None, status=200, **settings):
        return self.board.action(
            actor or self.owner, ACTION, {"ticket": TICKET, "change": change, **settings}, status=status,
        )

    def detail(self, **reference):
        return self.action("goal-outcome", query_string=reference)

    def activity_ids(self):
        activity = self.action("task-activity", query_string={"id": TICKET})["items"]
        return {event["id"] for event in activity}

    def test_signed_legacy_conversion_storage_parity(self):
        replay_goal_conversion(self, self.board, self.owner)

    def test_shared_index_includes_unmaterialized_goal_tickets(self):
        from tasks_goals import save_milestone
        from tasks_ring1 import mark_private

        with closing(self.board.connect()) as db, tasks_storage.write(db):
            projects.register(db, "ONLY", "Native-only sample", self.owner_id)
            projects.register(db, "LAB", "Restricted sample", self.owner_id)
            mark_private(db, "LAB", [self.owner_id])

            def milestone(project, title, deadline="2030-04-08"):
                _, number = save_milestone(db, project, self.owner_id, None, (title, deadline, []))
                return projects.row_reference(db.execute("SELECT * FROM tasks WHERE id = ?", (number,)).fetchone())

            open_goal = milestone("T", "Open ticket Goal", deadline="2030-03-31")
            closed_goal = milestone("T", "Completed ticket Goal")
            retired = milestone("T", "Retired ticket Goal")
            db.execute("UPDATE task_goals SET retired = 1 WHERE task_id = ?", (projects.resolve(db, retired),))
            only = milestone("ONLY", "Only ticket Goal")
            private = milestone("LAB", "Private ticket Goal")

        materialized = self.action("save-goal", {"kind": "standing", "summary": "Saved outcome Goal"})["ticket"]
        self.action("set-goal-review-time", {"id": open_goal, "time": "09:00"})
        review = self.action("complete-goal-occurrence", {
            "id": open_goal, "occurrence_key": f"review:{open_goal}:2030-04-01", "note": "The fixture passed.",
            "assessment": {"status": "on_track", "reason": "Expected evidence found.", "next_action": "Continue."},
        })
        for transition in ("start", "done"):
            self.action("advance-task", {"id": closed_goal, "transition": transition, "note": "Verified the sample."})

        def index(viewer, **scope):
            return self.board.call(viewer, "/api/v1/goals", query_string=scope).json["items"]

        portal = self.app.test_client()
        for viewer in (self.owner, self.peer, portal):
            mixed = {row["ticket"]: row for row in index(viewer, project="T")}
            self.assertEqual(set(mixed), {open_goal, closed_goal, materialized})
            self.assertEqual(mixed[closed_goal]["state"], "completed")
            self.assertEqual(mixed[open_goal]["latest_review"]["event_id"], review["event_id"])
            detail = self.board.call(viewer, f"/api/v1/tasks/{open_goal}/goal").json
            for field in ("goal_id", "ticket", "title", "state", "deadline", "health_status", "assessment", "can_edit"):
                self.assertEqual(mixed[open_goal][field], detail[field])
            self.assertFalse(mixed[open_goal]["can_edit"])
            self.assertEqual(detail["goal_id"], open_goal)
            self.assertEqual([row["ticket"] for row in index(viewer, project="ONLY")], [only])
            visible = {row["ticket"] for row in index(viewer, scope="all")}
            self.assertEqual(private in visible, viewer is self.owner)
        self.board.call(portal, "/api/v1/goals", query_string={"project": "LAB"}, status=404)
        with closing(self.board.connect()) as db:
            ids = [projects.resolve(db, key) for key in (open_goal, closed_goal, only, private)]
            self.assertTrue(all(outcomes.bound_to_ticket(db, number) is None for number in ids))

    def test_existing_link_can_be_removed_after_linked_ticket_becomes_goal(self):
        self.action("create-task", {"title": "Review the fixture", "step": "Inspect the result."})
        self.action("create-task", {"title": "Collect the result", "step": "Retain the evidence."})
        goal_id = self.convert("enable")["goal_id"]
        fields = {"goal_id": goal_id, "ticket": "T-2"}
        self.action("change-goal-work", {**fields, "change": "link"})
        self.action(ACTION, {"ticket": "T-2", "change": "enable"})
        self.assertEqual([item["ticket"] for item in self.detail(ticket=TICKET)["linked_work"]], ["T-2"])
        self.assertTrue(self.action("change-goal-work", {**fields, "change": "unlink"})["changed"])
        self.assertFalse(self.action("change-goal-work", {**fields, "change": "unlink"})["changed"])
        self.action("change-goal-work", {**fields, "change": "link"}, status=409)

    def test_cli_and_goal_owned_reminder(self):
        self.action("create-task", {"title": "Review the fixture reminder", "step": "Keep this handoff."})
        self.board.allow_long_parks("T")
        code, _, error = self.board.shared_cli(self.owner, "start", TICKET, "Check the sample.")
        self.assertEqual(code, 0, error)
        code, _, error = self.board.shared_cli(self.owner, "park", TICKET, "Keep this handoff.",
                                               "--until", "2030-04-02T19:00:00+00:00")
        self.assertEqual(code, 0, error)
        code, _, error = self.board.shared_cli(self.owner, ACTION, TICKET, "enable")
        self.assertEqual(code, 0, error)
        code, _, error = self.board.shared_cli(self.owner, ACTION, TICKET, "disable")
        self.assertEqual(code, 0, error)
        self.assertIn("defer_until", self.action("task", query_string={"id": TICKET})["task"]["context"])
        self.convert("enable")
        code, _, error = self.board.shared_cli(self.owner, "park", TICKET, "Keep this handoff.",
                                               "--until", "2030-04-03T19:00:00+00:00")
        self.assertEqual(code, 0, error)
        self.convert("disable")
        task = self.action("task", query_string={"id": TICKET})["task"]
        self.assertEqual((task["state"], task["note"]), ("parked", "Keep this handoff."))
        self.assertNotIn("defer_until", task["context"])

    def test_ordinary_ticket_round_trip_preserves_its_identity_activity_and_reminder(self):
        self.action("create-task", {
            "title": "Validate the fixture export", "brief": "Review the published records.",
            "step": "Collect the expected record count.", "label": "Fixture", "url": "https://example.test/export",
        })
        self.board.allow_long_parks("T")
        self.board.call(self.owner, f"/api/v1/tasks/{TICKET}/reminder", method="PUT",
                        headers={"Origin": service_fixtures.ORIGIN}, json={"date": "2030-04-03"})
        original = self.action("task", query_string={"id": TICKET})
        events = self.activity_ids()
        settings = {"deadline": "2030-04-08", "completion_check": "All expected records are present."}

        self.convert("enable", actor=self.app.test_client(), status=401, **settings)
        self.convert("enable", actor=self.peer, status=403, **settings)
        self.assertEqual(self.activity_ids(), events)
        enabled = self.convert("enable", **settings)
        self.assertEqual((enabled["ticket"], enabled["enabled"], enabled["changed"]), (TICKET, True, True))
        self.assertEqual(self.convert("enable", **settings)["changed"], False)
        goal_id = enabled["goal_id"]
        goal = self.detail(ticket=TICKET)
        self.assertEqual((goal["goal_id"], goal["ticket"], goal["owner"], goal["deadline"], goal["completion_check"]),
                         (goal_id, TICKET, self.owner_id, settings["deadline"], settings["completion_check"]))
        self.assertEqual(goal["title"], original["task"]["title"])
        self.convert("disable", actor=self.peer, status=403)
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            projects.set_owner(db, "T", self.peer_id, True)
        disabled = self.convert("disable", actor=self.peer)
        self.assertEqual((disabled["ticket"], disabled["goal_id"], disabled["enabled"], disabled["changed"]),
                         (TICKET, goal_id, False, True))
        self.assertEqual(self.convert("disable")["changed"], False)

        restored = self.action("task", query_string={"id": TICKET})
        fields = ("key", "title", "state", "dri", "note", "links", "context")
        self.assertEqual({field: restored["task"][field] for field in fields},
                         {field: original["task"][field] for field in fields})
        self.assertEqual(restored["brief"], original["brief"])
        self.assertTrue(events < self.activity_ids())
        self.action("goal-outcome", query_string={"ticket": TICKET}, status=404)
        self.assertEqual(self.detail(goal_id=goal_id)["state"], "stopped")
        with patch("tasks_core.timestamp", return_value="2030-04-03T07:00:00Z"):
            reminder, = self.action("my-task-reminders")["items"]
            self.assertEqual((reminder["key"], reminder["context"]["review_after"]), (TICKET, "2030-04-03"))

    def test_reversal_retires_issued_and_started_runs_and_keeps_completed_review(self):
        self.action("create-task", {"title": "Verify the fixture index", "step": "Check the sample index."})
        goal_id = self.convert("enable", deadline="2030-04-08")["goal_id"]
        base_schedule = {"goal_id": goal_id, "state": "active", "cadence": "interval", "time_zone": "UTC",
                         "cadence_hours": 1}
        review = self.action("save-goal-schedule", {**base_schedule, "action": "review", "anchor_at": FIRST_REVIEW})
        advance = self.action("save-goal-schedule", {**base_schedule, "action": "advance", "anchor_at": NEXT_RUNS})

        def issue(at):
            with closing(self.board.connect()) as db, tasks_storage.write(db):
                return outcomes.record_due(db, at, recorded_at=at, project="T")

        completed_run, = issue(FIRST_REVIEW)
        complete = {"goal_id": goal_id, "key": completed_run["key"], "note": "Reviewed the expected entries.",
                    "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path."}
        with patch("tasks_core.timestamp", return_value=FIRST_REVIEW):
            self.action("start-goal-run", {"goal_id": goal_id, "key": completed_run["key"]})
            completed = self.action("complete-goal-run", complete)

        due = {run["key"] for run in issue(NEXT_RUNS)}
        started, = (key for key in due if key.startswith("advance:"))
        pending, = due - {started}
        with patch("tasks_core.timestamp", return_value=NEXT_RUNS):
            started_receipt = self.action("start-goal-run", {"goal_id": goal_id, "key": started})
        with patch("tasks_core.timestamp", return_value=REVERSED_AT):
            disabled = self.convert("disable")
            self.assertTrue(disabled["changed"])
            self.action("start-goal-run", {"goal_id": goal_id, "key": pending}, status=409)
            self.action("complete-goal-run", {"goal_id": goal_id, "key": started, "note": "Late result."}, status=409)
            self.assertEqual(self.action("complete-goal-run", complete), completed)
            self.assertEqual(self.action("my-goal-occurrences")["items"], [])

        archived = self.detail(goal_id=goal_id)
        self.assertEqual((archived["ticket"], archived["legacy_ticket"], archived["state"]), (None, TICKET, "stopped"))
        self.action("save-goal-schedule", {**base_schedule, "action": "review", "anchor_at": FIRST_REVIEW}, status=409)
        self.assertEqual({row["schedule_id"]: (row["state"], row["next_at"]) for row in archived["schedules"]},
                         {identifier: ("canceled", None) for identifier in (review["schedule_id"], advance["schedule_id"])})
        runs = {run["key"]: run for run in archived["runs"]}
        self.assertEqual(runs[completed_run["key"]]["completed_event_id"], completed["event_id"])
        self.assertIsNone(runs[completed_run["key"]]["missed_event_id"])
        self.assertEqual(runs[started]["started_event_id"], started_receipt["event_id"])
        self.assertIsNone(runs[pending]["started_at"])
        retired_event = runs[started]["missed_event_id"]
        self.assertIn(retired_event, self.activity_ids())
        self.assertEqual({(runs[key]["missed_at"], runs[key]["missed_event_id"]) for key in (started, pending)},
                         {(REVERSED_AT, retired_event)})

        with patch("tasks_core.timestamp", return_value=REVERSED_AT):
            enabled = self.convert("enable", deadline="2030-04-09")
            self.assertEqual((enabled["goal_id"], enabled["enabled"], enabled["changed"]), (goal_id, True, True))
            self.action("start-goal-run", {"goal_id": goal_id, "key": pending}, status=409)
            self.action("complete-goal-run", {"goal_id": goal_id, "key": started, "note": "Late result."}, status=409)
        reopened = self.detail(ticket=TICKET)
        self.assertEqual((reopened["state"], reopened["deadline"], reopened["runs"]),
                         ("open", "2030-04-09", archived["runs"]))
        self.assertEqual(issue("2030-04-02T18:00:00Z"), [])
        reviews = self.action("goal-reviews", query_string={"ticket": TICKET})["items"]
        result, = (review["result"] for review in reviews if review["state"] == "completed")
        self.assertEqual(result["event_id"], completed["event_id"])

    def test_reversing_existing_goal_clears_legacy_cues_with_historical_readback(self):
        self.action("save-goal", {"kind": "standing", "summary": "Keep the fixture checked"})
        self.action("set-goal-review-time", {"id": TICKET, "time": "09:00"})
        occurrence_key = f"review:{TICKET}:2030-04-01"
        completed = self.action("complete-goal-occurrence", {
            "id": TICKET, "occurrence_key": occurrence_key, "note": "Review the sample checklist.",
            "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        })
        next_due = "2030-04-02T16:00:00Z"
        with patch("tasks_core.timestamp", return_value=next_due):
            eligible = self.action("my-goal-occurrences")["items"]
            self.assertIn(f"review:{TICKET}:2030-04-02", {item["key"] for item in eligible})
            goal_id = self.detail(ticket=TICKET)["goal_id"]
            self.assertTrue(self.convert("disable")["changed"])
            self.action("goal-outcome", query_string={"ticket": TICKET}, status=404)
            self.assertEqual(self.action("my-goal-occurrences")["items"], [])
            self.assertFalse(self.action("my-goals").get("review_times"))
            self.action("complete-goal-occurrence", {
                "id": TICKET, "occurrence_key": f"review:{TICKET}:2030-04-02", "note": "Retired occurrence.",
                "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
            }, status=409)
        goal = self.detail(goal_id=goal_id)
        self.assertEqual((goal["ticket"], goal["legacy_ticket"], goal["state"]), (None, TICKET, "stopped"))
        historical, = self.action("goal-reviews", query_string={"goal_id": goal_id})["items"]
        self.assertEqual((historical["key"], historical["completed_event_id"]),
                         (occurrence_key, completed["event_id"]))

        with patch("tasks_core.timestamp", return_value=next_due):
            self.action("advance-task", {"id": TICKET, "transition": "unpark", "note": "Ready for the handoff."})
            code, _, error = self.board.shared_cli(self.owner, "transfer", TICKET,
                                                   "Continue the sample checks.", "--dri", self.peer_id)
            self.assertEqual(code, 0, error)
            self.convert("enable", status=403)
            enabled = self.convert("enable", actor=self.peer)
            self.assertEqual((enabled["ticket"], enabled["goal_id"], enabled["changed"]), (TICKET, goal_id, True))
        restored = self.detail(ticket=TICKET)
        self.assertEqual((restored["owner"], restored["state"]), (self.peer_id, "open"))
        self.assertFalse(any(schedule["state"] == "active" for schedule in restored["schedules"]))
        historical, = self.action("goal-reviews", query_string={"ticket": TICKET})["items"]
        self.assertEqual((historical["key"], historical["completed_event_id"]),
                         (occurrence_key, completed["event_id"]))

    def test_reenabled_goal_keeps_an_elapsed_review_across_owner_handoff(self):
        first = "2030-04-01T16:00:00Z"
        accepted = "2030-04-01T17:59:59Z"
        completed_key = f"review:{TICKET}:{first}"
        missed_key = f"review:{TICKET}:{NOW}"
        withdrawn_key = f"review:{TICKET}:{FIRST_REVIEW}"
        self.action("save-goal", {"kind": "standing", "summary": "Keep canonical interval history"})
        path = f"/api/v1/tasks/{TICKET}/recurrence"
        with patch("tasks_core.timestamp", return_value=first):
            self.board.call(self.owner, path, method="POST", json={
                "change": "enable", "cadence_hours": 1, "next_at": first,
            })
            completed = self.action("complete-goal-occurrence", {
                "id": TICKET, "occurrence_key": completed_key, "note": "Verify the original slot.",
                "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
            })
        _, observer_id = self.board.login(self.app, "Quinn")
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            for recipient, key, at in (
                (self.owner_id, missed_key, accepted),
                (self.owner_id, withdrawn_key, FIRST_REVIEW),
                (observer_id, f"review:{TICKET}:2030-04-01T15:00:00Z", first),
            ):
                wake_receipts.record_in_transaction(
                    db, recipient, key, projects.resolve(db, TICKET), acceptance="accepted", attempts=1,
                    first_attempt=1, retry_at=1, renewed=False, observed_at=at,
                )
        goal_id = self.detail(ticket=TICKET)["goal_id"]

        def history(client):
            return self.board.action(client, "goal-reviews", query_string={"goal_id": goal_id})["items"]

        with patch("tasks_core.timestamp", return_value=FIRST_REVIEW):
            original = history(self.owner)
            self.assertEqual([(row["key"], row["state"]) for row in original],
                             [(missed_key, "missed"), (completed_key, "completed")])
            self.assertTrue(self.convert("disable")["changed"])
            self.assertEqual(history(self.owner), original)
            self.action("advance-task", {"id": TICKET, "transition": "unpark", "note": "Ready for handoff."})
            code, _, error = self.board.shared_cli(
                self.owner, "transfer", TICKET, "Continue the review work.", "--dri", self.peer_id,
            )
            self.assertEqual(code, 0, error)
            self.assertEqual(self.convert("enable", actor=self.peer)["goal_id"], goal_id)
            self.assertEqual(history(self.peer), original)
            self.board.call(self.peer, path, method="POST", json={
                "change": "enable", "cadence_hours": 2, "next_at": NOW,
            })
            offers = self.board.action(self.peer, "my-goal-occurrences")["items"]
            self.assertEqual([row["key"] for row in offers if row["kind"] == "review"], [missed_key])
            self.assertEqual(history(self.peer), original[1:])
            with closing(self.board.connect()) as db, tasks_storage.write(db):
                wake_receipts.record_in_transaction(
                    db, self.peer_id, missed_key, projects.resolve(db, TICKET), acceptance="accepted", attempts=1,
                    first_attempt=1, retry_at=1, renewed=False, observed_at=FIRST_REVIEW,
                )

        with patch("tasks_core.timestamp", return_value=NEXT_RUNS):
            offers = self.board.action(self.peer, "my-goal-occurrences")["items"]
            self.assertEqual([row["key"] for row in offers if row["kind"] == "review"],
                             [f"review:{TICKET}:{NEXT_RUNS}"])
            rows = history(self.peer)
            self.assertEqual(rows, original)
            elapsed, finished = rows
            self.assertEqual((elapsed["due_at"], elapsed["app_accepted_at"]), (NOW, accepted))
            self.assertIsNone(elapsed["completed_at"])
            self.assertIsNone(elapsed["missed_at"])
            self.assertEqual(finished["completed_event_id"], completed["event_id"])

    def test_reconversion_does_not_reopen_a_retired_final_report_decision(self):
        selected, selected_id = self.board.login(self.app, "Sam")
        self.action("create-task", {"title": "Review the release fixture", "step": "Check the release sample."})
        self.action("create-task", {"title": "Collect fixture results", "step": "Copy the sample results."})
        goal_id = self.convert("enable")["goal_id"]
        self.action("change-goal-work", {"goal_id": goal_id, "ticket": "T-2", "change": "link"})
        self.action("save-goal-schedule", {
            "goal_id": goal_id, "action": "review", "state": "active", "cadence": "interval", "time_zone": "UTC",
            "cadence_hours": 1, "anchor_at": NEXT_RUNS, "stop_after": FIRST_REVIEW,
        })
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            final, = outcomes.record_due(db, FIRST_REVIEW, recorded_at=FIRST_REVIEW, project="T")
        params = {"goal_id": goal_id, "key": final["key"]}
        with patch("tasks_core.timestamp", return_value=FIRST_REVIEW):
            self.action("start-goal-run", params)
            completed = self.action("complete-goal-run", {
                **params, "note": "Recorded the final sample count.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
            })
            request = self.action("request-goal-final-decision", {
                **params, "completed_event_id": completed["event_id"], "recipient": selected_id,
            })["final_report_decision"]
        answer = {"key": final["key"], "request_id": request["requested_event_id"], "choice": "Stop"}
        path = f"/api/v1/goals/{goal_id}"
        selected_view = self.board.call(selected, path).json
        self.assertTrue(selected_view["runs"][0]["final_report_decision"]["can_answer"])

        with patch("tasks_core.timestamp", return_value=REVERSED_AT):
            self.convert("disable")
            self.convert("enable")
            self.board.call(selected, f"{path}/runs/final-decision", method="POST", json=answer, status=409)
        reopened = self.board.call(selected, path).json
        self.assertEqual(reopened["state"], "open")
        self.assertEqual([work["ticket"] for work in reopened["linked_work"]], ["T-2"])
        final_run, = reopened["runs"]
        self.assertEqual(final_run["completed_event_id"], completed["event_id"])
        self.assertEqual(final_run["final_report_decision"], {**request, "state": "closed"})
