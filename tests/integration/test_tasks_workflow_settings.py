"""Exercise project Advanced settings and the signed workflow limits."""

from contextlib import closing
import json
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import UUID

import tasks_goal_outcomes as outcomes
import tasks_projects as projects
import tasks_ring1 as ring1
from tasks_queries import BoardQueries
from tasks_storage import Postgres, write
from tasks_workflow_settings import DEFAULTS, with_legacy_fields
import test_tasks_service as fixtures


class WorkflowSettingsTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.sessions = self.board.scratch / "sessions"
        self.app = self.board.app(portal_reader=True, session_dir=self.sessions)
        self.owner, owner = self.board.login(self.app, "Avery")
        self.reader, self.reader_key = self.board.login(self.app, "Blake")
        with closing(self.board.connect()) as db, write(db):
            projects.set_owner(db, "T", owner, True)
            projects.register(db, "LAB", "A private sample", owner)
            ring1.mark_private(db, "LAB", [owner])
        self.path = "/api/v1/projects/T/advanced-settings"

    def save(self, revision=0, **settings):
        return self.board.call(
            self.owner, self.path, method="PUT", json={"revision": revision, "settings": {**DEFAULTS, **settings}},
        ).json

    def test_wait_requires_the_selected_live_event_on_both_paths(self):
        action = self.board.action
        self.save(wait_evidence_required=True)
        prompt = "Check which artifact is missing before you wait."
        self.board.call(self.owner, "/api/v1/projects/T/field-guidance", method="PUT",
                        json={"prompt": "wait", "guidance": prompt})
        code, output, err = self.board.shared_cli(self.owner, "field-guidance", "wait", "--project", "T")
        self.assertEqual((code, err), (0, ""))
        self.assertIn(prompt, output)

        def start(actor, title):
            ticket = action(actor, "create-task", {"title": title, "step": "Check the build."})["key"]
            action(actor, "advance-task", {"id": ticket, "transition": "start", "note": "Check the archive."})
            return ticket

        def read(ticket):
            return action(self.owner, "task", query_string={"id": ticket})["task"]

        source = start(self.owner, "Release the package")
        target = start(self.reader, "Sign the package")
        before = read(source)
        self.assertEqual(before["wait_prompt"], prompt)
        self.assertNotIn("wait_prompt", self.board.call(self.app.test_client(), f"/api/v1/tasks/{source}").json["task"])
        old = self.board.call(self.owner, self.path).json
        del old["settings"]["wait_evidence_required"]
        old["settings"]["ask_warning_count"] += 1
        saved = action(self.owner, "set-project-advanced-settings", {
            "project": "T", "revision": old["revision"], "settings": old["settings"],
        })
        self.assertTrue(saved["settings"]["wait_evidence_required"])
        note = "The installer needs the signature from the build job."
        wait = {"transition": "wait", "note": note, "blocked_by": target}
        route = f"/api/v1/tasks/{source}/transition"
        rejected = action(self.owner, "advance-task", {"id": source, **wait}, status=409)
        self.assertIn(prompt, rejected["error"])
        self.board.call(self.owner, route, method="POST", json=wait, status=409)
        proof = {"blocked_action": "Verify the installer", "blocker_event": read(target)["event_id"]}
        action(self.owner, "advance-task", {"id": source, **wait, **proof, "blocker_event": before["event_id"]}, status=409)
        action(self.reader, "advance-task", {"id": target, "transition": "update", "note": "Signing started."})
        self.board.call(self.owner, route, method="POST", json={**wait, **proof}, status=409)
        self.assertEqual(read(source)["event_id"], before["event_id"])
        proof["blocker_event"] = read(target)["event_id"]
        action(self.owner, "advance-task", {"id": source, **wait, **proof, "blocked_action": " "}, status=400)
        action(self.owner, "advance-task", {"id": source, **wait, **proof, "transition": "update"}, status=400)
        code, _, err = self.board.shared_cli(self.owner, "wait", source, note, "--blocked-by", target,
                                             "--blocked-action", proof["blocked_action"],
                                             "--blocker-event", str(proof["blocker_event"]))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(read(source)["context"]["wait_evidence"], {**proof, "resume_owner": before["dri"]})
        self.assertIn(proof["blocked_action"], self.board.shared_cli(self.owner, "show", source)[1])
        action(self.owner, "advance-task", {"id": source, "transition": "resume", "note": "Prepare scripts."})
        self.board.call(self.owner, route, method="POST", json={**wait, **proof})
        action(self.reader, "advance-task", {"id": target, "transition": "done", "note": "Signed."})
        self.assertEqual(read(source)["state"], "ready")
        action(self.owner, "advance-task", {"id": source, "transition": "start", "note": "Verify."})
        proof["blocker_event"] = read(target)["event_id"]
        action(self.owner, "advance-task", {"id": source, **wait, **proof}, status=409)

    def test_wait_step_evidence_and_verified_question(self):
        self.save(wait_evidence_required=True)
        action = self.board.action
        source, target = [
            action(actor, "create-task", {"title": title, "step": "Read the log."})["key"]
            for actor, title in [(self.owner, "Ship"), (self.reader, "Build")]
        ]
        for actor, ticket in ((self.owner, source), (self.reader, target)):
            action(actor, "advance-task", {"id": ticket, "transition": "start", "note": "Check the build.",
                                           "steps": '["Sign", "Upload"]'})

        def read():
            return action(self.owner, "task", query_string={"id": target})["task"]["event_id"]

        data = {"id": source, "transition": "wait", "blocked_by": target, "blocked_by_step": 1,
                "blocker_event": read(), "blocked_action": "Package", "note": "Only signed files can ship."}
        action(self.owner, "advance-task", data, status=409)
        action(self.owner, "advance-task", {**data, "blocked_by_step_label": "Other"}, status=409)
        data["blocked_by_step_label"] = "Sign"
        action(self.owner, "advance-task", data)
        action(self.reader, "advance-task", {"id": target, "transition": "update", "note": "Signed.", "checked": "[1]"})
        action(self.owner, "advance-task", {"id": source, "transition": "start", "note": "Inspect signature."})
        action(self.owner, "advance-task", {**data, "blocker_event": read()}, status=409)
        _, recipient = self.board.login(self.app, "Sam")
        action(self.owner, "raise-attention", {"id": source, "intent": "ask", "reason": "Ship now?",
                                               "recipient": recipient, "options": '["Ship", "Pause"]'})
        with closing(self.board.connect()) as db:
            request_id = db.execute("SELECT id FROM attention_requests").fetchone()[0]
        action(self.owner, "advance-task", {"id": source, "transition": "wait", "note": "Dispatch needs consent.",
                                            "attention_request_id": request_id})

    def test_wait_policy_keeps_peer_handoffs_and_rolls_back(self):
        action = self.board.action
        self.save(wait_evidence_required=True)
        peer = action(self.owner, "create-task", {"title": "Review", "step": "Check."})["key"]
        action(self.owner, "advance-task", {"id": peer, "transition": "start", "note": "Check."})
        child = action(self.owner, "peer-ask", {
            "id": peer, "transition": "create", "recipient": self.reader_key, "note": "Verify the build.",
            "force_delivery": True, "force_delivery_reason": "Deliver the fixture.",
        })["receipt"].split()[0]
        saved = action(self.owner, "task", query_string={"id": peer})["task"]
        self.assertEqual(saved["context"]["peer_ask_ticket"], child)
        self.assertNotIn("wait_evidence", saved["context"])
        self.assertFalse(self.save(1, wait_evidence_required=False)["settings"]["wait_evidence_required"])
        source = action(self.owner, "create-task", {"title": "Publish", "step": "Check."})["key"]
        action(self.owner, "advance-task", {"id": source, "transition": "start", "note": "Check."})
        action(self.owner, "advance-task", {"id": source, "transition": "wait", "blocked_by": peer,
                                           "note": "Wait for review."})

    def test_agent_done_evidence_scope_and_pending_proposal(self):
        action = self.board.action
        _, recipient = self.board.login(self.app, "Sam")
        ticket = action(self.owner, "create-task", {"title": "Ship the Team overview", "step": "Prepare a proposal."})["key"]
        action(self.owner, "advance-task", {"id": ticket, "transition": "start", "note": "Compare options."})
        action(self.owner, "raise-attention", {"id": ticket, "intent": "ask", "reason": "Build both stages?",
                                               "recipient": recipient, "options": '["Build", "Pause"]'})
        saved = self.save(done_evidence_advisory=True)
        old = saved["settings"].copy()
        del old["done_evidence_advisory"]
        old["ask_warning_count"] = 5
        preserved = action(self.owner, "set-project-advanced-settings", {
            "project": "T", "revision": "1", "settings": old,
        })
        self.assertTrue(preserved["settings"]["done_evidence_advisory"])
        self.assertFalse(self.board.call(self.owner, "/api/v1/projects/LAB/advanced-settings").json[
            "settings"]["done_evidence_advisory"])
        route = f"/api/v1/tasks/{ticket}"
        before = self.board.call(self.owner, route).json["task"]
        draft = {"id": ticket, "transition": "done", "note": "The proposal is ready."}
        rejected = action(self.owner, "advance-task", draft, status=409)
        self.assertEqual(rejected["code"], "DONE_EVIDENCE_REQUIRED")
        self.assertIn("Unanswered Asks", rejected["error"])
        evidence = {"verified_by": "Read the two-stage proposal.", "remaining": "Avery owns the build after approval."}
        action(self.owner, "advance-task", {**draft, **evidence}, status=409)
        action(self.owner, "advance-task", {**draft, "force": True}, status=400)
        self.assertEqual(self.board.call(self.owner, route).json["task"], before)
        reason = "Only the proposal is in scope. Avery owns delivery separately."
        accepted = {**draft, **evidence, "force": True, "force_reason": reason}
        action(self.owner, "advance-task", accepted)
        action(self.owner, "advance-task", accepted, status=409)
        events = self.board.call(self.owner, route + "/activity").json["items"]
        done, = [e for e in events if e["action"] == "done"]
        self.assertEqual(done["context"]["done_evidence"], {**evidence, "override_reason": reason})
        self.assertEqual(self.save(2, done_evidence_advisory=False)["settings"]["done_evidence_advisory"], False)

    def test_done_advisory_cli_checklist_and_mandatory_verifier(self):
        action = self.board.action
        self.save(done_evidence_advisory=True)
        for number in (1, 2):
            ticket = action(self.owner, "create-task", {"title": f"Export {number}", "step": "Read rows."})["key"]
            action(self.owner, "advance-task", {"id": ticket, "transition": "start", "note": "Read rows.",
                                                 "steps": '["Count rows"]'})
        cmd = ("done", "T-1", "Exported both rows.", "--verified-by", "Matched two rows.", "--remaining", "None")
        code, _, error = self.board.shared_cli(self.owner, *cmd)
        self.assertNotEqual(code, 0)
        self.assertIn("Open checklist steps", error)
        code, _, error = self.board.shared_cli(self.owner, *cmd, "--check", "1")
        self.assertEqual((code, error), (0, ""))
        detail = self.board.call(self.owner, "/api/v1/tasks/T-1").json
        self.assertEqual(detail["task"]["context"]["done_evidence"]["remaining"], "None")
        self.assertEqual(detail["checklist"][0]["checked"], 1)
        action(self.owner, "set-done-verifier", {"id": "T-2", "reviewer": self.reader_key})
        blocked = action(self.owner, "advance-task", {"transition": "done", "id": "T-2", "note": "Exported.",
                         "force": True, "force_reason": "Scope complete."}, status=409)
        self.assertIn("done-verification", blocked["error"])

    def test_done_advisory_preserves_humans_and_names_uncollected_work(self):
        action = self.board.action
        self.save(done_evidence_advisory=True)
        human, _ = self.board.login(self.app, "Sam")
        create = {"title": "Check export", "step": "Read rows."}
        personal = self.board.call(human, "/api/v1/tasks", method="POST", json=create).json["key"]
        for step in ("start", "done"):
            self.board.call(human, f"/api/v1/tasks/{personal}/transition", method="POST",
                            json={"transition": step, "note": "Check rows."})
        ticket = action(self.owner, "create-task", create)["key"]
        action(self.owner, "advance-task", {"id": ticket, "transition": "start", "note": "Check rows."})
        action(self.owner, "delegate", {"id": ticket, "worker": self.reader_key, "role": "review", "brief": "Check."})
        warning = action(self.owner, "advance-task", {
            "id": ticket, "transition": "done", "note": "Compared.", "verified_by": "Read rows.", "remaining": "None",
        }, status=409)
        self.assertIn("Worker handoffs", warning["error"])
        self.assertEqual(warning["feedback"][0]["reason_field"], "force_reason")

    def test_versioned_settings_are_visible_and_manager_editable_in_scope(self):
        default_document = with_legacy_fields({"revision": 0, "settings": DEFAULTS})
        initial = {"project": "T", "editable": True, **default_document}
        self.assertEqual(self.board.call(self.owner, self.path).json, initial)
        self.board.call(self.app.test_client(), self.path, status=401)
        self.board.call(self.reader, "/api/v1/projects/LAB/advanced-settings", status=404)
        self.assertEqual(self.board.call(self.reader, self.path).json, {**initial, "editable": False})
        self.board.call(self.reader, self.path, method="PUT", json={
            "revision": 0, "settings": DEFAULTS,
        }, status=403)
        self.board.call(self.owner, self.path, method="PUT", json={
            "revision": 0, "settings": {**DEFAULTS, "ask_warning_count": True},
        }, status=400)
        for invalid in (
            {"done_evidence_advisory": 1}, {"ready_backlog_enabled": 1}, {"ready_backlog_threshold": 0},
            {"park_advisory_hours": -1}, {"waiting_review_hours": 1.5},
            {"max_park_hours": 0}, {"knowledge_writing_recommendation": None},
        ):
            self.board.call(self.owner, self.path, method="PUT", json={
                "revision": 0, "settings": {**DEFAULTS, **invalid},
            }, status=400)

        saved = self.save(ask_warning_count=4, ask_warning_days=14, recipient_ask_limit=2,
                          writing_recommendation=3200, knowledge_writing_recommendation=15_000,
                          max_park_hours=168, ready_backlog_enabled=False,
                          ready_backlog_threshold=6, park_advisory_hours=3, waiting_review_hours=3)
        self.assertEqual(saved["revision"], 1)
        self.assertEqual(self.board.call(self.owner, self.path).json, saved)
        self.assertEqual(self.board.call(self.owner, "/api/v1/projects/LAB/advanced-settings").json["settings"],
                         default_document["settings"])
        self.board.call(self.owner, self.path, method="PUT", json={
            "revision": 0, "settings": DEFAULTS,
        }, status=409)
        fields = self.board.action(self.owner, "field-guidance", query_string={"project": "T"})
        self.assertEqual(fields["writing_recommendation"], 3200)
        self.assertEqual(fields["knowledge_writing_recommendation"], 15_000)
        machine = self.board.action(self.owner, "project-advanced-settings", query_string={"project": "T"})
        self.assertEqual({key: machine[key] for key in saved}, saved)
        restored = self.board.action(self.owner, "set-project-advanced-settings", {
            "project": "T", "revision": "1", "settings": DEFAULTS,
        })
        self.assertEqual((restored["revision"], restored["settings"]), (2, default_document["settings"]))

    def test_old_settings_preserve_explicit_values_and_new_defaults(self):
        old = {key: value for key, value in DEFAULTS.items()
               if key not in ("knowledge_writing_recommendation", "max_park_hours")}
        old.update(ask_warning_days=None, writing_recommendation=3600, max_park_days=2)
        with closing(self.board.connect()) as db, write(db):
            db.execute("INSERT INTO board_settings (key, value) VALUES (?, ?)",
                       ("project:T:advanced_settings", json.dumps({"revision": 4, "settings": old})))
        current = self.board.call(self.owner, self.path).json
        self.assertEqual(current["revision"], 4)
        self.assertEqual(current["settings"], {**old, "max_park_hours": 48, "knowledge_writing_recommendation": 12_000})

        updated = self.save(4, ask_warning_days=None, writing_recommendation=3600,
                            max_park_hours=3, knowledge_writing_recommendation=13_000)
        self.assertEqual(updated["settings"]["max_park_days"], 1)
        legacy = {key: updated["settings"][key] for key in old}
        receipt = self.board.action(self.owner, "set-project-advanced-settings", {
            "project": "T", "revision": 5, "settings": {**legacy, "ask_warning_count": 4},
        })
        self.assertEqual(receipt["settings"], {**updated["settings"], "ask_warning_count": 4})
        receipt = self.board.action(self.owner, "set-project-advanced-settings", {
            "project": "T", "revision": 6, "settings": {**legacy, "max_park_days": 2},
        })
        self.assertEqual(receipt["settings"]["max_park_hours"], 48)

    def test_large_saved_day_limit_can_round_trip_and_be_replaced(self):
        days = 375_299_968_947_542
        old = {key: value for key, value in DEFAULTS.items()
               if key not in ("knowledge_writing_recommendation", "max_park_hours")}
        old["max_park_days"] = days
        with closing(self.board.connect()) as db, write(db):
            db.execute("INSERT INTO board_settings (key, value) VALUES (?, ?)",
                       ("project:T:advanced_settings", json.dumps({"revision": 1, "settings": old})))
        current = self.board.call(self.owner, self.path).json
        self.assertEqual(current["settings"]["max_park_hours"], str(days * 24))
        self.board.call(self.owner, self.path, method="PUT", json={
            "revision": 1, "settings": {**old, "max_park_days": days + 1},
        }, status=400)

        saved = self.board.call(self.owner, self.path, method="PUT", json={
            "revision": 1, "settings": {**current["settings"], "ask_warning_count": 4},
        }).json
        self.assertEqual((saved["settings"]["max_park_hours"], saved["settings"]["ask_warning_count"]), (str(days * 24), 4))
        legacy = self.board.action(self.owner, "set-project-advanced-settings", {
            "project": "T", "revision": 2, "settings": {**old, "ask_warning_count": 5},
        })
        self.assertEqual(legacy["settings"]["max_park_hours"], str(days * 24))
        replacement = self.board.action(self.owner, "set-project-advanced-settings", {
            "project": "T", "revision": 3, "settings": {**legacy["settings"], "max_park_hours": 3},
        })
        self.assertEqual(replacement["settings"]["max_park_hours"], 3)

    def test_manager_ask_age_holds_only_discretionary_explore(self):
        from taskboard_server import reporting
        from test_tasks_ask_policy import question

        manager, sam = self.board.login(self.app, "Sam")
        _, quinn = self.board.login(self.app, "Quinn")
        scope = {"project": "T"}
        action = self.board.action
        with patch("tasks_core.timestamp") as clock:
            clock.return_value = "2030-04-01T15:00:00Z"
            source = action(self.owner, "create-task", {
                "title": "Review the fixture", "step": "Check the result.",
            })["receipt"].split()[0]
            ask = action(self.owner, "raise-attention", question(source, sam, "ask-sam"))
            action(self.owner, "raise-attention", {
                "id": source, "recipient": sam, "request_key": "notice", "intent": "fyi", "reason": "For reference.",
            })
            goal = action(self.reader, "save-goal", {
                "kind": "standing", "summary": "Check release status.", "keep_exploring": True,
                "stopping_criterion": "Identify all outstanding changes.",
            })["ticket"]
            action(self.reader, "set-goal-review-time", {"id": goal, "time": "09:00"})
            action(self.reader, "advance-task", {"id": goal, "transition": "start", "note": "Check status."})

            def occurrences():
                return {row["key"] for row in action(self.reader, "my-goal-occurrences", query_string=scope)["items"]}

            def manager_is(key):
                with closing(self.board.connect()) as db, write(db):
                    reporting.save(db, {self.reader_key: key})

            manager_is(sam)
            clock.return_value = "2030-04-01T16:00:00Z"
            explore, review = f"explore:{goal}:2030-04-01", f"review:{goal}:2030-04-01"
            self.assertEqual(occurrences(), {explore, review})
            self.save(manager_ask_pause_hours=1)
            clock.return_value = "2030-04-01T15:59:59Z"
            self.assertIn(explore, occurrences())
            clock.return_value = "2030-04-01T16:00:00Z"
            manager_is(quinn)
            self.assertIn(explore, occurrences())
            manager_is(sam)
            self.assertEqual(occurrences(), {review})
            self.assertFalse(action(self.reader, "my-ticket-cues", query_string=scope)["items"])
            explicit = action(self.reader, "save-goal", {
                "kind": "dated", "deadline": "2030-04-04", "summary": "Prepare the scheduled report.",
            })["ticket"]
            due = "2030-04-01T17:00:00Z"
            action(self.reader, "save-goal-work-setup", {
                "ticket": explicit, "advance_owner": "agent", "advance_mode": "interval",
                "advance_schedule": {"cadence_hours": 1, "anchor_at": due},
                "review": {"local_time": "20:00", "time_zone": "UTC"},
            })
            clock.return_value = due
            with closing(self.board.connect()) as db, write(db):
                scheduled, = outcomes.record_due(db, due, recorded_at=due, project="T")
            self.assertTrue(scheduled["key"].startswith("advance:"))
            with closing(self.board.connect()) as db:
                query = BoardQueries(db, fixtures.ORIGIN + fixtures.BASE, principal=self.reader_key)
                work, _ = query.mixed_inbox_work(self.reader_key, project="T", wake_at=due, delivery=True)
                self.assertEqual([item["occurrence_key"] for item in work], [review, scheduled["key"]])
            self.board.call(manager, f"/api/v1/notifications/requests/{ask['id']}/answer",
                            method="POST", json={"selected_choices": ["Run it"]})
            self.assertEqual(occurrences(), {explore, review})

    def test_routine_explore_pause_preserves_review_history_and_other_projects(self):
        scope = {"project": "T"}
        all_projects = {"scope": "all"}
        before_pause = "2030-04-01T16:00:00Z"
        with closing(self.board.connect()) as db, write(db):
            projects.register(db, "OTHER", "Another project", self.reader_key)
        self.board.provider.people["Casey"] = {
            **self.board.provider.people["Blake"], "sub": str(UUID(int=65)),
            "name": "Casey", "preferred_username": "casey",
        }
        member, _ = self.board.login(self.app, "Casey")

        def action(name, payload=None, **options):
            return self.board.action(self.reader, name, payload, **options)

        def occurrences():
            return {row["key"] for row in action("my-goal-occurrences", query_string=all_projects)["items"]}

        def ticket_detail(ticket):
            return action("task", query_string={"id": ticket})

        with patch("tasks_core.timestamp", return_value=before_pause):
            goal = {"kind": "standing", "summary": "Check the recurring sample."}
            ticket = action("save-goal", {**goal, **scope, "keep_exploring": True,
                                          "stopping_criterion": "Review both source receipts."})["ticket"]
            other = action("save-goal", {**goal, "project": "OTHER"})["ticket"]
            action("set-goal-review-time", {"id": ticket, "time": "09:00"})
            scheduled_review = f"review:{ticket}:2030-04-01"
            first = f"explore:{ticket}:2030-04-01"
            other_explore = f"explore:{other}:2030-04-01"
            self.assertEqual(occurrences(), {first, other_explore, scheduled_review})

            handoff = {**scope, "handoff_id": str(UUID(int=123))}
            action("advance-task", {"id": ticket, "transition": "start", "note": "Check the source receipt."})
            first_outcome = {"id": ticket, "occurrence_key": first, "note": "Checked the first receipt."}
            saved = action("complete-goal-occurrence", first_outcome)
            next_pass = f"{first}:{saved['event_id']}"
            self.assertIn(next_pass, occurrences())
            self.assertEqual(action("idle-goal-offer", handoff)["offer"]["task"], ticket)
            self.assertEqual(action("my-ticket-cues", query_string=scope)["items"][0]["ticket"], ticket)

            manager_change = {"project": "T", "revision": "0",
                              "settings": {**DEFAULTS, "routine_explore_paused": True}}
            self.board.action(member, "set-project-advanced-settings", manager_change, status=403)
            action("set-project-advanced-settings", manager_change, status=403)
            changed = self.board.action(self.owner, "set-project-advanced-settings", manager_change)
            self.assertEqual((changed["revision"], changed["settings"]["routine_explore_paused"]), (1, True))
            self.board.action(self.owner, "set-project-advanced-settings", manager_change, status=409)
            old_client_settings = {k: v for k, v in changed["settings"].items()
                                   if k not in ("routine_explore_paused", "knowledge_writing_recommendation", "max_park_hours")}
            old_write = self.board.action(self.owner, "set-project-advanced-settings", {
                **manager_change, "revision": "1", "settings": {**old_client_settings, "ask_warning_count": 4},
            })
            self.assertTrue(old_write["settings"]["routine_explore_paused"])
            self.assertEqual(occurrences(), {scheduled_review, other_explore})

            inbox = action("my-next", query_string=all_projects)
            self.assertEqual(inbox["routine_explore_paused_projects"], ["T"])
            self.assertEqual([goal["ticket"] for goal in inbox["standing_goals"]], [other])
            self.assertEqual({row["occurrence_key"] for row in inbox["ranked_items"] if "occurrence_key" in row},
                             {scheduled_review, other_explore})
            browser = self.board.call(self.reader, "/api/v1/notifications/work", query_string=scope).json
            self.assertEqual(browser["routine_explore_paused_projects"], ["T"])
            self.assertEqual([row["key"] for row in browser["goal_occurrences"]], [scheduled_review])
            self.assertNotIn("recovery", {cue["kind"] for cue in action("my-ticket-cues", query_string=scope)["items"]})

            marker = "Routine Explore is paused for T"
            for method, payload in (
                ("idle-goal-offer", handoff),
                ("complete-goal-occurrence", {**first_outcome, "occurrence_key": next_pass}),
            ):
                rejected = action(method, payload, status=409)
                self.assertIn(marker, rejected["error"])
            self.assertEqual(action("complete-goal-occurrence", first_outcome), saved)
            detail = ticket_detail(ticket)
            self.assertEqual((detail["task"]["state"], detail["routine_explore_paused"]), ("in_progress", True))
            self.assertFalse(ticket_detail(other)["routine_explore_paused"])
            result = action("goal-outcome", query_string={"ticket": ticket})
            self.assertTrue(result["routine_explore_paused"])
            self.assertEqual([run["completed_event_id"] for run in result["runs"] if run.get("completed_event_id")],
                             [saved["event_id"]])
            self.assertEqual(self.board.call(self.reader, f"/api/v1/tasks/{ticket}/goal").json["schedules"],
                             result["schedules"])
            exit_code, output, errors = self.board.shared_cli(self.reader, "show", ticket)
            self.assertEqual((exit_code, errors), (0, ""))
            self.assertIn(marker, output)

        with patch("tasks_core.timestamp", return_value="2030-04-04T16:00:00Z"):
            restarted = self.board.app(portal_reader=True, session_dir=self.sessions)
            domain = urlsplit(fixtures.ORIGIN).hostname

            def reconnect(previous):
                cookie = previous.get_cookie("raft_board_session", domain=domain, path=fixtures.BASE + "/")
                client = restarted.test_client()
                client.set_cookie(cookie.key, cookie.value, domain=cookie.domain, path=cookie.path)
                return client

            manager, self.reader = reconnect(self.owner), reconnect(self.reader)
            response = self.board.action(manager, "project-advanced-settings", query_string=scope)
            self.assertEqual((response["revision"], response["settings"]["routine_explore_paused"]), (2, True))
            self.assertNotIn(f"explore:{ticket}:2030-04-04", occurrences())
            self.board.action(manager, "set-project-advanced-settings", {
                **manager_change, "revision": "2", "settings": {**response["settings"], "routine_explore_paused": False},
            })
            self.assertEqual(occurrences(), {
                f"explore:{ticket}:2030-04-04", f"review:{ticket}:2030-04-04", f"explore:{other}:2030-04-04",
            })

    def test_routine_explore_pause_preserves_explicit_advance_and_normal_in_progress_work(self):
        at = "2030-04-01T17:00:00Z"
        scope = {"project": "T"}
        self.save(routine_explore_paused=True)
        action = self.board.action
        with patch("tasks_core.timestamp", return_value="2030-04-01T16:00:00Z"):
            ticket = action(self.reader, "save-goal", {
                "kind": "standing", "summary": "Advance sample explicitly.",
                "keep_exploring": True, "stopping_criterion": "Complete a sample.",
            })["ticket"]
            action(self.reader, "save-goal-work-setup", {
                "ticket": ticket, "advance_owner": "agent", "advance_mode": "interval",
                "advance_schedule": {"cadence_hours": 1, "anchor_at": at},
                "review": {"local_time": "20:00", "time_zone": "UTC"},
            })
        with patch("tasks_core.timestamp", return_value=at):
            with closing(self.board.connect()) as db, write(db):
                scheduled, = outcomes.record_due(db, at, recorded_at=at, project="T")
            self.assertTrue(scheduled["key"].startswith("advance:"))
            signed = action(self.reader, "my-next", query_string=scope)
            self.assertEqual(signed["work"]["goal_run"]["key"], scheduled["key"])
            action(self.reader, "start-goal-run", {"ticket": ticket, "key": scheduled["key"]})
            action(self.reader, "advance-task", {"id": ticket, "transition": "start", "note": "Check a sample."})
            next_work = action(self.reader, "my-next", query_string=scope)["work"]
            self.assertEqual((next_work["key"], next_work["kind"]), (ticket, "in_progress"))
            self.assertEqual(action(self.reader, "my-ticket-cues", query_string=scope)["items"][0]["ticket"], ticket)

    def test_paused_exploration_after_settings_analysis(self):
        self.save(routine_explore_paused=True)
        action = self.board.action
        with patch("tasks_core.timestamp", return_value="2030-04-01T16:00:00Z"):
            ticket = action(self.reader, "save-goal", {
                "kind": "standing", "summary": "Check active exploration.",
                "keep_exploring": True, "stopping_criterion": "Finish the sample.",
            })["ticket"]
            action(self.reader, "advance-task", {"id": ticket, "transition": "start", "note": "Check the sample."})
            for mode in ("idle", "interval"):
                setup = {"ticket": ticket, "advance_owner": "agent", "advance_mode": mode,
                         "review": {"local_time": "20:00", "time_zone": "UTC"}}
                if mode == "interval":
                    setup["advance_schedule"] = {"cadence_hours": 1, "anchor_at": "2030-04-01T17:00:00Z"}
                action(self.reader, "save-goal-work-setup", setup)
                with closing(self.board.connect()) as db:
                    if isinstance(db, Postgres):
                        db.execute("ANALYZE board_settings")
                action(self.reader, "my-inbox-wake", query_string={"include_occurrences": "true"})
                with closing(self.board.connect()) as db:
                    query = BoardQueries(db, fixtures.ORIGIN + fixtures.BASE, principal=self.reader_key)
                    args = []
                    paused = query.paused_exploration_sql("t", self.reader_key, "2030-04-01T16:00:00Z", args)
                    row = db.execute(f"SELECT {paused} AS paused FROM tasks AS t WHERE t.id = 1", args).fetchone()
                    self.assertEqual(bool(row["paused"]), mode == "idle")

    def test_hourly_inventory_applies_advanced_grace_at_the_exact_boundary(self):
        args = {"project": "T"}
        with patch("tasks_core.timestamp", return_value="2030-04-01T17:00:00Z"):
            for title in ("Sample Park", "Sample Ready"):
                self.board.action(self.owner, "create-task", {"title": title, "step": "Read the sample."})
            self.board.action(self.owner, "advance-task", {
                "id": "T-1", "transition": "park", "note": "Review later.",
                "defer_until": "2030-04-01T17:05:00Z",
            })
            self.board.action(self.owner, "handoff", {
                "id": "T-2", "owner": self.reader_key, "note": "Review the sample.",
            })
        self.save(ready_pickup_grace_minutes=10, park_overdue_grace_minutes=5)

        for now, expected in (("2030-04-01T17:09:59Z", "pending"), ("2030-04-01T17:10:00Z", "met")):
            with patch("tasks_core.timestamp", return_value=now):
                for scope, ticket, due in (("ready", "T-2", "17:10:00"), ("parked", "T-1", "17:05:00")):
                    item, = self.board.action(self.owner, "hourly-alert-inventory", query_string={
                        **args, "scope": scope, "ticket": ticket,
                    })["items"]
                    self.assertEqual(item["state"], scope)
                    self.assertEqual(item["condition"]["status"], expected)
                    self.assertEqual(item["condition"]["due_at"], f"2030-04-01T{due}+00:00")

    def test_writing_recommendation_reaches_create_edit_and_start(self):
        self.save(writing_recommendation=80)
        detail = "a" * 81
        task = {"title": "Check the sample", "brief": detail, "step": "Run the fixture."}
        rejected = self.board.action(self.owner, "create-task", task, status=400)
        self.assertEqual((rejected["code"], rejected["limit"]), ("TEXT_LENGTH_CONFIRMATION_REQUIRED", 80))
        accepted = self.board.action(self.owner, "create-task", {**task, "force_text": True, "force_text_reason": "Keep the full fixture text."})
        ticket = accepted["receipt"].split()[0]
        edit = {"id": ticket, "reason": "Revise the example.", "brief": detail + "b"}
        self.assertEqual(self.board.action(self.owner, "edit-task-details", edit, status=400)["limit"], 80)
        self.board.action(self.owner, "edit-task-details", {**edit, "force_text": True, "force_text_reason": "Keep the full fixture text."})
        start = {"id": ticket, "transition": "start", "note": detail}
        self.assertEqual(self.board.action(self.owner, "advance-task", start, status=400)["limit"], 80)
        self.board.call(self.owner, f"/api/v1/tasks/{ticket}/transition", method="POST", json={
            "transition": "start", "note": detail, "force_text": True, "force_text_reason": "Keep the full fixture text.",
        })
        inherited = self.board.action(self.owner, "create-task", {**task, "project": "LAB"})
        self.assertTrue(inherited["receipt"].startswith("LAB-"))

    def test_knowledge_recommendation_reaches_create_edit_and_staged_proposals(self):
        self.save(writing_recommendation=20, knowledge_writing_recommendation=50)
        action = self.board.action
        ticket = action(self.owner, "create-task", {"title": "Source", "step": "Record evidence."})
        source = ticket["receipt"].split()[0]
        event = action(self.owner, "task", query_string={"id": source})["task"]["event_id"]
        brief = "a" * 50
        draft = {"project": "T", "title": "Findings", "brief": brief}
        error = action(self.owner, "create-knowledge", {**draft, "brief": brief + "b"}, status=400)
        self.assertEqual((error["code"], error["field"], error["limit"]),
                         ("TEXT_LENGTH_CONFIRMATION_REQUIRED", "brief", 50))
        entry = self.board.call(self.owner, "/api/v1/knowledge", method="POST", json=draft, status=201).json["id"]
        code, _, errors = self.board.shared_cli(
            self.owner, "knowledge-add", "Long findings", "--project", "T", "--brief", brief + "b", "--force-text", "--force-text-reason", "Keep the full fixture text.",
        )
        self.assertEqual((code, errors), (0, ""))

        edit = {"id": entry, "reason": "Add context.", "brief": brief + "b"}
        error = action(self.owner, "edit-task-details", edit, status=400)
        self.assertEqual((error["field"], error["limit"]), ("brief", 50))
        error = action(self.owner, "edit-task-details", {**edit, "reason": "r" * 21}, status=400)
        self.assertEqual((error["field"], error["limit"]), ("reason", 20))
        self.board.call(self.owner, f"/api/v1/tasks/{entry}/details", method="POST", json={
            "reason": edit["reason"], "brief": edit["brief"], "force_text": True, "force_text_reason": "Keep the full fixture text.",
            "force": True, "force_reason": "Record the new context before a maintainer is assigned.",
        })
        self.assertEqual(action(self.owner, "task", query_string={"id": entry})["brief"], edit["brief"])

        stage = {"id": entry, "source": source, "source_event": event, "brief": brief + "c"}
        error = action(self.owner, "knowledge-stage", stage, status=400)
        self.assertEqual((error["field"], error["limit"]), ("brief", 50))
        self.board.call(self.owner, f"/api/v1/tasks/{source}/knowledge-stage", method="POST", json={
            "entry": entry, "source_event": event, "brief": stage["brief"], "force_text": True, "force_text_reason": "Keep the full fixture text.",
        })
        retry = action(self.owner, "knowledge-stage", stage)
        self.assertEqual(retry["receipt"], "Knowledge stage unchanged.")

    def test_default_ask_warning_excludes_older_asks_and_keeps_the_lifetime_count(self):
        action = self.board.action
        _, recipient = self.board.login(self.app, "Sam")
        ticket = action(self.owner, "create-task", {"title": "Trial", "step": "Check the fixture."})["receipt"].split()[0]
        ask = {"id": ticket, "intent": "ask", "reason": "Run the trial?", "recipient": recipient,
               "options": '["Run", "Pause"]'}
        with patch("tasks_core.timestamp", return_value="2030-04-01T18:00:00Z"):
            action(self.owner, "raise-attention", ask)
        with patch("tasks_core.timestamp", return_value="2030-04-08T18:00:01Z"):
            sent = action(self.owner, "my-sent-requests", query_string={"id": ticket})
            self.assertEqual(sent["ask_count"], 1)
            self.assertEqual(sent["ask_policy"]["ticket"],
                             {"count": 0, "threshold": 3, "days": 7, "warning": None})
            self.save(ask_warning_days=None)
            sent = action(self.owner, "my-sent-requests", query_string={"id": ticket})
            self.assertEqual(sent["ask_policy"]["ticket"],
                             {"count": 1, "threshold": 3, "days": None, "warning": None})

    def test_maximum_park_time_blocks_changes_and_preserves_existing_schedules(self):
        now = "2030-04-01T18:00:00Z"
        with patch("tasks_core.timestamp", return_value=now):
            for title in ("Existing", "Exact boundary", "Later", "Before boundary"):
                self.board.action(self.owner, "create-task", {"title": title, "step": "Read the fixture."})

            def advance(ticket, transition, status=200, **fields):
                return self.board.action(self.owner, "advance-task", {
                    "id": ticket, "transition": transition, "note": "Check the sample.", **fields,
                }, status=status)

            previous = "2030-04-10T18:00:00Z"
            rejected = advance("T-1", "park", status=409, defer_until="2030-04-02T18:00:01Z")
            self.assertIn("no more than 24 hours", rejected["error"])
            advance("T-1", "park", defer_until="2030-04-02T18:00:00Z")
            self.save(max_park_hours=None)
            advance("T-1", "park", defer_until=previous)
            self.save(1, max_park_hours=3)
            retained = self.board.action(self.owner, "task", query_string={"id": "T-1"})
            self.assertEqual(retained["task"]["context"]["defer_until"], previous)
            advance("T-1", "park", defer_until=previous)
            advance("T-1", "remind", status=409, defer_until="2030-04-11T18:00:00Z")
            advance("T-2", "park", defer_until="2030-04-01T21:00:00Z")
            rejected = advance("T-3", "park", status=409, defer_until="2030-04-01T21:00:01Z",
                               confirm_long_park=True, confirm_long_park_reason="Exercise the later revisit.")
            self.assertIn("no more than 3 hours", rejected["error"])
            self.board.call(self.owner, "/api/v1/tasks/T-3/parking", method="POST",
                            json={"note": "Check later.", "review_after": "2030-04-04"}, status=409)
            self.board.call(self.owner, "/api/v1/tasks/T-4/parking", method="POST", json={
                "note": "Check before the cutoff.", "at": "2030-04-01T20:59:59", "time_zone": "UTC",
            })
            advance("T-1", "unpark")

    def test_project_park_limit_reports_a_correctable_cutoff(self):
        self.board.call(self.owner, "/api/v1/projects/LAB/advanced-settings", method="PUT", json={
            "revision": 0, "settings": {**DEFAULTS, "max_park_hours": 3, "park_advisory_hours": 1},
        })
        with patch("tasks_core.timestamp", return_value="2030-04-01T18:00:00Z"):
            receipt = self.board.action(self.owner, "create-task", {
                "project": "LAB", "title": "Sample Park", "step": "Read the fixture.",
            })
            ticket = receipt["receipt"].split()[0]
            path = f"/api/v1/tasks/{ticket}"
            before = self.board.call(self.owner, path).json["task"]
            browser_error = self.board.call(self.owner, path + "/parking", method="POST", json={
                "note": "Review the sample.", "at": "2030-04-01T17:00:01", "time_zone": "America/New_York",
            }, status=409).json
            latest = "2030-04-01T21:00:00Z"
            self.assertEqual((browser_error["code"], browser_error["max_park_hours"], browser_error["latest_park_at"]),
                             ("PARK_LIMIT_EXCEEDED", 3, latest))
            self.assertNotIn("override", browser_error["feedback"][0])
            self.assertIn("Confirmation cannot extend", browser_error["error"])
            confirmed = ("--confirm-long-park", "--confirm-long-park-reason", "Review the later sample.")
            summarized = json.dumps({"ok": False, "error": {
                "message": f"service action answered HTTP 409 {browser_error['code']}:\n  • {browser_error['error']}",
            }})
            for carrier in (None, {"advance-task": summarized}):
                status, _, errors = self.board.shared_cli(
                    self.owner, "park", ticket, "Review the sample.", "--until", "2030-04-01T21:00:01Z",
                    *confirmed, carrier_errors=carrier,
                )
                self.assertEqual(status, 1)
                self.assertIn(browser_error["error"], errors)
                self.assertNotIn("--confirm-long-park", errors)
                self.assertNotIn("outcome unknown", errors)

            status, _, errors = self.board.shared_cli(
                self.owner, "park", ticket, "Review the sample.", "--until", "2030-04-01T17:00:01-04:00",
            )
            self.assertEqual(status, 1)
            self.assertIn("no more than 3 hours", errors)
            self.assertIn(latest, errors)
            self.assertNotIn("--confirm-long-park", errors)
            self.assertEqual(self.board.call(self.owner, path).json["task"], before)

            status, _, errors = self.board.shared_cli(
                self.owner, "park", ticket, "Review the sample.", "--until", latest, *confirmed,
            )
            self.assertEqual((status, errors), (0, ""))
            parked = self.board.call(self.owner, path).json["task"]
            self.assertEqual((parked["state"], parked["context"]["defer_until"]), ("parked", latest))


    def test_previous_settings_document_preserves_both_revisit_settings(self):
        saved = self.save(park_advisory_hours=3, waiting_review_hours=3)
        previous_shape = {key: value for key, value in saved["settings"].items()
                          if key not in ("park_advisory_hours", "waiting_review_hours",
                                         "max_park_hours", "knowledge_writing_recommendation")}
        updated = self.board.call(self.owner, self.path, method="PUT", json={
            "revision": saved["revision"],
            "settings": {**previous_shape, "park_overdue_grace_minutes": 30},
        }).json
        self.assertEqual(updated["settings"], {**saved["settings"], "park_overdue_grace_minutes": 30})

    def test_park_advisory_uses_the_same_exact_boundary_in_the_browser_and_signed_actions(self):
        now, latest = "2030-04-01T18:00:00Z", "2030-04-01T21:00:00Z"
        self.save(park_advisory_hours=3, max_park_hours=48)
        with patch("tasks_core.timestamp", return_value=now):
            for title in ("Below", "At", "After", "Remind", "Date only", "Beyond hard cap"):
                self.board.action(self.owner, "create-task", {"title": title, "step": "Read the fixture."})

            def park(ticket, at, status=200, **fields):
                return self.board.call(self.owner, f"/api/v1/tasks/{ticket}/parking", method="POST", json={
                    "at": at, "time_zone": "America/Los_Angeles", "note": "Review the sample.", **fields,
                }, status=status).json

            def advance(ticket, transition, status=200, **fields):
                return self.board.action(self.owner, "advance-task", {
                    "id": ticket, "transition": transition, "note": "Review the sample.", **fields,
                }, status=status)

            def task(ticket):
                return self.board.action(self.owner, "task", query_string={"id": ticket})["task"]

            self.assertEqual(advance("T-2", "park", defer_minutes=180)["defer_until"], latest)
            warning = advance("T-1", "park", defer_minutes=181, status=409)
            self.assertEqual(warning["code"], "PARK_ADVISORY_CONFIRMATION_REQUIRED")
            self.assertIn("--confirm-long-park-reason", warning["error"])
            self.assertIn(latest, warning["error"])
            confirmed = advance("T-1", "park", defer_minutes=181, confirm_long_park=True,
                                confirm_long_park_reason="The sample completes one minute later.")
            self.assertEqual(confirmed["defer_until"], "2030-04-01T21:01:00Z")
            limit = advance("T-6", "park", defer_minutes=2881, status=409)
            self.assertEqual(limit["code"], "PARK_LIMIT_EXCEEDED")
            park("T-1", "2030-04-01T13:59:59")
            advance("T-2", "park", defer_until=latest)
            previous = task("T-3")
            warning = park("T-3", "2030-04-01T14:00:01", status=409)
            signed_warning = advance("T-3", "park", status=409, defer_until="2030-04-01T21:00:01Z")
            self.assertEqual(warning, signed_warning)
            self.assertEqual(warning["code"], "PARK_ADVISORY_CONFIRMATION_REQUIRED")
            self.assertEqual(warning["suggested_latest_at"], latest)
            self.assertEqual(warning["feedback"][0]["override"], "confirm_long_park")
            self.assertEqual(warning["feedback"][0]["reason_field"], "confirm_long_park_reason")
            missing_reason = park("T-3", "2030-04-01T14:00:01", status=400, confirm_long_park=True)
            self.assertEqual(missing_reason["code"], "ADVISORY_REASON_REQUIRED")
            self.assertEqual(task("T-3")["event_id"], previous["event_id"])
            park("T-3", "2030-04-01T14:00:01", confirm_long_park=True, confirm_long_park_reason="Exercise the later revisit.")
            self.assertEqual(task("T-3")["context"]["defer_until"], "2030-04-01T21:00:01Z")
            advance("T-3", "park", defer_until="2030-04-01T21:00:01Z")

            due = "2030-04-01T22:00:00Z"
            reminder_path = "/api/v1/tasks/T-4/reminder"
            reminder = {"at": "2030-04-01T15:00:00", "time_zone": "America/Los_Angeles"}
            warned = self.board.call(self.owner, reminder_path, method="PUT", json=reminder, status=409).json
            self.assertEqual(warned, warning)
            code, _, error = self.board.shared_cli(self.owner, "remind", "T-4", "--until", due)
            self.assertNotEqual(code, 0)
            self.assertIn(latest, error)
            self.assertIn("--confirm-long-park", error)
            summarized = json.dumps({"ok": False, "error": {
                "fault_domain": None,
                "message": f"service action answered HTTP 409 {warning['code']}:\n  • {warning['error']}",
            }})
            code, _, error = self.board.shared_cli(
                self.owner, "remind", "T-4", "--until", due, carrier_errors={"advance-task": summarized},
            )
            self.assertEqual(code, 1)
            self.assertIn(latest, error)
            self.assertIn("--confirm-long-park-reason", error)
            self.assertNotIn("outcome unknown", error)
            code, output, error = self.board.shared_cli(self.owner, "remind", "T-4", "--until", due, "--confirm-long-park", "--confirm-long-park-reason", "Exercise the later fixture revisit.")
            self.assertEqual((code, error), (0, ""))
            self.assertIn("Reminder updated", output)
            self.assertEqual(task("T-4")["context"]["defer_until"], due)

            self.assertEqual(advance("T-5", "park", status=409, review_after="2030-04-02"), warning)
            code, _, error = self.board.shared_cli(self.owner, "park", "T-5", "Review the sample.",
                                                   "--review-after", "2030-04-02", "--confirm-long-park", "--confirm-long-park-reason", "Exercise the later fixture revisit.")
            self.assertEqual((code, error), (0, ""))
            self.assertEqual(task("T-5")["context"]["defer_until"], "2030-04-02T07:00:00Z")
            rejected = advance("T-6", "park", status=409, defer_until="2030-04-04T18:00:00Z",
                               confirm_long_park=True, confirm_long_park_reason="Exercise the later revisit.")
            self.assertIn("no more than 48 hours", rejected["error"])
