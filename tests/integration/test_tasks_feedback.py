"""Optional feedback uses the signed workflow and the existing ledger."""

import test_tasks_service as service


class FeedbackTest(service.BackendTestCase):
    def setUp(self):
        self.board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.app = self.board.app(portal_reader=True)
        self.owner, _ = self.board.login(self.app, "Avery")
        self.reader, self.reader_id = self.board.login(self.app, "Sam")
        self.portal = self.app.test_client()
        self.action = self.board.action
        self.ticket = self.action(self.owner, "create-task", {
            "project": "T", "title": "Review the fixture", "step": "Read the sample.",
        })["receipt"].split()[0]

    def advance(self, transition, **fields):
        return self.action(self.owner, "advance-task", {
            "id": self.ticket, "transition": transition, "note": "Check the sample.", **fields,
        })

    def configure(self, client, *, enabled=True, status=200):
        return self.action(client, "set-ticket-feedback", {
            "id": self.ticket, "enabled": enabled, **({"question": "Was this review helpful?"} if enabled else {}),
        }, status=status)

    def feedback(self, client, *, key="repeat", answer="Use the simpler sample.", status=200):
        return self.board.call(
            client, f"/api/v1/tasks/{self.ticket}/feedback", method="POST", status=status,
            json={"request_key": key, "answer": answer},
        ).json

    def detail(self, client):
        return self.board.call(client, f"/api/v1/tasks/{self.ticket}").json

    def test_completed_ticket_reopens_once_and_keeps_independent_feedback(self):
        self.assertFalse(self.detail(self.portal)["feedback"]["enabled"])
        self.configure(self.reader, status=403)
        self.feedback(self.reader, status=409)
        self.configure(self.owner)
        self.feedback(self.portal, status=401)
        self.advance("start")
        self.advance("done")
        first = self.feedback(self.reader)
        self.assertEqual(first["feedback"]["author"], self.reader_id)
        self.assertEqual(first["feedback"]["question"], "Was this review helpful?")
        self.assertEqual(first["ready_event_id"], first["feedback"]["id"])
        self.assertEqual(self.feedback(self.reader), first)
        self.feedback(self.reader, answer="Changed retry", status=409)
        second = self.feedback(self.owner)
        self.assertIsNone(second["ready_event_id"])
        self.assertNotEqual(first["feedback"]["id"], second["feedback"]["id"])
        readback = self.detail(self.portal)
        self.assertEqual(readback["task"]["state"], "ready")
        self.assertEqual(readback["feedback"]["responses"], [second["feedback"], first["feedback"]])
        self.assertFalse(readback["feedback"]["can_submit"])
        self.configure(self.owner, enabled=False)
        self.assertEqual(self.feedback(self.reader), first)
        self.feedback(self.reader, key="after-disable", status=409)

    def test_blocking_decision_survives_feedback(self):
        self.configure(self.owner)
        self.advance("start")
        self.advance("assign-human", on=self.reader_id, options='["Continue"]', selection_mode="single")
        before = self.detail(self.reader)
        result = self.feedback(self.reader)
        self.assertIsNone(result["ready_event_id"])
        after = self.detail(self.reader)
        self.assertEqual(after["task"]["state"], "human_review")
        self.assertEqual(after["ticket_question"], before["ticket_question"])
        self.board.call(
            self.reader, f"/api/v1/tasks/{self.ticket}/decision/resolve", method="POST",
            json={"request_id": before["ticket_question"]["request_id"], "choice": "Continue"},
        )
        self.assertEqual(self.detail(self.reader)["task"]["state"], "ready")
