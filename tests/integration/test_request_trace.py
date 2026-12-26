"""Opt-in request history never becomes ticket Activity."""
from unittest.mock import Mock

import test_tasks_service as service


class RequestTraceTest(service.BackendTestCase):
    def setUp(self):
        board = self.board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        board.setUp()
        self.addCleanup(board.doCleanups)
        self.app = board.app(portal_reader=True)
        self.owner, _ = board.login(self.app, "Avery")
        self.peer, _ = board.login(self.app, "Blake")
        self.recipient, self.person = board.login(self.app, "Sam")
        self.action = board.action
        self.action(self.owner, "create-task", {"title": "Review sample", "step": "Read the page."})

    def send(self):
        result = self.action(self.owner, "raise-attention", {
            "id": "T-1", "recipient": self.person, "reason": "Choose a draft.", "intent": "ask",
            "options": '["First", "Second"]', "url": "https://example.test/private-proof",
        })
        return {"id": "T-1", "request_id": result["id"]}

    def test_private_trace(self):
        checker = Mock(return_value=True)
        self.app.config["REQUEST_TRACE"] = {"T": {"require_reason": True, "checker": checker}}
        ref = self.send()

        def read(client, status=200):
            return self.action(client, "request-trace", query_string=ref, status=status).get("items")

        self.assertEqual(read(self.owner)[0]["links"][0][1], "https://example.test/private-proof")
        self.action(self.owner, "cancel-attention", ref, status=400)
        data = {**ref, "withdrawal_reason": "Private correction"}
        self.action(self.peer, "cancel-attention", data, status=404)
        self.action(self.owner, "cancel-attention", data)
        self.action(self.owner, "cancel-attention", data)
        items = read(self.recipient)
        self.assertEqual(items, read(self.owner))
        self.assertEqual([item["change"] for item in items], ["sent", "withdrawn"])
        self.assertEqual(items[-1]["reason"], "Private correction")
        read(self.peer, 404)
        checker.assert_called_once()
        activity = self.board.call(self.app.test_client(), "/api/v1/tasks/T-1/activity").json
        for secret in ("Private correction", "private-proof"):
            self.assertNotIn(secret, str(activity))
        self.app.config["REQUEST_TRACE"] = {}
        read(self.owner, 404)

    def test_default_off(self):
        ref = self.send()
        self.action(self.owner, "cancel-attention", ref)
        self.app.config["REQUEST_TRACE"] = {"T": {}}
        self.assertEqual(self.action(self.owner, "request-trace", query_string=ref)["items"], [])

    def test_checker_rejection_and_edit(self):
        self.app.config["REQUEST_TRACE"] = {"T": {"checker": lambda actor, links: False}}
        self.action(self.owner, "raise-attention", {
            "id": "T-1", "recipient": self.person, "reason": "Choose a draft.", "intent": "ask",
            "options": '["First", "Second"]', "url": "https://example.test/private-proof",
        }, status=400)
        self.app.config["REQUEST_TRACE"] = {"T": {}}
        ref = self.send()
        self.action(self.owner, "adjust-ask", {**ref, "kind": "request", "expected_revision": 0,
                                                "prompt": "Which version?"})
        self.action(self.owner, "cancel-attention", ref)
        items = self.action(self.recipient, "request-trace", query_string=ref)["items"]
        self.assertEqual([i["change"] for i in items], ["sent", "edited", "withdrawn"])
        self.assertNotIn("Which version?", str(items))
