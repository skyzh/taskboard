"""A sender's review should neither defer nor answer the recipient's Inbox item."""

import json
from unittest.mock import patch

import test_tasks_service as fixture


class RequestReviewWebTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        app = self.board.app(portal_reader=True)
        self.owner, _ = self.board.login(app, "Avery")
        self.receiver, self.sam = self.board.login(app, "Sam")
        self.peer, self.peer_id = self.board.login(app, "Blake")

    def test_question_review_preserves_recipient_defer_and_answer(self):
        self.check_review("request")

    def test_decision_review_preserves_recipient_defer_and_answer(self):
        self.check_review("decision")

    def check_review(self, kind):
        action, call = self.board.action, self.board.call
        review = "2030-05-01T09:00:00Z"
        recipient_due = "2030-05-01T10:00:00Z"
        follow_up = "2030-05-01T11:00:00Z"
        inbox = "/api/v1/notifications/inbox?view=unified&type=question"
        evidence = "Neither file has been approved."

        with patch("tasks_core.timestamp", return_value="2030-05-01T08:00:00Z"):
            ticket = action(self.owner, "create-task", {"title": "Sample", "step": "Choose a file."})["key"]
            sent = f"/api/v1/tasks/{ticket}/sent-requests?include_answered=true"
            common = {"id": ticket, "options": '["First", "Last"]', "review_at": review}
            if kind == "request":
                identifier = action(self.owner, "raise-attention", {
                    **common, "recipient": self.sam, "intent": "ask", "reason": "Which file?",
                })["id"]
                reminder = f"/api/v1/notifications/requests/{identifier}/reminder"
                answer = f"/api/v1/notifications/requests/{identifier}/answer"
            else:
                action(self.owner, "advance-task", {"id": ticket, "transition": "start", "note": "Check files."})
                action(self.owner, "advance-task", {
                    **common, "transition": "assign-human", "on": self.sam, "note": "Which file?",
                })
                decision, = call(self.receiver, "/api/v1/notifications/decisions").json["items"]
                identifier = decision["decision_request_id"]
                reminder = f"/api/v1/notifications/decisions/{ticket}/{identifier}/reminder"
                answer = f"/api/v1/tasks/{ticket}/decision"
            call(self.receiver, reminder, method="PUT", json={"at": recipient_due})
            action(self.owner, "adjust-ask", {
                "id": ticket, "request_id": identifier, "kind": kind, "expected_revision": 0,
                "prompt": "Which sample file?",
            })

        with patch("tasks_core.timestamp", return_value=review):
            review_kind = "question_review" if kind == "request" else "decision_review"
            cue_key = f"{review_kind}:{identifier}:{review}"
            cue, = action(self.owner, "my-requested-asks", query_string={"cue_key": cue_key})["items"]
            self.assertEqual((cue["cue_key"], cue["question"]), (cue_key, "Which sample file?"))
            action(self.owner, "review-request", {
                "cue_key": cue["cue_key"], "at": follow_up, "evidence": evidence,
            })
            self.assertEqual(call(self.receiver, inbox).json["items"], [])
            deferred, = call(self.receiver, inbox + "&state=deferred").json["items"]
            self.assertEqual((deferred["id"], deferred["remind_on"]), (identifier, recipient_due))
            self.assertTrue(deferred["item"]["edited"])
            for view in (deferred, call(self.receiver, f"/api/v1/tasks/{ticket}").json,
                         call(self.peer, f"/api/v1/tasks/{ticket}/activity").json):
                serialized = json.dumps(view)
                for private in (evidence, review, follow_up):
                    self.assertNotIn(private, serialized)
            self.assertEqual(call(self.peer, sent).json["items"], [])

        with patch("tasks_core.timestamp", return_value=recipient_due):
            opened, = call(self.receiver, inbox).json["items"]
            self.assertEqual(opened["key"], deferred["key"])
            self.assertEqual(opened["item"]["reason" if kind == "request" else "note"], "Which sample file?")
            payload = {"selected_choices": ["Last"]}
            if kind == "decision":
                payload["request_id"] = identifier
            call(self.receiver, answer, method="POST", json=payload)

        with patch("tasks_core.timestamp", return_value=follow_up):
            closed, = call(self.receiver, inbox + "&state=history").json["items"]
            self.assertEqual((closed["key"], closed["receipt"]["status"]), (deferred["key"], "answered"))
            receipt, = call(self.owner, sent).json["items"]
            self.assertEqual((receipt["id"], receipt["reason"], receipt["answer"]),
                             (identifier, "Which sample file?", "Last"))
            pending = action(self.owner, "my-requested-asks", query_string={
                "cue_key": f"{review_kind}:{identifier}:{follow_up}",
            })["items"]
            self.assertFalse(any(item["cue_key"] for item in pending))

    def test_configured_interval_follows_requester_after_handoff_and_stops_on_late_answer(self):
        from contextlib import closing
        import tasks_storage
        import tasks_workflow_settings as settings

        action = self.board.action
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            settings.save(db, "T", 0, {**settings.DEFAULTS, "waiting_review_hours": 5})
        with patch("tasks_core.timestamp", return_value="2030-05-01T08:00:00Z"):
            ticket = action(self.owner, "create-task", {"title": "Export", "step": "Check formats."})["key"]
            send = {"id": ticket, "recipient": self.sam, "intent": "ask", "reason": "Which format?",
                    "options": '["CSV","JSON"]', "request_key": "choose"}
            number = action(self.owner, "raise-attention", send)["id"]
            action(self.owner, "raise-attention", {**send, "review_at": "2030-05-01T12:00:00Z"}, status=409)
            action(self.owner, "change-ownership", {
                "id": ticket, "action": "reassign", "owner": self.peer_id, "reason": "Hand over the export.",
            })
        due = "2030-05-01T13:00:00Z"
        cue = f"question_review:{number}:{due}"
        request = {"cue_key": cue, "at": "2030-05-02T14:00:00Z", "evidence": "Checked the new owner’s report."}
        with patch("tasks_core.timestamp", return_value="2030-05-02T13:00:00Z"):
            self.assertEqual(action(self.owner, "my-next", query_string={
                "timed_ask_rechecks": "true",
            })["ask_recheck"]["cue_key"], cue)
            action(self.peer, "review-request", request, status=404)
            self.board.call(self.receiver, f"/api/v1/notifications/requests/{number}/answer",
                            method="POST", json={"selected_choices": ["CSV"]})
            action(self.owner, "review-request", request, status=404)
            self.assertEqual(action(self.owner, "my-requested-asks")["items"], [])
            saved = action(self.peer, "task", query_string={"id": ticket})["task"]
            self.assertEqual((saved["state"], saved["dri"]), ("ready", self.peer_id))
