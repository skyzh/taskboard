"""Verify shared, advisory recipient capacity through the signed service."""

from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier

import test_tasks_service as fixture


class AskCapacityTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        app = self.board.app(portal_reader=True, project_admin_subject=self.board.provider.people["Sam"]["sub"])
        self.owner, _ = self.board.login(app, "Avery")
        self.peer, self.blake = self.board.login(app, "Blake")
        self.receiver, self.sam = self.board.login(app, "Sam")
        self.action = self.board.action

    def ticket(self, client):
        return self.action(client, "create-task", {"title": "Review a sample", "step": "Check the fixture."})["key"]

    def question(self, ticket, effort, **changes):
        return {
            "id": ticket, "recipient": self.sam, "request_key": f"sample-{ticket}", "intent": "ask",
            "reason": "Should we publish the sample?", "options": '["Publish", "Wait"]',
            "priority": "normal", "effort": effort, "needed_by": "2031-01-02", "time_zone": "America/Los_Angeles",
            **changes,
        }

    def preview(self, ticket, effort="M"):
        return self.action(self.owner, "ask-capacity", query_string={
            "id": ticket, "recipient": self.sam, "effort": effort,
        })

    def test_corrections_stay_private_and_an_answer_closes_the_edit_window(self):
        for kind in ("request", "decision"):
            with self.subTest(kind=kind):
                ticket = self.ticket(self.owner)
                if kind == "request":
                    initial = self.question(ticket, "M")
                    sent = self.action(self.owner, "raise-attention", initial)
                    identifier = sent["id"]
                else:
                    self.action(self.owner, "advance-task", {"id": ticket, "transition": "start", "note": "Review."})
                    sent = self.action(self.owner, "advance-task", {
                        "id": ticket, "transition": "assign-human", "on": self.sam, "request_key": "decision",
                        "note": "Choose a sample.", "options": '["Publish", "Wait"]', "effort": "M",
                        "priority": "normal", "needed_by": "2031-01-01", "time_zone": "UTC",
                    })
                    identifier = sent["editable"][0]["id"]
                draft = {"id": ticket, "request_id": identifier, "kind": kind,
                         "expected_revision": 0, "prompt": "Publish sample 7?"}
                self.action(self.peer, "adjust-ask", draft, status=403)
                self.action(self.owner, "adjust-ask", draft)
                self.action(self.owner, "adjust-ask", {**draft, "prompt": "Wrong copy?"}, status=409)
                edit = {**draft, "expected_revision": 1, "prompt": "Publish sample 8?"}
                self.action(self.owner, "adjust-ask", edit)
                self.action(self.owner, "adjust-ask", {
                    "id": ticket, "request_id": identifier, "kind": kind, "expected_revision": 2, "priority": "high",
                })
                current, = self.preview(ticket)["editable"]
                self.assertEqual((current["reason"], current["revision"]), (edit["prompt"], 3))
                inbox = self.board.call(self.receiver, "/api/v1/notifications/inbox", query_string={
                    "view": "unified", "type": "question", "project": "T",
                }).json
                row, = inbox["items"]
                self.assertEqual((row["id"], row["kind"]), (identifier, kind))
                self.assertTrue(row["item"]["edited"])
                self.assertEqual(row["item"]["reason" if kind == "request" else "note"], edit["prompt"])
                self.assertNotIn(draft["prompt"], json.dumps(inbox))
                outstanding, = self.action(self.owner, "my-requested-asks")["items"]
                self.assertEqual(outstanding["question"], edit["prompt"])
                path = f"/api/v1/tasks/{ticket}"
                detail = self.board.call(self.receiver, path).json
                if kind == "request":
                    ticket_ask, = detail["ticket_asks"]
                    self.assertEqual((ticket_ask["priority"], ticket_ask["urgency_level"]), ("high", 5))
                self.assertIn(edit["prompt"], json.dumps(detail))
                self.assertNotIn(edit["prompt"], json.dumps(self.board.call(self.peer, path).json))
                activity = self.action(self.peer, "task-activity", query_string={"id": ticket})
                self.assertNotIn(draft["prompt"], json.dumps(activity))
                self.assertNotIn(edit["prompt"], json.dumps(activity))
                if kind == "request":
                    retry = self.action(self.owner, "raise-attention", initial)
                    self.assertEqual(retry["id"], identifier)
                    self.board.call(self.receiver, f"/api/v1/notifications/requests/{identifier}/answer",
                                    method="POST", json={"selected_choices": ["Wait"]})
                else:
                    self.board.call(self.receiver, f"/api/v1/tasks/{ticket}/decision", method="POST",
                                    json={"request_id": identifier, "selected_choices": ["Wait"]})
                self.action(self.owner, "adjust-ask", {**draft, "expected_revision": 3}, status=409)
                history = self.board.call(self.receiver, "/api/v1/notifications/inbox", query_string={
                    "view": "unified", "type": "question", "project": "T", "state": "history",
                }).json
                closed = next(item for item in history["items"] if item["key"] == row["key"])
                self.assertEqual(closed["receipt"]["status"], "answered")
                sent_row, = self.action(self.owner, "my-sent-requests", query_string={
                    "id": ticket, "include_answered": "true",
                })["items"]
                for record in (closed, sent_row):
                    self.assertEqual((record["urgency_level"], record["urgency_scale"], record["urgency_label"]),
                                     (5, 6, "Urgent"))
                saved = self.board.call(self.receiver, "/api/v1/notifications/ask-history").json["items"]
                receipt = next(item for item in saved if item["ticket"] == ticket)
                self.assertEqual((receipt["question"], receipt["outcome"]), (edit["prompt"], "Wait"))
                self.assertEqual(closed["item"]["reason" if kind == "request" else "note"], edit["prompt"])

    def test_deleted_decision_keeps_its_routing_but_hides_the_correction(self):
        ticket = self.ticket(self.owner)
        self.action(self.owner, "advance-task", {"id": ticket, "transition": "start", "note": "Review."})
        self.action(self.owner, "advance-task", {
            "id": ticket, "transition": "assign-human", "on": self.sam,
            "note": "Which sample?", "options": '["First", "Last"]',
        })
        sent, = self.preview(ticket)["editable"]
        draft = {"id": ticket, "request_id": sent["id"], "kind": "decision",
                 "expected_revision": 0, "prompt": "Choose the beta sample."}
        self.action(self.owner, "adjust-ask", draft)
        self.action(self.owner, "delete-activity", {"id": ticket, "event": sent["id"]})
        self.action(self.owner, "adjust-ask", {**draft, "expected_revision": 1}, status=409)
        view = self.board.call(self.receiver, f"/api/v1/tasks/{ticket}").json["task"]
        self.assertEqual((view["decision_request_id"], view["note"]), (sent["id"], ""))
        self.assertEqual(self.preview(ticket)["editable"][0]["reason"], "")

    def test_preview_adjustment_retry_and_withdrawal(self):
        for effort in ("L", "M"):
            private = self.question(self.ticket(self.peer), effort, reason="Only Blake can edit this request.")
            self.action(self.peer, "raise-attention", private)
        ticket = self.ticket(self.owner)
        draft = self.question(ticket, "M")
        preview = self.preview(ticket)
        self.assertEqual(preview["editable"], [])
        self.assertNotIn(private["reason"], json.dumps(preview))
        self.assertEqual([preview["capacity"][key] for key in ("used", "limit", "projected")], [5, 6, 7])
        sent = self.action(self.owner, "raise-attention", draft)
        self.assertEqual(sent["capacity"]["used"], 7)
        self.assertNotIn(private["reason"], json.dumps(sent))

        editable, = self.preview(ticket)["editable"]
        self.assertEqual((editable["ticket"], editable["id"]), (ticket, sent["id"]))
        change = {"id": ticket, "request_id": sent["id"], "kind": "request",
                  "expected_revision": editable["revision"], "priority": "high"}
        self.action(self.peer, "adjust-ask", change, status=403)
        self.action(self.owner, "adjust-ask", {**change, "effort": "L"}, status=400)
        self.action(self.owner, "adjust-ask", change)
        changed = self.preview(ticket)
        self.assertEqual(changed["capacity"]["used"], 7)
        updated, = changed["editable"]
        self.assertEqual(updated["priority"], "high")
        self.action(self.owner, "adjust-ask", {**change, "effort": "S"}, status=409)
        self.action(self.owner, "adjust-ask", {**change, "expected_revision": updated["revision"], "effort": "S"})
        receipt, = self.action(self.owner, "my-sent-requests", query_string={"id": ticket})["items"]
        self.assertEqual((receipt["effort"], receipt["priority"], receipt["capacity"]["used"]), ("S", "high", 6))

        # A lost send response can arrive after an adjustment. Retry must not revert the edit.
        retry = self.action(self.owner, "raise-attention", draft)
        self.assertEqual(retry["id"], sent["id"])
        self.assertEqual(retry["capacity"], sent["capacity"])
        self.action(self.owner, "raise-attention", {**draft, "effort": "S"}, status=409)
        receipt, = self.action(self.owner, "my-sent-requests", query_string={"id": ticket})["items"]
        self.assertEqual((receipt["effort"], receipt["priority"], receipt["capacity"]["used"]), ("S", "high", 6))
        self.action(self.owner, "cancel-attention", {"id": ticket, "request_id": sent["id"]})
        recovered = self.preview(ticket)
        self.assertEqual(recovered["capacity"]["used"], 5)
        self.assertEqual(recovered["editable"], [])

    def test_invalid_metadata_does_not_consume_the_request_key(self):
        ticket = self.ticket(self.owner)
        draft = self.question(ticket, "M")
        for fields in ({"effort": "XL"}, {"needed_by": "2031-02-30"}, {"time_zone": "Unknown/Zone"}):
            with self.subTest(fields=fields):
                self.action(self.owner, "raise-attention", {**draft, **fields}, status=400)
        self.assertEqual(self.preview(ticket)["capacity"]["used"], 0)
        sent = self.action(self.owner, "raise-attention", draft)
        self.assertEqual(sent["capacity"]["used"], 2)

    def test_overflow_starts_at_first_excess_and_recomputes_after_edits(self):
        def budget(limit):
            self.action(self.receiver, "save-ask-policy", {
                "limit": limit, "weights": json.dumps({"S": 1, "M": 2, "L": 3}),
                "labels": json.dumps({"low": "Low", "normal": "Normal", "high": "Urgent"}),
            })

        def flags():
            rows = self.board.call(self.receiver, "/api/v1/notifications/inbox", query_string={
                "view": "unified", "type": "question", "project": "T",
            }).json["items"]
            return [(row["id"], row["over_capacity"]) for row in rows]

        budget(2)
        small, large = self.ticket(self.owner), self.ticket(self.owner)
        a = self.action(self.owner, "raise-attention", self.question(small, "S", priority="modest"))["id"]
        b = self.action(self.owner, "raise-attention", self.question(large, "L", priority="critical"))["id"]
        self.assertEqual(flags(), [(b, True), (a, True)])
        other = self.board.call(self.peer, "/api/v1/notifications/inbox", query_string={
            "view": "unified", "type": "question",
        }).json
        self.assertEqual(other["items"], [])
        self.assertNotIn("over_capacity", json.dumps(other))
        self.assertNotIn("over_capacity", json.dumps(self.board.call(self.peer, f"/api/v1/tasks/{large}").json))
        self.action(self.owner, "adjust-ask", {
            "id": large, "kind": "request", "request_id": b, "expected_revision": 0, "effort": "M",
        })
        self.assertEqual(flags(), [(b, False), (a, True)])
        self.action(self.owner, "adjust-ask", {
            "id": large, "kind": "request", "request_id": b, "expected_revision": 1, "priority": "low",
        })
        self.assertEqual(flags(), [(a, False), (b, True)])
        budget(0)
        self.assertEqual(flags(), [(a, True), (b, True)])
        budget(2)
        self.action(self.owner, "cancel-attention", {"id": small, "request_id": a})
        self.assertEqual(flags(), [(b, False)])
        self.assertEqual(self.preview(large)["capacity"]["used"], 2)

    def test_suggestions_start_with_the_lowest_urgency_and_latest_date(self):
        tickets = [self.ticket(self.owner) for _ in range(3)]
        for ticket, priority, day in zip(tickets, ("high", "low", "low"), ("09", "01", "03")):
            payload = self.question(ticket, "M", priority=priority, needed_by=f"2031-01-{day}")
            self.action(self.owner, "raise-attention", payload)
        preview = self.preview(tickets[0])
        self.assertEqual([item["ticket"] for item in preview["editable"]], list(reversed(tickets)))

    def test_defer_retains_points_answer_releases_and_fyi_is_free(self):
        ticket = self.ticket(self.owner)
        self.action(self.owner, "raise-attention", {
            "id": ticket, "intent": "fyi", "recipient": self.sam, "reason": "The sample is available.",
        })
        sent = self.action(self.owner, "raise-attention", self.question(ticket, "L"))
        path = f"/api/v1/notifications/requests/{sent['id']}"
        self.board.call(self.receiver, path + "/reminder", method="PUT", json={"date": "2031-01-01"})
        self.assertEqual(self.preview(ticket)["capacity"]["used"], 3)
        self.board.call(self.receiver, path + "/answer", method="POST", json={"selected_choices": ["Wait"]})
        self.assertEqual(self.preview(ticket)["capacity"]["used"], 0)

    def test_answered_receipt_keeps_effective_ask_fields_without_charging(self):
        ticket = self.ticket(self.owner)
        draft = self.question(ticket, "L")
        sent = self.action(self.owner, "raise-attention", draft)
        self.action(self.owner, "adjust-ask", {
            "id": ticket, "kind": "request", "request_id": sent["id"], "expected_revision": 0,
            "priority": "high", "effort": "M",
        })
        self.board.call(self.receiver, f"/api/v1/notifications/requests/{sent['id']}/answer",
                        method="POST", json={"selected_choices": ["Wait"]})
        receipt, = self.action(self.owner, "my-sent-requests", query_string={
            "id": ticket, "include_answered": "true",
        })["items"]
        self.assertEqual((receipt["id"], receipt["answer"], receipt["choices"]), (sent["id"], "Wait", ["Publish", "Wait"]))
        self.assertEqual((receipt["priority"], receipt["effort"], receipt["points"], receipt["revision"]),
                         ("high", "M", 2, 1))
        self.assertEqual((receipt["needed_by"], receipt["time_zone"]), (draft["needed_by"], draft["time_zone"]))
        self.assertEqual(receipt["capacity"]["used"], 0)
        self.assertEqual(self.preview(ticket)["editable"], [])

    def test_reassigning_a_ticket_does_not_transfer_decision_edit_rights(self):
        ticket = self.ticket(self.owner)
        self.action(self.owner, "advance-task", {"id": ticket, "transition": "start", "note": "Review the draft."})
        sent = self.action(self.owner, "advance-task", {
            "id": ticket, "transition": "assign-human", "on": self.sam, "request_key": "decision",
            "note": "Choose a sample.", "options": '["One", "Two"]', "effort": "M",
            "priority": "normal", "needed_by": "2031-01-01", "time_zone": "UTC",
        })
        decision, = sent["editable"]
        self.action(self.owner, "change-ownership", {
            "id": ticket, "action": "reassign", "owner": self.blake, "reason": "Continue the review.",
        })
        self.action(self.peer, "adjust-ask", {
            "id": ticket, "kind": "decision", "request_id": decision["id"],
            "expected_revision": decision["revision"], "effort": "S",
        }, status=409)
        preview = self.action(self.peer, "ask-capacity", query_string={
            "id": ticket, "recipient": self.sam, "effort": "M",
        })
        self.assertEqual(preview["editable"], [])
        self.assertEqual(preview["capacity"]["used"], 2)

    def test_concurrent_question_and_decision_commit_independent_totals(self):
        first = self.ticket(self.owner)
        self.action(self.owner, "raise-attention", self.question(first, "L"))
        question = self.question(self.ticket(self.owner), "M")
        ticket = self.ticket(self.peer)
        self.action(self.peer, "advance-task", {"id": ticket, "transition": "start", "note": "Review the draft."})
        decision = {
            "id": ticket, "transition": "assign-human", "on": self.sam, "request_key": "choose",
            "note": "Choose a sample.", "options": '["One", "Two"]', "effort": "M",
            "priority": "low", "needed_by": "2031-01-01", "time_zone": "UTC",
        }
        barrier = Barrier(2, timeout=10)

        def send(client, operation, payload):
            barrier.wait()
            return self.action(client, operation, payload)

        with ThreadPoolExecutor(max_workers=2) as pool:
            sent = pool.submit(send, self.owner, "raise-attention", question)
            assigned = pool.submit(send, self.peer, "advance-task", decision)
            results = [sent.result(), assigned.result()]
        self.assertCountEqual([item["capacity"]["used"] for item in results], [5, 7])
        self.assertEqual(self.preview(first)["capacity"]["used"], 7)
        item, = results[1]["editable"]
        self.assertEqual(item["kind"], "decision")
        self.action(self.peer, "adjust-ask", {
            "id": ticket, "request_id": item["id"], "kind": "decision",
            "expected_revision": item["revision"], "effort": "S",
        })
        self.assertEqual(self.preview(first)["capacity"]["used"], 6)
        replay = self.action(self.peer, "advance-task", decision)
        self.assertEqual(replay["capacity"], results[1]["capacity"])
        self.action(self.peer, "advance-task", {
            "id": ticket, "transition": "withdraw-decision", "reason": "No longer needed.", "note": "Review the result.",
        })
        self.assertEqual(self.preview(first)["capacity"]["used"], 5)

    def test_policy_change_preserves_open_requests(self):
        ticket = self.ticket(self.owner)
        initial = self.question(ticket, "M")
        sent = self.action(self.owner, "raise-attention", initial)
        policy = {"limit": 1, "weights": json.dumps({"S": 1, "M": 3, "L": 4}),
                  "labels": json.dumps({"high": "Urgent", "normal": "Standard", "low": "Later"})}
        self.action(self.peer, "save-ask-policy", policy, status=403)
        self.action(self.receiver, "save-ask-policy", policy)
        saved = self.action(self.owner, "ask-policy")
        self.assertEqual(saved["limit"], 1)
        self.assertEqual(saved["labels"]["normal"], "Standard")
        self.assertEqual(self.preview(ticket)["capacity"]["used"], 3)
        self.assertEqual(self.action(self.owner, "raise-attention", initial)["capacity"], sent["capacity"])
        extra = self.action(self.peer, "raise-attention", self.question(self.ticket(self.peer), "S"))
        self.assertEqual(extra["capacity"]["used"], 4)
