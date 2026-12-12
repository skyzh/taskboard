"""Check the Team briefing independently of status pagination."""

from unittest.mock import patch

import test_tasks_service as service


PATH = "/api/v1/team-briefing"


class TeamBriefingTest(service.BackendTestCase):
    def setUp(self):
        self.fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.app = self.fixture.app(portal_reader=True, project_admin_subject=self.fixture.provider.people["Sam"]["sub"])
        self.first, self.owner = self.fixture.login(self.app, "Avery")
        self.second, self.other = self.fixture.login(self.app, "Blake")
        self.human, self.recipient = self.fixture.login(self.app, "Sam")
        self.action = self.fixture.action

    def create(self, actor, title, project="T"):
        return self.action(actor, "create-task", {
            "project": project, "title": title, "step": "Check the sample.",
        })["receipt"].split()[0]

    def read(self, actor, **scope):
        response = self.fixture.call(actor, PATH, query_string=scope)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        return response.json

    def advance(self, ticket, transition, **options):
        self.action(self.first, "advance-task", {
            "id": ticket, "transition": transition, "note": "Check the decision.", **options,
        })

    def test_full_scope_inbox_order_and_ties(self):
        with patch("tasks_core.timestamp", return_value="2030-04-01T12:00:00Z"):
            first = self.create(self.first, "Oldest urgent")
            self.create(self.second, "Other work")
            for i in range(21):
                self.create(self.first, f"Another task {i}")
            result = self.read(self.first)
            self.assertTrue(all(item["order_unset"] for item in result["actions"]))
            self.action(self.first, "set-priority", {"id": first, "priority": "high"})
            result = self.read(self.first, project="T")
            self.assertEqual(result["actions"][0]["ticket"], first)
            self.assertFalse(result["actions"][0]["order_unset"])
            lane = result["owners"][0]
            self.assertEqual(lane["owner"], self.owner)
            expected = self.action(self.first, "my-next", query_string={"project": "T"})["ranked_items"]
            self.assertEqual([lane[key]["ticket"] for key in ("now", "next")], [x["key"] for x in expected[:2]])
            self.assertEqual(lane["owner_profile"]["name"], "Avery")

    @patch("tasks_core.timestamp", return_value="2098-12-31T21:00:00Z")
    def test_asks_and_waits_are_separate(self, _clock):
        parent = self.create(self.first, "Await prerequisite")
        blocker = self.create(self.second, "Unblock parent")
        self.advance(parent, "start")
        self.advance(parent, "wait", blocked_by=blocker)
        parked = self.create(self.first, "Scheduled review")
        self.advance(parked, "park", defer_until="2099-01-01T00:00:00Z")
        decision = self.create(self.first, "Decision")
        self.advance(decision, "start")
        self.advance(decision, "assign-human", on=self.recipient, options='["CSV", "JSON"]', selection_mode="single")
        question = self.action(self.first, "raise-attention", {
            "id": parked, "recipient": self.recipient, "intent": "ask", "reason": "Which format?",
            "options": '["CSV"]',
        })
        result = self.read(self.human)
        self.assertEqual(result["decisions"][0]["releases"], [decision])
        self.assertEqual(result["questions"][0]["ask_id"], question["id"])
        self.assertEqual(result["actions"][0]["releases"], [parent])
        self.assertEqual(result["conditional"][0]["waiting_for"], [blocker])
        self.assertEqual(result["timed"][0]["return_at"], "2099-01-01T00:00:00Z")
        for viewer in (self.second, self.app.test_client()):
            other = self.read(viewer)
            self.assertEqual((other["decisions"], other["questions"]), ([], []))
            self.assertNotIn("Which format?", str(other))

    def test_visibility_precedes_ranking(self):
        self.fixture.call(self.human, "/api/v1/projects", method="POST", json={
            "prefix": "LAB", "title": "Restricted project", "visibility": "ring1",
        })
        self.fixture.call(self.human, "/api/v1/projects/LAB/ring1", method="PUT",
                          json={"principal": self.owner, "allowed": True})
        private = self.create(self.first, "Restricted work", "LAB")
        self.action(self.first, "set-priority", {"id": private, "priority": "high"})
        public = self.create(self.second, "Public work")
        self.assertEqual(self.read(self.first, scope="all")["actions"][0]["ticket"], private)
        for viewer in (self.second, self.app.test_client()):
            result = self.read(viewer, scope="all")
            self.assertNotIn("Restricted", str(result))
            self.assertEqual([row["ticket"] for row in result["actions"]], [public])
        self.fixture.call(self.first, PATH, query_string={"project": "T", "scope": "all"}, status=400)

    def test_review_precedes_active_and_deleted_steps_stay_hidden(self):
        ticket = self.create(self.first, "Review this")
        self.advance(ticket, "start")
        event = self.action(self.first, "task", query_string={"id": ticket})["task"]["event_id"]
        self.action(self.first, "delete-activity", {"id": ticket, "event": event})
        self.assertNotIn("Check the decision.", str(self.read(self.second)))
        self.action(self.first, "delegate", {
            "id": ticket, "worker": self.other, "role": "review", "brief": "Review the sample.",
        })
        active = self.create(self.second, "Another task")
        self.action(self.second, "advance-task", {"id": active, "transition": "start", "note": "In progress."})
        expected = self.action(self.second, "my-next", query_string={"project": "T"})["ranked_items"]
        self.assertEqual([item["key"] for item in expected[:2]], [ticket, active])
        for viewer in (self.first, self.second, self.app.test_client()):
            lane = next(item for item in self.read(viewer)["owners"] if item["owner"] == self.other)
            self.assertEqual([lane[key]["ticket"] for key in ("now", "next")], [ticket, active])
            self.assertIsNone(lane["now"]["ready_since"])
