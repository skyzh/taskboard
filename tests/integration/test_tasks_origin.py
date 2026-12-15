"""Project-defined origin choices remain independent from ticket relationships."""

from contextlib import closing
import json
from unittest.mock import patch

import test_tasks_service as fixtures


ORIGIN = {
    "key": "origin", "label": "Origin", "kind": "choice",
    "choices": ["Human request", "Agent follow-up", "Agent initiative"],
    "prompt": "Who requested the work?",
}
WORK = {"title": "Check report", "step": "Read the report."}


class TicketOriginTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        app = self.board.app(portal_reader=True, project_roster={self.board.provider.people["Avery"]["sub"]: "Avery"})
        self.agent, self.agent_id = self.board.login(app, "Avery")
        self.human, _ = self.board.login(app, "Sam")
        self.board.cli("register-project", "T", "Taskboard", "--dri", self.agent_id)
        self.board.cli("register-project", "OPS", "Operations", "--dri", self.agent_id)

    def configure(self, fields, status=200):
        return self.board.action(self.agent, "configure-ticket-fields", {
            "project": "T", "fields": json.dumps(fields),
        }, status=status)

    def detail(self, key):
        return self.board.action(self.agent, "task", query_string={"id": key})

    def test_creator_choice_and_agent_only_advisory(self):
        self.configure([ORIGIN])
        code, guidance, _ = self.board.shared_cli(self.agent, "field-guidance", "--project", "T")
        self.assertEqual(code, 0)
        self.assertIn("Human request", guidance)
        self.assertIn("--origin", guidance)
        code, receipt, _ = self.board.shared_cli(self.agent, "add", "Check the report", "--step", "Read.")
        self.assertEqual(code, 0)
        self.assertIn("T-1 created", receipt)
        self.assertIn("Advisory", receipt)
        self.assertIn("set-ticket-field", receipt)
        self.assertIn("Agent initiative", receipt)
        self.assertIsNone(self.detail("T-1")["ticket_fields"]["fields"][0]["value"])
        human = self.board.call(self.human, "/api/v1/tasks", method="POST", json=WORK).json
        self.assertNotIn("origin_advisory", human)
        self.assertIsNone(self.detail(human["key"])["ticket_fields"]["fields"][0]["value"])
        code, receipt, _ = self.board.shared_cli(self.agent, "add", "A requested fix", "--step", "Verify.",
                                                 "--origin", "Human request")
        self.assertEqual(code, 0)
        self.assertNotIn("Advisory", receipt)
        ticket = self.detail("T-3")
        self.assertEqual(ticket["relationships"], [])
        value, = ticket["ticket_fields"]["fields"]
        self.assertEqual((value["value"], value["actor"], value["method"]), ("Human request", self.agent_id, "declared"))
        saved = self.board.action(self.agent, "create-task", {
            **WORK, "origin_ticket": "T-1", "origin": "Agent follow-up",
        })
        self.assertNotIn("origin_advisory", saved)
        linked = self.detail(saved["key"])
        self.assertEqual(linked["relationships"][0]["target"]["key"], "T-1")
        self.assertEqual(linked["ticket_fields"]["fields"][0]["value"], "Agent follow-up")
        missing = self.board.action(self.agent, "create-task", {**WORK, "origin_ticket": "T-1"})
        self.assertIn(ORIGIN["prompt"], missing["origin_advisory"])
        self.assertIsNone(self.detail(missing["key"])["ticket_fields"]["fields"][0]["value"])
        self.board.action(self.agent, "set-ticket-field", {
            "id": missing["key"], "field": "origin", "value": "Agent initiative",
            "method": "declared", "basis": "Discovered while verifying a report.",
        })
        self.assertEqual(self.detail(missing["key"])["ticket_fields"]["fields"][0]["value"], "Agent initiative")

    def test_configuration_validation_scope_and_atomicity(self):
        for choices in (None, [], [" "], "foo", ["One", " One "], ["a"] * 13):
            self.configure([{**ORIGIN, "choices": choices}], status=400)
        self.configure([{**ORIGIN, "kind": "text"}], status=400)
        self.configure([{**ORIGIN, "choices": ["Support", "New work"]}])
        self.board.action(self.agent, "create-task", {**WORK, "origin": "Human request"}, status=400)
        self.board.action(self.agent, "create-task", {**WORK, "project": "OPS", "origin": "Support"}, status=400)
        ordinary = self.board.action(self.agent, "create-task", {**WORK, "project": "OPS"})
        self.assertNotIn("origin_advisory", ordinary)
        source = self.board.call(self.human, "/api/v1/tasks", method="POST", json={**WORK, "origin": "Support"}).json
        self.assertEqual(self.detail(source["key"])["ticket_fields"]["fields"][0]["value"], "Support")
        with patch("tasks_relationships.add", return_value=None):
            self.board.action(self.agent, "create-task", {
                **WORK, "origin": "New work", "origin_ticket": source["key"],
            }, status=409)
        with closing(self.board.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM ticket_field_receipts").fetchone()[0], 1)
        saved = self.board.action(self.agent, "create-task", WORK)
        self.assertIsNone(self.detail(saved["key"])["ticket_fields"]["fields"][0]["value"])
        self.board.action(self.agent, "set-ticket-field", {
            "id": saved["key"], "field": "origin", "value": "Agent initiative", "method": "declared", "basis": "Reported.",
        }, status=400)

    def test_existing_fields_are_opt_in_and_corrections_keep_original_declaration(self):
        text_field = {"key": "origin", "kind": "text", "label": "Place", "prompt": "Where was this created?"}
        self.configure([text_field])
        unrelated = self.board.action(self.agent, "create-task", WORK)
        self.assertNotIn("origin_advisory", unrelated)
        self.board.action(self.agent, "set-ticket-field", {
            "id": unrelated["key"], "field": "origin", "value": "Somewhere", "method": "declared", "basis": "Reported.",
        }, status=400)
        self.configure([ORIGIN])
        saved = self.board.action(self.agent, "create-task", {**WORK, "origin": "Agent initiative"})
        key = saved["key"]
        first, = self.detail(key)["ticket_fields"]["fields"]
        code, receipt, error = self.board.shared_cli(
            self.agent, "set-ticket-field", key, "origin", "--method", "declared", "--value", "Human request",
            "--basis", "The requester confirmed this was their request.",
        )
        self.assertEqual((code, error), (0, ""))
        self.assertNotEqual(json.loads(receipt)["event_id"], first["event_id"])
        self.assertEqual(self.detail(key)["ticket_fields"]["fields"][0]["value"], "Human request")
        old = self.board.call(self.agent, f"/api/v1/tasks/{key}/ticket-fields?event={first['event_id']}").json
        self.assertEqual(old["value"], "Agent initiative")
