"""Check recovery of signed review assignments through the disposable sender."""

from dataclasses import replace
import json
from unittest.mock import patch

from test_tasks_idle_offer import SignedBoard
import test_tasks_inbox_batch as batches
import test_tasks_service as service


class ReviewRecoveryTest(service.BackendTestCase):
    def setUp(self):
        self.sender = batches.InboxBatchTest()
        self.sender.postgres_dsn = self.postgres_dsn
        self.addCleanup(self.sender.doCleanups)
        self.sender.setUp()
        self.sender.origin = int(self.sender.origin)
        self.fixture = self.sender.fixture
        self.fixture.scope = replace(self.fixture.scope, board_wide=True)
        self.fixture.provider.on_event = lambda event: (202, {"status": "queued", "delivery": event["delivery"]}, {})
        self.enterContext(patch("workers.timestamp", side_effect=self.fixture.fixture_timestamp))
        client, _ = self.fixture.service.login(self.fixture.service.app(portal_reader=True), "Blake")
        self.author = SignedBoard(self.fixture.service, client)
        self.ticket = self.author.invoke("create-task", {
            "title": "Check the export", "step": "Read the sample.",
        }, write=True)["receipt"].split()[0]

    def delegate(self, offset):
        self.fixture.now = self.sender.origin + offset
        return self.author.invoke("delegate", {
            "id": self.ticket, "worker": self.fixture.owner, "role": "review", "brief": "Check the export.",
        }, write=True)["receipt"].split()[0]

    def poll(self, offset, presence="idle"):
        self.sender.gate.read_status = lambda: presence
        return self.sender.poll(offset, enrollment_revision=0, app_delivery="inbox", recovery_profile="balanced")

    def assert_delivery(self, offset, delivery, *runs, presence="idle"):
        count = len(self.sender.wire)
        status, key = self.poll(offset, presence)
        self.assertEqual(status, "accepted")
        self.assertEqual(len(self.sender.wire), count + 1)
        self.assertEqual(json.loads(self.sender.wire[-1])["delivery"], delivery)
        members = json.loads(self.sender.history(key)["members"])
        self.assertCountEqual(
            [(item["kind"], item["key"], item["source_event"]) for item in members],
            [("review", "review:" + run.removeprefix("W-"), None) for run in runs],
        )

    def test_new_runs_on_one_ticket_survive_exhaustion_and_batch_on_first_idle(self):
        old = self.delegate(0)
        self.assert_delivery(0, "inbox", old, presence="working")
        for offset in (300, 480, 660):
            self.assert_delivery(offset, "wake", old)
        self.assertEqual(self.poll(840), ("idle", None))

        first, second, withdrawn = (self.delegate(850) for _ in range(3))
        self.assert_delivery(850, "inbox", first, second, withdrawn, presence="working")
        self.author.invoke("worker-handoff", {
            "run": withdrawn, "transition": "stop", "note": "The sample was withdrawn.",
        }, write=True)
        self.sender.restart()
        self.assertEqual(self.poll(1149), ("idle", None))
        self.assertEqual(self.poll(1150, "unknown"), ("awaiting_idle", None))
        self.assert_delivery(1151, "wake", first, second)
        self.assertEqual(len(self.sender.wire), 6)

    def test_worker_start_removes_only_that_review_before_first_wake(self):
        started, pending = self.delegate(0), self.delegate(0)
        self.assert_delivery(0, "inbox", started, pending, presence="working")
        self.fixture.now = self.sender.origin + 120
        self.fixture.board.invoke("worker-handoff", {
            "run": started, "transition": "start", "handle": "fixture-review",
        }, write=True)
        self.assert_delivery(300, "wake", pending)
        self.assertFalse(any(row["acceptance"] == "accepted" for row in self.fixture.receipts()))
