import unittest
from urllib.parse import urljoin

from flask import Flask, Response, request
from werkzeug.middleware.dispatcher import DispatcherMiddleware

from taskboard_server.external_agents import ACTION_FIELDS
from tasks_raft import invoke_action, register_actions


ORIGIN = "https://board.test"
CLIENT_ID = "fixture-board"
MANIFEST = "/.well-known/raft-agent-manifest.json"
ACTIONS = "/api/v1/raft"


class RaftActionRoutesTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.app = self.make_app()
        self.client = self.app.test_client()

    def make_app(self, mount=""):
        app = Flask(__name__)
        register_actions(app, public_url=f"{ORIGIN}{mount}/", client_id=CLIENT_ID, dispatch=self.dispatch)
        if mount:
            app.wsgi_app = DispatcherMiddleware(Response(status=404), {mount: app.wsgi_app})
        return app

    def dispatch(self, action, data):
        self.calls.append((action, data, request.script_root))
        return {"action": action, "parameters": data}

    def get(self, action, **kwargs):
        return self.client.get(f"{ACTIONS}/{action}", base_url=ORIGIN, **kwargs)

    def post(self, action, **kwargs):
        return self.client.post(f"{ACTIONS}/{action}", base_url=ORIGIN, **kwargs)

    def test_watcher_ticket_actions_use_only_the_external_pilot_contract(self):
        target = {"id": "T-1", "expected_event": 42, "expected_owner": "agent-a"}
        actions = {
            "watcher-create": {"title": "Check release", "step": "Inspect results", "dri": "agent-a"},
            "watcher-annotate": {**target, "note": "Checks passed."},
            "watcher-reassign": {**target, "dri": "agent-b"},
            "watcher-wake": target,
        }
        for name, data in actions.items():
            with self.subTest(action=name):
                path = f"/api/v1/external-agents/actions/{name}"
                self.assertEqual(ACTION_FIELDS[name], set(data))
                self.assertEqual(self.post(name, json=data).status_code, 404)
                with self.app.test_request_context(path):
                    self.assertEqual(invoke_action(name, self.dispatch).status_code, 405)
                for key in data:
                    partial = {field: value for field, value in data.items() if field != key}
                    with self.app.test_request_context(path, method="POST", json=partial):
                        self.assertEqual(invoke_action(name, self.dispatch).json["error"], "MISSING_PARAMETER")
                with self.app.test_request_context(path, method="POST", json={**data, "project": "OTHER"}):
                    self.assertEqual(invoke_action(name, self.dispatch).json["error"], "UNKNOWN_PARAMETER")
                with self.app.test_request_context(path, method="POST", json=data):
                    self.assertEqual(invoke_action(name, self.dispatch).json["parameters"], data)
        self.assertEqual(self.calls, [(name, data, "") for name, data in actions.items()])

    def test_manifest_is_public_and_declares_the_exact_integration_contract(self):
        response = self.client.get(MANIFEST, base_url=ORIGIN)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/json")
        manifest = response.json
        self.assertEqual(manifest["schema"], "raft-agent-manifest.v0")
        self.assertEqual(manifest["name"], "Taskboard")
        self.assertEqual(manifest["service"], CLIENT_ID)
        self.assertEqual(manifest["app_origin"], ORIGIN)
        self.assertEqual(manifest["execution"], {"mode": "http_api", "base_url": ORIGIN})
        self.assertEqual(manifest["auth"], {"type": "login_with_raft", "login_url": f"{ORIGIN}/auth/login"})
        self.assertEqual(manifest["context_check"], {"url": f"{ORIGIN}{ACTIONS}/context", "method": "GET"})
        self.assertNotIn("docs_url", manifest)
        expected = {
            "context": ("GET", "", "cli_version"),
            "project-resources": ("GET", "project", ""),
            "resource-history": ("GET", "project key", "before limit"),
            "define-resource": ("POST", "project key title conditions max_minutes", "capacity per_dri_cap release_policy"),
            "claim-resource": ("POST", "project key request_key minutes checked_conditions", "ticket pr_url units"),
            "renew-resource": ("POST", "project key request_key claim_id revision minutes", ""),
            "release-resource": ("POST", "project key request_key claim_id revision", ""),
            "enqueue-resource": ("POST", "project key request_key ticket minutes checked_conditions", "units"),
            "cancel-resource-queue": ("POST", "project key queue_id", ""),
            "list-projects": ("GET", "", ""),
            "dependency-edges": ("GET", "project", ""),
            "hourly-alert-inventory": ("GET", "project scope", "before limit ticket"),
            "set-project-icon": ("POST", "project icon_base64", ""),
            "project-owners": ("GET", "project", ""),
            "set-project-owner": ("POST", "project principal allowed", ""),
            "ring1-members": ("GET", "project", ""),
            "set-ring1-member": ("POST", "project principal allowed", ""),
            "agent-usage-report": ("GET", "", ""),
            "stats-runtime-coverage": ("GET", "project from to", ""),
            "stats-delivery-latency": ("GET", "from to", "project scope"),
            "raft-channel-show": ("GET", "project", ""),
            "raft-channel-set": ("POST", "project channel_id", ""),
            "field-guidance": ("GET", "", "project"),
            "set-agent-prompt": ("POST", "project prompt", "guidance"),
            "configure-ticket-fields": ("POST", "project fields", ""),
            "my-next": ("GET", "", "project scope refresh_guidance for_wake timed_ask_rechecks feedback_rechecks"),
            "open-ready-wake": ("POST", "wake_member", "project"),
            "my-ready-wake-history": ("GET", "project id", "before limit"),
            "my-inbox-wake": ("GET", "", "project scope include_occurrences timed_ask_rechecks feedback_rechecks"),
            "my-notification-plan": ("GET", "project", "cue_key"),
            "my-requested-asks": ("GET", "", "project scope cue_key"),
            "shared-asks": ("GET", "", "project before limit scope kind request_id count"),
            "team-asks": ("GET", "", "project before limit scope state count agent agent_options sort dri_group tag"),
            "review-request": ("POST", "cue_key evidence at", ""),
            "acknowledge-ask-recheck": ("POST", "cue_key", ""),
            "defer-ask-recheck": ("POST", "cue_key", "minutes"),
            "my-ticket-cues": ("GET", "", "project scope limit"),
            "decision-delivery": ("GET", "id request_id", ""),
            "escalate-request-to-question": ("POST", "id request_id wait_event recipient note",
                                             "details options selection_mode priority tags review_needed recommendation delay_cost url label force_text force force_reason"),
            "dri-postboard": ("GET", "project dri", ""),
            "dri-postboard-history": ("GET", "project dri", "before limit"),
            "save-dri-postboard": ("POST", "project content source_ticket_ids", "expected_revision_id"),
            "idle-goal-offer": ("POST", "handoff_id", "project for_wake"),
            "my-goals": ("GET", "", "project"),
            "goal-outcome": ("GET", "", "goal_id ticket"),
            "transfer-goal-owner": ("POST", "expected_owner note owner", "force_text goal_id ticket"),
            "change-ticket-goal": ("POST", "ticket change", "deadline completion_check"),
            "save-goal-assessment": ("POST", "assessment url", "ticket goal_id label request_key"),
            "goal-reviews": ("GET", "", "goal_id ticket before limit event_id"),
            "change-goal-work": ("POST", "ticket change", "goal_id goal_ticket"),
            "save-goal-work-setup": ("POST", "review", "goal_id ticket advance_owner advance_mode advance_schedule stopping_criterion"),
            "start-goal-run": ("POST", "key", "goal_id ticket"),
            "complete-goal-run": ("POST", "key note", "goal_id ticket details url label assessment force_without_assessment"),
            "handoff-review-clock": ("POST", "schedule_id source_ticket due_at", "definition_id goal_id ticket digest"),
            "save-goal-schedule": ("POST", "action state cadence time_zone",
                                   "goal_id ticket schedule_id request_key local_time cadence_hours anchor_at stop_after prompt"),
            "request-goal-final-decision": ("POST", "key completed_event_id recipient", "goal_id ticket"),
            "my-goal-occurrences": ("GET", "", "project scope"),
            "complete-goal-occurrence": ("POST", "id occurrence_key note", "url label details assessment force_without_assessment"),
            "set-goal-exploration": ("POST", "id keep_exploring", "stopping_criterion"),
            "report-runtime-observation": ("POST", "project state observed_at run_id", "raft_status"),
            "report-watcher-health": ("POST", "state stalled goals", "project revision"),
            "my-goal-cues": ("GET", "", "project include_timed for_wake include_occurrences"),
            "set-goal-review-time": ("POST", "id time", ""),
            "my-cue-pauses": ("GET", "", ""),
            "acknowledge-stalled-cue": ("POST", "id event", ""),
            "set-cue-pause": ("POST", "id kind", "event until minutes reason"),
            "my-agent-delivery-choice": ("GET", "", ""),
            "confirm-agent-delivery-choice": ("POST", "mechanism revision", ""),
            "my-wake-subscriptions": ("GET", "", "project"),
            "set-wake-subscription": ("POST", "event_type enabled", "project"),
            "save-goal": ("POST", "kind summary",
                          "deadline create ticket milestone tickets project keep_exploring stopping_criterion initial_advance"),
            "my-queue": ("GET", "", "state waiting_on order project scope before limit"),
            "my-task-reminders": ("GET", "", "project scope before limit"),
            "board-tasks": ("GET", "state", "dri waiting_on order project scope before limit"),
            "unassigned-tasks": ("GET", "", "state waiting_on order project scope before limit"),
            "my-reviews": ("GET", "", "project before limit"),
            "my-wake-workers": ("GET", "status", "before limit"),
            "my-readiness": ("GET", "", "project scope before limit"),
            "task": ("GET", "id", ""),
            "set-ticket-feedback": ("POST", "id enabled", "question options"),
            "submit-ticket-feedback": ("POST", "id request_key", "choice other answer"),
            "resolve-ticket-ask": ("POST", "id request_id", "answer choice selected_choices other force_text"),
            "resolve-ticket-question": ("POST", "id request_id", "note choice selected_choices details other"),
            "tagged-tasks": ("GET", "project tag", "before limit"),
            "search-results": ("GET", "", "q type ticket activity_type text_contains project scope before limit"),
            "search-result": ("GET", "ref", ""),
            "search-tasks": ("GET", "q project", "before limit"),
            "search-with-decisions": ("GET", "q", "before limit"),
            "knowledge-areas": ("GET", "", "project tree"),
            "pull-brain": ("GET", "", "project id"),
            "knowledge-sweep": ("GET", "", "scope q project before limit"),
            "knowledge-assign": ("POST", "id", "dri"),
            "knowledge-archive": ("POST", "id archived expected_revision", ""),
            "create-project": ("POST", "prefix title", "dri visibility"),
            "create-knowledge": ("POST", "brief project title", "area force_text"),
            "knowledge-place": ("POST", "area id", "index"),
            "knowledge-stage": ("POST", "id source", "brief source_event review_event force_text"),
            "knowledge-stage-review": ("GET", "id staged_event", ""),
            "knowledge-stage-acknowledge": ("POST", "id staged_event entry_revision", "note force_text"),
            "knowledge-stage-reconcile": ("POST", "id staged_event entry_revision", ""),
            "knowledge-stage-withdraw": ("POST", "id staged_event entry_revision", ""),
            "knowledge-reconcile": ("POST", "project", "dri"),
            "search-activity": ("GET", "q project", "before limit"),
            "task-tag": ("POST", "id tag action", ""),
            "task-activity": ("GET", "id", "before limit"),
            "confirm-blocker": ("POST", "id wait_event note", "url label force force_reason force_text blocker_event"),
            "assignees": ("GET", "", "query project before limit"),
            "suggest-duplicates": ("GET", "title", "project"),
            "create-task": ("POST", "title step", "request_key brief origin_ticket origin project url label force_text"),
            "recurring-add": ("POST", "key title step cadence_hours next_at", "project force_text"),
            "recurring-tick": ("POST", "project", ""),
            "recurring-state": ("POST", "change", "id ticket next_at"),
            "ticket-recurrence": (
                "POST", "id change", "cadence_hours next_at schedule_id review_time note details url label force_text review_ready_event_id",
            ),
            "complete-recurring-review": ("POST", "note", "id ticket details url label force_text review_ready_event_id"),
            "my-recurring-schedules": ("GET", "", "project scope before limit"),
            "recurring-show": ("GET", "", "id ticket"),
            "maintenance-show": ("GET", "project", ""),
            "project-watcher-config": ("GET", "project", ""),
            "project-self-diagnostics": ("GET", "project", ""),
            "set-project-self-diagnostics": ("POST", "project settings", ""),
            "set-project-watcher-config": ("POST", "project expected_revision settings", ""),
            "project-advanced-settings": ("GET", "project", ""),
            "set-project-advanced-settings": ("POST", "project revision settings", ""),
            "reporting-lines": ("GET", "project", ""),
            "set-reporting-line": ("POST", "agent", "project reports_to clear"),
            "project-extension-health": ("GET", "project", ""),
            "reports-summary": ("GET", "", "project scope view before limit preview_limit hide_requests include_self"),
            "maintenance-update": ("POST", "project", "owner cadence_hours next_at state members"),
            "escalate-wait-cycle": ("POST", "id prerequisite_ticket source_event", "note force_delivery force_text"),
            "advance-task": (
                "POST", "id transition note",
                "review_at request_id on on_name attention_request_id feedback_prompt_id blocked_by blocker_event blocked_action blocked_by_step blocked_by_step_label prerequisite_ticket options selection_mode priority effort needed_by time_zone tags request_key automation "
                "review_after defer_until defer_minutes confirm_long_park review_on review_criteria reviewed_event feature_deferred steps started checked eta "
                "clear_eta reason details url label force force_reason force_text standing_pass force_delivery review_wait recheck_at verified_by remaining verification_attempt verification_revision review_needed recommendation delay_cost wake_member wait_attempt_id",
            ),
            "set-wait-review-policy": ("POST", "project required", ""),
            "propose-wait": ("POST", "id attempt_key reviewer wait", "url label force force_reason force_text"),
            "wait-verification": ("GET", "id", "attempt_id reviewers"),
            "record-wait-verdict": ("POST", "id attempt_id verdict note", "url label force_text"),
            "confirm-external-wait": ("POST", "id wait_event_id note url", "label force_text"),
            "set-done-verifier": ("POST", "id reviewer", ""),
            "propose-done-verification": ("POST", "id attempt_key request_url criteria_url artifact_url revision note url",
                                          "label details checked force_text"),
            "done-verification": ("GET", "id", "attempt_id"),
            "record-done-verdict": ("POST", "id attempt_id verdict note", "url label force_text"),
            "peer-ask": ("POST", "id transition note", "recipient title prerequisite_ticket review review_pr review_head review_base resume_source park_source_until label url force_text force_delivery"),
            "handoff": ("POST", "id note", "owner owner_name url label force_text expected_owner expected_state expected_event_id"),
            "change-ownership": ("POST", "id action reason",
                                 "owner review_action expected_event url label force force_reason force_text expected_owner expected_state expected_event_id"),
            "close-task": ("POST", "id reason", "related verified_by remaining url label force force_reason force_text"),
            "set-ticket-field": ("POST", "id field method basis", "value currency coverage url label"),
            "set-rollout-status": (
                "POST", "id status owner current_audience intended_audience expansion_criteria rollback_criteria",
                "next_check_at blocker outcome expected_event stages url label force_text",
            ),
            "edit-task-details": ("POST", "id reason", "title brief clear_brief url label force_text force force_reason"),
            "move-task": ("POST", "id project", ""),
            "edit-checklist": ("POST", "id action", "position label"),
            "set-priority": ("POST", "id priority", ""),
            "record-activity": ("POST", "id note", "details human_request response_ref disposition url label force force_reason"),
            "delete-activity": ("POST", "id event", ""),
            "backfill-activity": ("POST", "id kind note occurred_at source_url request_key",
                                  "source_author details url label force_text"),
            "record-decision": ("POST", "id note details", "url label"),
            "record-checkpoint": ("POST", "id note", "details wait_review_key url label force force_reason"),
            "delegate": ("POST", "id worker role brief", "effort model runtime force_text"),
            "register-subagent": ("POST", "id handle role brief", "effort model runtime force_text"),
            "worker-handoff": ("POST", "run transition",
                               "note handle result model runtime session_id session_url subagent url label force_text"),
            "worker-check-show": ("GET", "run", ""),
            "worker-check": ("POST", "run mode", "at"),
            "watch-task": ("POST", "id", "watch watch_mode"),
            "my-watches": ("GET", "", "project scope before limit"),
            "my-activity": ("GET", "", "project scope before limit"),
            "ask-capacity": ("GET", "id effort", "recipient recipient_name"),
            "ask-policy": ("GET", "", "project"),
            "save-ask-policy": ("POST", "", "project urgency_levels limit weights labels"),
            "adjust-ask": ("POST", "id request_id expected_revision kind", "priority effort prompt force_text"),
            "raise-attention": ("POST", "id reason",
                                "review_at check_evidence audience recipient recipient_name request_key intent options selection_mode priority "
                                "effort needed_by time_zone tags unblocks url label force_text force force_reason"),
            "cancel-attention": ("POST", "id request_id", "withdrawal_reason review_evidence"),
            "request-trace": ("GET", "id request_id", ""),
            "acknowledge-sent-response": ("POST", "id response_ref", ""),
            "my-sent-requests": ("GET", "id", "before limit include_answered include_fyi_history"),
            "edit-fyi": ("POST", "id request_id expected_revision reason", "priority tags url label force_text"),
            "fyi-revisions": ("GET", "id request_id", "before limit"),
            "link-github": ("POST", "id github_url", ""),
            "link-reference": ("POST", "id label url", "icon duplicate_reason watch release_condition release_action contains_change"),
            "save-relationship": ("POST", "kind", "id goal_id target_id relationship_id"),
            "remove-relationship": ("POST", "relationship_id", "id goal_id"),
            "remove-ticket-link": ("POST", "id removal_key", ""),
            "fetch-github": ("POST", "id", "merge_url merge_commit"),
            "set-profile": ("POST", "", "role short_role description photo_base64"),
        }
        actions = manifest["actions"]
        reason_fields = {
            "force_text": "force_text_reason",
            "confirm_long_park": "confirm_long_park_reason",
            "force_delivery": "force_delivery_reason",
            "force_without_assessment": "force_without_assessment_reason",
        }
        self.assertEqual(len(actions), len(expected))
        for action in actions:
            name = action["name"]
            with self.subTest(action=name):
                method, required, optional = expected[name]
                self.assertEqual(action["endpoint"], {"method": method, "path": f"{ACTIONS}/{name}"})
                params = action["parameters"]
                expected_fields = set(required.split() + optional.split()) | {"work_ticket"}
                expected_reasons = {reason_fields[flag] for flag in expected_fields & reason_fields.keys()}
                self.assertEqual(set(params), expected_fields | expected_reasons)
                self.assertEqual({key for key, spec in params.items() if spec["required"]}, set(required.split()))
                self.assertTrue(all(spec["type"] == "string" and spec["description"] for spec in params.values()))
                if name in ("complete-goal-run", "complete-goal-occurrence"):
                    self.assertIn("partial draft", params["assessment"]["description"])
                    self.assertIn("confirm Review completion", params["force_without_assessment"]["description"])
        self.assertEqual(self.calls, [])

    def test_mounted_manifest_resolves_every_action_under_the_tasks_prefix(self):
        app = self.make_app("/tasks")
        client = app.test_client()
        self.assertEqual(client.get(MANIFEST, base_url=ORIGIN).status_code, 404)
        response = client.get(f"/tasks{MANIFEST}", base_url=ORIGIN,
                              headers={"X-Forwarded-Host": "untrusted.test"})
        manifest = response.json
        self.assertEqual(manifest["auth"]["login_url"], f"{ORIGIN}/tasks/auth/login")
        self.assertEqual(manifest["context_check"]["url"], f"{ORIGIN}/tasks{ACTIONS}/context")
        for action in manifest["actions"]:
            name = action["name"]
            endpoint = action["endpoint"]
            url = urljoin(manifest["execution"]["base_url"], endpoint["path"])
            self.assertEqual(url, f"{ORIGIN}/tasks{ACTIONS}/{name}")
            data = {key: "fixture" for key, spec in action["parameters"].items() if spec["required"]}
            if endpoint["method"] == "GET":
                result = client.get(url, query_string=data)
            else:
                result = client.post(url, json=data)
            self.assertEqual(result.status_code, 200, name)
            self.assertEqual(self.calls[-1], (name, data, "/tasks"))

    def test_query_parameters_stay_text_and_validation_is_left_to_dispatch(self):
        data = {"state": "ready", "before": "cursor/+", "limit": "10"}
        result = self.get("my-queue", query_string=data)
        self.assertEqual(result.json, {"action": "my-queue", "parameters": data})
        self.assertEqual(result.headers["Cache-Control"], "no-store")
        self.assertEqual(self.calls[-1], ("my-queue", data, ""))
        result = self.get("task", query_string={"id": "T-0"})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.calls[-1], ("task", {"id": "T-0"}, ""))

    def test_post_preserves_json_strings_and_accepts_rafts_matching_id_mirror(self):
        data = {"id": "T-49", "transition": "assign-human", "note": "Choose a format",
                "on": "person", "options": '["SQLite", "JSON"]', "automation": "false"}
        for query in ({}, {"id": "T-49"}):
            with self.subTest(query=query):
                result = self.post("advance-task", query_string=query, json=data)
                self.assertEqual(result.status_code, 200)
                self.assertEqual(self.calls[-1], ("advance-task", data, ""))
        result = self.post("set-profile", json={"photo_base64": "aW1hZ2UtZml4dHVyZQ=="})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.calls[-1][1], {"photo_base64": "aW1hZ2UtZml4dHVyZQ=="})

    def test_link_reference_forwards_source_watch_objects(self):
        for watch in ({"event": "status", "status": "Done"}, {"remove": True}):
            data = {"id": "T-7", "label": "Issue", "url": "https://example.test/browse/ABC-1", "watch": watch}
            self.assertEqual(self.post("link-reference", json=data).status_code, 200)
            self.assertEqual(self.calls[-1], ("link-reference", data, ""))

    def test_human_request_key_is_specific_to_ordinary_activity(self):
        data = {"id": "T-49", "note": "The export was requested again.", "human_request": "session:42"}
        self.assertEqual(self.post("record-activity", json=data).status_code, 200)
        self.assertEqual(self.post("record-checkpoint", json=data).status_code, 400)
        self.assertEqual(self.calls, [("record-activity", data, "")])

    def test_post_forwards_response_outcomes_and_closure_evidence(self):
        for reference, disposition, note in (
            ("ask:12", "action", "Added the requested export."),
            ("decision:35", "handoff", "The release owner will verify the export."),
            ("feedback:78", "decline", "The existing export already includes that field."),
        ):
            with self.subTest(reference=reference):
                data = {"id": "T-49", "note": note, "response_ref": reference, "disposition": disposition}
                self.assertEqual(self.post("record-activity", json=data).status_code, 200)
                self.assertEqual(self.calls[-1], ("record-activity", data, ""))
        data = {"id": "T-49", "reason": "Duplicate of T-50.", "related": "T-50",
                "verified_by": "Compared the two export requests.", "remaining": "Avery owns T-50."}
        self.assertEqual(self.post("close-task", json=data).status_code, 200)
        self.assertEqual(self.calls[-1], ("close-task", data, ""))

    def test_invalid_methods_and_undeclared_actions_never_dispatch(self):
        self.assertEqual(self.get("create-task").status_code, 405)
        self.assertEqual(self.post("context", json={}).status_code, 405)
        result = self.client.head(f"{ACTIONS}/context", base_url=ORIGIN)
        self.assertEqual(result.status_code, 405)
        self.assertEqual(result.headers["Allow"], "GET")
        self.assertEqual(self.get("undeclared").status_code, 404)
        self.assertEqual(self.calls, [])

    def test_unknown_duplicate_and_missing_parameters_never_dispatch(self):
        for response, error in (
            (self.get("context", query_string={"actor": "spoof"}), "UNKNOWN_PARAMETER"),
            (self.get("task"), "MISSING_PARAMETER"),
            (self.get("task", query_string=[("id", "T-1"), ("id", "T-2")]), "INVALID_PARAMETERS"),
            (self.get("task", json={"id": "T-49"}), "INVALID_PARAMETERS"),
            (self.post("record-activity", json={"id": "T-1", "note": None}), "MISSING_PARAMETER"),
            (self.post("watch-task", json={"id": "T-1", "secret": "sensitive"}), "UNKNOWN_PARAMETER"),
            (self.post("advance-task", json=[], content_type="application/json"), "INVALID_PARAMETERS"),
            (self.post("create-task", data="{", content_type="application/json"), "INVALID_PARAMETERS"),
        ):
            with self.subTest(error=error):
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json["error"], error)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertNotIn("sensitive", response.get_data(as_text=True))
        result = self.post("create-task", data={"title": "title", "step": "first step"})
        self.assertEqual(result.status_code, 415)
        self.assertEqual(result.json["error"], "JSON_REQUIRED")
        self.assertEqual(self.calls, [])

    def test_post_refuses_mismatched_mirrors_and_non_mirror_query_parameters(self):
        for query, body in (
            ({"id": "T-2"}, {"id": "T-1"}),
            ({"id": "T-1"}, {}),
            ({"id": "T-1", "watch": "true"}, {"id": "T-1"}),
            ({"watch": "true"}, {"id": "T-1"}),
            ([("id", "T-1"), ("id", "T-1")], {"id": "T-1"}),
        ):
            with self.subTest(query=query):
                result = self.post("watch-task", query_string=query, json=body)
                self.assertEqual(result.status_code, 400)
                self.assertEqual(result.json["error"], "INVALID_PARAMETERS")
        self.assertEqual(self.calls, [])

    def test_manifest_rejects_insecure_or_ambiguous_configuration(self):
        for url in (
            "http://board.test/tasks", "https://fixture:secret@board.test/tasks",
            "https://board.test/tasks?token=value", "https://board.test/tasks#fragment",
            "https://board.test/tasks/../other", "https://board.test//other", "//board.test/tasks",
        ):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "Invalid public board URL"):
                register_actions(Flask(__name__), public_url=url, client_id=CLIENT_ID, dispatch=self.dispatch)
        with self.assertRaisesRegex(ValueError, "Invalid Raft client ID"):
            register_actions(Flask(__name__), public_url=ORIGIN, client_id="invalid client", dispatch=self.dispatch)


if __name__ == "__main__":
    unittest.main()
