"""Request-level filters honor the visible audience before paging or counting."""

import test_tasks_service as service


class RequestTagFiltersTest(service.BackendTestCase):
    def setUp(self):
        self.board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        app = self.board.app(portal_reader=True, project_admin_subject=self.board.provider.people["Sam"]["sub"])
        self.agent, self.sender = self.board.login(app, "Avery")
        self.human, self.owner = self.board.login(app, "Sam")
        self.portal = app.test_client()
        self.ticket = self.create("T")

    def create(self, project):
        return self.board.action(self.agent, "create-task", {
            "project": project, "title": "Review a draft", "step": "Select a format.",
        })["receipt"].split()[0]

    def page(self, **filters):
        return self.board.call(self.human, "/api/v1/notifications/inbox", query_string={
            "view": "unified", "scope": "all", "agent_options": "true", "count": "true", **filters,
        }).json

    def test_personal_tags_stay_with_the_request_through_history(self):
        self.board.action(self.agent, "raise-attention", {
            "id": self.ticket, "recipient": self.owner, "intent": "ask", "reason": "Which format?",
            "options": '["CSV", "JSON"]', "tags": ["size:s", "CSV%_"],
        })
        fyi = self.board.action(self.agent, "raise-attention", {
            "id": self.ticket, "recipient": self.owner, "intent": "fyi", "reason": "Please review the draft.",
            "tags": ["size:l"],
        })["id"]
        sent = self.board.action(self.agent, "my-sent-requests", query_string={"id": self.ticket})["items"]
        self.assertEqual({item["intent"]: item["tags"] for item in sent},
                         {"ask": ["size:s", "CSV%_"], "fyi": ["size:l"]})
        decision = self.create("T")
        self.board.action(self.agent, "advance-task", {"id": decision, "transition": "start", "note": "Review."})
        self.board.action(self.agent, "advance-task", {
            "id": decision, "transition": "assign-human", "on": self.owner, "note": "Which file?",
            "options": '["CSV", "JSON"]', "selection_mode": "single", "tags": ["size:s"],
        })
        page = self.page(tag="size:s", agent=self.sender, sort="oldest", limit=1, track_deadline="true")
        self.assertEqual(page["tag_options"], ["CSV%_", "size:l", "size:s"])
        self.assertEqual(page["actionable_count"], 2)
        second = self.page(tag="size:s", agent=self.sender, sort="oldest", before=page["next_cursor"])
        self.assertCountEqual([row["kind"] for row in page["items"] + second["items"]], ["decision", "request"])
        self.assertEqual(second["actionable_count"], 1)
        self.assertEqual(self.page(tag="CSV%_")["items"][0]["tags"], ["size:s", "CSV%_"])
        self.assertEqual(self.page(tag="CSV")["items"], [])
        for tag, expected in (("size:s", 2), ("size:l", 1), ("size:S", 0)):
            preview = self.board.call(self.human, "/api/v1/notifications/needs-you",
                                      query_string={"tag": tag, "limit": 10}).json
            self.assertEqual(len(preview["items"]), expected)
            self.assertTrue(all(tag in item["tags"] for item in preview["items"]))
        self.board.call(self.human, f"/api/v1/notifications/requests/{fyi}/handled", method="POST")
        self.assertNotIn("size:l", self.page()["tag_options"])
        self.assertEqual(self.page(state="history", tag="size:l")["items"][0]["tags"], ["size:l"])
        self.board.call(self.human, f"/api/v1/tasks/{decision}/decision", method="POST", json={
            "request_id": self.board.task_event(self.agent, decision)["event"], "choice": "CSV",
        })
        receipt, = self.page(state="history", tag="size:s")["items"]
        self.assertEqual(receipt["receipt"]["answer"]["choice"], "CSV")

    def test_team_choices_exclude_restricted_and_personal_tags_on_empty_pages(self):
        self.board.call(self.human, "/api/v1/projects", method="POST", json={
            "prefix": "LAB", "title": "Private lab", "visibility": "ring1",
        })
        self.board.call(self.human, "/api/v1/projects/LAB/ring1", method="PUT",
                        json={"principal": self.sender, "allowed": True})
        private = self.create("LAB")
        for key, ticket, tags in (("private", private, ["hidden"]), ("small", self.ticket, ["size:s"]),
                                  ("medium", self.ticket, ["size:m"]), ("legacy", self.ticket, [])):
            self.board.action(self.agent, "raise-attention", {
                "id": ticket, "audience": "team", "request_key": key, "reason": "Review " + key + "?",
                **({"tags": tags} if tags else {}),
            })
        self.board.action(self.agent, "raise-attention", {
            "id": self.ticket, "recipient": self.owner, "intent": "fyi", "reason": "Draft.", "tags": ["personal"],
        })

        def team(**filters):
            return self.board.call(self.portal, "/api/v1/notifications/team-asks", query_string={
                "scope": "all", "count": "true", "agent_options": "true", "limit": 1, **filters,
            }).json

        empty = team(tag="hidden")
        self.assertEqual(empty["tag_options"], ["size:m", "size:s"])
        self.assertEqual(empty["actionable_count"], 0)
        self.assertEqual(team()["actionable_count"], 3)
        selected = team(tag="size:s", dri_group="team")
        self.assertEqual(selected["actionable_count"], 1)
        self.assertEqual(selected["items"][0]["tags"], ["size:s"])
        self.assertIsNone(selected["next_cursor"])
        signed = self.board.action(self.agent, "team-asks", query_string={"tag": "size:s", "agent": self.sender})
        self.assertEqual([item["id"] for item in signed["items"]], [selected["items"][0]["id"]])
        self.assertEqual(self.page(type="question", audience="all", tag="hidden")["actionable_count"], 1)
