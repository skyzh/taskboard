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
        test.assertIn("Choose Review only or Advance and Review for the Goal owner.", saved["next_step"])
        ticket = saved["ticket"]
        shown = board.action(owner, "goal-outcome", query_string={"ticket": ticket})
        test.assertIn("Review for the Goal owner", shown["work_setup"]["advisory"]["message"])
        goal_id = shown["goal_id"]
        board.action(owner, "set-goal-review-time", {"id": ticket, "time": "08:30"})

    previous_at = "2030-04-01T16:00:00Z"
    with patch("tasks_core.timestamp", return_value=previous_at):
        prior_key = f"review:{ticket}:2030-04-01"
        prior = board.action(owner, "complete-goal-occurrence", {
            "id": ticket, "occurrence_key": prior_key, "note": "Recorded the previous Review.",
            "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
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
        unscheduled = board.call(owner, path, method="PUT", json={"review": review_clock}).json
        test.assertTrue(unscheduled["changed"])
        test.assertEqual(unscheduled["goal"]["work_setup"]["advance_owner"], "others")
        test.assertIsNone(unscheduled["goal"]["work_setup"]["advance_mode"])
        test.assertEqual(unscheduled["goal"]["work_setup"]["review"], review_clock)
        test.assertEqual(unscheduled["feedback"][0]["code"], "GOAL_REVIEW_ONLY_GUIDANCE")
        test.assertFalse(board.call(owner, path, method="PUT", json=review_only).json["changed"])
        combined = {"review": review_clock, "advance_mode": "with_review"}
        persisted = board.action(owner, "save-goal-work-setup", {"ticket": ticket, **combined})
        test.assertTrue(persisted["changed"])
        test.assertEqual(persisted["goal"]["work_setup"]["advance_owner"], "agent")
        test.assertIsNone(persisted["goal"]["work_setup"]["advisory"])
        test.assertFalse(board.call(owner, path, method="PUT", json={**combined, "advance_owner": "agent"}).json["changed"])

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
        test.assertIn("Link each ticket from the Goal and cite it in the outcome.", work["goal_follow_up_guidance"])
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
        for scope in ({"project": "T"}, {"scope": "all"}):
            rows = board.call(other, "/api/v1/schedules", query_string={"view": "team", **scope}).json["goal_reviews"]
            team = next(row for row in rows if row["ticket"] == legacy)
            test.assertEqual(team["review_schedule"], detail["review_schedule"])
            test.assertEqual(team["review_time"], native["local_time"] if state == "active" else None)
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
        board.action(owner, "ticket-recurrence", {
            "id": legacy, "change": "move", "schedule_id": native["schedule_id"], "next_at": "2030-04-08T22:39:00Z",
        })
        assert_review_summary("active")


class GoalWorkSetupTest(TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.board.doCleanups)
        self.board.setUp()
        self.app = self.board.app(portal_reader=True)

    def test_signed_work_setup_and_prior_progress(self):
        replay_goal_work_setup(self, self.board, self.app, self.board.connect)

    def test_cli_field_guidance_prints_goal_advance(self):
        board, app = self.board, self.app
        manager, manager_id = board.login(app, "Sam")
        reader, _ = board.login(app, "Avery")
        board.cli("register-project", "T", "Taskboard", "--dri", manager_id)
        settings = "/api/v1/projects/T/field-guidance"
        defaults = board.call(reader, settings).json["prompts"]
        self.assertEqual(defaults["goal-advance"]["source"], "default")

        status, output, errors = board.shared_cli(reader, "field-guidance", "goal-advance", "--project", "T")
        self.assertEqual((status, errors), (0, ""))
        self.assertIn(f"Goal advance\n{defaults['goal-advance']['prompt']}", output)
        self.assertNotIn(defaults["goal-review"]["prompt"], output)

        advance = "Advance the checked inventory."
        board.call(manager, settings, method="PUT", json={"prompt": "goal-advance", "guidance": advance})
        status, output, errors = board.shared_cli(reader, "field-guidance", "--project", "T")
        self.assertEqual((status, errors), (0, ""))
        self.assertIn(f"Goal advance\n{advance}", output)
        self.assertIn(f"Goal review\n{defaults['goal-review']['prompt']}", output)

    def test_typed_goal_runs_use_the_effective_prompts_for_their_actions(self):
        board, app = self.board, self.app
        manager, manager_id = board.login(app, "Sam")
        owner, _ = board.login(app, "Avery")
        board.cli("register-project", "T", "Taskboard", "--dri", manager_id)
        settings = "/api/v1/projects/T/field-guidance"
        follow_up_lead = "Before recording the outcome, search for an existing ticket for each actionable follow-up or fix."
        overrides = {
            "goal-advance": "Advance the checked sample.",
            "goal-review": f"Review the checked sample. {follow_up_lead} Link the matching ticket.",
        }
        fixtures = (
            ("advance", "review_only", "17:00", ("goal-advance",)),
            ("review", "review_only", "18:00", ("goal-review",)),
            ("review", "with_review", "19:00", ("goal-advance", "goal-review")),
        )
        with patch("tasks_core.timestamp", return_value="2030-04-01T16:00:00Z"):
            tickets = []
            for action, mode, time, _ in fixtures:
                ticket = board.action(owner, "save-goal", {
                    "kind": "dated", "summary": (
                        "Monitor disk space only. Escalate below 50 GB." if time == "18:00" else
                        f"Restore 50 GB free by {time}. The last two checks found 45 GB and 44 GB free."
                    ),
                    "deadline": "2030-04-05", "initial_advance": mode,
                })["ticket"]
                board.action(owner, "save-goal-schedule", {
                    "ticket": ticket, "action": action, "state": "active",
                    "cadence": "daily", "time_zone": "UTC", "local_time": time,
                })
                tickets.append(ticket)

        for ticket, (action, _, time, expected) in zip(tickets, fixtures, strict=True):
            with patch("tasks_core.timestamp", return_value=f"2030-04-01T{time}:00Z"):
                due = ledger.timestamp()
                with closing(board.connect()) as db, tasks_storage.write(db):
                    issued, = outcomes.record_due(db, due, recorded_at=due, project="T")
                for customized in (False, True):
                    if customized:
                        for key, value in overrides.items():
                            board.call(manager, settings, method="PUT", json={"prompt": key, "guidance": value})
                    inbox = board.action(owner, "my-next", query_string={"project": "T"})
                    run = inbox["work"]["goal_run"]
                    self.assertEqual((run["ticket"], run["key"]), (ticket, issued["key"]))
                    visible, = board.call(owner, "/api/v1/notifications/work").json["goal_runs"]
                    self.assertEqual(run, visible)
                    for key in overrides:
                        field = key.replace("-", "_") + "_prompt"
                        if key not in expected:
                            self.assertNotIn(field, run)
                            continue
                        self.assertIn(field, run)
                        self.assertEqual(run[field]["source"], "project" if customized else "default")
                        prompt = overrides[key] if customized else run[field]["prompt"]
                        self.assertIn(prompt, inbox["next_step"])
                    self.assertEqual(inbox["next_step"].count(follow_up_lead), 1)
                    for phrase in ("For monitoring-only Goals", "remains unmet across runs",
                                   "measure its impact against the baseline", "concrete blocker",
                                   "owner and next check"):
                        self.assertEqual(inbox["next_step"].count(phrase), 1)
                    if len(expected) == 2:
                        self.assertIn("record that work in the same outcome", inbox["next_step"])
                    status, output, errors = board.shared_cli(owner, "next", "--project", "T")
                    self.assertEqual((status, errors), (0, ""))
                    self.assertEqual(output.count("remains unmet across runs"), 1)
                    self.assertEqual(output.count(follow_up_lead), 1)
                    if customized:
                        for key, prompt in overrides.items():
                            self.assertEqual(prompt in output, key in expected)
                data = {"ticket": ticket, "key": issued["key"]}
                board.action(owner, "start-goal-run", data)
                result = {"note": "The signed sample was checked."}
                if action == "review":
                    result["assessment"] = {"status": "on_track", "reason": "The evidence matched.",
                                            "next_action": "Check the next sample."}
                completed = board.action(owner, "complete-goal-run", {**data, **result})
                self.assertTrue(completed["event_id"])
                for key in overrides:
                    board.call(manager, settings, method="PUT", json={"prompt": key, "guidance": None})

    def test_profile_review_only_is_explicit_and_accepts_a_review_clock_later(self):
        board = self.board
        owner, owner_id = board.login(self.app, "Avery")
        other, _ = board.login(self.app, "Blake")
        instant = "2030-04-01T18:00:00Z"
        standing_endpoint = "/api/v1/profile/standing-goal"
        dated_endpoint = "/api/v1/profile/goal"
        milestone_endpoint = "/api/v1/profile/milestone"
        dated = {"summary": "Review the outcome.", "deadline": "2030-04-06", "tickets": []}
        milestone = {**dated, "summary": "Review the other milestone."}
        with patch("tasks_core.timestamp", return_value=instant):
            board.call(owner, standing_endpoint, method="PATCH", json={"summary": "Review ongoing work.", "work_setup": {}})
            board.call(owner, dated_endpoint, method="PATCH", json={"goal": dated, "work_setup": {"advance_mode": None}})
            board.call(owner, milestone_endpoint, method="PATCH", json={"goal": milestone, "work_setup": {"advance_mode": None}})
            untouched = board.action(other, "save-goal", {"kind": "standing", "summary": "Keep the legacy default."})["ticket"]
        with closing(board.connect()) as db:
            tickets = {row["kind"]: projects.row_reference(row) for row in goals.goal_rows(db, [owner_id], "T")}
        profile = board.call(owner, "/api/v1/assignee", query_string={"owner": owner_id}).json
        self.assertEqual(profile["standing_goal"]["work_setup"], {"advance_mode": None})
        self.assertEqual(profile["goal"]["work_setup"], {"advance_mode": None})
        self.assertEqual(profile["milestones"][0]["work_setup"], {"advance_mode": None})
        for ticket in tickets.values():
            result = board.action(owner, "goal-outcome", query_string={"ticket": ticket})
            self.assertEqual(result["work_setup"]["advance_owner"], "others")
            self.assertIsNone(result["work_setup"]["advance_mode"])
            self.assertIsNone(result["work_setup"]["review"])
            self.assertEqual(result["schedules"], [])
        with patch("tasks_core.timestamp", return_value=instant):
            def occurrences(actor):
                return board.action(actor, "my-goal-occurrences", query_string={"project": "T"})["items"]

            self.assertFalse(any(item["kind"] == "explore" for item in occurrences(owner)))
            self.assertTrue(any(item["ticket"] == untouched and item["kind"] == "explore" for item in occurrences(other)))
            standing = tickets["standing"]
            board.action(owner, "set-goal-review-time", {"id": standing, "time": "09:30"})
            result = board.action(owner, "goal-outcome", query_string={"ticket": standing})
            self.assertEqual(result["work_setup"]["review"], {"local_time": "09:30", "time_zone": "America/Los_Angeles"})
            self.assertTrue(any(item["ticket"] == standing and item["kind"] == "review" for item in occurrences(owner)))
            self.assertFalse(any(item["kind"] == "explore" for item in occurrences(owner)))
            ticket = tickets["original"]
            clock = {"local_time": "19:00", "time_zone": "UTC"}
            schedule = board.action(owner, "save-goal-schedule", {
                "ticket": ticket, "action": "review", "state": "active", "cadence": "daily", **clock,
            })
            result = board.action(owner, "goal-outcome", query_string={"ticket": ticket})
            rows = board.call(other, "/api/v1/schedules?view=team&project=T").json["goal_reviews"]
            team = next(row for row in rows if row["ticket"] == ticket)
            self.assertEqual(team["review_schedule"]["next_at"], "2030-04-01T19:00:00Z")
            self.assertEqual(team["review_time"], "19:00")
            self.assertEqual(result["work_setup"]["review"], clock)
            self.assertEqual([item["schedule_id"] for item in result["schedules"]], [schedule["schedule_id"]])
            self.assertFalse(board.action(owner, "save-goal-work-setup", {"ticket": ticket, "review": clock})["changed"])
            board.action(owner, "save-goal-work-setup", {"ticket": ticket, "review": clock, "advance_mode": "with_review"})
            board.call(owner, dated_endpoint, method="PATCH", json={"goal": {**dated, "summary": "Edit its title."}})
            updated = board.action(owner, "goal-outcome", query_string={"ticket": ticket})
            self.assertEqual(updated["work_setup"]["advance_mode"], "with_review")
            self.assertEqual(updated["work_setup"]["review"], clock)
            self.assertEqual([item["schedule_id"] for item in updated["schedules"]], [schedule["schedule_id"]])

    def test_new_profile_goals_use_combined_setup_before_setting_a_review_time(self):
        board = self.board
        owner, owner_id = board.login(self.app, "Avery")
        seed_at = "2030-04-01T18:00:00Z"
        combined = {"advance_mode": "with_review"}
        dated = {"summary": "Advance the dated outcome.", "deadline": "2030-04-06", "tickets": []}
        with patch("tasks_core.timestamp", return_value=seed_at):
            board.call(owner, "/api/v1/profile/standing-goal", method="PATCH",
                       json={"summary": "Advance an ongoing outcome.", "work_setup": combined})
            board.call(owner, "/api/v1/profile/goal", method="PATCH", json={"goal": dated, "work_setup": combined})
            board.call(owner, "/api/v1/profile/milestone", method="PATCH", json={
                "goal": {**dated, "summary": "Advance a milestone."}, "work_setup": combined,
            })
            board.call(owner, "/api/v1/profile/goal", method="PATCH", status=400, json={
                "goal": dated, "work_setup": {"advance_mode": "idle"},
            })
            profile = board.call(owner, "/api/v1/assignee", query_string={"owner": owner_id}).json
            for goal in (profile["standing_goal"], profile["goal"], profile["milestones"][0]):
                self.assertEqual(goal["work_setup"], combined)
            with closing(board.connect()) as db:
                tickets = {row["kind"]: projects.row_reference(row) for row in goals.goal_rows(db, [owner_id], "T")}
            for ticket in tickets.values():
                result = board.action(owner, "goal-outcome", query_string={"ticket": ticket})
                self.assertEqual(result["work_setup"]["advance_owner"], "agent")
                self.assertEqual(result["work_setup"]["advance_mode"], "with_review")
                self.assertIsNone(result["work_setup"]["review"])
                self.assertEqual(result["schedules"], [])
            offers = board.action(owner, "my-goal-occurrences", query_string={"project": "T"})["items"]
            self.assertFalse(any(item["ticket"] in tickets.values() for item in offers))

    def test_fresh_signed_modes_and_legacy_edits_keep_the_same_review_schedule(self):
        board = self.board
        owner, _ = board.login(self.app, "Avery")
        saved_at = "2030-04-01T18:00:00Z"
        clock = {"local_time": "19:00", "time_zone": "UTC"}
        with patch("tasks_core.timestamp", return_value=saved_at):
            combined_goal = {"kind": "standing", "summary": "Advance the main outcome."}
            standing = board.action(owner, "save-goal", {**combined_goal, "initial_advance": "with_review"})
            self.assertNotIn("feedback", standing)
            dated = {"kind": "dated", "summary": "Review contributor work.", "deadline": "2030-04-06"}
            saved = board.action(owner, "save-goal", {**dated, "initial_advance": "review_only"})
            review_only = saved["ticket"]
            self.assertEqual(saved["feedback"][0]["level"], "advisory")
            self.assertEqual(saved["feedback"][0]["code"], "GOAL_REVIEW_ONLY_GUIDANCE")
            repeated = board.action(owner, "save-goal", {**dated, "initial_advance": "with_review"})
            self.assertEqual(repeated["ticket"], review_only)
            shown = board.action(owner, "goal-outcome", query_string={"ticket": review_only})
            self.assertEqual(shown["work_setup"]["advance_owner"], "others")
            self.assertIsNone(shown["work_setup"]["advance_mode"])

            combined = standing["ticket"]
            schedule = board.action(owner, "save-goal-schedule", {
                "ticket": combined, "action": "review", "state": "active", "cadence": "daily", **clock,
            })
            retry = board.action(owner, "save-goal", {**combined_goal, "initial_advance": "review_only"})
            self.assertEqual(retry["ticket"], combined)
            self.assertNotIn("feedback", retry)
            scheduled = board.action(owner, "goal-outcome", query_string={"ticket": combined})
            self.assertEqual(scheduled["work_setup"]["advance_mode"], "with_review")
            self.assertEqual(scheduled["work_setup"]["review"], clock)
            self.assertEqual([(item["action"], item["schedule_id"]) for item in scheduled["schedules"]],
                             [("review", schedule["schedule_id"])])
        due = "2030-04-01T19:00:00Z"
        with closing(board.connect()) as db, tasks_storage.write(db):
            issued, = outcomes.record_due(db, due, recorded_at=due, project="T")
        with patch("tasks_core.timestamp", return_value=due):
            work = board.action(owner, "my-next", query_string={"project": "T"})
            run, = work["goal_runs"]
            self.assertEqual(run["key"], issued["key"])
            self.assertEqual(run["action"], "review")
            self.assertTrue(run["includes_advance"])
            self.assertEqual(run["ticket"], combined)
            instruction = work["next_step"]
            self.assertIn(f"start-goal-run action with ticket {combined} and run {run['key']}.", instruction)
            self.assertIn("Advance the Goal as part of this Review", instruction)
            self.assertIn("search for an existing ticket for each actionable follow-up or fix", instruction)
            self.assertIn("Link each ticket from the Goal and cite it in the outcome.", instruction)
            self.assertIn("--assessment STATUS REASON NEXT_ACTION", instruction)
            edited = board.action(owner, "save-goal-work-setup", {"ticket": combined, "review": clock})["goal"]
            self.assertIsNone(edited["work_setup"]["advance_mode"])
            self.assertEqual(edited["work_setup"]["review"], clock)
            self.assertEqual([item["schedule_id"] for item in edited["schedules"]], [schedule["schedule_id"]])

    def test_explicit_legacy_exploration_overrides_initial_advance_for_a_new_goal(self):
        board = self.board
        owner, _ = board.login(self.app, "Avery")
        with patch("tasks_core.timestamp", return_value="2030-04-01T18:00:00Z"):
            saved = board.action(owner, "save-goal", {
                "kind": "standing", "summary": "Explore until the deliverable works.", "keep_exploring": True,
                "stopping_criterion": "Verify the new deliverable.", "initial_advance": "with_review",
            })
            ticket = saved["ticket"]
            result = board.action(owner, "goal-outcome", query_string={"ticket": ticket})
            self.assertEqual(result["work_setup"]["advance_mode"], "idle")
            self.assertEqual(result["work_setup"]["stopping_criterion"], "Verify the new deliverable.")
            offers = board.action(owner, "my-goal-occurrences", query_string={"project": "T"})["items"]
            self.assertTrue(any(item["ticket"] == ticket and item["kind"] == "explore" for item in offers))

    def test_legacy_daily_clock_keeps_new_combined_goal_on_one_review_run(self):
        board = self.board
        owner, _ = board.login(self.app, "Avery")
        seed_at = "2030-04-01T18:00:00Z"
        with patch("tasks_core.timestamp", return_value=seed_at):
            ticket = board.action(owner, "save-goal", {
                "kind": "standing", "summary": "Advance alongside a daily Review.", "initial_advance": "with_review",
            })["ticket"]

            def set_time(value):
                return board.action(owner, "set-goal-review-time", {"id": ticket, "time": value})

            def saved_review():
                goal = board.action(owner, "goal-outcome", query_string={"ticket": ticket})
                self.assertEqual(goal["work_setup"]["advance_mode"], "with_review")
                schedule, = goal["schedules"]
                self.assertEqual(schedule["action"], "review")
                self.assertNotIn("legacy_ticket", schedule)
                return schedule

            self.assertEqual(set_time("11:30")["review_time"], "11:30")
            first = saved_review()
            self.assertEqual(first["next_at"], "2030-04-01T18:30:00Z")
            self.assertEqual(set_time("12:00")["state"], "active")
            self.assertEqual(saved_review()["schedule_id"], first["schedule_id"])
            self.assertIsNone(set_time("")["review_time"])
            self.assertEqual(saved_review()["state"], "canceled")
            self.assertEqual(set_time("12:00")["state"], "active")
            self.assertEqual(saved_review()["schedule_id"], first["schedule_id"])

        due = "2030-04-01T19:00:00Z"
        with closing(board.connect()) as db, tasks_storage.write(db):
            issued, = outcomes.record_due(db, due, recorded_at=due, project="T")
        with patch("tasks_core.timestamp", return_value=due):
            legacy = board.action(owner, "my-goal-occurrences", query_string={"project": "T"})["items"]
            self.assertFalse(any(item["ticket"] == ticket for item in legacy))
            run, = board.action(owner, "my-next", query_string={"project": "T"})["goal_runs"]
            self.assertEqual(run["key"], issued["key"])
            self.assertTrue(run["includes_advance"])

    def test_legacy_interval_clock_pairs_new_combined_goal_at_its_first_review(self):
        board = self.board
        owner, _ = board.login(self.app, "Avery")
        due = "2030-04-01T19:00:00Z"
        with patch("tasks_core.timestamp", return_value="2030-04-01T18:00:00Z"):
            ticket = board.action(owner, "save-goal", {
                "kind": "standing", "summary": "Advance on a repeating Review.", "initial_advance": "with_review",
            })["ticket"]
            receipt = board.action(owner, "ticket-recurrence", {
                "id": ticket, "change": "enable", "cadence_hours": 3, "next_at": due,
            })
            self.assertEqual(receipt["next_at"], due)
            result = board.action(owner, "goal-outcome", query_string={"ticket": ticket})
            self.assertEqual(result["work_setup"]["review"], {"cadence_hours": 3, "anchor_at": due})
            self.assertEqual([schedule["action"] for schedule in result["schedules"]], ["review"])
        with closing(board.connect()) as db, tasks_storage.write(db):
            issued, = outcomes.record_due(db, due, recorded_at=due, project="T")
        with patch("tasks_core.timestamp", return_value=due):
            run, = board.action(owner, "my-next", query_string={"project": "T"})["goal_runs"]
            self.assertEqual(run["key"], issued["key"])
            self.assertTrue(run["includes_advance"])

    def test_legacy_clock_can_clear_the_same_schedule_after_switching_to_review_only(self):
        board = self.board
        owner, _ = board.login(self.app, "Avery")
        with patch("tasks_core.timestamp", return_value="2030-04-01T18:00:00Z"):
            ticket = board.action(owner, "save-goal", {
                "kind": "standing", "summary": "Review the shared outcome.", "initial_advance": "with_review",
            })["ticket"]
            board.action(owner, "set-goal-review-time", {"id": ticket, "time": "12:00"})
            edited = board.action(owner, "save-goal-work-setup", {
                "ticket": ticket, "review": {"local_time": "12:00", "time_zone": "America/Los_Angeles"},
            })["goal"]
            first, = edited["schedules"]
            self.assertIsNone(edited["work_setup"]["advance_mode"])
            cleared = board.action(owner, "set-goal-review-time", {"id": ticket, "time": ""})
            self.assertIsNone(cleared["review_time"])
            saved = board.action(owner, "goal-outcome", query_string={"ticket": ticket})
            canceled, = saved["schedules"]
            self.assertEqual(canceled["schedule_id"], first["schedule_id"])
            self.assertEqual(canceled["state"], "canceled")
            self.assertIsNone(canceled["next_at"])

    def test_independent_advance_is_adopted_and_review_only_pauses_saved_rows(self):
        board = self.board
        owner, owner_id = board.login(self.app, "Avery")
        clock = {"local_time": "19:00", "time_zone": "UTC"}
        cadence = {"cadence_hours": 5, "anchor_at": "2030-04-01T20:00:00Z"}
        data = {"action": "advance", "state": "active", "cadence": "interval", "time_zone": "UTC", **cadence}
        with patch("tasks_core.timestamp", return_value="2030-04-01T18:00:00Z"):
            ticket = board.action(owner, "save-goal", {"kind": "standing", "summary": "Advance on one clock."})["ticket"]
            setup = {"ticket": ticket, "review": clock}
            board.action(owner, "save-goal-work-setup", setup)
            advance_id = board.action(owner, "save-goal-schedule", {"ticket": ticket, **data})["schedule_id"]
            detail = board.action(owner, "goal-outcome", query_string={"ticket": ticket})
            self.assertEqual(detail["work_setup"]["advance_mode"], "interval")
            self.assertEqual(detail["work_setup"]["advance_schedule"], cadence)
            profile = board.call(owner, "/api/v1/assignee", query_string={"owner": owner_id}).json
            self.assertEqual(profile["standing_goal"]["work_setup"], {"advance_mode": "interval"})
            changed_clock = {**setup, "review": {**clock, "local_time": "20:15"},
                             "advance_mode": "interval", "advance_schedule": cadence}
            saved = board.action(owner, "save-goal-work-setup", changed_clock)
            self.assertEqual([item["schedule_id"] for item in saved["goal"]["schedules"] if item["action"] == "advance"],
                             [advance_id])
            board.action(owner, "save-goal-schedule", {
                "ticket": ticket, "schedule_id": advance_id, **data, "state": "paused",
            })
            self.assertFalse(board.action(owner, "save-goal-work-setup", changed_clock)["changed"])
            detail = board.action(owner, "goal-outcome", query_string={"ticket": ticket})
            self.assertEqual(detail["work_setup"]["advance_mode"], "interval")
            self.assertEqual([item["state"] for item in detail["schedules"] if item["schedule_id"] == advance_id],
                             ["paused"])
            extra_id = board.action(owner, "save-goal-schedule", {"ticket": ticket, **data})["schedule_id"]
            final = board.action(owner, "save-goal-work-setup", setup)["goal"]
            self.assertIsNone(final["work_setup"]["advance_mode"])
            self.assertEqual({item["schedule_id"]: item["state"] for item in final["schedules"] if item["action"] == "advance"},
                             {advance_id: "paused", extra_id: "paused"})

    def test_review_only_advice_follows_the_saved_schedule_on_signed_and_browser_paths(self):
        board = self.board
        owner, owner_id = board.login(self.app, "Avery")
        with patch("tasks_core.timestamp", return_value="2030-04-01T18:00:00Z"):
            browser = board.call(owner, "/api/v1/profile/standing-goal", method="PATCH", json={
                "summary": "Review a fictional result.", "work_setup": {"advance_mode": None},
            }).json
            feedback, = browser["feedback"]
            self.assertEqual((feedback["level"], feedback["code"]), ("advisory", "GOAL_REVIEW_ONLY_GUIDANCE"))
            ticket = board.call(owner, "/api/v1/assignee", query_string={
                "owner": owner_id,
            }).json["standing_goal"]["ticket"]
            review = {"local_time": "09:00", "time_zone": "America/Los_Angeles"}
            config = {"state": "active", "cadence": "daily", **review}
            signed = board.action(owner, "save-goal-schedule", {"ticket": ticket, **config, "action": "review"})
            self.assertEqual(signed["feedback"], [feedback])
            schedule_path = f"/api/v1/tasks/{ticket}/goal/schedules"
            added = board.call(owner, schedule_path, method="POST", json={
                **config, "action": "review", "local_time": "16:00",
            }).json
            self.assertEqual(added["feedback"], [feedback])
            active = board.action(owner, "save-goal-schedule", {"ticket": ticket, **config, "action": "advance"})
            self.assertNotIn("feedback", active)
            response = board.call(owner, f'{schedule_path}/{active["schedule_id"]}', method="PATCH", json={
                **config, "action": "advance", "state": "paused",
            }).json
            self.assertEqual(response["feedback"], [feedback])
            setup_path = f"/api/v1/tasks/{ticket}/goal/work-setup"
            unchanged = board.call(owner, setup_path, method="PUT", json={"review": review}).json
            self.assertEqual(unchanged["feedback"], [feedback])
            self.assertEqual(len([row for row in unchanged["goal"]["schedules"] if row["action"] == "review"]), 2)
