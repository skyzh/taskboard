"""Project-scoped DRI groups across the signed and portal APIs."""

from contextlib import closing
import json

import test_tasks_service as service
from taskboard_server import local_dri, project_lifecycle
import tasks_core as ledger
import tasks_notification_log as notices
import tasks_projects as projects
import tasks_ring1 as ring1
from tasks_storage import write


class ReportingLinesTest(service.BackendTestCase):
    def setUp(self):
        self.board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.app = self.board.app(portal_reader=True)
        self.call = self.board.call
        self.writer, self.agent = self.board.login(self.app, "Avery")
        self.peer, self.other = self.board.login(self.app, "Blake")
        self.person, self.parent = self.board.login(self.app, "Sam")
        self.editor, self.editor_key = self.board.login(self.app, "Quinn")
        self.portal = self.app.test_client()
        with closing(self.board.connect()) as db, write(db):
            projects.register(db, "T", "Taskboard", self.parent)
            projects.register(db, "LAB", "Lab", self.parent)
            projects.register(db, "PRIVATE", "Restricted", self.parent)
            ring1.mark_private(db, "PRIVATE", [self.parent, self.agent])
            server = db.execute("SELECT server_id FROM board_principals WHERE ledger_key = ?", (self.agent,)).fetchone()[0]
            self.local = local_dri.register(db, self.parent, server, "LAB", "Assistant")

    def change(self, agent, parent, *, client=None, project="T", status=200):
        return self.call(client or self.editor, f"/api/v1/projects/{project}/reporting-lines", method="PUT",
                         json={"agent": agent, "reports_to": parent}, status=status).json

    def legacy(self, agent, parent):
        with closing(self.board.connect()) as db, write(db):
            db.execute("INSERT INTO board_settings (key, value) VALUES (?, ?)",
                       ("reporting-lines:T", json.dumps({agent: parent})))

    def test_signed_owner_edits_only_its_project(self):
        read = "reporting-lines"
        save = "set-reporting-line"
        args = {"project": "T", "agent": self.other}
        with closing(self.board.connect()) as db, write(db):
            projects.set_owner(db, "T", self.agent, True)
            projects.register(db, "OPS", "Operations", self.agent)
        access = self.call(self.writer, "/api/v1/reporting-lines?scope=all").json
        self.assertCountEqual(access["editable_projects"], ["T", "OPS"])
        self.change(self.other, self.parent, client=self.writer, project="OPS")
        self.change(self.other, self.parent, client=self.writer, project="LAB", status=403)
        self.board.action(self.writer, save, {**args, "reports_to": self.parent})
        result = self.board.action(self.writer, read, query_string={"project": "T"})
        self.assertEqual(result["editable_projects"], ["T"])
        self.assertEqual(next(r["reports_to"] for r in result["items"] if r["key"] == self.other), self.parent)
        self.board.action(self.peer, save, {**args, "clear": "true"}, status=403)
        self.board.action(self.peer, read, query_string={"project": "PRIVATE"}, status=404)
        self.board.action(self.writer, save, {**args, "reports_to": self.agent}, status=404)
        self.board.action(self.writer, save, {**args, "reports_to": self.parent, "clear": "true"}, status=400)
        result = self.board.action(self.writer, save, {**args, "clear": "true"})
        self.assertTrue(all(r["reports_to"] is None for r in result["items"]))
        with closing(self.board.connect()) as db, write(db):
            project_lifecycle.change(db, "OPS", self.agent, archive=True)
        self.board.action(self.writer, save, {**args, "project": "OPS", "clear": "true"}, status=409)

    def test_human_edit_visibility_and_legacy_display(self):
        self.legacy(self.agent, self.other)
        self.change(self.agent, self.parent, client=self.portal, status=401)
        self.change(self.agent, self.parent, client=self.writer, status=403)
        self.change(self.parent, self.agent, status=404)
        self.change(self.agent, self.agent, status=404)
        self.change(self.agent, self.other, status=404)
        self.change(self.other, self.agent, status=404)
        self.change(self.other, self.parent)
        self.change(self.agent, self.parent, project="PRIVATE", status=404)
        self.change(self.agent, self.editor_key, project="PRIVATE", client=self.person, status=404)
        self.change(self.agent, self.parent, project="PRIVATE", client=self.person)
        self.change(self.agent, self.local, project="LAB", status=404)
        self.change(self.local, self.agent, project="LAB", status=404)
        self.change(self.local, self.parent, project="LAB")
        url = "/api/v1/reporting-lines?scope=all"
        result = self.call(self.portal, url).json
        self.assertEqual(result["editable_projects"], [])
        rows = {(r["project"], r["key"]): r for r in result["items"]}
        self.assertEqual({p for p, _ in rows}, {"T", "LAB"})
        self.assertEqual(rows["T", self.agent]["reports_to"], self.other)
        self.assertIsNone(rows["LAB", self.agent]["reports_to"])
        self.assertEqual(rows["LAB", self.local]["kind"], "local_dri")
        self.assertNotIn(("T", self.local), rows)
        self.assertCountEqual(self.call(self.editor, url).json["editable_projects"], ["T", "LAB"])
        self.call(self.editor, "/api/v1/projects/T/reporting-lines", method="PUT",
                  json={"agent": self.agent}, status=400)
        result = self.change(self.agent, None)
        self.assertIsNone(next(r["reports_to"] for r in result["items"] if r["key"] == self.agent))

    def test_removed_parent_and_archived_project(self):
        self.legacy(self.agent, self.other)
        self.change(self.agent, self.parent, project="LAB")
        with closing(self.board.connect()) as db, write(db):
            db.execute("INSERT INTO project_dri_removals VALUES (?, ?, ?, ?)", ("T", self.other, "check", "{}"))
            project_lifecycle.change(db, "LAB", self.parent, archive=True)
        result = self.call(self.editor, "/api/v1/reporting-lines?scope=all").json
        self.assertEqual(result["editable_projects"], ["T"])
        self.assertNotIn(self.other, {item["key"] for item in result["items"]})
        self.assertTrue(all(item["reports_to"] is None for item in result["items"]))
        self.change(self.agent, self.other, status=404)
        self.change(self.agent, None, project="LAB", status=409)
        self.assertEqual(self.call(self.editor, "/api/v1/reporting-lines?project=LAB").json["editable_projects"], [])

    def test_combined_filters_before_paging(self):
        self.legacy(self.other, self.agent)
        self.change(self.agent, self.parent)
        for project in ("T", "LAB"):
            ticket = self.board.action(self.writer, "create-task", {
                "project": project, "title": project + " sample", "step": "Check the sample.",
            })["receipt"].split()[0]
            with closing(self.board.connect()) as db, write(db):
                event = db.execute("SELECT id, at FROM events ORDER BY id DESC LIMIT 1").fetchone()
                notices.record(db, {
                    "schema": notices.RECEIPT_SCHEMA, "kind": "ready", "recipient": self.agent,
                    "source": {"event": event["id"], "at": event["at"], "task": ticket},
                    "pending": True, "status_at": event["at"], "observations": {},
                })
            self.call(self.writer, f"/api/v1/tasks/{ticket}/needs-you", method="POST", json={
                "kind": "ask", "audience": "team", "reason": "Which sample?", "request_key": project,
            })
        filters = {"scope": "all", "dri_group": "reports:" + self.parent, "limit": 1}
        for path, extra in (("/tasks", {}), ("/notifications/log", {}),
                            ("/notifications/team-asks", {"count": "true"}),
                            ("/notifications/inbox", {"view": "unified", "audience": "all", "type": "question", "state": "open"})):
            with self.subTest(path=path):
                url = "/api/v1" + path
                page = self.call(self.person, url, query_string={**filters, **extra}).json
                self.assertEqual(len(page["items"]), 1, page)
                self.assertIn("T-1", str(page["items"][0]))
                self.assertIsNone(page.get("next_cursor"))
                team = self.call(self.person, url, query_string={**filters, **extra, "dri_group": "team", "limit": 5})
                self.assertEqual(len(team.json["items"]), 2)
        for key in (self.agent, "unknown"):
            result = self.call(self.portal, "/api/v1/tasks", query_string={**filters, "dri_group": "reports:" + key})
            self.assertEqual(result.json["items"], [])
        self.call(self.portal, "/api/v1/tasks", query_string={**filters, "dri": self.agent}, status=400)
        self.call(self.portal, "/api/v1/notifications/log", query_string={**filters, "dri_group": "bad"}, status=400)

    def test_ongoing_filters_outcome_actors_before_limit(self):
        self.change(self.agent, self.parent)
        path = "/api/v1/reports/ongoing"
        group = "group:reports:" + self.parent

        def history(client, *owners, project=None):
            args = {"project": project} if project else {"scope": "all"}
            return self.call(client, path, query_string={**args, "history_owner": list(owners)}).json

        def finish(project, actor, action="done"):
            ticket = self.board.seed_ticket("Outcome", project=project, dri=self.other, step="Check.")
            with closing(self.board.connect()) as db, write(db):
                number = projects.resolve(db, ticket)
                ledger.record(db, number, "start", self.other, "in_progress", "Check.", None, [])
                ledger.record(db, number, action, actor, "done", "Checked.", None, [])
            return ticket

        self.board.seed_ticket("Open", project="T", dri=self.other, step="Keep open.")
        matches = [finish("T", self.agent) for _ in range(11)]
        decision = finish("T", self.parent, "decide")
        private = finish("PRIVATE", self.agent)
        for _ in range(11):
            finish("LAB", self.other)
        baseline = history(self.portal)
        filtered = history(self.portal, group, self.parent, group)
        for key in ("tasks", "goals", "schedules"):
            self.assertEqual(filtered[key], baseline[key])
        self.assertEqual([r["task_key"] for r in filtered["outcomes"]["items"]],
                         [decision, *reversed(matches[-9:])])
        self.assertEqual([r["task_key"] for r in history(self.portal, group)["outcomes"]["items"]],
                         list(reversed(matches[-10:])))
        self.assertEqual(history(self.portal, self.agent, project="LAB")["outcomes"]["items"], [])
        self.assertEqual(history(self.portal, "group:reports:absent")["outcomes"]["items"], [])
        self.assertEqual(history(self.writer, self.agent)["outcomes"]["items"][0]["task_key"], private)
        self.assertEqual(len(history(self.portal, "group:team", project="LAB")["outcomes"]["items"]), 10)
        self.call(self.portal, path, query_string={"history_owner": "group:bad"}, status=400)

    def test_activity_group_scopes_counts_and_each_wake_stream(self):
        from types import SimpleNamespace
        import tasks_wake_members as members

        self.change(self.agent, self.parent)
        for project in ("T", "LAB"):
            ticket = self.board.action(self.writer, "create-task", {
                "project": project, "title": project + " sample", "step": "Check the sample.",
            })["receipt"].split()[0]
            with closing(self.board.connect()) as db, write(db):
                event = db.execute("SELECT id, at, task_id FROM events ORDER BY id DESC LIMIT 1").fetchone()
                db.execute("""INSERT INTO goal_wake_receipts
                    (recipient, occurrence_key, task_id, acceptance, attempts, first_attempt, retry_at, renewed, observed_at)
                    VALUES (?, ?, ?, 'accepted', 1, 1, 1, 0, ?)""", (self.agent, ticket, event["task_id"], event["at"]))
                member = SimpleNamespace(ticket=ticket, task_id=event["task_id"], kind="in_progress",
                                         key=ticket, source_event=event["id"])
                members.record(db, recipient=self.agent, envelope=ticket, members=[member],
                               acceptance="accepted", at=event["at"])

        url = "/api/v1/activity"
        filters = {"scope": "all", "dri_group": "reports:" + self.parent, "limit": 1}
        page = self.call(self.portal, url, query_string={**filters, "action": "add", "remaining_count": "true"}).json
        self.assertEqual([row["task_key"] for row in page["items"]], ["T-1"])
        self.assertEqual(page["remaining_count"], 0)
        self.assertIsNone(page["next_cursor"])
        self.call(self.person, url, query_string={**filters, "actor": self.agent}, status=400)
        for mode in ({}, {"wake_status": "pending"}, {"wake_status": "goals"}, {"wake_status": "all"}):
            with self.subTest(mode=mode):
                query = {**filters, "action": "wake", **mode}
                rows = []
                for _ in range(4):
                    page = self.call(self.person, url, query_string=query).json
                    rows.extend(page["items"])
                    if not page["next_cursor"]:
                        break
                    query["before"] = page["next_cursor"]
                self.assertIsNone(page["next_cursor"])
                self.assertEqual([item["task"] for item in rows], ["T-1"] * (3 if mode.get("wake_status") == "all" else 1))
