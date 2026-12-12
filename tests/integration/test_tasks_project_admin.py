"""Check shared project creation and its Settings grants on an isolated board."""

from contextlib import closing, redirect_stdout
from io import StringIO
import json
from unittest.mock import patch
from uuid import UUID

import tasks_projects as projects
from tasks_storage import write
from taskboard_client.direct import DirectBoard

import test_tasks_service as service


SETTINGS = "/api/v1/admin/project-creation"
REGISTRATIONS = "/api/v1/admin/registrations"
PROJECTS = "/api/v1/projects"
ORIGIN = {"Origin": service.ORIGIN}
DENIED = "Taskboard project creation permission is required."


class ProjectAdminTest(service.BackendTestCase):
    def test_portal_archive_directory_preserves_project_scope_and_writes(self):
        fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        call, action = fixture.call, fixture.action
        app = fixture.app(portal_reader=True, project_admin_subject=fixture.provider.people["Sam"]["sub"])
        manager, _ = fixture.login(app, "Sam")
        viewer, _ = fixture.login(app, "Quinn")
        writer, writer_id = fixture.login(app, "Avery")
        portal = app.test_client()
        archive_query = {"lifecycle": "archived"}

        self.assertEqual(call(portal, PROJECTS, query_string=archive_query).json["items"], [])
        for prefix, visibility in (("LAB", "shared"), ("HIDE", "ring1")):
            call(manager, PROJECTS, method="POST", json={
                "prefix": prefix, "title": f"Finished {prefix}", "visibility": visibility,
            })
            if visibility == "ring1":
                call(manager, f"{PROJECTS}/{prefix}/ring1", method="PUT", json={"principal": writer_id, "allowed": True})
            call(manager, "/api/v1/schedules/maintenance", method="POST", json={
                "project": prefix, "state": "paused",
            })
            action(writer, "create-task", {"project": prefix, "title": "Finished work", "step": "Check history."})
            for transition in ("start", "done"):
                action(writer, "advance-task", {"id": f"{prefix}-1", "transition": transition, "note": "Checked."})
            call(manager, f"{PROJECTS}/{prefix}/archive", method="POST", json={})

        public_directory = call(portal, PROJECTS, query_string=archive_query).json
        self.assertEqual(public_directory, call(viewer, PROJECTS, query_string=archive_query).json)
        public_project, = public_directory["items"]
        self.assertEqual(public_project["prefix"], "LAB")
        self.assertFalse(public_project["can_manage_lifecycle"])
        self.assertIsNotNone(public_project["archived_at"])
        self.assertEqual(call(portal, PROJECTS + "/LAB").json["project"], public_project)
        call(portal, PROJECTS + "/HIDE", status=404)
        self.assertEqual({row["prefix"] for row in call(manager, PROJECTS, query_string=archive_query).json["items"]},
                         {"LAB", "HIDE"})
        self.assertEqual({row["prefix"] for row in call(portal, PROJECTS).json["items"]}, {"T"})
        self.assertEqual(call(portal, "/api/v1/tasks", query_string={"scope": "all"}).json["items"], [])
        for scope, expected in (({"scope": "all"}, 0), ({"project": "LAB"}, 1)):
            profile = call(portal, "/api/v1/assignee", query_string={"owner": writer_id, **scope}).json
            self.assertEqual(profile["task_counts"]["done"], expected)
        call(portal, "/api/v1/activity", query_string={"project": "LAB"})
        call(portal, "/api/v1/tasks/LAB-1")
        call(portal, "/api/v1/tasks/HIDE-1", status=404)

        call(portal, PROJECTS + "/LAB/archive", method="POST", json={}, status=401)
        call(portal, PROJECTS + "/LAB/restore", method="POST", json={}, status=401)
        call(viewer, PROJECTS + "/LAB/restore", method="POST", json={}, status=403)
        call(manager, PROJECTS + "/LAB/restore", method="POST", json={})
        self.assertEqual(call(portal, PROJECTS, query_string=archive_query).json["items"], [])
        self.assertEqual({row["prefix"] for row in call(portal, PROJECTS).json["items"]}, {"T", "LAB"})

        closed_board = fixture.app(portal_reader=False)
        call(closed_board.test_client(), PROJECTS, query_string=archive_query, status=401)
        call(closed_board.test_client(), PROJECTS + "/LAB", status=401)

    def test_archived_project_preserves_knowledge_history_and_resource_release(self):
        fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        call, action = fixture.call, fixture.action
        app = fixture.app(portal_reader=True, project_admin_subject=fixture.provider.people["Sam"]["sub"])
        manager, _ = fixture.login(app, "Sam")
        writer, _ = fixture.login(app, "Avery")
        lab = PROJECTS + "/LAB"
        call(manager, PROJECTS, method="POST", json={"prefix": "LAB", "title": "Hackathon"})
        call(manager, "/api/v1/schedules/maintenance", method="POST", json={"project": "LAB", "state": "paused"})
        entry = action(writer, "create-knowledge", {
            "project": "LAB", "title": "Hackathon notes", "brief": "Original notes.",
        })["id"]
        work = action(writer, "create-task", {
            "project": "LAB", "title": "Check the notes", "step": "Review the notes.",
        })["receipt"].split()[0]
        for transition in ("start", "done"):
            action(writer, "advance-task", {"id": work, "transition": transition, "note": "Checked."})
        source_event = action(writer, "task-activity", query_string={"id": work})["items"][0]["id"]
        proposal = {"id": entry, "source": work, "source_event": source_event, "brief": "Revised notes."}
        action(writer, "knowledge-stage", proposal)
        staged = action(writer, "task", query_string={"id": entry})["knowledge_stages"][0]["staged_event_id"]
        reference = {"id": entry, "staged_event": staged}
        review = action(writer, "knowledge-stage-review", query_string=reference)
        apply = {**reference, "entry_revision": review["entry_revision"]}

        resource = lab + "/resources/build"
        definition = {"title": "Build host", "conditions": "Use for the build.", "max_minutes": 30}
        call(manager, resource, method="PUT", json=definition)
        claim_request = {"minutes": 20, "checked_conditions": True, "ticket": work}
        claim = call(writer, resource + "/claim", method="POST", json={
            **claim_request, "request_key": str(UUID(int=1)),
        }).json["claim"]

        call(manager, lab + "/archive", method="POST", json={})
        action(writer, "knowledge-stage-reconcile", apply, status=409)
        action(writer, "knowledge-stage", {**proposal, "brief": "A second revision."}, status=409)
        action(writer, "knowledge-reconcile", {"project": "LAB"}, status=409)
        history = action(writer, "task", query_string={"id": entry})
        self.assertEqual(history["knowledge_stages"][0]["staged_event_id"], staged)
        archived_review = action(writer, "knowledge-stage-review", query_string=reference)
        self.assertEqual(archived_review["current_brief"], "Original notes.")
        self.assertFalse(archived_review["can_reconcile"])
        call(manager, lab + "/resources/new", method="PUT", json=definition, status=409)
        call(writer, resource + "/claim", method="POST", json={
            **claim_request, "request_key": str(UUID(int=2)),
        }, status=409)
        self.assertFalse(call(manager, lab + "/resources").json["can_define"])
        call(writer, resource + "/history")
        call(writer, resource + "/release", method="POST", json={
            "claim_id": claim["claim_id"], "revision": claim["revision"], "request_key": str(UUID(int=3)),
        })

        call(manager, lab + "/restore", method="POST", json={})
        action(writer, "knowledge-stage-reconcile", apply)
        self.assertEqual(action(writer, "knowledge-stage-review", query_string=reference)["current_brief"], "Revised notes.")
        call(manager, lab + "/resources/new", method="PUT", json=definition)

    def test_project_archive_preview_restore_and_visibility(self):
        fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        call, action = fixture.call, fixture.action
        app = fixture.app(portal_reader=True, project_admin_subject=fixture.provider.people["Sam"]["sub"])
        sam, sam_id = fixture.login(app, "Sam")
        quinn, quinn_id = fixture.login(app, "Quinn")
        avery, avery_id = fixture.login(app, "Avery")
        outsider, _ = fixture.login(app, "Blake")
        lab = PROJECTS + "/LAB"
        call(sam, PROJECTS, method="POST", json={"prefix": "LAB", "title": "Finished lab", "visibility": "ring1"})
        call(sam, lab + "/ring1", method="PUT", headers=ORIGIN, json={"principal": quinn_id, "allowed": True})
        call(sam, lab + "/ring1", method="PUT", headers=ORIGIN, json={"principal": avery_id, "allowed": True})
        call(sam, lab + "/owners", method="PUT", headers=ORIGIN, json={"principal": avery_id, "allowed": True})

        self.assertTrue(call(sam, lab).json["project"]["can_manage_lifecycle"])
        self.assertFalse(call(quinn, lab).json["project"]["can_manage_lifecycle"])
        call(quinn, lab + "/archive", status=403)
        call(outsider, lab + "/archive", method="POST", json={}, status=404)
        self.assertIn("default_project", {
            row["kind"] for row in call(sam, PROJECTS + "/T/archive").json["blockers"]
        })
        self.assertEqual([row["kind"] for row in call(sam, lab + "/archive").json["blockers"]],
                         ["enabled_schedules"])
        call(sam, lab + "/archive", method="POST", json={}, status=409)
        call(sam, "/api/v1/schedules/maintenance", method="POST", json={"project": "LAB", "state": "paused"})
        create = {"project": "LAB", "title": "Hackathon delivery", "step": "Check the result."}
        action(avery, "create-task", create)
        action(avery, "create-task", {**create, "project": "T"})
        self.assertEqual([row["kind"] for row in call(sam, lab + "/archive").json["blockers"]],
                         ["unfinished_work"])
        call(sam, lab + "/archive", method="POST", json={}, status=409)
        action(avery, "advance-task", {"id": "LAB-1", "transition": "start", "note": "Verify"})
        action(avery, "advance-task", {"id": "LAB-1", "transition": "done", "note": "Verified"})
        with closing(fixture.connect()) as db, write(db):
            prior_event = db.execute("SELECT MIN(id) FROM events WHERE task_id = ?", (projects.resolve(db, "LAB-1"),)).fetchone()[0]
            db.execute(
                """INSERT INTO notification_log (source_event_id, kind, recipient, pending, status_at)
                   VALUES (?, 'ready', ?, 1, '2026-12-10T12:00:00Z')""", (prior_event, avery_id),
            )
        self.assertEqual([row["kind"] for row in call(sam, lab + "/archive").json["blockers"]],
                         ["outstanding_cues"])
        call(sam, lab + "/archive", method="POST", json={}, status=409)
        with closing(fixture.connect()) as db, write(db):
            db.execute("UPDATE notification_log SET pending = 0 WHERE source_event_id = ?", (prior_event,))
        self.assertEqual(call(sam, lab + "/archive").json["blockers"], [])

        saved = call(sam, lab + "/archive", method="POST", json={}).json["project"]
        self.assertIsNotNone(saved["archived_at"])
        self.assertEqual(call(sam, lab).json["project"], saved)
        self.assertEqual(call(sam, lab + "/archive", method="POST", json={}).json["project"], saved)
        self.assertNotIn("LAB", {row["prefix"] for row in action(sam, "list-projects")["items"]})
        for client, expected in ((quinn, {"LAB"}), (outsider, set())):
            directory = call(client, PROJECTS, query_string={"lifecycle": "archived"}).json
            self.assertEqual(directory["default_project"], "T")
            self.assertEqual({row["prefix"] for row in directory["items"]}, expected)
        call(outsider, lab, status=404)
        call(quinn, lab + "/restore", method="POST", json={}, status=403)
        call(quinn, "/api/v1/tasks/LAB-1")
        call(quinn, "/api/v1/tasks/LAB-1/activity")
        call(outsider, "/api/v1/tasks/LAB-1", status=404)
        action(avery, "create-task", create, status=409)
        call(sam, "/api/v1/schedules/maintenance", method="POST", json={"project": "LAB", "state": "active"},
             status=409)
        all_work = call(sam, "/api/v1/tasks", query_string={"scope": "all"}).json["items"]
        self.assertEqual({row["key"] for row in all_work}, {"T-2"})
        historical = call(sam, "/api/v1/tasks", query_string={"project": "LAB"}).json["items"]
        self.assertEqual({row["key"] for row in historical}, {"LAB-1"})
        with closing(fixture.connect()) as db:
            self.assertFalse(projects.current_cue(db, "LAB", None, event=prior_event))

        call(sam, lab + "/ring1", method="PUT", headers=ORIGIN, json={"principal": quinn_id, "allowed": False})
        call(quinn, lab, status=404)
        restored = call(sam, lab + "/restore", method="POST", json={}).json["project"]
        self.assertIsNone(restored["archived_at"])
        self.assertEqual(call(sam, lab + "/archive").json["blockers"], [])
        self.assertIn("LAB", {row["prefix"] for row in action(sam, "list-projects")["items"]})
        action(avery, "create-task", create)
        with closing(fixture.connect()) as db:
            new_event = db.execute("SELECT MAX(id) FROM events WHERE task_id = ?", (projects.resolve(db, "LAB-2"),)).fetchone()[0]
            self.assertFalse(projects.current_cue(db, "LAB", None, event=prior_event))
            self.assertTrue(projects.current_cue(db, "LAB", None, event=new_event))
            changes = db.execute(
                """SELECT operation, actor FROM audit_events WHERE record_type = 'project' AND record_id = 'LAB'
                   AND operation IN ('archive-project', 'restore-project') ORDER BY id""",
            ).fetchall()
            self.assertEqual([tuple(row) for row in changes], [("archive-project", sam_id), ("restore-project", sam_id)])

    def test_project_manager_cannot_move_tickets_across_private_project_boundaries(self):
        fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        app = fixture.app(portal_reader=True, project_admin_subject=fixture.provider.people["Sam"]["sub"])
        sam, _ = fixture.login(app, "Sam")
        manager, key = fixture.login(app, "Avery")
        fixture.call(sam, SETTINGS, method="PUT", headers=ORIGIN, json={"principal": key, "allowed": True})
        for project, visibility in (("LAB", "ring1"), ("HIDE", "ring1"), ("OPEN", "shared")):
            fixture.action(manager, "create-project", {
                "prefix": project, "title": project, "visibility": visibility,
            })
            fixture.action(manager, "create-task", {"title": project, "step": "Check scope.", "project": project})
        for source, destination in (("LAB", "OPEN"), ("OPEN", "LAB"), ("LAB", "HIDE")):
            result = fixture.action(manager, "move-task", {"id": source + "-1", "project": destination}, status=409)
            self.assertEqual(result["error"], "Keep links between Ring 1 records within their project.")
        same = fixture.action(manager, "move-task", {"id": "LAB-1", "project": "LAB"})
        self.assertEqual(same["key"], "LAB-1")

    def test_project_access_http_actions_and_cli_agree_on_grants_and_failures(self):
        fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        app = fixture.app(portal_reader=True, project_admin_subject=fixture.provider.people["Sam"]["sub"])
        sam, _ = fixture.login(app, "Sam")
        owner, owner_id = fixture.login(app, "Avery")
        member, principal = fixture.login(app, "Blake")
        fixture.call(sam, PROJECTS, method="POST",
                     json={"prefix": "LAB", "title": "Private lab", "visibility": "ring1"})
        for endpoint in ("ring1", "owners"):
            fixture.call(sam, f"{PROJECTS}/LAB/{endpoint}", method="PUT", headers=ORIGIN,
                         json={"principal": owner_id, "allowed": True})
        for role, endpoint, read, change in (
            ("ring1", "ring1", "ring1-members", "set-ring1-member"),
            ("owner", "owners", "project-owners", "set-project-owner"),
        ):
            path = f"{PROJECTS}/LAB/{endpoint}"
            malformed = {"principal": principal, "allowed": 1}
            for result in (
                fixture.call(owner, path, method="PUT", headers=ORIGIN, json=malformed, status=400).json,
                fixture.action(owner, change, {"project": "LAB", **malformed}, status=400),
            ):
                self.assertEqual(result["error"], "Send allowed as true or false.")
            actions = []
            command = ("project-access", "LAB", role)
            status, _, errors = fixture.shared_cli(owner, *command, "grant", "--principal", principal, actions=actions)
            self.assertEqual((status, errors, actions[-1]), (0, "", change))
            status, output, errors = fixture.shared_cli(owner, *command, "show", actions=actions)
            self.assertEqual((status, errors, actions[-1]), (0, "", read))
            state = fixture.call(owner, path).json
            response = json.loads(output)
            self.assertEqual({key: response[key] for key in state}, state)
            if role == "ring1":
                for result in (
                    fixture.call(member, path, status=403).json,
                    fixture.action(member, read, query_string={"project": "LAB"}, status=403),
                ):
                    self.assertEqual(result["error"], "Use a signed-in project manager.")
        for role in ("owner", "ring1"):
            status, _, errors = fixture.shared_cli(owner, "project-access", "LAB", role, "revoke",
                                                   "--principal", principal)
            self.assertEqual((status, errors), (0, ""))
        fixture.action(member, "ring1-members", query_string={"project": "LAB"}, status=404)
        history = fixture.call(owner, PROJECTS + "/LAB/ring1").json["history"]
        self.assertEqual([row["operation"] for row in history if row["principal"] == principal], ["revoke", "grant"])

    def test_signed_local_and_team_project_access_uses_the_same_grants(self):
        fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        call, action = fixture.call, fixture.action
        root = fixture.provider.people["Sam"]["sub"]
        app = fixture.app(portal_reader=True, project_admin_subject=root)
        sam, sam_id = fixture.login(app, "Sam")
        team, team_id = fixture.login(app, "Avery")
        _, other_id = fixture.login(app, "Blake")
        local_id = call(sam, "/api/v1/personal-agents/local-dris", method="POST", headers=ORIGIN,
                        json={"name": "Fixture Local DRI", "project": "T"}).json["local_dri"]["id"]
        token = call(sam, "/api/v1/personal-agents/connections", method="POST", headers=ORIGIN,
                     json={"session": "Fixture"}).json["token"]
        headers = {**ORIGIN, "Authorization": "Bearer " + token, "X-Taskboard-Local-DRI": local_id}
        local = app.test_client()
        call(sam, PROJECTS, method="POST", json={"prefix": "LAB", "title": "Private lab", "visibility": "ring1"})
        payload = {"project": "LAB", "principal": other_id, "allowed": True}
        for identity in (team_id, local_id):
            call(sam, PROJECTS + "/LAB/owners", method="PUT", headers=ORIGIN, status=404,
                 json={"principal": identity, "allowed": True})
            call(sam, PROJECTS + "/LAB/ring1", method="PUT", headers=ORIGIN,
                 json={"principal": identity, "allowed": True})
        for client, auth in ((team, ORIGIN), (local, headers)):
            action(client, "set-project-owner", payload, headers=auth, status=403)
            action(client, "ring1-members", query_string={"project": "LAB"}, headers=auth, status=403)
        for identity in (team_id, local_id):
            call(sam, PROJECTS + "/LAB/owners", method="PUT", headers=ORIGIN,
                 json={"principal": identity, "allowed": True})
        for client, auth in ((team, ORIGIN), (local, headers)):
            result = action(client, "project-owners", query_string={"project": "LAB"}, headers=auth)
            self.assertEqual({owner["id"] for owner in result["owners"]}, {sam_id, team_id, local_id})
            action(client, "set-project-owner", payload, headers=auth, status=404)
            action(client, "set-ring1-member", payload, headers=auth)
            action(client, "set-project-owner", payload, headers=auth)
            action(client, "set-project-owner", {**payload, "allowed": False}, headers=auth)
            action(client, "set-ring1-member", {**payload, "allowed": False}, headers=auth)
        usage = action(team, "agent-usage-report")
        self.assertEqual(action(local, "agent-usage-report", headers=headers), usage)
        browser_usage = call(local, "/api/v1/reports/agent-usage", headers=headers).json
        self.assertEqual(browser_usage, {key: value for key, value in usage.items() if key != "next_step"})
        self.assertEqual(fixture.shared_cli(team, "project-access", "LAB", "owner", "show")[0], 0)
        board = DirectBoard(service.ORIGIN + service.BASE, local_dri=local_id)

        def signed_request(path, method="GET", body=None):
            response = call(local, path, method=method, headers=headers, json=body)
            return response.status_code, response.json

        with (
            patch.object(board, "request", side_effect=signed_request),
            patch("taskboard_cli.shared.DirectBoard", return_value=board),
            redirect_stdout(StringIO()) as output,
        ):
            command = ["--shared", "--url", board.base, "--local-dri", local_id]
            self.assertEqual(service.tasks_main([*command, "project-access", "LAB", "owner", "show"]), 0)
            self.assertTrue(json.loads(output.getvalue())["editable"])
        call(sam, PROJECTS + "/LAB/owners", method="PUT", headers=ORIGIN,
             json={"principal": local_id, "allowed": False})
        call(sam, PROJECTS + "/LAB/ring1", method="PUT", headers=ORIGIN,
             json={"principal": local_id, "allowed": False})
        action(local, "project-owners", query_string={"project": "LAB"}, headers=headers, status=404)

    def test_shared_create_and_settings_permissions(self):
        fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        call, action = fixture.call, fixture.action
        subject = fixture.provider.people["Sam"]["sub"]
        app = fixture.app(portal_reader=True, project_admin_subject=subject, personal_agent_tailnet_subject=subject)
        fixture.provider.people["Quinn"]["preferred_username"] = ""
        sam, sam_id = fixture.login(app, "Sam")
        quinn, quinn_id = fixture.login(app, "Quinn")
        avery, avery_id = fixture.login(app, "Avery")
        fixture.provider.people["Blake"]["name"] = "Avery"
        other_agent = app.test_client()
        call(other_agent, "/auth/callback", query_string={"code": "Blake"})
        other_id = call(other_agent, "/api/v1/session").json["actor"]["id"]
        anonymous = app.test_client()
        baseline = call(anonymous, PROJECTS).json
        call(anonymous, SETTINGS, status=401)
        payload = {"prefix": "LAB", "title": "Sample Lab", "dri": quinn_id}
        call(anonymous, PROJECTS, method="POST", json=payload, status=401)
        call(avery, PROJECTS, method="POST", json=payload, status=403)
        result = action(avery, "create-project", payload, status=403)
        self.assertEqual(result["error"], DENIED)
        denied = fixture.shared_cli(avery, "create-project", "LAB", "Sample Lab", "--dri", quinn_id)
        self.assertEqual(denied[0], 1)
        self.assertIn(DENIED, denied[2])
        self.assertEqual(baseline, call(anonymous, PROJECTS).json)

        def grant(owner, principal, allowed=True, *, headers=ORIGIN, status=200):
            return call(owner, SETTINGS, method="PUT", headers=headers,
                        json={"principal": principal, "allowed": allowed}, status=status).json

        settings = call(sam, SETTINGS).json
        self.assertTrue(settings["can_manage_permissions"])
        directory = {row["id"]: row for row in settings["principals"]}
        self.assertEqual(directory[sam_id], {
            "id": sam_id, "name": "Sam", "handle": "sam",
            "kind": "human", "can_create_project": True, "managed": False,
        })
        self.assertEqual((directory[avery_id]["name"], directory[avery_id]["handle"]), ("Avery", "avery"))
        self.assertEqual((directory[other_id]["name"], directory[other_id]["handle"]), ("Avery", "blake"))
        self.assertIsNone(directory[quinn_id]["handle"])
        self.assertEqual(call(quinn, SETTINGS).json, {
            "can_manage_permissions": False, "can_create_project": False, "principals": [],
        })
        grant(sam, sam_id, False, status=403)
        grant(sam, avery_id, headers={}, status=403)
        grant(quinn, quinn_id, status=403)
        grant(sam, avery_id)
        grant(sam, quinn_id)
        grant(avery, avery_id, status=403)

        direct = call(avery, PROJECTS, method="POST", json=payload).json
        self.assertEqual(direct["project"], payload)
        revision = call(sam, "/api/v1/revision").json
        self.assertEqual(action(avery, "create-project", payload)["project"], direct["project"])
        self.assertEqual(fixture.shared_cli(avery, "create-project", "LAB", "Sample Lab", "--dri", quinn_id),
                         (0, "Project LAB · Registered\nNext: Check your Taskboard Inbox for the next actionable item.\n", ""))
        self.assertEqual(call(sam, "/api/v1/revision").json, revision)
        self.assertEqual(call(avery, PROJECTS, method="POST", status=409,
                              json={**payload, "title": "Other title"}).json["error"], "Project LAB is already registered.")
        call(avery, PROJECTS, method="POST", json={**payload, "prefix": "BAD-?"}, status=400)
        call(avery, PROJECTS, method="POST", json={**payload, "dri": "unknown"}, status=404)
        self.assertEqual(call(quinn, PROJECTS, method="POST", json={"prefix": "Q", "title": "Quinn's project"}).json[
            "project"]["dri"], quinn_id)

        connection = call(sam, "/api/v1/personal-agents/connections", method="POST", headers=ORIGIN,
                          json={"session": "Fixture CLI"}).json
        token_headers = {**ORIGIN, "Authorization": "Bearer " + connection["token"]}
        grant(anonymous, avery_id, headers=token_headers, status=403)
        self.assertEqual(action(anonymous, "create-project", {"prefix": "S", "title": "Sam's project"},
                                headers=token_headers)["project"]["dri"], sam_id)
        call(anonymous, PROJECTS, method="POST", json={"prefix": "NO", "title": "Denied"}, status=403,
             headers={**ORIGIN, "X-Taskboard-Personal-Agent": "1", "X-Portal-Auth-Method": "tailscale"})
        local = call(sam, "/api/v1/personal-agents/local-dris", method="POST", headers=ORIGIN,
                     json={"name": "Fixture Local DRI", "project": "LAB"}).json["local_dri"]
        local_headers = {**token_headers, "X-Taskboard-Local-DRI": local["id"]}
        action(anonymous, "create-project", {"prefix": "LOCAL", "title": "Local project"},
               headers=local_headers, status=403)
        grant(sam, local["id"])
        self.assertTrue(action(anonymous, "context", headers=local_headers)["can_create_project"])
        self.assertEqual(action(anonymous, "create-project", {"prefix": "LOCAL", "title": "Local project"},
                                headers=local_headers)["project"]["dri"], local["id"])
        grant(sam, local["id"], False)

        with closing(fixture.connect()) as db, write(db):
            db.execute(
                "INSERT INTO board_principals (ledger_key, server_id, kind, subject, name) VALUES (?, ?, ?, ?, ?)",
                ("foreign-fixture", "different-board", "human", subject, "Foreign"),
            )
        self.assertTrue(call(sam, "/api/v1/session").json["can_manage_registrations"])
        for client, headers, status in (
            (quinn, {}, 403), (avery, {}, 403), (anonymous, {}, 401),
            (anonymous, token_headers, 403),
            (anonymous, {**token_headers, "X-Taskboard-Local-DRI": local["id"]}, 403),
        ):
            session_status = 403 if "X-Taskboard-Local-DRI" in headers else 200
            session = call(client, "/api/v1/session", headers=headers, status=session_status).json
            self.assertFalse(session.get("can_manage_registrations"))
            call(client, REGISTRATIONS, headers=headers, status=status)
        revision = call(sam, "/api/v1/revision").json
        response = call(sam, REGISTRATIONS)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        registrations = {row["id"]: row for row in response.json["items"]}
        self.assertEqual(set(registrations), {sam_id, quinn_id, avery_id, other_id, local["id"]})
        self.assertEqual({key: value for key, value in registrations[sam_id].items() if key != "permissions"},
                         {"id": sam_id, "name": "Sam", "handle": "sam", "kind": "human"})
        self.assertTrue(registrations[sam_id]["permissions"]["manage_board_permissions"])
        self.assertEqual((registrations[avery_id]["kind"], registrations[avery_id]["handle"]), ("team_dri", "avery"))
        self.assertEqual((registrations[other_id]["name"], registrations[other_id]["handle"]), ("Avery", "blake"))
        self.assertEqual({key: value for key, value in registrations[local["id"]].items() if key != "permissions"}, {
            "id": local["id"], "name": "Fixture Local DRI", "handle": None, "kind": "local_dri",
        })
        self.assertTrue(registrations[local["id"]]["permissions"]["view_project"])
        self.assertEqual(call(sam, "/api/v1/revision").json, revision)

        action(anonymous, "create-project", {"prefix": "NO", "title": "Denied"},
               headers={**token_headers, "X-Taskboard-Local-DRI": local["id"]}, status=403)

        grant(sam, avery_id, False)
        self.assertEqual(action(avery, "create-project", payload, status=403)["error"], DENIED)
        state = call(sam, PROJECTS).json
        self.assertEqual([row["prefix"] for row in state["items"]], ["T", "LAB", "LOCAL", "Q", "S"])
        evidence = fixture.audit_events()
        self.assertEqual([(row[1], row[4]) for row in evidence if row[2] == "create-project"],
                         [(avery_id, "LAB"), (quinn_id, "Q"), (sam_id, "S"), (local["id"], "LOCAL")])

    def test_project_owners_can_manage_prompts_and_transfer_access_without_moving_tickets(self):
        fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        call, action = fixture.call, fixture.action
        root = fixture.provider.people["Sam"]["sub"]
        app = fixture.app(portal_reader=True, project_admin_subject=root, personal_agent_tailnet_subject=root)
        sam, sam_id = fixture.login(app, "Sam")
        owner, owner_id = fixture.login(app, "Quinn")
        agent, agent_id = fixture.login(app, "Avery")
        outsider, outsider_id = fixture.login(app, "Blake")
        unsigned = app.test_client()
        call(sam, SETTINGS, method="PUT", headers=ORIGIN, json={"principal": owner_id, "allowed": True})
        self.assertEqual(call(owner, PROJECTS, method="POST", json={"prefix": "LAB", "title": "Fictional lab"}).json[
            "project"]["dri"], owner_id)
        self.assertEqual(call(sam, PROJECTS, method="POST", json={"prefix": "OPS", "title": "Fictional operations"}).json[
            "project"]["dri"], sam_id)
        call(sam, SETTINGS, method="PUT", headers=ORIGIN, json={"principal": agent_id, "allowed": True})
        self.assertEqual(action(agent, "create-project", {"prefix": "TEAM", "title": "Team project"})["project"]["dri"], agent_id)
        action(agent, "create-task", {"project": "LAB", "title": "Keep ownership", "step": "Compare permissions."})
        owners = PROJECTS + "/LAB/owners"
        guidance = PROJECTS + "/LAB/field-guidance"
        update = {"field": "title", "guidance": "Name the verified result."}

        def change(actor, principal, allowed, *, status=200, headers=ORIGIN, route=owners):
            return call(actor, route, method="PUT", status=status, headers=headers,
                        json={"principal": principal, "allowed": allowed}).json

        self.assertEqual([item["id"] for item in call(owner, owners).json["owners"]], [owner_id])
        call(unsigned, owners, status=401)
        self.assertFalse(call(outsider, owners).json["editable"])
        change(outsider, outsider_id, True, status=403)
        change(sam, owner_id, False, status=409)
        change(unsigned, agent_id, True, status=403,
               headers={**ORIGIN, "X-Taskboard-Personal-Agent": "1", "X-Portal-Auth-Method": "tailscale"})

        local = call(owner, "/api/v1/personal-agents/local-dris", method="POST", headers=ORIGIN,
                     json={"name": "Lab fixture", "project": "LAB"}).json["local_dri"]
        self.assertIn(local["id"], {item["id"] for item in call(owner, owners).json["choices"]})
        with closing(fixture.connect()) as db, write(db):
            db.execute(
                "INSERT INTO board_principals (ledger_key, server_id, kind, subject, name) VALUES (?, ?, ?, ?, ?)",
                ("foreign-fixture-owner", "foreign-board", "human", root, "Foreign fixture"),
            )
        change(sam, "foreign-fixture-owner", True, status=404)
        call(agent, guidance, method="PUT", json=update, status=403)
        schedule_list = "/api/v1/schedules?project=LAB"
        schedule_id = call(owner, schedule_list).json["maintenance"]["schedule"]["id"]
        schedule_detail = f"/api/v1/schedules/{schedule_id}?project=LAB"
        call(agent, schedule_detail, status=404)
        self.assertEqual([item["id"] for item in change(owner, agent_id, True)["owners"]], [owner_id, agent_id])
        self.assertTrue(call(agent, schedule_list).json["maintenance"]["editable"])
        self.assertEqual(call(agent, schedule_detail).json["schedule"]["owner"], owner_id)
        call(agent, guidance, method="PUT", json=update)
        call(agent, PROJECTS + "/OPS/field-guidance", method="PUT", json=update, status=403)

        def permissions(project):
            result = call(sam, REGISTRATIONS, query_string={"project": project}).json
            self.assertEqual(result["project"], project)
            self.assertNotIn("foreign-fixture-owner", {row["id"] for row in result["items"]})
            return {row["id"]: row["permissions"] for row in result["items"]}

        lab = permissions("LAB")
        self.assertTrue(lab[agent_id]["edit_project_prompts"])
        self.assertTrue(lab[agent_id]["manage_project_owners"])
        self.assertTrue(lab[agent_id]["create_projects"])
        self.assertFalse(lab[agent_id]["manage_board_permissions"])
        self.assertTrue(permissions("OPS")[local["id"]]["view_project"])
        self.assertTrue(lab[local["id"]]["edit_shared_content"])
        self.assertFalse(lab[local["id"]]["manage_project_owners"])

        card = "/api/v1/settings/permissions"
        call(unsigned, card, status=401)

        def card_people(viewer, project):
            response = call(viewer, card, query_string={"project": project})
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(response.json["project"], project)
            return {item["id"]: item for item in response.json["items"]}

        admin_card = card_people(sam, "LAB")
        self.assertEqual(set(admin_card), {sam_id, owner_id, agent_id, outsider_id, local["id"]})
        self.assertTrue(admin_card[agent_id]["can_edit_create_projects"])
        self.assertTrue(admin_card[agent_id]["project_owner"])
        self.assertFalse(admin_card[sam_id]["can_edit_create_projects"])
        self.assertTrue(admin_card[local["id"]]["can_edit_project_owner"])
        owner_card = card_people(owner, "LAB")
        self.assertTrue(owner_card[outsider_id]["can_edit_project_owner"])
        self.assertFalse(owner_card[outsider_id]["can_edit_create_projects"])
        self.assertNotIn("create_projects", owner_card[outsider_id]["permissions"])
        self.assertTrue(owner_card[owner_id]["permissions"]["create_projects"])
        self.assertTrue(owner_card[local["id"]]["can_edit_project_owner"])
        read_card = card_people(outsider, "LAB")
        self.assertEqual(set(read_card), {owner_id, agent_id, outsider_id})
        self.assertTrue(read_card[agent_id]["permissions"]["edit_project_prompts"])
        self.assertNotIn("create_projects", read_card[agent_id]["permissions"])
        self.assertTrue(all(not item["can_edit_project_owner"] and not item["can_edit_create_projects"]
                            for item in read_card.values()))
        self.assertFalse(card_people(sam, "OPS")[agent_id]["project_owner"])

        change(sam, owner_id, False)
        self.assertEqual([item["id"] for item in call(agent, owners).json["owners"]], [agent_id])
        call(owner, guidance, method="PUT", json=update, status=403)
        call(owner, schedule_detail, status=404)
        self.assertEqual(call(agent, schedule_detail).json["schedule"]["owner"], owner_id)
        change(owner, outsider_id, True, status=403)
        change(agent, agent_id, False, status=409)
        self.assertFalse(permissions("LAB")[owner_id]["edit_project_prompts"])
        self.assertEqual(call(agent, "/api/v1/tasks/LAB-1").json["task"]["dri"], agent_id)
        self.assertEqual([(row[1], row[2], row[4]) for row in fixture.audit_events() if row[3] == "project-owner"],
                         [(owner_id, "grant-project-owner", f"LAB:{agent_id}"),
                          (sam_id, "revoke-project-owner", f"LAB:{owner_id}")])
