"""Prove tracked answer disclosure through the existing external bearer grants."""

from contextlib import closing
import unittest
from unittest.mock import patch

from test_tasks_decision_edits import DecisionHttpFixture
import test_tasks_service as service
import tasks_decision_edits as answers
import tasks_projects as projects
from tasks_storage import open_sqlite, write


class ExternalDecisionAnswerTest(unittest.TestCase):
    def setUp(self):
        self.board = service.TasksServiceTest()
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        app = self.board.app(portal_reader=True, external_agent_pilot=True,
                             project_admin_subject=self.board.provider.people["Sam"]["sub"])
        self.fixture = DecisionHttpFixture(self.board, app, lambda: open_sqlite(self.board.database))
        self.client = app.test_client()
        self.enrollment = "/api/v1/external-agents"
        with closing(self.fixture.connect()) as db, write(db):
            projects.register(db, "OPS", "Operations fixture", self.fixture.responder_id)

    def enroll(self, *actions):
        approved = self.board.call(self.fixture.responder, self.enrollment, method="POST", status=201,
                                   json={"project": "OPS", "name": "Synthetic agent", "actions": list(actions)}).json
        session = self.board.call(self.client, self.enrollment + "/claim", method="POST",
                                  json={"claim": approved["claim"]}).json
        return approved["principal"], {"Authorization": f"Bearer {session['token']}"}

    def question(self, owner):
        ticket = self.board.action(self.fixture.owner, "create-task", {
            "project": "OPS", "title": "Pick a format", "step": "Review the export.",
        })["receipt"].split()[0]
        self.board.action(self.fixture.owner, "advance-task", {
            "id": ticket, "transition": "start", "note": "Review the export.",
        })
        self.board.action(self.fixture.owner, "advance-task", {
            "id": ticket, "transition": "assign-human", "on": self.fixture.responder_id,
            "note": "Which format?", "options": '["CSV", "JSON"]',
        })
        path = f"/api/v1/tasks/{ticket}"
        responder = self.fixture.responder
        request_id = self.board.call(responder, path).json["task"]["decision_request_id"]
        self.board.call(responder, path + "/ownership", method="POST", json={
            "action": "reassign", "owner": owner, "reason": "The approved external agent will use the answer.",
        })
        self.board.call(responder, path + "/decision", method="POST", json={
            "request_id": request_id, "choice": "CSV", "note": "Original HTTP answer.",
            "details": "Original HTTP rationale.",
        })
        task = self.board.call(responder, path).json["task"]
        task_id, answer_id = task["id"], task["event_id"]
        with closing(self.fixture.connect()) as db, write(db):
            self.assertTrue(answers.track_new_answer(db, task_id, request_id, answer_id))
        return ticket, task_id, request_id, answer_id

    def action(self, credentials, name, query=None, **options):
        return self.board.call(self.client, f"{self.enrollment}/actions/{name}",
                               headers=credentials, query_string=query, **options)

    def test_bearer_task_and_queue_reproject_stale_answers_before_disclosure(self):
        authorize = answers.authorize_disclosure
        for name in ("task", "my-queue"):
            with self.subTest(name=name):
                self.fixture.app.testing = False
                owner, credentials = self.enroll(name)
                questions = [self.question(owner) for _ in range(2 if name == "my-queue" else 1)]
                query = {"id": questions[0][0]} if name == "task" else {"state": "ready", "limit": "1"}
                read_key = "task" if name == "task" else "items"
                baseline = self.action(credentials, name, query).json[read_key]
                selected = baseline if name == "task" else baseline[0]
                key = next(question for question in questions if question[3] == selected["event_id"])
                self.assertIsNone(self.fixture.saved(key)["locked_at"])
                self.fixture.enable()
                observations = []

                def race(db, generations, **options):
                    if not observations:
                        self.fixture.edit(key, 1)
                    allowed = authorize(db, generations, **options)
                    observations.append((generations, options["viewer"], allowed))
                    return allowed

                with patch.object(answers, "authorize_disclosure", side_effect=race):
                    response = self.action(credentials, name, query)
                self.assertEqual(observations, [({key[3]: 1}, owner, False), ({key[3]: 2}, owner, True)])
                self.assertNotIn("Original HTTP", response.get_data(as_text=True))
                item = response.json[read_key]
                item = item if name == "task" else item[0]
                self.assertEqual((item["event_id"], item["note"]), (key[3], "JSON · Corrected HTTP answer."))
                self.assertNotIn("context", item)
                self.assertEqual(self.fixture.saved(key)["lock_reason"], "disclosure")
                with self.assertRaises(answers.EditConflict):
                    self.fixture.edit(key, 2)
                for omitted in (question for question in questions if question != key):
                    self.assertIsNone(self.fixture.saved(omitted)["locked_at"])

    def test_gate_and_bearer_permissions_leave_undisclosed_answers_editable(self):
        owner, credentials = self.enroll("task", "my-queue")
        _, other = self.enroll("task", "my-queue")
        nominee, title_only = self.enroll("my-next", "advance-task")
        key, cue = self.question(owner), self.question(nominee)
        foreign = self.fixture.decision()
        self.fixture.edit(key, 1)
        self.fixture.app.extensions["decision_answer_replay"] = True
        self.assertEqual(self.action(credentials, "task", {"id": key[0]}).json["task"]["note"],
                         "CSV · Original HTTP answer.")
        self.assertIsNone(self.fixture.saved(key)["locked_at"])

        self.fixture.enable()
        self.action(credentials, "task", {"id": key[0]}, method="HEAD", status=405)
        self.action(other, "task", {"id": key[0]}, status=404)
        self.assertEqual(self.action(other, "my-queue").json["items"], [])
        self.action(credentials, "task", {"id": foreign[0]}, status=403)
        self.action(title_only, "task", {"id": cue[0]}, status=403)
        self.action(title_only, "my-queue", status=403)
        offered = self.action(title_only, "my-next").json["work"]
        self.assertEqual((offered["key"], set(offered)), (cue[0], {"kind", "id", "key", "title"}))
        for answer in (key, foreign, cue):
            self.assertIsNone(self.fixture.saved(answer)["locked_at"])
        self.fixture.edit(cue, 1)
        self.assertEqual(self.fixture.saved(cue)["generation"], 2)
