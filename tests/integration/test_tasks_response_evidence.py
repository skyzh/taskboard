"""Signed owner follow-through on open and completed work."""

from contextlib import closing
import json
import re

import tasks_projects as projects
from tasks_storage import write
from tasks_workflow_settings import DEFAULTS
import test_tasks_service as fixtures


EVIDENCE = {"verified_by": "Compared the sample with the export.", "remaining": "None"}


class ResponseEvidenceTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        app = self.board.app(portal_reader=True)
        self.owner, self.owner_id = self.board.login(app, "Avery")
        self.other, _ = self.board.login(app, "Blake")
        self.human, self.human_id = self.board.login(app, "Sam")
        self.action = self.board.action
        with closing(self.board.connect()) as db, write(db):
            projects.set_owner(db, "T", self.owner_id, True)

    def enable(self):
        self.action(self.owner, "set-project-advanced-settings", {
            "project": "T", "revision": "0", "settings": {**DEFAULTS, "done_evidence_advisory": True},
        })

    def start(self, ticket):
        self.action(self.owner, "advance-task", {"id": ticket, "transition": "start", "note": "Check CSV."})

    def create(self, title, *, previous_owner=False):
        ticket = self.action(self.other if previous_owner else self.owner, "create-task", {
            "title": title, "step": "Review the export.",
        })["key"]
        if not previous_owner:
            self.start(ticket)
        return ticket

    def finish(self, ticket, transition, *, status=200, **fields):
        if transition == "done":
            return self.action(self.owner, "advance-task", {
                "id": ticket, "transition": "done", "note": "Verified the export.", **fields,
            }, status=status)
        return self.action(self.owner, "close-task", {
            "id": ticket, "reason": "The sample was superseded.", **fields,
        }, status=status)

    def question(self, ticket, sender):
        return self.action(sender, "raise-attention", {
            "id": ticket, "intent": "ask", "recipient": self.human_id,
            "reason": "Which export?", "selection_mode": "single", "options": '["CSV","JSON"]',
        })["id"]

    def responses(self, ticket):
        ask = self.question(ticket, self.owner)
        self.board.call(self.human, f"/api/v1/notifications/requests/{ask}/answer",
                        method="POST", json={"choice": "CSV"})
        self.action(self.owner, "advance-task", {
            "id": ticket, "transition": "assign-human", "on": self.human_id,
            "note": "Include headers?", "selection_mode": "single", "options": '["Include","Omit"]',
        })
        path = f"/api/v1/tasks/{ticket}"
        request = self.board.call(self.human, path).json["ticket_question"]["request_id"]
        self.board.call(self.human, path + "/decision", method="POST", json={"request_id": request, "choice": "Include"})
        decision = self.board.call(self.human, f"{path}/decision/{request}").json["answer"]["event_id"]
        self.start(ticket)
        self.action(self.owner, "set-ticket-feedback", {"id": ticket, "enabled": True})
        feedback = [self.action(self.human, "submit-ticket-feedback", {
            "id": ticket, "answer": text, "request_key": key,
        })["feedback"]["id"] for key, text in (("labels", "Use labels."), ("dates", "Include dates."))]
        return [f"ask:{ask}", f"decision:{decision}", *(f"feedback:{event}" for event in feedback)]

    def test_each_response_needs_its_own_recorded_outcome(self):
        self.enable()
        for transition in ("done", "close"):
            with self.subTest(transition=transition):
                ticket = self.create(f"Review responses before {transition}")
                references = self.responses(ticket)
                path = f"/api/v1/tasks/{ticket}"
                self.assertEqual(self.board.call(self.owner, path).json["task"]["state"], "in_progress")
                self.action(self.owner, "record-activity", {"id": ticket, "note": "Read all responses."})
                outcomes = [("action", "Exported CSV."), ("handoff", "Blake will add headers."),
                            ("decline", "Labels are already included."), ("action", "Added dates.")]
                for index, (disposition, note) in enumerate(outcomes):
                    rejection = self.finish(ticket, transition, status=409, **EVIDENCE)
                    self.assertEqual(rejection["code"], "DONE_EVIDENCE_REQUIRED")
                    self.assertCountEqual(re.findall(r"(?:ask|decision|feedback):\d+", rejection["error"]),
                                          references[index:])
                    self.assertEqual(self.board.call(self.owner, path).json["task"]["state"], "in_progress")
                    outcome = {"response_ref": references[index], "disposition": disposition}
                    self.action(self.owner, "record-activity", {"id": ticket, "note": note, **outcome})
                    events = self.board.call(self.owner, path + "/activity").json["items"]
                    saved, = [event for event in events if event["note"] == note]
                    self.assertIn(references[index], saved["label"])
                    self.assertIn(disposition, saved["label"])
                    self.assertEqual(saved["actor"], self.owner_id)
                    self.assertEqual(saved["context"]["response_acknowledgment"], outcome)
                self.finish(ticket, transition, **EVIDENCE)
                result = self.board.call(self.owner, path).json["task"]
                self.assertEqual(result["context"]["done_evidence"], EVIDENCE)
                self.assertEqual("closure" in result["context"], transition == "close")

    def test_pending_ask_survives_handoff_and_exception_records_reason(self):
        self.enable()
        for transition in ("done", "close"):
            with self.subTest(transition=transition):
                ticket = self.create(f"Inherited work for {transition}", previous_owner=True)
                ask = self.question(ticket, self.other)
                self.action(self.other, "handoff", {"id": ticket, "owner": self.owner_id, "note": "Check CSV."})
                self.start(ticket)
                rejected = self.finish(ticket, transition, status=409, **EVIDENCE)
                self.assertEqual(rejected["code"], "DONE_EVIDENCE_REQUIRED")
                self.assertIn(f"ask:{ask}", rejected["error"])
                self.action(self.owner, "record-activity", {
                    "id": ticket, "note": "Waiting on an answer.", "response_ref": f"ask:{ask}", "disposition": "action",
                }, status=409)
                self.finish(ticket, transition, status=400, force=True, **EVIDENCE)
                reason = "Only sample verification is in scope. Blake owns the format choice."
                self.finish(ticket, transition, force=True, force_reason=reason, **EVIDENCE)
                event = self.board.call(self.owner, f"/api/v1/tasks/{ticket}").json["task"]
                self.assertEqual(event["context"]["done_evidence"], {**EVIDENCE, "override_reason": reason})

    def test_cli_acknowledges_an_answer_before_closing(self):
        self.enable()
        ticket = self.create("Export superseded")
        ask = self.question(ticket, self.owner)
        self.board.call(self.human, f"/api/v1/notifications/requests/{ask}/answer",
                        method="POST", json={"choice": "CSV"})
        close = ("close", ticket, "Replaced by the CSV job.", "--verified-by", "Checked the job.", "--remaining", "None")
        code, _, error = self.board.shared_cli(self.owner, *close)
        self.assertNotEqual(code, 0)
        self.assertIn(f"ask:{ask}", error)
        code, _, error = self.board.shared_cli(self.owner, "log", ticket, "Avery owns CSV.",
                                               "--response-ref", f"ask:{ask}", "--disposition", "handoff")
        self.assertEqual((code, error), (0, ""))
        code, _, error = self.board.shared_cli(self.owner, *close)
        self.assertEqual((code, error), (0, ""))

    def test_acknowledgment_requires_owner_and_matching_ticket(self):
        self.enable()
        ticket = self.create("Collect answers")
        other = self.create("Independent export")
        reference = self.responses(ticket)[0]
        data = {"response_ref": reference, "disposition": "action", "note": "Exported CSV."}
        self.action(self.other, "record-activity", {"id": ticket, **data}, status=403)
        self.action(self.owner, "record-activity", {"id": other, **data}, status=409)
        self.assertIn(reference, self.finish(ticket, "done", status=409, **EVIDENCE)["error"])

    def test_done_owner_acknowledges_exact_answer_without_reopening(self):
        ticket = self.create("Review the export", previous_owner=True)
        ask = self.question(ticket, self.other)
        self.action(self.other, "handoff", {"id": ticket, "owner": self.owner_id, "note": "Check CSV."})
        self.start(ticket)
        self.finish(ticket, "done", **EVIDENCE)
        path = f"/api/v1/tasks/{ticket}"
        done = self.board.call(self.owner, path).json["task"]
        self.board.call(self.human, f"/api/v1/notifications/requests/{ask}/answer",
                        method="POST", json={"choice": "CSV"})
        ref = f"ask:{ask}"
        self.action(self.owner, "acknowledge-sent-response", {"id": ticket, "response_ref": ref}, status=404)
        code, output, error = self.board.shared_cli(self.other, "acknowledge-sent-response", ticket, ref)
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(json.loads(output)["response_ref"], ref)
        data = {"id": ticket, "note": "Verified the CSV export.", "response_ref": ref, "disposition": "action"}
        self.action(self.other, "record-activity", data, status=403)
        self.action(self.owner, "record-activity", {**data, "response_ref": f"ask:{ask + 1}"}, status=409)
        self.action(self.owner, "record-activity", {"id": ticket, "note": "Unrelated log."}, status=409)
        merge = {"schema": "taskboard-merge/v1", "action": "submit", "candidate": "a" * 40, "target": "main"}
        self.action(self.owner, "record-activity", {**data, "details": json.dumps(merge)}, status=409)
        code, _, error = self.board.shared_cli(self.owner, "log", ticket, data["note"],
                                               "--response-ref", ref, "--disposition", "action")
        self.assertEqual((code, error), (0, ""))
        self.action(self.owner, "record-activity", data, status=409)
        current = self.board.call(self.owner, path).json["task"]
        self.assertEqual(current["state"], "done")
        self.assertEqual(current["context"]["done_evidence"], EVIDENCE)
        for field in ("event_id", "note", "context"):
            self.assertEqual(current[field], done[field])
        events = self.board.call(self.owner, path + "/activity").json["items"]
        saved, = [event for event in events if event["context"].get("response_acknowledgment")]
        self.assertEqual(saved["actor"], self.owner_id)
        self.assertEqual(saved["context"]["response_acknowledgment"], {"response_ref": ref, "disposition": "action"})

    def test_sent_history_and_private_receipts_on_done(self):
        ticket = self.create("Verify sent answers")
        ask, decision, *_ = self.responses(ticket)
        self.finish(ticket, "done", **EVIDENCE)
        path = f"/api/v1/tasks/{ticket}"
        before = self.board.call(self.owner, path).json["task"]
        activity = self.board.call(self.owner, path + "/activity").json
        query = {"id": ticket, "include_answered": "true"}

        def sent(actor, **fields):
            return self.action(actor, "my-sent-requests", query_string={**query, **fields})

        items = sent(self.owner)["items"]
        self.assertEqual(len(items), 2)
        self.assertEqual(sent(self.other)["items"], [])
        self.assertEqual(self.board.call(self.human, path + "/sent-requests", query_string=query).json["items"], [])
        self.assertEqual(self.board.call(self.owner, path + "/sent-requests").json["items"], [])
        self.assertEqual(self.board.call(self.owner, path + "/sent-requests", query_string=query).json["items"], items)
        by_ref = {item["response_ref"]: item for item in items}
        self.assertEqual(by_ref[ask]["answer"], "CSV")
        self.assertNotIn("answer_event_id", by_ref[ask])
        self.assertIn("Include", by_ref[decision]["answer"])
        self.assertEqual(by_ref[decision]["answer_event_id"], int(decision.split(":")[1]))
        first = sent(self.owner, limit=1)
        second = sent(self.owner, limit=1, before=first["next_cursor"])
        self.assertEqual(first["items"] + second["items"], items)
        self.assertIsNone(second["next_cursor"])
        for ref in (ask, decision):
            data = {"id": ticket, "response_ref": ref}
            self.action(self.other, "acknowledge-sent-response", data, status=404)
            saved = self.action(self.owner, "acknowledge-sent-response", data)
            self.assertEqual(self.action(self.owner, "acknowledge-sent-response", data), saved)
            self.assertTrue(saved["acknowledged_at"])
        self.assertTrue(all(item["acknowledged_at"] for item in sent(self.owner)["items"]))
        self.assertEqual(self.board.call(self.owner, path).json["task"], before)
        self.assertEqual(self.board.call(self.owner, path + "/activity").json, activity)

    def test_done_owner_can_acknowledge_decision_but_not_feedback(self):
        ticket = self.create("Review the chosen format")
        _, decision, feedback, _ = self.responses(ticket)
        self.finish(ticket, "done", **EVIDENCE)
        data = {"id": ticket, "note": "Confirmed the export headers.", "disposition": "action"}
        self.action(self.owner, "record-activity", {**data, "response_ref": feedback}, status=409)
        self.action(self.owner, "record-activity", {**data, "response_ref": decision})
        self.assertEqual(self.board.call(self.owner, f"/api/v1/tasks/{ticket}").json["task"]["state"], "done")

    def test_closed_ticket_remains_locked_for_outstanding_answers(self):
        ticket = self.create("Superseded export")
        ask = self.question(ticket, self.owner)
        self.board.call(self.human, f"/api/v1/notifications/requests/{ask}/answer",
                        method="POST", json={"choice": "CSV"})
        self.finish(ticket, "close", **EVIDENCE)
        denied = self.action(self.owner, "record-activity", {
            "id": ticket, "note": "Checked CSV.", "response_ref": f"ask:{ask}", "disposition": "action",
        }, status=409)
        self.assertIn("read-only", denied["error"])

    def test_reopening_feedback_requires_its_own_outcome_and_close_evidence(self):
        self.enable()
        ticket = self.create("Verify the original CSV")
        self.action(self.owner, "set-ticket-feedback", {"id": ticket, "enabled": True})
        self.finish(ticket, "done", **EVIDENCE)
        saved = self.action(self.human, "submit-ticket-feedback", {
            "id": ticket, "answer": "Check another sample.", "request_key": "another",
        })
        self.assertEqual(saved["ready_event_id"], saved["feedback"]["id"])
        ref = f"feedback:{saved['ready_event_id']}"
        self.start(ticket)
        self.assertIn(ref, self.finish(ticket, "close", status=409, **EVIDENCE)["error"])
        self.action(self.owner, "record-activity", {
            "id": ticket, "note": "Compared the second sample.", "response_ref": ref, "disposition": "action",
        })
        for missing in EVIDENCE:
            supplied = {key: value for key, value in EVIDENCE.items() if key != missing}
            error = self.finish(ticket, "close", status=409, **supplied)
            self.assertEqual(error["code"], "DONE_EVIDENCE_REQUIRED")
            self.assertIn(missing, error["error"])
            self.assertNotIn(next(iter(supplied)), error["error"])
        self.finish(ticket, "close", **EVIDENCE)

    def test_request_evidence_is_optional_and_never_blocks_or_changes_a_retry(self):
        ticket = self.create("Export")
        request = {"id": ticket, "intent": "ask", "recipient": self.human_id, "request_key": "missing",
                   "reason": "Which export?", "selection_mode": "single", "options": '["CSV","JSON"]'}
        original = self.action(self.owner, "raise-attention", request)
        self.assertNotIn("evidence_advisory", original)
        retry = self.action(self.owner, "raise-attention", {**request, "check_evidence": "true"})
        self.assertEqual(original["id"], retry["id"])
        self.assertIn("No evidence link", retry["evidence_advisory"])
        self.action(self.owner, "raise-attention", {**request, "check_evidence": "invalid"}, status=400)
        cli = self.create("Send the decision")
        code, out, err = self.board.shared_cli(self.owner, "raise-attention", cli, "Check the CSV.",
                                               "--on", self.human_id, "--intent", "fyi", "--check-evidence")
        self.assertEqual(code, 0, err)
        self.assertIn("No evidence link", out)

    def test_evidence_checks_do_not_disclose_target_or_membership_details(self):
        with closing(self.board.connect()) as db, write(db):
            projects.register(db, "LAB", "Other project", self.owner_id)
        target = self.action(self.owner, "create-task", {
            "title": "Other instructions", "step": "Read it.", "project": "LAB",
        })["key"]
        base = fixtures.ORIGIN + fixtures.BASE
        url = f"{base}/tickets/{target}"
        event = self.action(self.owner, "task", query_string={"id": target})["task"]["event_id"]

        def send(url):
            return self.action(self.owner, "raise-attention", {
                "id": self.create("Check a source"), "intent": "fyi",
                "recipient": self.human_id, "reason": "Check the CSV.", "check_evidence": True,
                "url": url, "label": "Private example",
            })

        self.assertNotIn("evidence_advisory", send(url))
        self.assertNotIn("evidence_advisory", send(f"{base}/activity/events/{event}"))
        with closing(self.board.connect()) as db, write(db):
            db.execute("INSERT INTO project_dri_removals (project, principal, preview, receipt) VALUES (?, ?, ?, ?)",
                       ("LAB", self.human_id, "{}", "{}"))
        hidden = send(url)["evidence_advisory"]
        self.assertEqual(hidden, send(f"{base}/activity/events/{event}")["evidence_advisory"])
        self.assertEqual(hidden, send("https://example.invalid/private")["evidence_advisory"])
        self.assertEqual(hidden, send(f"{base}/tickets/T-99999")["evidence_advisory"])
        for text in ("LAB", "Private example", "Other instructions", self.human_id, url):
            self.assertNotIn(text, hidden)

    def test_default_allows_unacknowledged_responses_without_evidence(self):
        for transition in ("done", "close"):
            with self.subTest(transition=transition):
                ticket = self.create(f"Default settings for {transition}")
                self.responses(ticket)
                self.finish(ticket, transition)
                result = self.board.call(self.owner, f"/api/v1/tasks/{ticket}").json["task"]
                self.assertNotIn("done_evidence", result["context"])
