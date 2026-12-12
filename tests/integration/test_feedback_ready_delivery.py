"""Keep delivery, offer and Start attribution distinct across Feedback on the same ticket."""

from dataclasses import replace

import test_tasks_inbox_batch as batches
import test_tasks_service as service


class FeedbackDeliveryTest(service.BackendTestCase):
    def test_feedback_after_manual_pickup_needs_its_own_exact_offer(self):
        sender = batches.InboxBatchTest()
        sender.postgres_dsn = self.postgres_dsn
        self.addCleanup(sender.doCleanups)
        sender.setUp()
        fixture = sender.fixture
        fixture.scope = replace(fixture.scope, board_wide=True)
        board = fixture.board
        reader, _ = fixture.service.login(fixture.service.app(portal_reader=True), "Sam")
        first = fixture.create()
        ticket = first["task"]

        def history():
            return board.invoke("my-ready-wake-history", {"project": "T", "id": ticket})["items"]

        def start(reference, status=200):
            return fixture.service.action(board.client, "advance-task", {
                "id": ticket, "transition": "start", "note": "Verify the response.", "wake_member": reference,
            }, status=status)

        self.assertEqual(sender.quiet_poll(0)[0], "accepted")
        original, = history()
        self.assertEqual(original["source_event_id"], first["event"])
        board.invoke("my-next", {"project": "T"})
        start(original["id"], status=409)
        self.assertIsNone(history()[0]["offered_at"])
        board.invoke("open-ready-wake", {"wake_member": original["id"]}, write=True)
        for transition in ("start", "done"):
            board.invoke("advance-task", {"id": ticket, "transition": transition, "note": "Manual pickup."}, write=True)
        board.invoke("set-ticket-feedback", {"id": ticket, "enabled": True, "question": "Any changes?"}, write=True)
        payload = {"answer": "Keep this response private.", "request_key": "once"}
        response = fixture.service.call(reader, f"/api/v1/tasks/{ticket}/feedback", method="POST", json=payload).json
        event = response["feedback"]["id"]
        self.assertEqual(response["ready_event_id"], event)
        start(original["id"], status=409)

        def lose_reply(envelope):
            fixture.provider.accept(envelope)
            raise TimeoutError("Acceptance response lost")

        fixture.provider.on_event = lose_reply
        status, key = sender.quiet_poll(10)
        self.assertEqual(status, "retry")
        sender.restart()
        fixture.provider.on_event = fixture.provider.accept
        self.assertEqual(sender.quiet_poll(20), ("accepted", key))
        self.assertEqual(sender.wire[-2], sender.wire[-1])
        self.assertNotIn(payload["answer"].encode(), sender.wire[-1])
        current, previous = history()
        self.assertEqual(previous["id"], original["id"])
        self.assertEqual(current["source_event_id"], event)
        offer = board.invoke("open-ready-wake", {"wake_member": current["id"]}, write=True)
        self.assertEqual((offer["work"]["key"], offer["source_event_id"]), (ticket, event))
        started = start(current["id"])["start_event_id"]
        self.assertEqual(start(current["id"])["start_event_id"], started)
        current, previous = history()
        self.assertEqual(current["start_event_id"], started)
        self.assertIsNone(previous["start_event_id"])
