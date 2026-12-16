"""Signed request authoring, retry identity and private FYI tag revisions."""

from contextlib import closing
import json

import test_tasks_service as service
from tasks_storage import SCHEMA_REVISION_TABLE, write


class RequestTagAuthoringTest(service.BackendTestCase):
    def setUp(self):
        self.board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        app = self.board.app(portal_reader=True)
        self.sender, _ = self.board.login(app, "Avery")
        self.reader, self.sam = self.board.login(app, "Sam")
        _, self.quinn = self.board.login(app, "Quinn")
        self.action = self.board.action
        self.action(self.sender, "create-task", {"title": "Review findings", "step": "Send a report."})

    def cli(self, *args):
        status, output, error = self.board.shared_cli(self.sender, *args)
        self.assertEqual((status, error), (0, ""), output)
        return output

    def test_request_tags_are_independent_of_each_other_and_ticket_tags(self):
        self.cli("raise-attention", "T-1", "What should we do?", "--audience", "team",
                 "--request-key", "team-one", "--tag", "size:s", "--tag", "triage", "--tag", "size:s")
        team = {"id": "T-1", "reason": "What should we do?", "audience": "team", "request_key": "team-one"}
        self.action(self.sender, "raise-attention", {**team, "tags": ["size:s", "triage"]})
        self.action(self.sender, "raise-attention", {**team, "tags": ["size:l"]}, status=409)
        self.assertEqual(json.loads(self.cli("team-asks", "--tag", "size:m"))["items"], [])
        item, = json.loads(self.cli("team-asks", "--tag", "size:s"))["items"]
        self.assertEqual(item["tags"], ["size:s", "triage"])
        url = "/api/v1/tasks/T-1/needs-you"
        person = {"kind": "attention", "recipient": self.sam, "options": ["Yes", "No"], "reason": "Try this?"}
        for invalid in ([None], [" "], ["x" * 121], ["tag"] * 21, "size:m", {}):
            self.board.call(self.sender, url, method="POST", json={**person, "tags": invalid}, status=400)
        self.board.call(self.sender, url, method="POST", json={**person, "tags": [" size:m ", "Design"]})
        with closing(self.board.connect()) as db:
            rows = db.execute("SELECT tags FROM attention_requests ORDER BY id").fetchall()
            self.assertEqual([json.loads(row["tags"]) for row in rows], [["size:s", "triage"], ["size:m", "Design"]])
            self.assertEqual(db.execute("SELECT COUNT(*) AS n FROM task_tags").fetchone()["n"], 0)

    def test_edit_fyi_preserves_replaces_and_clears_tags(self):
        fyi = {"id": "T-1", "recipient": self.sam, "intent": "fyi", "reason": "First report.",
               "request_key": "one-fyi", "tags": ["size:l", "draft"]}
        sent = self.action(self.sender, "raise-attention", fyi)
        request = {"id": "T-1", "request_id": sent["id"]}
        edit = ("edit-fyi", "T-1", str(sent["id"]), "Revised report.", "--expected-revision")
        self.assertEqual(json.loads(self.cli(*edit, "0"))["revision"], 1)
        tagged = (*edit, "1", "--tag", "size:s", "--tag", "ready")
        self.assertEqual(json.loads(self.cli(*tagged))["revision"], 2)
        self.assertEqual(json.loads(self.cli(*edit, "2", "--clear-tags"))["revision"], 3)
        self.assertEqual(json.loads(self.cli(*tagged))["revision"], 2)
        self.action(self.sender, "edit-fyi", {**request, "expected_revision": 1, "reason": "Revised report."}, status=409)
        self.assertEqual(self.action(self.sender, "raise-attention", fyi), sent)
        self.action(self.sender, "raise-attention", {**fyi, "tags": []}, status=409)
        self.action(self.sender, "raise-attention", {**fyi, "request_key": "second-fyi"}, status=409)
        history = self.action(self.sender, "fyi-revisions", query_string=request)["items"]
        self.assertEqual([item["tags"] for item in history], [["size:s", "ready"], fyi["tags"], fyi["tags"]])
        current, = self.action(self.sender, "my-sent-requests", query_string={"id": "T-1"})["items"]
        self.assertFalse(current.get("tags"))

    def test_decision_redirect_preserves_tags_and_retry_checks_them(self):
        self.action(self.sender, "advance-task", {"id": "T-1", "transition": "start", "note": "Inspect."})
        self.cli("assign-human", "T-1", "Proceed?", "--on", self.sam, "--option", "Yes", "--option", "No",
                 "--request-key", "tagged-decision", "--tag", "size:m", "--tag", "design")
        self.action(self.sender, "advance-task", {
            "id": "T-1", "transition": "assign-human", "note": "Proceed?", "on": self.sam,
            "options": '["Yes", "No"]', "request_key": "tagged-decision", "tags": ["size:l"],
        }, status=409)
        self.action(self.sender, "advance-task", {
            "id": "T-1", "transition": "redirect-decision", "on": self.quinn, "note": "Ask the reviewer.",
        })
        with closing(self.board.connect()) as db:
            rows = db.execute("SELECT context FROM events WHERE action IN ('assign-human', 'redirect-decision')").fetchall()
            self.assertEqual([json.loads(row["context"])["tags"] for row in rows], [["size:m", "design"]] * 2)

    def test_older_board_keeps_untagged_writes_and_rejects_tags(self):
        with closing(self.board.connect()) as db, write(db):
            db.execute("ALTER TABLE attention_requests DROP COLUMN tags")
            db.execute("ALTER TABLE attention_fyi_revisions DROP COLUMN tags")
            db.execute(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = '0022_wake_audit'")
        fyi = {"id": "T-1", "recipient": self.sam, "intent": "fyi", "reason": "First report.", "request_key": "one"}
        team = {"id": "T-1", "audience": "team", "reason": "Which route?", "request_key": "two"}
        decision = {"id": "T-1", "transition": "assign-human", "on": self.sam, "note": "Proceed?",
                    "options": '["Yes", "No"]', "request_key": "three"}
        self.action(self.sender, "advance-task", {"id": "T-1", "transition": "start", "note": "Inspect."})
        for command, fields in (("raise-attention", fyi), ("raise-attention", team), ("advance-task", decision)):
            error = self.action(self.sender, command, {**fields, "tags": ["size:s"]}, status=409)
            self.assertIn("0024", error["error"])
        posted = self.action(self.sender, "raise-attention", fyi)
        ref = {"id": "T-1", "request_id": posted["id"]}
        edit = {**ref, "expected_revision": 0, "reason": "Updated report."}
        self.action(self.sender, "edit-fyi", {**edit, "tags": []}, status=409)
        updated = self.action(self.sender, "edit-fyi", edit)
        self.assertEqual(self.action(self.sender, "edit-fyi", edit), updated)
        self.assertEqual(self.action(self.sender, "raise-attention", fyi), posted)
        prior, = self.action(self.sender, "fyi-revisions", query_string=ref)["items"]
        self.assertEqual(prior["reason"], fyi["reason"])
        self.assertNotIn("tags", prior)
        sent = self.action(self.sender, "raise-attention", team)
        self.assertEqual(self.action(self.sender, "raise-attention", team), sent)
        self.action(self.sender, "advance-task", decision)
