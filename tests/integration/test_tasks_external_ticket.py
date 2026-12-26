"""Route unambiguous external wait reasons through the ordinary ticket dependency checks."""

from contextlib import closing
from uuid import UUID

import tasks_projects as projects
from tasks_ring1 import mark_private
from tasks_storage import write
from tasks_workflow_settings import DEFAULTS
import test_tasks_service as service


class ExternalTicketTest(service.BackendTestCase):
    def setUp(self):
        self.board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.board.doCleanups)
        self.board.setUp()
        app = self.board.app(portal_reader=True)
        self.owner, self.owner_id = self.board.login(app, "Avery")
        self.reviewer, self.reviewer_id = self.board.login(app, "Blake")
        self.source = self.start("Inspect the sample")
        self.blocker = self.start("Prepare the sample")

    def start(self, title, project="T"):
        ticket = self.board.action(self.owner, "create-task", {
            "title": title, "project": project, "step": "Read the sample.",
        })["receipt"].split()[0]
        self.board.action(self.owner, "advance-task", {
            "id": ticket, "transition": "start", "note": "Check the source.",
        })
        return ticket

    def task(self, ticket):
        return self.board.action(self.owner, "task", query_string={"id": ticket})["task"]

    def external(self, ticket, note, reason="A sample is pending.", status=200):
        self.board.action(self.owner, "advance-task", {
            "id": ticket, "transition": "wait", "on": "Example supplier", "note": note,
            "force": True, "force_reason": reason, "recheck_at": "2099-01-01T00:00:00Z",
        }, status=status)

    def test_one_distinct_ticket_becomes_a_dependency_and_keeps_the_reason(self):
        note = f"Verify {self.blocker} after the upload."
        reason = f"Only {self.blocker.lower()} can supply this sample."
        self.external(self.source, note, reason)
        task = self.task(self.source)
        self.assertEqual((task["waiting_on"], task["note"]), (self.blocker, note))
        self.assertEqual(task["context"]["blocked_by"], self.task(self.blocker)["id"])
        self.assertEqual(task["context"]["wait_override_reason"], reason)
        self.assertIsNone(task["reminder"])
        self.board.action(self.owner, "advance-task", {
            "id": self.blocker, "transition": "done", "note": "Uploaded.",
        })
        self.assertEqual(self.task(self.source)["state"], "ready")

    def test_ambiguous_terminal_or_restricted_references_do_not_link(self):
        with closing(self.board.connect()) as db, write(db):
            projects.register(db, "LAB", "Restricted", self.reviewer_id)
            mark_private(db, "LAB", [self.reviewer_id])
        secret = self.board.action(self.reviewer, "create-task", {
            "title": "Confidential sample", "project": "LAB", "step": "Inspect it.",
        })["receipt"].split()[0]
        done = self.start("Complete the first sample")
        self.board.action(self.owner, "advance-task", {"id": done, "transition": "done", "note": "Done."})
        closed = self.start("Remove an obsolete sample")
        self.board.action(self.owner, "close-task", {"id": closed, "reason": "Retired."})
        for refs in (f"{self.source} or {self.blocker}", secret, f"{secret} or {self.blocker}",
                     done, closed, "T-99999", "https://elsewhere.example/#task-2"):
            with self.subTest(refs=refs):
                ticket = self.start("Read the sample")
                self.external(ticket, f"Wait for evidence about {refs}.")
                task = self.task(ticket)
                self.assertEqual((task["waiting_on"], task["wait_kind"]), ("Example supplier", "external"))
                self.assertNotIn("blocked_by", task["context"])
                self.assertNotIn("Confidential sample", str(task))

    def test_inference_preserves_cycle_and_current_event_requirements(self):
        self.external(self.source, "Wait for upload.", f"See {self.blocker} for progress.")
        self.external(self.blocker, f"Depends on {self.source}.", status=409)
        self.assertEqual(self.task(self.blocker)["state"], "in_progress")
        with closing(self.board.connect()) as db, write(db):
            projects.set_owner(db, "T", self.owner_id, True)
        self.board.action(self.owner, "set-project-advanced-settings", {
            "project": "T", "revision": 0, "settings": {**DEFAULTS, "wait_evidence_required": True},
        })
        another = self.start("Verify the PDF")
        self.external(another, f"Await {self.blocker}.", status=409)
        self.assertEqual(self.task(another)["state"], "in_progress")

    def test_review_pins_the_dependency_before_approval(self):
        with closing(self.board.connect()) as db, write(db):
            projects.set_owner(db, "T", self.owner_id, True)
        self.board.action(self.owner, "set-wait-review-policy", {"project": "T", "required": True})
        note = f"The supplier will post the sample in {self.blocker}."
        self.external(self.source, note, status=409)
        proposed = {"id": self.source, "attempt_key": str(UUID(int=42)), "reviewer": self.reviewer_id,
                    "wait": {"external_actor": "Sample supplier", "note": note, "trigger": {
                        "event": "Sample uploaded", "actor": "Supplier", "evidence": "Attached sample",
                        "work_now": "Check the sample format.",
                    }}, "url": "https://example.test/proposal"}
        attempt = self.board.action(self.owner, "propose-wait", proposed)["attempt_id"]
        fields = {"id": self.source, "attempt_id": attempt}
        read = self.board.action(self.reviewer, "wait-verification", query_string=fields)["attempt"]
        self.assertEqual(read["wait"]["blocked_by"], self.blocker)
        self.assertEqual(read["target"]["event_id"], self.task(self.blocker)["event_id"])
        commit = {"id": self.source, "transition": "wait", "note": note, "wait_attempt_id": attempt}
        self.board.action(self.owner, "advance-task", commit, status=409)
        self.board.action(self.reviewer, "record-wait-verdict", {
            **fields, "verdict": "pass", "note": "Checked the trigger.", "url": "https://example.test/check",
        })
        self.board.action(self.owner, "advance-task", commit)
        self.assertEqual(self.task(self.source)["waiting_on"], self.blocker)
        self.board.action(self.owner, "close-task", {"id": self.blocker, "reason": "Canceled."})
        self.assertEqual(self.task(self.source)["state"], "ready")
        self.assertEqual(self.board.action(self.owner, "propose-wait", proposed)["attempt_id"], attempt)
