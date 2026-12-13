"""Exercise urgent handoffs through the effective guidance on a disposable board."""

from contextlib import closing
from datetime import datetime
from unittest.mock import patch

import tasks_agent_delivery as delivery
from tasks_guidance import AgentGuidance
import tasks_projects as projects
from tasks_storage import write
import test_tasks_service as service


class UrgentGuidanceTest(service.BackendTestCase):
    def setUp(self):
        self.board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.clock = self.enterContext(patch("tasks_core.timestamp", return_value="2030-04-01T16:00:00Z"))
        app = self.board.app(portal_reader=True)
        self.agent, self.key = self.board.login(app, "Avery")
        self.ticket = self.board.action(self.agent, "create-task", {
            "title": "Restore urgent report delivery", "step": "Check the missing recipient.",
        })["key"]

    def advance(self, transition, note, **options):
        self.board.action(self.agent, "advance-task", {
            "id": self.ticket, "transition": transition, "note": note, **options,
        })

    def test_same_blocker_after_two_scheduled_returns(self):
        def pickup():
            offer = self.board.action(self.agent, "my-next", query_string={"project": "T"})
            self.assertEqual(offer["work"]["key"], self.ticket)
            return offer["workflow_prompt"]["prompt"]

        first = pickup()
        for minute in (10, 20):
            self.advance("start", "Check one recipient's report.")
            until = f"2030-04-01T16:{minute}:00Z"
            self.advance("park", "Still waiting for access.", defer_until=until)
            self.clock.return_value = until
            self.advance("unpark", "Access check is due.")
            returned = pickup()
            self.assertIn("change approach", returned)
            self.assertIn("escalate", returned)
        self.advance("start", "Review the two missed checks.")
        cue, = self.board.action(self.agent, "my-ticket-cues", query_string={"project": "T"})["items"]
        self.assertIn("observable outcome", first)
        self.assertIn("owner", first)
        self.assertIn("next evidence", first)
        self.assertIn("change approach", cue["workflow_prompt"]["prompt"])
        self.assertIn("escalate", cue["workflow_prompt"]["prompt"])

    def test_running_sender_without_a_receipt_does_not_prove_delivery(self):
        at = self.clock.return_value
        with closing(self.board.connect()) as db, write(db):
            delivery.report(db, self.key, 0, revision="fixture", state="running", observed_at=at)
            status = delivery.status(db, {"agent_id": self.key}, can_edit=False, now=datetime.fromisoformat(at))
            self.assertEqual(status["delivery"]["state"], "enabled")
        history = self.board.action(self.agent, "my-ready-wake-history", query_string={
            "project": "T", "id": self.ticket,
        })
        self.assertEqual(history["items"], [])
        self.assertEqual(self.board.action(self.agent, "my-next")["work"]["key"], self.ticket)
        prompt = self.board.action(self.agent, "field-guidance")["prompts"]["end-task"]
        self.assertEqual(prompt["source"], "default")
        guidance = " ".join(prompt["prompt"].split())
        self.assertIn("affected user", guidance)
        self.assertIn("receipt and pickup separately", guidance)
        self.assertIn("keep the outcome open", guidance)

    def test_reopening_existing_ledger_preserves_custom_pickup_and_board_guidance(self):
        with closing(self.board.connect()) as db, write(db):
            projects.set_owner(db, "T", self.key, True)
        custom = "Call the shift supervisor before dispatch."
        self.board.call(self.agent, "/api/v1/projects/T/field-guidance", method="PUT",
                        json={"prompt": "ready-pickup", "guidance": custom})
        local = "Use the incident desk."
        app = self.board.app(portal_reader=True, agent_guidance=AgentGuidance(prompts={"stalled-follow-up": local}))
        reader, _ = self.board.login(app, "Blake")
        prompts = self.board.action(reader, "field-guidance")["prompts"]
        self.assertEqual(prompts["ready-pickup"], {"source": "project", "prompt": custom})
        self.assertEqual(prompts["stalled-follow-up"], {"source": "board", "prompt": local})
        self.assertIn("affected user", " ".join(prompts["end-task"]["prompt"].split()))
