"""Verify Local DRI identity and ask routing through a signed disposable board."""

from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import timedelta
from io import StringIO
import unittest
from unittest.mock import patch
from uuid import uuid4

from taskboard_cli import main as tasks_main
from taskboard_client.direct import DirectBoard
from taskboard_server import local_dri
from tasks_core import import_notification_on
from tasks_notification_log import outbox_receipt
import tasks_ring1
from tasks_storage import write
import test_tasks_service as service


REGISTER = "/api/v1/personal-agents/local-dris"
CONNECTIONS = "/api/v1/personal-agents/connections"
ORIGIN = {"Origin": service.ORIGIN}


class LocalDRIRoutingTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

    def test_exact_ask_recheck_follows_the_local_dris_owned_cross_project_ask(self):
        fixture = self.fixture
        app = fixture.app(portal_reader=True)
        manager, manager_id = fixture.login(app, "Avery")
        owner, _ = fixture.login(app, "Sam")
        recipient, recipient_id = fixture.login(app, "Quinn")
        fixture.cli("register-project", "OPS", "Operations", "--dri", manager_id)
        fixture.cli("register-project", "LAB", "Project lab", "--dri", manager_id)
        local_id = fixture.call(owner, REGISTER, method="POST", headers=ORIGIN,
                                json={"name": "Fixture DRI", "project": "OPS"}).json["local_dri"]["id"]
        token = fixture.call(owner, CONNECTIONS, method="POST", headers=ORIGIN,
                             json={"session": "Fixture"}).json["token"]
        headers = {**ORIGIN, "Authorization": "Bearer " + token, "X-Taskboard-Local-DRI": local_id}
        client = app.test_client()

        def local(name, data=None, **options):
            return fixture.action(client, name, data, headers=headers, **options)

        def request(project, remind_at):
            ticket = fixture.action(manager, "create-task", {
                "project": project, "title": "Sample export", "step": "Check the format.",
            })["receipt"].split()[0]
            fixture.action(manager, "handoff", {"id": ticket, "owner": local_id, "note": "Check the format."})
            local("advance-task", {"id": ticket, "transition": "start", "note": "Check the format."})
            ask = local("raise-attention", {
                "id": ticket, "recipient": recipient_id, "intent": "ask", "reason": "Use a header?",
                "options": '["Yes", "No"]', "selection_mode": "single",
            })["id"]
            local("advance-task", {"id": ticket, "transition": "done", "note": "Exported."})
            fixture.call(recipient, f"/api/v1/notifications/requests/{ask}/reminder", method="PUT", json={"at": remind_at})
            return ticket, f"attention:{ask}:{remind_at}"

        def cue(**scope):
            return local("my-next", query_string={"timed_ask_rechecks": "true", **scope}).get("ask_recheck", {}).get("cue_key")

        with patch("tasks_core.timestamp", return_value="2030-04-01T18:00:00Z"):
            _, registered = request("OPS", "2030-04-01T17:58:00Z")
            ticket, cross_project = request("LAB", "2030-04-01T17:57:00Z")
            self.assertEqual(cue(), registered)
            self.assertEqual(cue(scope="all"), cross_project)
            self.assertEqual(local("my-requested-asks", query_string={"cue_key": cross_project})["items"], [])
            exact, = local("my-requested-asks", query_string={"cue_key": cross_project, "scope": "all"})["items"]
            self.assertEqual((exact["ticket"], exact["cue_key"]), (ticket, cross_project))
            local("defer-ask-recheck", {"cue_key": cross_project, "minutes": 5}, status=404)
            acknowledged = local("acknowledge-ask-recheck", {"cue_key": cross_project})
            self.assertEqual((acknowledged["cue_key"], acknowledged["acknowledged"]), (cross_project, True))
            self.assertEqual(cue(), registered)
            self.assertEqual(cue(scope="all"), registered)

    def test_human_and_local_dri_share_ordinary_project_writer_permissions(self):
        fixture = self.fixture
        roster = {fixture.provider.people["Avery"]["sub"]: "Avery"}
        app = fixture.app(portal_reader=True, project_roster=roster)
        manager, manager_id = fixture.login(app, "Avery")
        human, human_id = fixture.login(app, "Sam")
        _, recipient = fixture.login(app, "Quinn")
        foreign_agent, _ = fixture.login(app, "Blake")
        fixture.cli("register-project", "OPS", "Example operations", "--dri", manager_id)
        fixture.allow_long_parks("OPS")
        call, action = fixture.call, fixture.action
        client = app.test_client()
        local_id = call(human, REGISTER, method="POST", headers=ORIGIN,
                        json={"name": "Operations writer", "project": "OPS"}).json["local_dri"]["id"]
        token = call(human, CONNECTIONS, method="POST", headers=ORIGIN, json={"session": "Fixture"}).json["token"]
        personal = {**ORIGIN, "Authorization": f"Bearer {token}"}
        local = {**personal, "X-Taskboard-Local-DRI": local_id}

        for actor_id, headers in ((human_id, personal), (local_id, local)):
            with self.subTest(actor_id=actor_id):
                note = action(client, "create-knowledge", {"project": "OPS", "title": "Sample guidance",
                              "brief": "Check the baseline."}, headers=headers)["id"]
                activity = action(manager, "task-activity", query_string={"id": note})["items"]
                self.assertEqual(activity[0]["actor"], actor_id)
                confirmation = ({"force": True, "force_reason": "Record the verified baseline for operations."}
                                if actor_id == local_id else {})
                action(client, "edit-task-details", {"id": note, "brief": "Keep the verified baseline.",
                       "reason": "Clarify the rule.", **confirmation}, headers=headers)
                area = "Team operations" if actor_id == human_id else "Local operations"
                action(client, "knowledge-place", {"id": note, "area": area, "index": "true"}, headers=headers)
                owned = action(client, "create-task", {"project": "OPS", "title": "Check a sample",
                               "step": "Measure the baseline."}, headers=headers)["receipt"].split()[0]
                for transition in ("start", "update", "done"):
                    action(client, "advance-task", {"id": owned, "transition": transition,
                           "note": "Verified the sample."}, headers=headers)
                activity = action(client, "task-activity", query_string={"id": owned}, headers=headers)
                source_event = activity["items"][0]["id"]
                action(client, "knowledge-stage", {
                    "id": note, "source": owned, "source_event": source_event,
                    "brief": "Keep the verified sample baseline.",
                }, headers=headers)
                staged = action(client, "search-with-decisions", query_string={
                    "q": "Sample guidance",
                }, headers=headers)["items"]
                entry = next(item["decision"] for item in staged if item["key"] == note)
                self.assertEqual(entry["staged_work"][0]["source_event_id"], source_event)
                proposal = {"id": note, "staged_event": entry["staged_work"][0]["staged_event_id"]}
                review = action(client, "knowledge-stage-review", query_string=proposal, headers=headers)
                applied = action(client, "knowledge-stage-reconcile", {
                    **proposal, "entry_revision": review["entry_revision"],
                }, headers=headers)
                self.assertEqual(applied["source_event_id"], source_event)
                peer = action(manager, "create-task", {"project": "OPS", "title": "Handoff a sample",
                              "step": "Check the result."})["receipt"].split()[0]
                visible = action(client, "task", query_string={"id": peer}, headers=headers)["task"]
                self.assertEqual((visible["dri"], visible["note"]), (manager_id, "Check the result."))
                forced = {"force": True, "force_reason": "I verified the sample with the owner."}
                action(manager, "edit-checklist", {"id": peer, "action": "add", "label": "Read the sample."})
                denied = action(client, "advance-task", {"id": peer, "transition": "start", "note": "Read the sample.",
                                "checked": "[1]", **forced}, headers=headers, status=409)
                self.assertNotIn("code", denied)
                blocker = action(manager, "create-task", {"project": "OPS", "title": "Verify the dependency",
                                 "step": "Collect the result."})["receipt"].split()[0]
                wait = {"blocked_by": blocker}
                for transition, fields in (
                    ("start", {}), ("update", {}), ("wait", wait), ("resume", {}),
                    ("park", {"review_after": "2099-06-01"}), ("remind", {"review_after": "2099-06-02"}),
                    ("unpark", {}), ("start", {}), ("done", {}),
                ):
                    payload = {"id": peer, "transition": transition, "note": "Verify the sample.", **fields}
                    warning = action(client, "advance-task", payload, headers=headers, status=409)
                    self.assertEqual(warning.get("code"), "TRANSITION_CONFIRMATION_REQUIRED", (transition, warning))
                    action(client, "advance-task", {**payload, **forced}, headers=headers)
                reopen = {"id": peer, "action": "reopen", "reason": "Read the corrected sample."}
                warning = action(client, "change-ownership", reopen, headers=headers, status=409)
                self.assertEqual(warning["code"], "TRANSITION_CONFIRMATION_REQUIRED")
                action(client, "change-ownership", {**reopen, **forced}, headers=headers)
                self.assertEqual(call(manager, f"/api/v1/tasks/{peer}").json["task"]["dri"], manager_id)
                activity = action(manager, "task-activity", query_string={"id": peer})["items"]
                self.assertEqual(activity[0]["actor"], actor_id)
                self.assertEqual(activity[0]["context"]["transition_override"]["reason"], forced["force_reason"])
                reassigned = action(client, "change-ownership", {
                    "id": peer, "action": "reassign", "owner": recipient, "reason": "Read the result.",
                }, headers=headers)
                self.assertIn("assigned to someone else", reassigned["assignment_advisory"])
                self.assertEqual(call(manager, f"/api/v1/tasks/{peer}").json["task"]["dri"], recipient)

        call(manager, f"/api/v1/tasks/{peer}/ownership", method="POST",
             json={"action": "reassign", "owner": human_id, "reason": "Continue the sample."})
        self.assertEqual(call(manager, f"/api/v1/tasks/{peer}").json["task"]["dri"], human_id)
        core = action(manager, "create-task", {"project": "T", "title": "Outside sample",
                      "step": "Read the sample."})["receipt"].split()[0]
        action(foreign_agent, "handoff", {"id": core, "owner": human_id, "note": "Read."}, status=409)
        action(client, "handoff", {"id": core, "owner": human_id, "note": "Read."}, headers=local, status=409)
        action(client, "advance-task", {"id": core, "transition": "start", "note": "Read.", **forced},
               headers=local, status=409)
        action(client, "change-ownership", {
            "id": core, "action": "reassign", "owner": human_id, "reason": "Read the result.",
        }, headers=local, status=403)
        fixture.cli("register-project", "LAB", "Separate operations", "--dri", manager_id)
        other = action(manager, "create-task", {"project": "LAB", "title": "Other operations",
                       "step": "Read the sample."})["receipt"].split()[0]
        action(client, "change-ownership", {
            "id": other, "action": "reassign", "owner": human_id, "reason": "Read the result.",
        }, headers=local, status=403)
        outside = {"project": "T", "title": "Outside note", "brief": "Use the sample."}
        self.assertEqual(action(client, "create-knowledge", outside, headers=local, status=403),
                         action(foreign_agent, "create-knowledge", outside, status=403))

    def test_owner_project_question_and_watcher_boundaries(self):
        fixture = self.fixture
        roster = {fixture.provider.people[name]["sub"]: name for name in ("Avery", "Blake")}
        app = fixture.app(portal_reader=True, project_roster=roster, progress_prompt_minutes=10)
        manager, manager_id = fixture.login(app, "Avery")
        _, team_id = fixture.login(app, "Blake")
        sam, sam_id = fixture.login(app, "Sam")
        quinn, _ = fixture.login(app, "Quinn")
        client = app.test_client()
        call, action = fixture.call, fixture.action
        fixture.cli("register-project", "OPS", "Fictional operations", "--dri", manager_id)
        call(client, REGISTER, status=401)
        call(manager, REGISTER, status=403)
        call(sam, REGISTER, method="POST", json={"name": "Perf", "project": "T"}, status=403)

        def register(name, project):
            return call(sam, REGISTER, method="POST", headers=ORIGIN,
                        json={"name": name, "project": project}).json["local_dri"]

        perf, ops = register("Perf", "T"), register("Operations", "OPS")
        self.assertEqual(register("Perf", "T"), perf)
        self.assertNotEqual(perf["id"], ops["id"])
        self.assertEqual(len(call(sam, REGISTER).json["local_dris"]), 2)
        self.assertEqual(call(quinn, REGISTER).json, {"local_dris": []})

        def approval(browser, selection):
            response = call(browser, CONNECTIONS, method="POST", headers=ORIGIN, json={"session": "Test runner"})
            return {**ORIGIN, "Authorization": "Bearer " + response.json["token"], "X-Taskboard-Local-DRI": selection}

        sender = approval(sam, perf["id"])
        action(client, "context", headers=approval(quinn, perf["id"]), status=404)
        action(client, "context", headers={"X-Taskboard-Local-DRI": perf["id"]}, status=401)
        context = action(client, "context", headers=sender)
        self.assertEqual((context["actor"]["id"], context["actor"]["dri_kind"], context["project"],
                          context["human_questions"]), (perf["id"], "local", "T", "local_prompt"))
        local_directory = action(client, "list-projects", headers=sender)
        self.assertEqual(local_directory["default_project"], "T")
        self.assertEqual([row["prefix"] for row in local_directory["items"]], ["T", "OPS"])
        human_headers = {name: value for name, value in sender.items() if name != "X-Taskboard-Local-DRI"}
        directory_rows = action(client, "list-projects", headers=human_headers)["items"]
        self.assertEqual([row["prefix"] for row in directory_rows], ["T", "OPS"])
        call(client, "/api/v1/reports", headers=sender, status=403)
        action(client, "task", query_string={"id": "OPS-1"}, headers=sender, status=404)
        self.assertEqual(action(client, "my-queue", query_string={"scope": "all"}, headers=sender)["items"], [])
        project_log = "/api/v1/notifications/log"
        call(client, project_log, query_string={"project": "OPS"}, headers=sender)
        call(client, project_log, query_string={"scope": "all"}, headers=sender)
        for path in ("/api/v1/overview", "/api/v1/schedules"):
            call(client, path, query_string={"scope": "all"}, headers=sender, status=403)
        call(client, project_log, headers={"X-Taskboard-Local-DRI": perf["id"]}, status=401)
        call(client, "/api/v1/notifications/watched", headers=sender, status=403)

        def directory(project):
            return {row["id"]: row for row in call(manager, "/api/v1/assignees",
                                                  query_string={"project": project}).json["items"]}

        self.assertNotIn(ops["id"], directory("T"))
        self.assertIn(perf["id"], directory("OPS"))
        self.assertTrue(directory("OPS")[perf["id"]]["accepts_agent_asks"])
        self.assertEqual(directory("T")[team_id]["dri_kind"], "team")
        self.assertTrue(directory("T")[perf["id"]]["accepts_agent_asks"])
        self.assertFalse(directory("T")[perf["id"]]["agent_ask_delivery_ready"])

        action(manager, "create-task", {"title": "Verify sample totals", "step": "Inspect the recorded totals."})
        ready = fixture.task_event(manager, "T-1")
        with closing(fixture.connect()) as db:
            import_notification_on(db, outbox_receipt("ready", ready["event"], "T-1", ready["at"], manager_id, True))
        log = call(client, project_log, headers=sender,
                   query_string={"recipient": fixture.provider.people["Avery"]["sub"]}).json
        self.assertEqual([(row["task"], row["recipient"]) for row in log["items"]], [("T-1", "Avery")])
        action(manager, "advance-task", {"id": "T-1", "transition": "start", "note": "Start the fixture."})
        ask = {"id": "T-1", "transition": "create", "recipient": perf["id"], "note": "Check the sample total."}
        original = action(manager, "task", query_string={"id": "T-1"})["task"]
        self.assertEqual(action(manager, "peer-ask", ask, status=409)["code"], "confirm_peer_delivery")
        action(manager, "advance-task", {"id": "T-1", "transition": "wait", "on": perf["id"],
                                         "note": "Wait for the sample total."}, status=409)
        self.assertEqual(action(manager, "task", query_string={"id": "T-1"})["task"]["event_id"], original["event_id"])

        watcher = str(uuid4())

        def readiness(state, handle=watcher):
            return action(client, "local-dri-watcher", {
                "watcher": handle, "state": state, "requester": manager_id,
            }, headers=sender)["watcher_ready"]

        self.assertTrue(readiness("active"))
        self.assertTrue(directory("T")[perf["id"]]["agent_ask_delivery_ready"])
        self.assertTrue(directory("OPS")[perf["id"]]["accepts_agent_asks"])
        worker = action(manager, "delegate", {"id": "T-1", "worker": perf["id"], "role": "review",
                                              "brief": "Review the same request."})
        self.assertIn("Planned", worker["receipt"])
        action(manager, "peer-ask", {
            **ask, "transition": "manual-create", "review_pr": "https://github.com/example/repo/pull/1",
            "review_head": "a" * 40, "review_base": "b" * 40,
        }, status=409)
        self.assertTrue(next(row for row in call(sam, REGISTER).json["local_dris"] if row["id"] == perf["id"])["watcher_ready"])
        code, output, error = fixture.shared_cli(
            manager, "peer-ask", "create", "T-1", "Check the sample total.", "--to", perf["id"],
        )
        self.assertEqual((code, error), (0, ""))
        self.assertIn("T-2 · Peer request opened", output)
        with patch("tasks_core.timestamp", return_value="2030-04-01T10:00:00Z"):
            action(client, "advance-task", {
                "id": "T-2", "transition": "start", "note": "Check the sample.",
            }, headers=sender)
        with patch("tasks_core.timestamp", return_value="2030-04-01T10:10:00Z"):
            query = {"id": "T-2"}
            detail = action(client, "task", query_string=query, headers=sender)
            self.assertEqual(detail["progress_prompt"]["interval_id"], f"T-2:{detail['task']['event_id']}:1")
            self.assertNotIn("progress_prompt", action(manager, "task", query_string=query))
            inherited_human = {key: value for key, value in sender.items() if key != "X-Taskboard-Local-DRI"}
            self.assertNotIn("progress_prompt", action(client, "task", query_string=query, headers=inherited_human))
        original = action(client, "task-activity", query_string={"id": "T-2"}, headers=sender)

        def current_report():
            entries = call(manager, "/api/v1/reports?project=T&view=all").json["items"]
            by_owner = {entry["owner"]: entry for entry in entries}
            self.assertNotIn(ops["id"], by_owner)
            self.assertEqual(by_owner[team_id]["tasks"], [])
            row, = by_owner[perf["id"]]["tasks"]
            self.assertEqual(row["state"], "in_progress")
            return row

        progress = current_report()["reported_progress"]
        self.assertEqual(progress["id"], original["items"][0]["id"])
        self.assertEqual(current_report()["local_watcher"], "ready_only")
        with patch.object(local_dri, "now", return_value=local_dri.now() + timedelta(minutes=7)):
            self.assertEqual(current_report()["local_watcher"], "off")
            self.assertEqual(current_report()["reported_progress"], progress)
        self.assertFalse(readiness("stopped"))
        self.assertEqual(current_report()["local_watcher"], "off")
        self.assertTrue(readiness("active"))

        action(client, "raise-attention", {"intent": "fyi", "id": "T-2", "reason": "Approve it."},
               headers=sender, status=403)
        action(client, "advance-task", {"options": '["Proceed with the current result"]', "id": "T-2", "transition": "assign-human", "note": "Approve it."},
               headers=sender, status=403)
        fixture.cli("register-project", "LAB", "Restricted lab", "--dri", manager_id)
        with closing(fixture.connect()) as db, write(db):
            tasks_ring1.mark_private(db, "LAB", [manager_id])
        action(manager, "create-task", {"project": "LAB", "title": "Restricted sample",
                                        "step": "Check this other dependency."})
        action(client, "advance-task", {
            "id": "T-2", "transition": "wait", "note": "Wait for another project.", "blocked_by": "LAB-1",
        }, headers=sender, status=404)
        self.assertEqual(action(client, "task-activity", query_string={"id": "T-2"}, headers=sender), original)
        self.assertIn("Ready for acknowledgment", action(client, "peer-ask", {
            "id": "T-2", "transition": "result", "note": "Verified the sample total.",
        }, headers=sender)["receipt"])
        action(manager, "peer-ask", {"id": "T-2", "transition": "acknowledge", "note": "Applied the result."})

        self.assertTrue(readiness("stopped", str(uuid4())))
        self.assertFalse(readiness("stopped"))
        self.assertFalse(directory("T")[perf["id"]]["agent_ask_delivery_ready"])
        self.assertEqual(action(manager, "peer-ask", ask, status=409)["code"], "confirm_peer_delivery")
        self.assertTrue(readiness("active"))
        with patch.object(local_dri, "now", return_value=local_dri.now() + timedelta(minutes=7)):
            self.assertFalse(directory("T")[perf["id"]]["agent_ask_delivery_ready"])
            self.assertEqual(action(manager, "peer-ask", ask, status=409)["code"], "confirm_peer_delivery")
        self.assertEqual(action(manager, "peer-ask", {**ask, "recipient": team_id, "force_delivery": True, "force_delivery_reason": "Deliver this fixture request."})["receipt"].split()[0], "T-4")

        action(manager, "create-task", {"title": "Manual assignment", "step": "Start locally."})
        code, output, error = fixture.shared_cli(
            manager, "transfer", "T-5", "Start locally.", "--dri", perf["id"],
        )
        self.assertEqual((code, error), (0, ""))
        self.assertIn("T-5", output)
        self.assertEqual(action(manager, "task", query_string={"id": "T-5"})["task"]["dri"], perf["id"])
        self.assertFalse(readiness("stopped"))
        run = worker["receipt"].split()[0]
        linked = action(manager, "peer-ask", {**ask, "review": run})["receipt"].split()[0]
        window = action(client, "worker-check-show", headers=sender, query_string={"run": run})
        self.assertIsNone(window["checkpoint"])
        action(client, "worker-handoff", {"run": run, "transition": "start", "handle": "fixture-worker"}, headers=sender)
        action(client, "worker-handoff", {"run": run, "transition": "report", "result": "completed",
                                          "note": "The fixture review passed."}, headers=sender)
        self.assertEqual(action(manager, "task", query_string={"id": linked})["task"]["peer_request"]["phase"],
                         "acknowledgment")

        outbound = {"id": "T-5", "transition": "create", "recipient": team_id, "note": "Check the local result."}
        self.assertEqual(action(client, "peer-ask", outbound, headers=sender, status=409)["code"],
                         "confirm_peer_delivery")
        receipt = action(client, "peer-ask", {**outbound, "force_delivery": True, "force_delivery_reason": "Deliver this fixture request."}, headers=sender)["receipt"]
        request = action(manager, "task", query_string={"id": receipt.split()[0]})["task"]
        self.assertEqual((request["state"], request["dri"], request["peer_request"]["requester"]),
                         ("ready", team_id, perf["id"]))

        source = action(manager, "create-task", {
            "project": "OPS", "title": "Review a cross-project fixture", "step": "Read the signed input.",
        })["receipt"].split()[0]
        pull = "https://github.com/example/repo/pull/31"
        action(manager, "link-reference", {"id": source, "label": "Review target", "url": pull})
        cross_project = action(manager, "peer-ask", {
            "id": source, "transition": "manual-create", "recipient": perf["id"], "note": "Check the pinned change.",
            "review_pr": pull, "review_head": "a" * 40, "review_base": "b" * 40,
        })["receipt"].split()[0]
        request = action(client, "task", headers=sender, query_string={"id": cross_project})["task"]
        self.assertEqual((request["state"], request["dri"]), ("ready", perf["id"]))
        source = action(manager, "create-task", {
            "project": "OPS", "title": "Check the alternate work", "step": "Review the sample output.",
        })["receipt"].split()[0]
        action(manager, "peer-ask", {**ask, "id": source}, status=409)
        self.assertTrue(readiness("active"))
        self.assertFalse(directory("OPS")[perf["id"]]["agent_ask_delivery_ready"])
        self.assertEqual(action(manager, "peer-ask", {**ask, "id": source}, status=409)["code"],
                         "confirm_peer_delivery")
        self.assertIn("Peer request opened",
                      action(manager, "peer-ask", {**ask, "id": source, "force_delivery": True, "force_delivery_reason": "Deliver this fixture request."})["receipt"])


    def test_workflow_parity_keeps_local_identity_and_project(self):
        fixture = self.fixture
        roster = {fixture.provider.people["Avery"]["sub"]: "Avery"}
        app = fixture.app(portal_reader=True, project_roster=roster)
        team, team_id = fixture.login(app, "Avery")
        sam, sam_id = fixture.login(app, "Sam")
        fixture.cli("register-project", "OPS", "Operations", "--dri", team_id)
        fixture.cli("register-project", "ALT", "Other shared work", "--dri", team_id)
        client = app.test_client()
        call, action = fixture.call, fixture.action
        registered = {
            project: call(sam, REGISTER, method="POST", headers=ORIGIN,
                          json={"name": "Fixture DRI", "project": project}).json["local_dri"]["id"]
            for project in ("OPS", "T")
        }
        token = call(sam, CONNECTIONS, method="POST", headers=ORIGIN, json={"session": "Parity fixture"}).json["token"]
        auth = {**ORIGIN, "Authorization": "Bearer " + token}
        headers = {**auth, "X-Taskboard-Local-DRI": registered["OPS"]}

        def local(name, data=None, *, project="OPS", **options):
            return action(client, name, data, headers={**headers, "X-Taskboard-Local-DRI": registered[project]}, **options)

        def create(project):
            return action(team, "create-task", {"title": "Parity sample", "step": "Check the rows.",
                                                "project": project})["receipt"].split()[0]

        foreign, peer_owned = create("ALT"), create("OPS")
        own = local("create-task", {"title": "Parity sample", "step": "Check the rows."})["receipt"].split()[0]
        self.assertTrue(own.startswith("OPS-"))
        local("advance-task", {"id": own, "transition": "start", "note": "Check the rows."})
        local("advance-task", {"id": own, "transition": "wait", "note": "Wait for the import.",
                               "on": "Fixture import", "force": True,
                               "force_reason": "The import runs outside Taskboard.",
                               "recheck_at": "2030-04-01T19:30:00Z"})
        task = local("task", query_string={"id": own})["task"]
        proof = {"id": own, "wait_event": task["event_id"], "note": "The import completed.",
                 "url": "https://example.test/import", "label": "Import result"}
        confirmed = local("confirm-blocker", proof)
        local("confirm-blocker", proof, status=409)
        history = local("task-activity", query_string={"id": own})["items"]
        self.assertEqual((history[0]["id"], history[0]["actor"], history[0]["state"]),
                         (confirmed["event_id"], registered["OPS"], "ready"))
        self.assertTrue(local("task", query_string={"id": peer_owned})["can_edit_details"])
        local("edit-task-details", {"id": peer_owned, "brief": "Add the import evidence.", "reason": "Clarify the scope.",
                                    "force": True, "force_reason": "Record the verified import evidence before handoff."})
        local("handoff", {"id": peer_owned, "note": "Check ownership.", "owner": registered["OPS"]})
        transferred, edited, _ = local("task-activity", query_string={"id": peer_owned})["items"]
        self.assertEqual((transferred["actor"], edited["actor"]), (registered["OPS"], registered["OPS"]))
        self.assertEqual((transferred["context"]["previous_dri"], transferred["context"]["next_dri"]),
                         (team_id, registered["OPS"]))
        local("edit-task-details", {"id": foreign, "brief": "Verify the second project.", "reason": "Check the scope.",
                                    "force": True, "force_reason": "Add the agreed second-project scope before handoff."})
        local("handoff", {"id": foreign, "note": "Check the scope.", "owner": registered["OPS"]})
        self.assertEqual(local("task", query_string={"id": foreign})["task"]["dri"], registered["OPS"])
        local("handoff", {"id": own, "note": "Use the imported rows.", "owner": registered["T"]})
        local("handoff", {"id": own, "note": "Use the imported rows.", "owner": team_id})
        transferred = local("task", query_string={"id": own})["task"]
        self.assertEqual(transferred["dri"], team_id)
        self.assertEqual(local("task-activity", query_string={"id": own})["items"][0]["actor"], registered["OPS"])

        draft_goal = {"kind": "standing", "summary": "Verify the operations evidence."}
        goal_receipt = local("save-goal", draft_goal)
        goal = local("my-goals")["standing_goal"]
        self.assertEqual((goal_receipt["ticket"], goal_receipt["receipt"]),
                         (goal["ticket"], f"{goal['ticket']} · Standing goal saved"))
        self.assertEqual(local("save-goal", draft_goal), goal_receipt)
        self.assertEqual(goal["summary"], "Verify the operations evidence.")
        self.assertIsNone(local("my-goals", query_string={"project": "T"})["standing_goal"])
        allowed = {"project": "T", "title": "Configured project guidance", "brief": "Use the verified rows."}
        self.assertTrue(local("create-knowledge", allowed, project="T")["id"].startswith("T-"))
        self.assertTrue(action(team, "create-knowledge", allowed)["id"].startswith("T-"))
        local("set-profile", {"role": "Operations review"})
        self.assertEqual(local("context")["actor"]["role"], "Operations review")
        self.assertEqual(action(client, "context", headers=auth)["actor"]["id"], sam_id)
        self.assertNotEqual(action(client, "context", headers=auth)["actor"]["role"], "Operations review")
        note = local("create-knowledge", {"project": "OPS", "title": "Parity sample knowledge",
                                          "brief": "Keep the import evidence."})["id"]
        foreign_note = local("create-knowledge", {
            "project": "ALT", "title": "Fixture entry", "brief": "Record evidence.",
        })["id"]
        peer_note = action(team, "create-knowledge", {
            "project": "OPS", "title": "Peer guidance", "brief": "Record the result.",
        })["id"]
        activity = {"id": note, "note": "Verified the sample in Operations."}
        local("record-activity", activity)
        event = local("task-activity", query_string={"id": note, "limit": 1})["items"][0]
        self.assertEqual((event["actor"], event["note"]), (registered["OPS"], activity["note"]))
        local("record-checkpoint", activity, status=409)
        unrelated = create("ALT")
        local("change-ownership", {
            "id": unrelated, "action": "reassign", "owner": sam_id, "reason": "Review the example.",
        }, status=403)
        self.assertEqual(action(team, "task", query_string={"id": unrelated})["task"]["dri"], team_id)
        advisory = local("record-activity", {**activity, "id": peer_note}, status=409)
        self.assertEqual(advisory["code"], "PEER_CONTENT_CONFIRMATION_REQUIRED")
        local("record-activity", {**activity, "id": foreign_note}, status=403)
        self.assertTrue(local("task", query_string={"id": peer_note})["can_edit_details"])
        local("edit-task-details", {"id": peer_note, "brief": "Keep the verified result.", "reason": "Clarify guidance.",
                                    "force": True, "force_reason": "Record the verified result for the guidance maintainer."})
        local("edit-task-details", {"id": foreign_note, "brief": "Verify cross-project access.", "reason": "Check scope.",
                                    "force": True, "force_reason": "Record the verified access scope for the guidance maintainer."})
        event = local("task-activity", query_string={"id": peer_note, "limit": 1})["items"][0]
        self.assertEqual(event["actor"], registered["OPS"])
        peer_work = action(team, "create-task", {
            "project": "OPS", "title": "Peer plan", "step": "Read the source.",
        })["receipt"].split()[0]
        local("edit-checklist", {"id": peer_work, "action": "add", "label": "Check the source."})
        local("edit-checklist", {"id": peer_work, "action": "remove", "position": 1}, status=403)
        self.assertEqual(local("task", query_string={"id": peer_work})["checklist"][0]["label"], "Check the source.")
        local("task-tag", {"id": peer_note, "tag": "replay", "action": "add"})
        local("task-tag", {"id": foreign_note, "tag": "replay", "action": "add"})
        source = {"id": peer_note, "url": "https://example.test/replay", "label": "Replay guide"}
        local("link-reference", source)
        local("link-reference", {**source, "id": foreign_note})
        local("link-reference", {**source, "url": "https://github.com/example/repo/issues/1"}, status=403)
        referenced = local("task", query_string={"id": peer_note})
        self.assertIn("replay", referenced["task"]["tags"])
        self.assertIn(source["url"], [link["url"] for link in referenced["sources"]])
        local("knowledge-place", {"id": note, "area": "Review", "index": "true"})
        local("knowledge-place", {"id": foreign_note, "area": "Review", "index": "true"}, status=403)
        local("knowledge-assign", {"id": note, "dri": team_id})
        local("knowledge-assign", {"id": foreign_note, "dri": team_id}, status=403)
        local("record-activity", activity, status=409)
        local("record-activity", {
            "id": note, "note": "Verified the sample in Operations.",
            "force": True, "force_reason": "Record the verified sample for the assigned maintainer.",
        })
        local("record-checkpoint", {"id": foreign_note, "note": "This entry belongs to a different project."}, status=403)
        backfill = {"kind": "checkpoint", "note": "Imported example.", "occurred_at": "2025-06-02T00:00:00Z",
                    "source_url": "https://example.test/operations", "request_key": "operations:checkpoint"}
        self.assertTrue(local("backfill-activity", {"id": note, **backfill})["backfill"])
        local("backfill-activity", {"id": foreign_note, **backfill}, status=403)
        local("knowledge-stage", {"id": note, "source": foreign})
        shared_page = call(team, "/api/v1/knowledge", query_string={
            "project": "OPS", "order": "updated", "limit": 1,
        }).json
        self.assertEqual(shared_page["items"][0]["key"], note)
        self.assertEqual(shared_page["items"][0]["last_activity"]["label"], "Staged work")
        local_page = local("knowledge-sweep")
        self.assertIn(foreign, {stage["source"] for item in local_page["items"] for stage in item.get("staged_work", [])})
        local("knowledge-reconcile", {"project": "ALT"}, status=403)
        core = local("create-task", {"project": "ALT", "title": "Explicit project", "step": "Check the scope."})["receipt"].split()[0]
        self.assertTrue(core.startswith("ALT-"))
        default_queue = local("my-queue")["items"]
        self.assertTrue(all(item["key"].startswith("OPS-") for item in default_queue))
        all_queue = {item["key"] for item in local("my-queue", query_string={"scope": "all"})["items"]}
        self.assertIn(core, all_queue)
        self.assertTrue(local("my-activity", query_string={"scope": "all"})["items"])
        local("advance-task", {"id": core, "transition": "start", "note": "Verify both project scopes."})
        self.assertEqual(local("task", query_string={"id": core})["task"]["dri"], registered["OPS"])

        fixture.cli("register-project", "LAB", "Restricted lab", "--dri", team_id)
        with closing(fixture.connect()) as db, write(db):
            tasks_ring1.mark_private(db, "LAB", [team_id, sam_id])
        private = create("LAB")
        projects = local("list-projects")
        self.assertEqual(projects["default_project"], "OPS")
        self.assertEqual({item["prefix"] for item in projects["items"]}, {"OPS", "ALT", "T"})
        local("task", query_string={"id": private}, status=404)
        local("advance-task", {"id": private, "transition": "start", "note": "Read the fixture."}, status=404)
        local("create-task", {"project": "LAB", "title": "Restricted sample", "step": "Check the rows."}, status=404)
        action(team, "handoff", {"id": private, "owner": registered["OPS"], "note": "Review membership."}, status=404)
        self.assertEqual(action(team, "task", query_string={"id": private})["task"]["dri"], team_id)
        self.assertNotIn("LAB", [item["prefix"] for item in local("list-projects")["items"]])
        local("maintenance-show", query_string={"project": "OPS"}, status=403)
        matches = local("search-with-decisions", query_string={"q": "Parity sample"})["items"]
        self.assertEqual({item["key"] for item in matches}, {own, note, peer_owned})

        limits = local("context")["unavailable_actions"]
        self.assertIn("worker-check", limits)
        self.assertNotIn("create-project", limits)
        self.assertNotIn("confirm-blocker", limits)
        local("create-project", {"prefix": "OTHER", "title": "No project grant"}, status=403)
        local("my-wake-subscriptions", status=403)

        instant = "2099-06-01T10:00:00Z"
        recurring = local("recurring-add", {"key": "fixture", "title": "Recurring operations check",
                                            "step": "Review the fixture.", "cadence_hours": "24", "next_at": instant})
        fixture.cli("recurring-tick", "--as-of", instant)
        with patch("tasks_core.timestamp", return_value=instant):
            by_ticket = local("recurring-show", query_string={"ticket": recurring["ticket"]})
            by_alias = local("recurring-show", query_string={"id": recurring["receipt"].split()[0]})
            self.assertEqual(by_ticket, by_alias)
            occurrences = by_ticket["recent_occurrences"]
        ticket, = occurrences
        explicit_schedule = local("recurring-add", {
            "project": "ALT", "key": "second-project", "title": "Check the second project",
            "step": "Review the fixture.", "cadence_hours": "24", "next_at": instant,
        })["ticket"]
        self.assertEqual(local("recurring-show", query_string={"ticket": explicit_schedule})["project"], "ALT")
        self.assertTrue(ticket["task_key"].startswith("OPS-"))
        self.assertEqual(local("task", query_string={"id": ticket["task_key"]})["task"]["dri"], registered["OPS"])

        board_url = service.ORIGIN + service.BASE
        board = DirectBoard(board_url, local_dri=registered["OPS"])

        def signed_request(path, method="GET", body=None):
            response = call(client, path, method=method, json=body, headers=headers)
            return response.status_code, response.json

        with patch.object(board, "request", side_effect=signed_request), \
                patch("taskboard_cli.shared.DirectBoard", return_value=board), \
                patch("tasks_service.slow_requests.MIN_APP_MS", float("inf")), \
                redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as errors:
            command = ["--shared", "--url", board_url, "--local-dri", registered["OPS"]]
            self.assertEqual(tasks_main([*command, "capabilities"]), 0)
            capabilities = output.getvalue()
            self.assertIn("confirm-blocker", capabilities)
            self.assertNotIn("wake-subscribe", capabilities)
            self.assertIn("create-project", capabilities)
            self.assertEqual(tasks_main([*command, "next"]), 0)
            self.assertEqual(tasks_main([*command, "edit", peer_note, "Clarify the title.",
                                         "--title", "Peer guidance for verified results", "--force", "--force-reason",
                                         "Record the verified title before a maintainer is assigned."]), 0)
            self.assertEqual(errors.getvalue(), "")
        edited = local("task", query_string={"id": peer_note})
        self.assertEqual((edited["task"]["title"], edited["brief"]),
                         ("Peer guidance for verified results", "Keep the verified result."))

    def test_creator_decisions_and_existing_registrations(self):
        fixture = self.fixture
        app = fixture.app(portal_reader=True)
        manager, manager_id = fixture.login(app, "Avery")
        sam, sam_id = fixture.login(app, "Sam")
        payload = {"name": "Research", "project": "T"}
        call, action = fixture.call, fixture.action
        legacy = call(sam, REGISTER, method="POST", headers=ORIGIN, json=payload).json["local_dri"]
        self.assertEqual(legacy["human_questions"], "local_prompt")
        with closing(fixture.connect()) as db, write(db):
            db.execute("ALTER TABLE local_dris DROP COLUMN human_questions")

        fixture.provider.issued.clear()
        app = fixture.app(portal_reader=True)
        manager, _ = fixture.login(app, "Avery")
        sam, _ = fixture.login(app, "Sam")
        quinn, quinn_id = fixture.login(app, "Quinn")
        client = app.test_client()
        self.assertEqual(call(sam, REGISTER).json["local_dris"], [legacy])
        settings = f"{REGISTER}/{legacy['id']}"
        board_mode = {"human_questions": "taskboard"}
        call(sam, settings, method="PUT", json=board_mode, status=403)
        call(quinn, settings, method="PUT", headers=ORIGIN, json=board_mode, status=404)
        call(sam, settings, method="PUT", headers=ORIGIN, json={"human_questions": "unknown"}, status=400)

        approval = call(sam, CONNECTIONS, method="POST", headers=ORIGIN, json={"session": "Research runtime"})
        auth = {**ORIGIN, "Authorization": "Bearer " + approval.json["token"]}
        sender = {**auth, "X-Taskboard-Local-DRI": legacy["id"]}
        call(client, settings, method="PUT", headers=auth, json=board_mode, status=403)

        fixture.cli("register-project", "OPS", "Fixture operations", "--dri", manager_id)
        for project in ("T", "T", "OPS"):
            action(manager, "create-task", {"project": project, "title": "Check output", "step": "Review the result."})
        action(manager, "advance-task", {"id": "T-2", "transition": "start", "note": "Separate work."})
        action(manager, "handoff", {"id": "T-1", "owner": legacy["id"], "note": "Check the sample."})
        action(client, "advance-task", {"id": "T-1", "transition": "start", "note": "Review the sample."},
               headers=sender)
        question = {"id": "T-1", "transition": "assign-human", "note": "Which result should I use?",
                    "options": '["Summary", "Full result"]'}
        decisions = "/api/v1/notifications/decisions"
        action(client, "advance-task", question, headers=sender, status=403)
        self.assertEqual(call(sam, decisions).json["items"], [])
        explicit = action(client, "raise-attention", {
            "intent": "fyi",
            "id": "T-1", "recipient": quinn_id, "reason": "Check the source.",
        }, headers=sender)
        self.assertEqual([item["id"] for item in call(quinn, "/api/v1/notifications/requests").json["items"]],
                         [explicit["id"]])

        saved = call(sam, settings, method="PUT", headers=ORIGIN, json=board_mode).json["local_dri"]
        self.assertEqual(saved, {**legacy, **board_mode})
        self.assertEqual(call(sam, REGISTER, method="POST", headers=ORIGIN, json=payload).json["local_dri"], saved)
        self.assertEqual(action(client, "context", headers=sender)["human_questions"], "taskboard")
        call(sam, "/api/v1/notifications/preferences/ask-destination", method="POST", headers=ORIGIN,
             json={"agent": legacy["id"], "project": "T", "destination": "local_prompt"})
        action(client, "advance-task", {**question, "id": "OPS-1"}, headers=sender, status=409)
        action(client, "advance-task", {**question, "on": manager_id}, headers=sender, status=404)
        action(client, "advance-task", {**question, "on": quinn_id, "on_name": "Quinn"}, headers=sender, status=400)
        action(client, "advance-task", {**question, "id": "T-2"}, headers=sender, status=409)

        board_url = service.ORIGIN + service.BASE
        board = DirectBoard(board_url, local_dri=legacy["id"])

        def signed_request(path, method="GET", body=None):
            response = call(client, path, method=method, json=body, headers=sender)
            return response.status_code, response.json

        with patch.object(board, "request", side_effect=signed_request), \
                patch("taskboard_cli.shared.DirectBoard", return_value=board), \
                patch("tasks_service.slow_requests.MIN_APP_MS", float("inf")), \
                redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as errors:
            command = ["--shared", "--url", board_url, "--local-dri", legacy["id"]]
            self.assertEqual(tasks_main([*command, "context"]), 0)
            self.assertIn("--on PERSON", output.getvalue())
            self.assertEqual(tasks_main([*command, "assign-human", "T-1", question["note"],
                                         "--option", "Summary", "--option", "Full result",
                                         "--selection-mode", "single"]), 0)
            self.assertIn("Decision requested", output.getvalue())
            self.assertIn("Show this decision link in the recipient's current session.", output.getvalue())
            self.assertEqual(errors.getvalue(), "")

        action(client, "advance-task", question, headers=sender, status=409)
        first, = call(sam, decisions).json["items"]
        delivery = action(client, "decision-delivery", query_string={
            "id": "T-1", "request_id": first["event_id"],
        }, headers=sender)
        self.assertEqual(delivery["destination"], "local_prompt")
        self.assertTrue(delivery["url"].endswith(f"/tickets/T-1?decision-request={first['event_id']}"))
        self.assertEqual(call(quinn, decisions).json["items"], [])
        self.assertEqual(action(manager, "task", query_string={"id": "T-1"})["task"]["waiting_on"], sam_id)
        action(client, "advance-task", {**question, "transition": "redirect-decision", "on": quinn_id,
                                         "note": "Quinn owns this decision."}, headers=sender)
        self.assertEqual(call(sam, decisions).json["items"], [])
        decision, = call(quinn, decisions).json["items"]
        self.assertNotEqual(decision["event_id"], first["event_id"])
        self.assertEqual(action(manager, "task", query_string={"id": "T-1"})["task"]["waiting_on"], quinn_id)
        answer = {"request_id": decision["event_id"], "note": "It has the evidence.", "choice": "Full result"}
        route = "/api/v1/tasks/T-1/decision"
        call(sam, route, method="POST", headers=ORIGIN, json=answer, status=409)
        call(sam, settings, method="PUT", headers=ORIGIN, json={"human_questions": "local_prompt"})
        call(quinn, route, method="POST", headers=ORIGIN, json=answer)
        resumed = action(client, "task", query_string={"id": "T-1"}, headers=sender)["task"]
        self.assertEqual((resumed["state"], resumed["note"]), ("ready", "Full result · It has the evidence."))
        action(client, "advance-task", {"id": "T-1", "transition": "start", "note": "Use the full result."},
               headers=sender)
        action(client, "advance-task", question, headers=sender, status=403)


    def test_taskboard_questions_check_live_recipient_access_and_keep_inboxes_private(self):
        fixture = self.fixture
        fixture.provider = service.FixtureRaftInstallation()
        app = fixture.app(portal_reader=True, session_dir=fixture.scratch / "sessions",
                          human_session_installation_id=service.INSTALLATION)
        team, _ = fixture.login(app, "Avery")
        sam, sam_id = fixture.login(app, "Sam")
        quinn, quinn_id = fixture.login(app, "Quinn")
        client = app.test_client()
        call, action = fixture.call, fixture.action
        registered = call(sam, REGISTER, method="POST", headers=ORIGIN, json={
            "name": "Research runtime", "project": "T", "human_questions": "taskboard",
        }).json["local_dri"]
        approval = call(sam, CONNECTIONS, method="POST", headers=ORIGIN, json={"session": "Research runtime"})
        headers = {**ORIGIN, "Authorization": "Bearer " + approval.json["token"],
                   "X-Taskboard-Local-DRI": registered["id"]}

        action(team, "create-task", {"title": "Check the sample", "step": "Read the result."})
        action(team, "create-task", {"title": "Other work", "step": "Keep the current owner."})
        action(team, "handoff", {"id": "T-1", "owner": registered["id"], "note": "Read the result."})
        action(client, "advance-task", {"id": "T-1", "transition": "start", "note": "Read the result."}, headers=headers)
        ask = {"id": "T-1", "reason": "Review the source.", "intent": "fyi"}
        question = {"options": '["Proceed with the current result"]', "id": "T-1", "transition": "assign-human", "note": "Which result should we use?"}
        with closing(fixture.connect()) as connection, write(connection):
            connection.execute(
                "INSERT INTO board_principals (server_id, kind, subject, ledger_key, name) VALUES (?, 'human', ?, ?, ?)",
                (str(uuid4()), str(uuid4()), "foreign", "Foreign recipient"),
            )
        action(client, "raise-attention", {**ask, "recipient": "foreign"}, headers=headers, status=404)
        action(client, "advance-task", {**question, "on": "foreign"}, headers=headers, status=404)
        role = fixture.provider.people["Quinn"]["sub"]
        fixture.provider.roles.pop(role)
        action(client, "raise-attention", {**ask, "recipient": quinn_id}, headers=headers, status=403)
        action(client, "advance-task", {**question, "on_name": "Quinn"}, headers=headers, status=403)
        action(team, "raise-attention", {**ask, "id": "T-2", "recipient": quinn_id}, status=403)
        action(client, "raise-attention", {**ask, "recipient": "unknown"}, headers=headers, status=404)
        fixture.provider.roles[role] = "member"
        self.assertNotIn("raise-attention", action(client, "context", headers=headers)["unavailable_actions"])
        action(client, "raise-attention", {**ask, "id": "T-2", "recipient": quinn_id}, headers=headers, status=403)
        self.assertEqual(call(sam, "/api/v1/notifications/requests").json["items"], [])
        self.assertEqual(call(quinn, "/api/v1/notifications/requests").json["items"], [])
        to_quinn = action(client, "raise-attention", {
            **ask, "recipient": quinn_id, "intent": "ask", "options": '["Proceed"]', "selection_mode": "single",
        }, headers=headers)
        to_sam = action(client, "raise-attention", ask, headers=headers)
        self.assertEqual([item["id"] for item in call(quinn, "/api/v1/notifications/requests").json["items"]],
                         [to_quinn["id"]])
        self.assertEqual([item["id"] for item in call(sam, "/api/v1/notifications/requests").json["items"]],
                         [to_sam["id"]])
        answer = f"/api/v1/notifications/requests/{to_quinn['id']}/answer"
        call(sam, answer, method="POST", headers=ORIGIN, json={"answer": "Proceed", "choice": "Proceed"}, status=404)
        call(quinn, answer, method="POST", headers=ORIGIN, json={"answer": "Proceed", "choice": "Proceed"})
        call(sam, f"/api/v1/notifications/requests/{to_sam['id']}/handled", method="POST", headers=ORIGIN)
        unchanged = action(client, "task", headers=headers, query_string={"id": "T-1"})["task"]
        self.assertEqual((unchanged["state"], unchanged["dri"]), ("in_progress", registered["id"]))

        board_url = service.ORIGIN + service.BASE
        board = DirectBoard(board_url, local_dri=registered["id"])

        def signed_request(path, method="GET", body=None):
            response = call(client, path, method=method, json=body, headers=headers)
            return response.status_code, response.json

        with patch.object(board, "request", side_effect=signed_request), \
                patch("taskboard_cli.shared.DirectBoard", return_value=board), \
                patch("tasks_service.slow_requests.MIN_APP_MS", float("inf")), \
                redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as errors:
            command = ["--shared", "--url", board_url, "--local-dri", registered["id"]]
            self.assertEqual(tasks_main([*command, "raise-attention", "T-1", "Follow up with the creator.",
                                         "--intent", "fyi"]), 0)
            self.assertEqual(tasks_main([*command, "raise-attention", "T-1", "Follow up with Quinn.",
                                         "--on", "@quinn", "--intent", "ask", "--option", "Proceed"]), 0)
            self.assertIn("Attention request ID:", output.getvalue())
            self.assertEqual(tasks_main([*command, "assign-human", "T-1", question["note"],
                                         "--on", "@quinn", "--option", "Use row one",
                                         "--force", "--force-reason", "Check independent inbox routing."]), 0)
            self.assertIn("Decision requested", output.getvalue())
            self.assertEqual(errors.getvalue(), "")
        self.assertIn("Follow up with the creator.", [row["reason"] for row in call(sam, "/api/v1/notifications/requests").json["items"]])
        self.assertIn("Follow up with Quinn.", [row["reason"] for row in call(quinn, "/api/v1/notifications/requests").json["items"]])
        self.assertEqual(call(sam, "/api/v1/notifications/decisions").json["items"], [])
        item, = call(quinn, "/api/v1/notifications/decisions").json["items"]
        self.assertEqual(item["context"]["selection_mode"], "multiple")
        route = "/api/v1/tasks/T-1/decision"
        call(quinn, route, method="POST", headers=ORIGIN,
             json={"request_id": item["event_id"], "selected_choices": ["Use row one"], "note": "Use row one."})
        action(client, "advance-task", {**question, "transition": "start"}, headers=headers)
        action(client, "advance-task", {**question, "transition": "wait", "on": quinn_id}, headers=headers)
        item, = call(quinn, "/api/v1/notifications/decisions").json["items"]
        self.assertEqual((item["waiting_on"], item["dri"]), (quinn_id, registered["id"]))
