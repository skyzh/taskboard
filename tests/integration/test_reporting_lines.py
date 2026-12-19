"""Global reporting and project-scoped membership across signed and portal APIs."""

from contextlib import closing
import json

import test_tasks_service as service
from taskboard_server import local_dri, project_admin, project_lifecycle, reporting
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
        self.app = self.board.app(portal_reader=True, project_admin_subject=self.board.provider.people["Sam"]["sub"])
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

    def change(self, agent, parent, *, client=None, status=200):
        return self.call(client or self.person, "/api/v1/reporting-lines", method="PUT",
                         json={"agent": agent, "reports_to": parent}, status=status).json

    def test_legacy_project_writes_cannot_change_the_global_manager(self):
        legacy = {"project": "T", "agent": self.other}
        for change in ({"reports_to": self.parent}, {"clear": "true"}):
            if "clear" in change:
                self.change(self.other, self.parent)
            before = self.board.action(self.person, "reporting-lines", query_string={"project": "T"})
            result = self.board.action(self.person, "set-reporting-line", {**legacy, **change}, status=400)
            self.assertIn("Omit project", str(result))
            self.assertEqual(self.board.action(self.person, "reporting-lines", query_string={"project": "T"}), before)
            self.board.action(self.writer, "set-reporting-line", {**legacy, **change}, status=403)

    def test_global_authority_and_memberships(self):
        args = {"agent": self.other, "reports_to": self.parent}
        with closing(self.board.connect()) as db, write(db):
            projects.set_owner(db, "T", self.agent, True)
            project_admin.set_grant(db, self.agent, True)
        for client in (self.writer, self.editor, self.peer):
            self.change(self.other, self.parent, client=client, status=403)
            self.board.action(client, "set-reporting-line", args, status=403)
        self.change(self.agent, self.parent, client=self.portal, status=401)
        self.change(self.parent, self.agent, status=404)
        self.change(self.agent, self.other, status=404)
        self.change(self.agent, self.local, status=404)
        self.call(self.person, "/api/v1/reporting-lines", method="PUT", json={"agent": self.agent}, status=400)
        self.board.action(self.person, "set-reporting-line", {**args, "clear": "true"}, status=400)
        self.board.action(self.person, "set-reporting-line", args)
        with closing(self.board.connect()) as db, write(db):
            projects.register(db, "OPS", "Operations", self.agent)
        for project in ("T", "LAB", "OPS"):
            result = self.board.action(self.writer, "reporting-lines", query_string={"project": project})
            self.assertFalse(result["editable"])
            self.assertEqual(next(r["reports_to"] for r in result["items"] if r["key"] == self.other), self.parent)
        self.board.action(self.person, "set-reporting-line", {"agent": self.other, "clear": "true"})
        result = self.call(self.person, "/api/v1/reporting-lines?scope=all").json
        self.assertTrue(result["editable"])
        self.assertTrue(all(r["reports_to"] is None for r in result["items"]))

    def test_global_group_and_clear_across_projects(self):
        url = "/api/v1/tasks"
        query = {"scope": "all", "dri_group": "reports:" + self.parent}
        self.change(self.agent, self.parent)
        for project in ("T", "LAB", "PRIVATE"):
            self.board.action(self.writer, "create-task", {
                "project": project, "title": project + " sample", "step": "Check the sample.",
            })
        rows = self.call(self.portal, url, query_string=query).json["items"]
        self.assertEqual(len(rows), 2)
        self.assertNotIn("PRIVATE", str(rows))
        self.assertEqual(len(self.call(self.person, url, query_string=query).json["items"]), 3)
        self.change(self.agent, None)
        self.assertEqual(self.call(self.person, url, query_string=query).json["items"], [])

    def test_reports_group_includes_visible_manager_and_agent_work_once(self):
        self.change(self.agent, self.parent)
        for project in ("T", "LAB", "PRIVATE"):
            for label, owner in (("manager", self.parent), ("agent", self.agent)):
                self.board.seed_ticket(f"{project} {label}", project=project, dri=owner, step="Review.")
        self.board.seed_ticket("Unrelated", project="T", dri=self.other, step="Review.")

        def titles(client, **scope):
            query = {**scope, "dri_group": "reports:" + self.parent}
            rows = self.call(client, "/api/v1/tasks", query_string=query).json["items"]
            return [row["title"] for row in rows]

        public = ["T manager", "T agent", "LAB manager", "LAB agent"]
        self.assertCountEqual(titles(self.portal, project="T"), public[:2])
        self.assertCountEqual(titles(self.portal, scope="all"), public)
        self.assertCountEqual(titles(self.person, scope="all"), [*public, "PRIVATE manager", "PRIVATE agent"])

    def test_visibility_and_local_membership(self):
        self.change(self.agent, self.editor_key)
        self.change(self.local, self.parent)
        self.board.action(self.peer, "reporting-lines", query_string={"project": "PRIVATE"}, status=404)
        url = "/api/v1/reporting-lines?scope=all"
        result = self.call(self.portal, url).json
        self.assertFalse(result["editable"])
        rows = {(r["project"], r["key"]): r for r in result["items"]}
        self.assertEqual({p for p, _ in rows}, {"T", "LAB"})
        self.assertEqual(rows["LAB", self.local]["reports_to"], self.parent)
        self.assertNotIn(("T", self.local), rows)
        private = self.call(self.person, "/api/v1/reporting-lines?project=PRIVATE").json
        self.assertNotIn(self.editor_key, str(private["items"]))
        self.assertIsNone(next(r["reports_to"] for r in private["items"] if r["key"] == self.agent))
        with closing(self.board.connect()) as db, write(db):
            db.execute("INSERT INTO project_dri_removals VALUES (?, ?, ?, ?)", ("T", self.editor_key, "check", "{}"))
            project_lifecycle.change(db, "LAB", self.parent, archive=True)
        self.assertNotIn(self.editor_key, str(self.call(self.portal, url).json["items"]))

    def test_editor_can_verify_disjoint_memberships_without_changing_filters(self):
        with closing(self.board.connect()) as db, write(db):
            db.execute("INSERT INTO project_dri_removals VALUES (?, ?, ?, ?)", ("LAB", self.editor_key, "check", "{}"))
        self.change(self.local, self.editor_key)
        url = "/api/v1/reporting-lines?scope=all"
        result = self.call(self.person, url).json
        self.assertEqual(result["assignments"], {self.local: self.editor_key})
        self.assertTrue(all(row["reports_to"] is None for row in result["items"]))
        for client in (self.editor, self.writer, self.portal):
            self.assertNotIn("assignments", self.call(client, url).json)
        self.assertNotIn("assignments", self.call(self.person, "/api/v1/reporting-lines?project=LAB").json)
        with closing(self.board.connect()) as db, write(db):
            db.execute("INSERT INTO project_dri_removals VALUES (?, ?, ?, ?)", ("T", self.editor_key, "check", "{}"))
        self.assertEqual(self.call(self.person, url).json["assignments"], {})
        self.change(self.local, None)
        with closing(self.board.connect()) as db:
            self.assertNotIn(self.local, reporting.read_state(db)[0])

    def test_staged_reads_pause_only_manager_edits_until_atomic_apply(self):
        url = "/api/v1/reporting-lines?scope=all"
        with closing(self.board.connect()) as db, write(db):
            db.execute("INSERT INTO board_settings VALUES (?, ?)",
                       ("reporting-lines:T", json.dumps({self.agent: self.parent})))
        before = self.call(self.person, url).json
        self.assertFalse(before["editable"])
        self.assertTrue(before["upgrade_pending"])
        self.assertEqual(before["assignments"], {self.agent: self.parent})
        self.assertNotIn("assignments", self.call(self.portal, url).json)
        self.change(self.agent, None, status=409)
        self.board.action(self.person, "set-reporting-line", {"agent": self.agent, "clear": "true"}, status=409)
        # An older serving slot edits the original mapping after the first check.
        with closing(self.board.connect()) as db, write(db):
            db.execute("UPDATE board_settings SET value = ? WHERE key = 'reporting-lines:T'",
                       (json.dumps({self.agent: self.editor_key}),))
            self.assertEqual(reporting.read_state(db), ({self.agent: self.editor_key}, True))
            reporting.convert(db, "apply")
        after = self.call(self.person, url).json
        self.assertTrue(after["editable"])
        self.assertEqual(after["assignments"], {self.agent: self.editor_key})
        with closing(self.board.connect()) as db, write(db):
            reporting.convert(db, "rollback")
        self.assertFalse(self.call(self.person, url).json["editable"])
        self.change(self.agent, None, status=409)

    def test_conversion_checks_every_setting_and_rollback(self):
        with closing(self.board.connect()) as db, write(db):
            def legacy(project, parent):
                db.execute("""INSERT INTO board_settings (key, value) VALUES (?, ?)
                    ON CONFLICT (key) DO UPDATE SET value = excluded.value""",
                           ("reporting-lines:" + project, json.dumps({self.agent: parent})))
            legacy("T", self.parent)
            legacy("PRIVATE", self.editor_key)
            with self.assertRaisesRegex(ValueError, "conflicting"):
                reporting.read_state(db)
            with self.assertRaisesRegex(ValueError, "conflicting"):
                reporting.convert(db, "apply")
            legacy("PRIVATE", self.other)
            with self.assertRaisesRegex(ValueError, "invalid"):
                reporting.convert(db, "apply")
            legacy("PRIVATE", self.parent)
            legacy("LAB", None)
            self.assertEqual(reporting.convert(db, "check"), {"legacy_settings": 3, "agents_with_manager": 1})
            reporting.convert(db, "apply")
            reporting.convert(db, "apply")
            self.assertEqual(reporting.read_state(db)[0], {self.agent: self.parent})
            reporting.save(db, {})
            with self.assertRaisesRegex(ValueError, "Reconcile"):
                reporting.convert(db, "rollback")
            reporting.save(db, {self.agent: self.parent})
            self.assertEqual(reporting.convert(db, "rollback"), {"restored_settings": 3})
            self.assertEqual(reporting.convert(db, "check")["agents_with_manager"], 1)

    def test_combined_filters_before_paging(self):
        self.change(self.agent, self.parent)
        with closing(self.board.connect()) as db, write(db):
            db.execute("INSERT INTO project_dri_removals VALUES (?, ?, ?, ?)", ("LAB", self.parent, "check", "{}"))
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
                page = self.call(self.editor, url, query_string={**filters, **extra}).json
                self.assertEqual(len(page["items"]), 1, page)
                self.assertIn("T-1", str(page["items"][0]))
                self.assertIsNone(page.get("next_cursor"))
                team = self.call(self.editor, url, query_string={**filters, **extra, "dri_group": "team", "limit": 5})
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
                         [decision, *reversed(matches[-9:])])
        self.assertEqual(history(self.portal, self.agent, project="LAB")["outcomes"]["items"], [])
        self.assertEqual(history(self.portal, "group:reports:absent")["outcomes"]["items"], [])
        self.assertEqual(history(self.writer, self.agent)["outcomes"]["items"][0]["task_key"], private)
        self.assertEqual(len(history(self.portal, "group:team", project="LAB")["outcomes"]["items"]), 10)
        self.call(self.portal, path, query_string={"history_owner": "group:bad"}, status=400)

    def test_activity_group_scopes_counts_and_each_wake_stream(self):
        from types import SimpleNamespace
        import tasks_wake_members as members

        self.change(self.agent, self.parent)
        with closing(self.board.connect()) as db, write(db):
            db.execute("INSERT INTO project_dri_removals VALUES (?, ?, ?, ?)", ("LAB", self.parent, "check", "{}"))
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
        self.call(self.editor, url, query_string={**filters, "actor": self.agent}, status=400)
        for mode in ({}, {"wake_status": "pending"}, {"wake_status": "goals"}, {"wake_status": "all"}):
            with self.subTest(mode=mode):
                query = {**filters, "action": "wake", **mode}
                rows = []
                for _ in range(4):
                    page = self.call(self.editor, url, query_string=query).json
                    rows.extend(page["items"])
                    if not page["next_cursor"]:
                        break
                    query["before"] = page["next_cursor"]
                self.assertIsNone(page["next_cursor"])
                self.assertEqual([item["task"] for item in rows], ["T-1"] * (3 if mode.get("wake_status") == "all" else 1))
