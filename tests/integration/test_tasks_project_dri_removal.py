"""Project DRI removal through the signed browser API."""

from contextlib import closing
from unittest.mock import patch

from taskboard_server import board_watcher_config, external_agents
import test_tasks_service as service


class ProjectDRIRemovalTest(service.BackendTestCase):
    def setUp(self):
        self.board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.call, self.action = self.board.call, self.board.action

    def open_board(self, **options):
        app = self.board.app(portal_reader=True, **options)
        self.manager, self.owner = self.board.login(app, "Avery")
        self.agent, self.principal = self.board.login(app, "Blake")
        self.human, self.human_id = self.board.login(app, "Sam")
        self.anonymous = app.test_client()
        self.board.cli("register-project", "T", "Project T", "--dri", self.owner)

    def create(self, client, title, project="T"):
        result = self.action(client, "create-task", {"title": title, "step": "Check the fixture.", "project": project})
        return result["receipt"].split()[0]

    def transition(self, client, ticket, transition, **fields):
        return self.action(client, "advance-task", {
            "id": ticket, "transition": transition, "note": "Record the fixture.", **fields,
        })

    def ticket(self, key, client=None):
        return self.call(client or self.manager, f"/api/v1/tasks/{key}").json["task"]

    def removal(self, project="T", *, client=None, status=200, **kwargs):
        return self.call(client or self.manager, f"/api/v1/projects/{project}/dris/removal", status=status, **kwargs).json

    def preview(self, principal=None, project="T", **kwargs):
        return self.removal(project, query_string={"principal": principal or self.principal}, **kwargs)

    def remove(self, preview, destination=None, project="T", **kwargs):
        return self.removal(project, method="POST", json={
            "principal": preview["principal"], "destination": destination, "preview": preview["preview"],
        }, **kwargs)

    def test_builtin_watcher_can_be_removed_but_cannot_receive_work(self):
        import tasks_extensions as extensions
        import json

        self.open_board(project_extensions=extensions.configuration(json.dumps({"T": {extensions.EVENTS: {
            "repository": "example/board", "merge": {"notify_dri": True},
        }}})))
        watcher = "watcher:T:github-events"
        ticket = self.create(self.agent, "Keep this assignment")
        preview = self.preview()
        self.assertNotIn(watcher, [row["id"] for row in preview["destinations"]])
        self.remove(preview, watcher, status=400)
        self.assertEqual(self.ticket(ticket)["dri"], self.principal)
        self.remove(self.preview(watcher))
        self.preview(watcher, status=404)

    def test_reassignment_preserves_other_projects_waits_and_history(self):
        self.open_board()
        self.board.cli("register-project", "OPS", "Other project", "--dri", self.principal)
        assigned = self.create(self.agent, "In progress")
        waiting = self.create(self.agent, "Waiting")
        completed = self.create(self.agent, "Completed")
        unrelated = self.create(self.agent, "Other assignment", "OPS")
        blocker = self.create(self.manager, "Dependency")
        for ticket in (assigned, waiting, completed):
            self.transition(self.agent, ticket, "start")
        self.transition(self.agent, waiting, "wait", blocked_by=blocker)
        self.transition(self.agent, completed, "done")
        original_wait = self.ticket(waiting)
        original_completion = self.ticket(completed)

        self.assertIn(self.principal, [row["id"] for row in self.removal()["items"]])
        self.assertNotIn(self.owner, [row["id"] for row in self.removal()["items"]])
        self.preview(self.owner, status=409)
        self.preview(client=self.human, status=403)
        self.preview(project="OPS", status=403)
        self.preview(client=self.anonymous, status=401)
        preview = self.preview()
        self.assertEqual(
            [(row["key"], row["state"]) for row in preview["assignments"]],
            [(assigned, "in_progress"), (waiting, "waiting")],
        )
        self.assertEqual([row["id"] for row in preview["destinations"]], [self.owner])
        self.remove(preview, self.principal, status=400)
        self.remove(preview, self.human_id, status=400)
        self.remove(preview, self.owner, client=self.agent, status=403)
        self.removal(method="POST", json={"principal": self.principal, "preview": preview["preview"]}, status=400)
        self.assertEqual(self.ticket(assigned)["dri"], self.principal)

        extra = self.create(self.agent, "Added after preview")
        self.remove(preview, self.owner, status=409)
        self.assertEqual(self.ticket(extra)["dri"], self.principal)
        preview = self.preview()
        first = self.remove(preview, self.owner)
        self.assertEqual(self.remove(preview, self.owner), first)
        self.remove(preview, status=409)
        self.assertEqual((self.ticket(assigned)["dri"], self.ticket(assigned)["state"]), (self.owner, "ready"))
        saved_wait = self.ticket(waiting)
        self.assertEqual(saved_wait["dri"], self.owner)
        for field in ("event_id", "state", "blockers"):
            self.assertEqual(saved_wait[field], original_wait[field])
        self.assertEqual(self.ticket(completed), original_completion)
        self.assertEqual(self.ticket(unrelated, self.agent)["dri"], self.principal)
        for view in ("all", "idle", "recent"):
            report = self.call(self.manager, f"/api/v1/reports?view={view}&project=T").json
            self.assertNotIn(self.principal, [item["owner"] for item in report["items"]])
        other_reports = self.call(self.agent, "/api/v1/reports?view=all&project=OPS").json
        self.assertIn(self.principal, [item["owner"] for item in other_reports["items"]])
        self.call(self.agent, f"/api/v1/tasks/{assigned}", status=404)
        self.action(self.agent, "create-task", {
            "title": "Cannot start in T", "step": "Check.", "project": "T",
        }, status=404)
        self.action(self.manager, "change-ownership", {
            "id": assigned, "action": "reassign", "owner": self.principal, "reason": "Do not put the removed DRI back.",
        }, status=404)
        self.assertNotIn(self.principal, [row["id"] for row in self.removal()["items"]])
        history = self.action(self.manager, "task-activity", query_string={"id": assigned})["items"]
        self.assertEqual(history[0]["context"]["previous_dri"], self.principal)
        self.assertEqual(history[0]["context"]["next_dri"], self.owner)
        self.assertEqual(sum(row["context"].get("project_dri_removal") == self.principal for row in history), 1)

    def test_ring1_unassign_revokes_only_removed_project_enrollment_and_handles_empty_assignment_list(self):
        self.open_board(external_agent_pilot=True, project_admin_subject=self.board.provider.people["Sam"]["sub"])
        self.board.cli("register-project", "OPS", "Other project", "--dri", self.owner)
        self.call(self.human, "/api/v1/projects", method="POST", json={
            "prefix": "LAB", "title": "Restricted project", "visibility": "ring1",
        })
        actions = ["context", "my-next", "my-queue", "task", "advance-task"]
        external = "/api/v1/external-agents"

        def enroll(project):
            granted = actions if project == "LAB" else [*actions, *sorted(board_watcher_config.ACTIONS)]
            return self.call(self.human, external, method="POST", status=201, json={
                "project": project, "name": f"{project} token agent", "actions": granted, "ring1": project == "LAB",
            }).json

        lab, ops = enroll("LAB"), enroll("OPS")

        def exchange(enrollment):
            return self.call(self.anonymous, external + "/claim", method="POST", json={"claim": enrollment["claim"]}).json

        lab_session, ops_session = exchange(lab), exchange(ops)
        self.board.seed_ticket("Assigned fixture", dri=lab["principal"], step="Check the fixture.", project="LAB")
        ticket = "LAB-1"
        before = self.preview(lab["principal"], "LAB", client=self.human)
        self.assertEqual([item["key"] for item in before["assignments"]], [ticket])
        with patch("taskboard_server.external_agents.revoke", side_effect=ValueError("Injected revoke failure.")):
            self.remove(before, project="LAB", client=self.human, status=409)
        self.assertEqual(self.ticket(ticket, self.human)["dri"], lab["principal"])
        self.assertEqual(self.preview(lab["principal"], "LAB", client=self.human), before)
        context = external + "/actions/context"
        self.call(self.anonymous, context, headers={"Authorization": f"Bearer {lab_session['token']}"})
        self.remove(before, project="LAB", client=self.human)
        self.assertEqual(self.ticket(ticket, self.human)["dri"], "")
        self.assertEqual(self.ticket(ticket, self.human)["state"], "ready")
        self.call(self.anonymous, context, headers={"Authorization": f"Bearer {lab_session['token']}"}, status=401)
        self.call(self.anonymous, context, headers={"Authorization": f"Bearer {ops_session['token']}"})
        self.call(self.human, f"{external}/{lab['id']}/claim", method="POST", status=403)
        ops_claim = self.call(self.human, f"{external}/{ops['id']}/claim", method="POST").json["claim"]
        watcher_path = "/api/v1/board-watcher-config"
        self.assertEqual(self.call(self.human, watcher_path).json["watcher"], "OPS token agent")
        listed = self.call(self.human, "/api/v1/projects/LAB/ring1").json
        self.assertNotIn(lab["principal"], [row["id"] for row in listed["members"] + listed["choices"]])
        with closing(self.board.connect()) as connection:
            receipt = connection.execute(
                "SELECT claim_digest, bearer_digest FROM external_agent_enrollments WHERE id = ?", (lab["id"],),
            ).fetchone()
            self.assertEqual(tuple(receipt), (None, None))

        # A board permission manager can remove an empty DRI in another project.
        empty = self.preview(ops["principal"], "OPS", client=self.human)
        self.assertEqual(empty["assignments"], [])
        self.assertEqual(self.remove(empty, project="OPS", client=self.human)["assignments"], [])
        self.assertIsNone(self.call(self.human, watcher_path).json["watcher"])
        self.call(self.human, f"{external}/{ops['id']}/claim", method="POST", status=403)
        self.call(self.anonymous, external + "/claim", method="POST", status=401, json={"claim": ops_claim})

    def test_removing_raft_agent_revokes_attached_team_enrollment_in_one_project(self):
        self.open_board(team_dri_project="T")
        self.board.cli("register-project", "OPS", "Other project", "--dri", self.principal)
        external = "/api/v1/external-agents"
        registration = self.call(self.manager, external, method="POST", status=201, json={
            "project": "T", "principal": self.principal, "actions": sorted(external_agents.TEAM_ACTIONS),
        }).json
        credentials = self.call(self.anonymous, external + "/claim", method="POST", json={
            "enrollment_id": registration["id"], "claim": registration["claim"],
        }).json
        headers = {"Authorization": f"Bearer {credentials['token']}"}
        self.assertEqual(self.call(self.anonymous, external + "/actions/context", headers=headers).json["actor"]["id"],
                         self.principal)
        self.assertEqual([item["id"] for item in self.call(self.manager, external + "?project=T").json["items"]],
                         [registration["id"]])
        task = self.create(self.agent, "Assigned in T")
        other_task = self.create(self.agent, "Assigned in OPS", "OPS")
        pending = self.call(self.manager, f"{external}/{registration['id']}/claim", method="POST").json
        self.remove(self.preview(), self.owner)
        self.assertEqual(self.ticket(task)["dri"], self.owner)
        self.assertEqual(self.ticket(other_task, self.agent)["dri"], self.principal)
        self.assertEqual(self.call(self.manager, external + "?project=T").json["items"], [])
        self.call(self.anonymous, external + "/actions/context", headers=headers, status=401)
        self.call(self.anonymous, external + "/claim", method="POST", status=401, json={
            "enrollment_id": registration["id"], "claim": pending["claim"],
        })
        self.call(self.manager, f"{external}/{registration['id']}/claim", method="POST", status=403)

    def test_protected_recurrence_blocks_all_changes_until_its_owner_cancels_it(self):
        self.open_board()
        ordinary = self.create(self.agent, "Ordinary")
        recurring = self.create(self.agent, "Recurring")
        self.action(self.agent, "ticket-recurrence", {
            "id": recurring, "change": "enable", "cadence_hours": 24, "next_at": "2099-05-01T18:00:00Z",
        })
        before = self.preview()
        self.assertIn("recurrence", before["assignments"][1]["blocker"])
        self.remove(before, self.owner, status=409)
        self.assertEqual(self.ticket(ordinary)["dri"], self.principal)
        self.assertEqual(self.ticket(recurring)["dri"], self.principal)
        self.action(self.agent, "ticket-recurrence", {"id": recurring, "change": "cancel"})
        self.remove(self.preview(), self.owner)
        self.assertEqual(self.ticket(ordinary)["dri"], self.owner)

    def test_pending_worker_runs_block_removal_but_preserve_reported_work(self):
        self.open_board()
        source = self.create(self.manager, "Owned by another DRI")
        self.transition(self.manager, source, "start")
        self.action(self.manager, "delegate", {
            "id": source, "worker": self.principal, "role": "review", "brief": "Check the test evidence.",
        })
        planned = self.preview()
        self.assertEqual(planned["assignments"], [])
        self.assertEqual([(row["key"], row["run"]) for row in planned["active_worker_runs"]], [(source, "W-1")])
        self.remove(planned, status=409)

        self.action(self.manager, "worker-handoff", {"run": "1", "transition": "start", "handle": "fixture-run"})
        running = self.preview()
        self.assertEqual(running["active_worker_runs"], planned["active_worker_runs"])
        self.remove(running, status=409)
        self.action(self.agent, "worker-handoff", {
            "run": "1", "transition": "report", "result": "completed", "note": "Review evidence saved.",
        })
        reported = self.preview()
        self.assertEqual(reported["active_worker_runs"], [])
        self.remove(running, status=409)
        self.remove(reported)
        self.action(self.manager, "worker-handoff", {"run": "1", "transition": "collect", "note": "Review collected."})
        with closing(self.board.connect()) as connection:
            row = connection.execute("SELECT worker, status, report FROM worker_runs WHERE id = 1").fetchone()
            self.assertEqual(tuple(row), (self.principal, "collected", "Review evidence saved."))
