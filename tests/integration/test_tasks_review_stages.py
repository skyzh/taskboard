"""Replay same-ticket handoffs through the signed service and disposable Inbox sender."""

from contextlib import closing
from dataclasses import replace
import json
from uuid import UUID

from tasks_core import release_due_deferrals
from tasks_storage import write
import test_tasks_inbox_batch as batches
import test_tasks_service as service


class ReviewStageTest(service.BackendTestCase):
    def setUp(self):
        self.sender = batches.InboxBatchTest()
        self.sender.postgres_dsn = self.postgres_dsn
        self.addCleanup(self.sender.doCleanups)
        self.sender.setUp()
        fixture = self.sender.fixture
        fixture.scope = replace(fixture.scope, board_wide=True)
        self.board = fixture.service
        self.reviewer, self.reviewer_id = fixture.board.client, fixture.owner
        app = self.board.app(portal_reader=True)
        self.reader = app.test_client()
        self.author, self.author_id = self.board.login(app, "Blake")
        self.person, self.person_id = self.board.login(app, "Sam")
        self.ticket = self.board.action(self.author, "create-task", {
            "title": "Implement export", "step": "Verify the file format.",
        })["receipt"].split()[0]
        self.path = f"/api/v1/tasks/{self.ticket}"
        self.advance(self.author, "start")

    def task(self):
        return self.board.call(self.reader, self.path).json["task"]

    def advance(self, client, transition, status=200, **extra):
        return self.board.action(client, "advance-task", {
            "id": self.ticket, "transition": transition, "note": "Check the export.", **extra,
        }, status=status)

    def move(self, action="review", *, actor=None, owner=None, event=None, status=200, reason="Check the export."):
        return self.board.action(actor or self.author, "change-ownership", {
            "id": self.ticket, "action": "reassign", "reason": reason,
            "owner": owner or self.reviewer_id, "review_action": action,
            "expected_event": event if event is not None else self.task()["event_id"],
        }, status=status)

    def assert_review(self, state):
        public = self.task()
        signed = self.board.action(self.reviewer, "task", query_string={"id": self.ticket})["task"]
        for task in (public, signed):
            self.assertEqual((task["state"], task["stage"], task["dri"], task["return_owner"]),
                             (state, "agent_review", self.reviewer_id, self.author_id))
        return public["event_id"]

    def test_one_ready_and_one_delivery_despite_action_and_sender_retries(self):
        before = self.task()
        self.assertNotIn("stage", before)
        self.move(event=before["event_id"])
        source = self.assert_review("ready")
        self.move(event=before["event_id"])
        self.move(event=before["event_id"], reason="Different evidence.", status=409)
        self.assertEqual(self.assert_review("ready"), source)
        work = self.board.action(self.reviewer, "my-next")["work"]
        self.assertEqual((work["key"], work["stage"], work["return_owner"]),
                         (self.ticket, "agent_review", self.author_id))
        self.assertIsNone(self.board.action(self.author, "my-next")["work"])
        with closing(self.board.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)
        fixture = self.sender.fixture

        def lose_reply(envelope):
            fixture.provider.accept(envelope)
            raise TimeoutError("Lost acceptance response")

        fixture.provider.on_event = lose_reply
        result, key = self.sender.quiet_poll(0)
        self.assertEqual(result, "retry")
        self.sender.restart()
        fixture.provider.on_event = fixture.provider.accept
        self.assertEqual(self.sender.quiet_poll(10), ("accepted", key))
        self.assertEqual(self.sender.quiet_poll(20), ("idle", None))
        self.assertEqual(len(fixture.provider.accepted), 1)
        self.assertIn("Agent review · Implement export", json.loads(self.sender.wire[0])["summary"])
        query = {"project": "T", "id": self.ticket}
        receipt, = self.board.action(self.reviewer, "my-ready-wake-history", query_string=query)["items"]
        self.assertEqual(receipt["source_event_id"], source)
        with closing(self.board.connect()) as db:
            rows = db.execute("SELECT recipient FROM inbox_wake_members WHERE source_event_id = ?", (source,))
            self.assertEqual([row["recipient"] for row in rows], [self.reviewer_id])
        offer = {"wake_member": receipt["id"]}
        self.board.action(self.author, "open-ready-wake", offer, status=404)
        opened = self.board.action(self.reviewer, "open-ready-wake", offer)
        self.assertEqual((opened["work"]["key"], opened["source_event_id"]), (self.ticket, source))
        self.assertEqual((opened["work"]["stage"], opened["work"]["return_owner"]),
                         ("agent_review", self.author_id))
        self.advance(self.reviewer, "start", **offer)
        self.assert_review("in_progress")
        for action in ("changes", "approve"):
            self.move(action, actor=self.reviewer, owner=self.author_id)
            task = self.task()
            self.assertEqual((task["state"], task["stage"], task["dri"]), ("ready", "implementation", self.author_id))
            self.advance(self.author, "start")
            if action == "changes":
                self.move()
                self.advance(self.reviewer, "start")
                self.assert_review("in_progress")
        self.advance(self.author, "done")
        self.assertEqual(self.task()["state"], "done")
        self.assertEqual(self.sender.quiet_poll(30), ("idle", None))

    def test_stale_offer_and_unauthorized_actions_cannot_redirect_review(self):
        before = self.task()
        self.move(actor=self.person, status=403)
        self.move(actor=self.reviewer, owner=self.author_id, status=403)
        self.move(owner=self.author_id, status=409)
        self.move("approve", status=409)
        self.move(owner=self.person_id, status=404)
        self.move(event=before["event_id"] - 1, status=409)
        self.assertEqual(self.task()["event_id"], before["event_id"])
        self.move()
        self.assertEqual(self.sender.quiet_poll(0)[0], "accepted")
        receipt, = self.board.action(self.reviewer, "my-ready-wake-history", query_string={
            "id": self.ticket, "project": "T",
        })["items"]
        offer = {"wake_member": receipt["id"]}
        self.board.action(self.reviewer, "open-ready-wake", offer)
        self.advance(self.reviewer, "start")
        self.board.provider.people["Cedar"] = {
            **self.board.provider.people["Blake"], "sub": str(UUID(int=59)),
            "name": "Cedar", "preferred_username": "cedar",
        }
        _, other = self.board.login(self.reviewer.application, "Cedar")
        self.move("changes", actor=self.reviewer, owner=other, status=409)
        self.move("changes", actor=self.reviewer, owner=self.author_id)
        self.advance(self.author, "start")
        self.move()
        source = self.assert_review("ready")
        self.board.action(self.reviewer, "open-ready-wake", offer, status=409)
        self.advance(self.reviewer, "start", status=409, **offer)
        self.assertEqual(self.assert_review("ready"), source)

    def test_stage_survives_parking_and_a_separate_peer_result(self):
        self.move()
        self.advance(self.reviewer, "start")
        at = self.sender.stamp(600)
        self.advance(self.reviewer, "park", defer_until=at)
        self.assert_review("parked")
        with closing(self.board.connect()) as db, write(db):
            self.assertEqual(release_due_deferrals(db, at), [self.ticket])
        self.assert_review("ready")
        self.advance(self.reviewer, "start")
        child = self.board.action(self.reviewer, "peer-ask", {
            "id": self.ticket, "transition": "create", "recipient": self.author_id,
            "note": "Supply the output fixture.", "force_delivery": True,
            "force_delivery_reason": "Deliver this fixture request.",
        })["receipt"].split()[0]
        self.assertNotEqual(child, self.ticket)
        self.assert_review("waiting")
        self.board.action(self.author, "advance-task", {
            "id": child, "transition": "start", "note": "Prepare the example.",
        })
        self.board.action(self.author, "peer-ask", {
            "id": child, "transition": "result", "note": "Example attached.",
            "url": "https://example.test/sample", "label": "Sample",
        })
        self.board.action(self.reviewer, "peer-ask", {
            "id": child, "transition": "acknowledge", "note": "Check the example.",
        })
        self.assert_review("ready")

    def test_human_choice_requires_agent_assessment_and_returns_to_reviewer(self):
        self.move()
        self.advance(self.reviewer, "start")
        question = {"on": self.person_id, "options": '["CSV", "JSON"]', "note": "Which format?"}
        assessment = {"review_needed": "The recipient owns the export contract.",
                      "recommendation": "Use CSV.", "delay_cost": "The export cannot ship."}
        for missing in assessment:
            fields = {key: value for key, value in assessment.items() if key != missing}
            self.advance(self.reviewer, "assign-human", status=409, **question, **fields)
        self.assert_review("in_progress")
        self.advance(self.reviewer, "assign-human", **question, **assessment)
        detail = self.board.call(self.person, self.path).json
        request = detail["ticket_question"]
        self.assertEqual(request["recipient"], self.person_id)
        context = detail["task"]["context"]
        self.assertEqual(context["choices"], ["CSV", "JSON"])
        self.assertEqual({key: context[key] for key in assessment}, assessment)
        reply = {"request_id": request["request_id"], "other": True, "note": "Use TSV."}
        self.board.call(self.person, self.path + "/decision", method="POST", json=reply)
        source = self.assert_review("ready")
        self.board.call(self.person, self.path + "/decision", method="POST", json=reply, status=409)
        self.assertEqual(self.assert_review("ready"), source)
        self.assertEqual(self.sender.quiet_poll(0)[0], "accepted")
        self.assertEqual(self.sender.quiet_poll(10), ("idle", None))
        receipt, = self.board.action(self.reviewer, "my-ready-wake-history", query_string={
            "id": self.ticket, "project": "T",
        })["items"]
        self.assertEqual(receipt["source_event_id"], source)

    def test_review_is_project_scoped_and_plain_reassignment_stays_plain(self):
        self.board.cli("register-project", "LAB", "Other work", "--dri", self.author_id)
        ticket = self.board.action(self.author, "create-task", {
            "title": "Verify a sample", "step": "Inspect the sample.", "project": "LAB",
        })["receipt"].split()[0]
        self.board.action(self.author, "advance-task", {
            "id": ticket, "transition": "start", "note": "Check the sample.",
        })
        path = f"/api/v1/tasks/{ticket}"
        event = self.board.call(self.reader, path).json["task"]["event_id"]
        change = {"action": "reassign", "owner": self.reviewer_id, "reason": "Finish the sample."}
        review = {**change, "review_action": "review", "expected_event": event}
        self.board.call(self.author, path + "/ownership", method="POST", status=400, json=review)
        self.board.action(self.author, "change-ownership", {"id": ticket, **review}, status=409)
        self.board.call(self.author, path + "/ownership", method="POST", json=change)
        task = self.board.call(self.reader, path).json["task"]
        self.assertEqual((task["state"], task["dri"]), ("ready", self.reviewer_id))
        self.assertNotIn("stage", task)

    def test_project_move_ends_review(self):
        with closing(self.board.connect()) as db, write(db):
            service.register(db, "T", "Taskboard", self.author_id)
            service.register(db, "LAB", "Other work", self.author_id)
        self.move()
        self.ticket = self.board.action(self.author, "move-task", {"id": self.ticket, "project": "LAB"})["key"]
        self.path = f"/api/v1/tasks/{self.ticket}"
        self.assertNotIn("stage", self.task())
        self.advance(self.reviewer, "start")
        self.advance(self.reviewer, "assign-human", on=self.person_id, options='["CSV", "JSON"]')

    def test_paused_ordinary_reassignment_ends_review(self):
        self.move()
        self.advance(self.reviewer, "start")
        self.advance(self.reviewer, "park", defer_until=self.sender.stamp(600))
        self.board.action(self.reviewer, "change-ownership", {
            "id": self.ticket, "action": "reassign", "owner": self.author_id, "reason": "Resume as author.",
        })
        self.assertNotIn("stage", self.task())
        self.assertEqual(self.task()["state"], "parked")

    def test_escalation_requires_same_review_assessment_on_retry(self):
        self.move()
        self.advance(self.reviewer, "start")
        request = self.board.action(self.reviewer, "raise-attention", {
            "id": self.ticket, "recipient": self.person_id, "reason": "Check the format.", "intent": "fyi",
        })["id"]
        self.board.seed_legacy_request_wait(self.task()["id"], self.reviewer_id, request, "Wait for feedback.")
        action = "escalate-request-to-question"
        data = {"id": self.ticket, "request_id": request, "wait_event": self.task()["event_id"],
                "recipient": self.person_id, "note": "Which format?", "options": '["CSV", "JSON"]'}
        self.board.action(self.reviewer, action, data, status=409)
        data.update(review_needed="The owner decides.", recommendation="CSV", delay_cost="Later release.")
        result = self.board.action(self.reviewer, action, data)
        self.assertEqual(self.board.action(self.reviewer, action, data), result)
        self.board.action(self.reviewer, action, {**data, "recommendation": "JSON"}, status=409)
