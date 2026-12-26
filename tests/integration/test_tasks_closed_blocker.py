"""Closing a dependency calls for review, without claiming its work succeeded."""

from dataclasses import replace
import json

import test_tasks_inbox_batch as batches
import test_tasks_service as service


class ClosedBlockerTest(service.BackendTestCase):
    def setUp(self):
        self.sender = batches.InboxBatchTest()
        self.sender.postgres_dsn = self.postgres_dsn
        self.addCleanup(self.sender.doCleanups)
        self.sender.setUp()
        fixture = self.sender.fixture
        fixture.scope = replace(fixture.scope, board_wide=True)
        self.board = fixture.service
        self.owner, self.owner_id = fixture.board.client, fixture.owner
        self.other, _ = self.board.login(self.board.app(portal_reader=True), "Blake")

    def start(self, client, title, steps=()):
        key = self.board.action(client, "create-task", {
            "title": title, "step": "Check the fixture.",
        })["receipt"].split()[0]
        self.board.action(client, "advance-task", {
            "id": key, "transition": "start", "steps": json.dumps(steps), "note": "Inspect the sample.",
        })
        return key

    def task(self, key):
        return self.board.action(self.owner, "task", query_string={"id": key})["task"]

    def wait(self, blocker, **fields):
        ticket = self.start(self.owner, "Review the result")
        self.board.action(self.owner, "advance-task", {
            "id": ticket, "transition": "wait", "blocked_by": blocker, "note": "Check the result.", **fields,
        })
        return ticket, self.task(ticket)["event_id"]

    def close(self, blocker, status=200):
        self.board.action(self.other, "close-task", {
            "id": blocker, "reason": "This experiment was canceled.",
        }, status=status)

    def test_closure_releases_only_the_current_whole_ticket_wait_once(self):
        blocker = self.start(self.other, "Run an experiment", ["Measure throughput"])
        direct, wait = self.wait(blocker)
        step, step_wait = self.wait(blocker, blocked_by_step=1)
        unrelated, other_wait = self.wait(self.start(self.other, "Run another experiment"))

        self.close(blocker)
        closed = self.task(blocker)["event_id"]
        ready = self.task(direct)
        self.assertEqual((ready["state"], ready["dri"]), ("ready", self.owner_id))
        self.assertEqual(ready["context"]["confirmed_blocker_event"], wait)
        self.assertIn(f"{blocker} was closed", ready["note"])
        self.assertTrue(ready["links"][0]["url"].endswith(f"/#event-{closed}-log"))
        for ticket, event in ((step, step_wait), (unrelated, other_wait)):
            current = self.task(ticket)
            self.assertEqual((current["state"], current["event_id"]), ("waiting", event))

        self.assertEqual(self.board.action(self.owner, "my-next")["work"]["key"], direct)
        status, key = self.sender.quiet_poll(0)
        self.assertEqual(status, "accepted")
        member, = json.loads(self.sender.history(key)["members"])
        self.assertEqual((member["ticket"], member["source_event"], member["wait_event"], member["blocker_event"]),
                         (direct, ready["event_id"], wait, closed))
        self.close(blocker, status=409)
        self.assertEqual(self.task(direct)["event_id"], ready["event_id"])
        self.sender.restart()
        self.assertEqual(self.sender.quiet_poll(10), ("idle", None))
        self.assertEqual(len(self.sender.wire), 1)

    def test_wait_on_already_closed_ticket_can_confirm_only_the_current_outcome(self):
        blocker = self.start(self.other, "Run an experiment")
        self.close(blocker)
        closed = self.task(blocker)["event_id"]
        ticket, wait = self.wait(blocker)
        work = self.board.action(self.owner, "my-inbox-wake")["work"]
        self.assertEqual((work["kind"], work["key"], work["wait_event"], work["blocker_event"]),
                         ("resolved-wait", ticket, wait, closed))
        proof = {"id": ticket, "wait_event": wait, "note": "The cancellation calls for a revised plan."}
        self.board.action(self.owner, "confirm-blocker", {**proof, "blocker_event": closed - 1}, status=409)
        self.board.action(self.owner, "confirm-blocker", {**proof, "blocker_event": closed})
        ready = self.task(ticket)
        self.assertEqual(ready["state"], "ready")
        self.assertTrue(ready["links"][0]["url"].endswith(f"/#event-{closed}-log"))
