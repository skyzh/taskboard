"""Disposable comparison of strict Idle and a narrow bare-Online ticket lane.

The candidate policy exists only in this replay. SQLite ledgers, the signed
identities, the Raft command and Agent Events transport all use test fixtures.
"""

from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
import json
import subprocess
import unittest
from unittest.mock import patch

from taskboard_server.inbox_batch import InboxBatchDelivery
from taskboard_server.managed_ready import SampledIdleGate
from taskboard_server import managed_ready_operator as operator
import tasks_app_wake_activity as activity
from tasks_storage import open_sqlite, write
from tasks_wake_members import member_id
from test_tasks_idle_offer import SignedBoard
import test_tasks_inbox_batch as baseline
import test_tasks_managed_ready as managed


BARE = "Status: active; online"
IDLE = "Status: active; online: Idle"
WORKING = "Status: active; online: Working"
OFFLINE = "Status: active; offline"


class BareOnlineReplay(unittest.TestCase):
    def setUp(self):
        self.harness = baseline.InboxBatchTest()
        self.harness.setUp()
        self.addCleanup(self.harness.doCleanups)
        self.fixture = self.harness.fixture
        self.harness.origin = datetime(2030, 4, 1, 16, tzinfo=timezone.utc).timestamp()
        self.fixture.now = self.harness.origin
        self.fixture.scope = replace(self.fixture.scope, board_wide=True)
        self.fixture.service.call(self.fixture.board.client, f"/api/v1/agent-delivery/{self.fixture.owner}",
                                  method="PUT", json={"mechanism": "raft_app", "revision": 0})
        self.status = BARE
        self.user = managed.RECIPIENT
        self.fail_read = False
        self.before_read = lambda: None
        self.bare_lane = False
        self.observations = []
        self.enterContext(patch.object(operator, "_raft", side_effect=self.raft_read))
        self.restart_gate()

    def raft_read(self, *args):
        if args == ("auth", "whoami"):
            return json.dumps({"data": {"serverConfirmed": True, "server": {
                "id": self.fixture.identity.server_id, "slug": "fixture",
            }}})
        self.assertEqual(args, ("user", "info", f"@{managed.RECIPIENT.lower()}", "--limit", "1"))
        self.before_read()
        offset = int(self.fixture.now - self.harness.origin)
        self.observations.append((offset, self.status, self.user, self.fail_read))
        if self.fail_read:
            raise subprocess.TimeoutExpired(args, 5)
        # Substitute only the exact bare line in the candidate fixture so the
        # real recipient/kind/header checks and duration/final-read gate run.
        status = IDLE if self.bare_lane and self.status == BARE else self.status
        if self.bare_lane and self.status == IDLE:
            status = "Status: active; explicit Idle uses its normal lane"
        return f"## User\nUser: @{self.user}\nKind: agent\n{status}\n"

    def restart_gate(self):
        self.harness.restart()
        db = self.enterContext(closing(open_sqlite(self.fixture.ledger)))
        read = operator._pilot_status(db, self.fixture.identity, "fixture")
        self.harness.gate = SampledIdleGate(
            read, clock=lambda: self.fixture.now - self.harness.origin, include_boundary=True,
        )

    def enable_bare_lane(self):
        self.bare_lane = True
        native_selected = InboxBatchDelivery._selected

        def select_ticket_lane(batch, *args, **kwargs):
            members, items, tip, _, generic, _ = native_selected(batch, *args, **kwargs)
            # Keep only exact Ready rows, which include returned peer results
            # on this deployed selector. Never put other cue text on this lane.
            tickets = [(member, item) for member, item in zip(members, items)
                       if member.kind == "ready" and member.wait_event is None]
            return [member for member, _ in tickets], tuple(item for _, item in tickets), tip, False, generic, {}

        self.enterContext(patch.object(InboxBatchDelivery, "_selected", select_ticket_lane))

    def poll(self, offset):
        return self.harness.poll(offset, goals=True, enrollment_revision=1)

    def waiting(self, *offsets):
        for offset in offsets:
            self.assertEqual(self.poll(offset), ("awaiting_idle", None))

    def signed(self, name, fields=None, *, write=False):
        return self.fixture.board.invoke(name, fields or {}, write=write)

    def start(self, ticket, **extra):
        return self.signed("advance-task", {
            "id": ticket, "transition": "start", "note": "Start the signed fixture.", **extra,
        }, write=True)

    def acknowledge(self, ticket):
        return self.signed("peer-ask", {
            "id": ticket, "transition": "acknowledge", "note": "Apply the signed fixture result.",
        }, write=True)

    def returned_peer_result(self):
        source = self.fixture.create()["task"]
        self.start(source)
        client, recipient = self.fixture.service.login(self.fixture.service.app(portal_reader=True), "Blake")
        receiver = SignedBoard(self.fixture.service, client)
        created = self.signed("peer-ask", {
            "id": source, "transition": "create", "recipient": recipient, "force_delivery": True,
            "note": "Review the signed fixture.",
        }, write=True)
        ticket = created["receipt"].split()[0]
        for operation, transition in (("advance-task", "start"), ("peer-ask", "result")):
            receiver.invoke(operation, {
                "id": ticket, "transition": transition, "note": "The signed fixture passed.",
            }, write=True)
        returned = self.fixture.service.task_event(self.fixture.board.client, ticket)
        self.assertEqual(self.signed("task", {"id": ticket})["task"]["peer_request"]["phase"], "acknowledgment")
        return returned

    def set_goal(self):
        self.signed("save-goal", {"kind": "standing", "summary": "Inspect the fixture"}, write=True)
        standing = self.signed("my-goals")["standing_goal"]["ticket"]
        self.signed("set-goal-review-time", {"id": standing, "time": "09:00"}, write=True)
        return standing

    def signed_ranked(self):
        return self.signed("my-next", {"scope": "all"})["ranked_items"]

    def members(self, key):
        return json.loads(self.harness.history(key)["members"])

    def assert_ready_members(self, key, ready, returned):
        by_event = {row["source_event"]: row for row in self.members(key) if row["kind"] == "ready"}
        for expected in (ready, returned):
            self.assertEqual(by_event[expected["event"]]["ticket"], expected["task"])

    def test_current_sender_waits_under_sustained_bare_online(self):
        ready = self.fixture.create()
        returned = self.returned_peer_result()
        standing = self.set_goal()
        self.waiting(0, 10, 20, 30, 40)
        self.assertEqual(self.harness.wire, [])
        self.assertIsNone(self.harness.journal())
        self.assertGreaterEqual({row["key"] for row in self.signed_ranked()}, {ready["task"], returned["task"]})

        self.status = IDLE
        self.waiting(50, 60, 70)
        status, key = self.poll(80)
        self.assertEqual(status, "accepted")
        self.assert_ready_members(key, ready, returned)
        self.assertIn((standing, "goal_explore"), {(row["ticket"], row["kind"]) for row in self.members(key)})
        self.assertEqual([sample[0] for sample in self.observations], [0, 10, 20, 30, 40, 50, 60, 70, 80, 80])

    def test_bare_online_rechecks_presence_then_dedupes_frozen_retry(self):
        self.enable_bare_lane()
        ready = self.fixture.create()
        returned = self.returned_peer_result()
        standing = self.set_goal()
        stalled = self.fixture.create()["task"]
        self.start(stalled)
        self.waiting(0, 10, 20)
        provider = self.fixture.provider
        provider.on_exchange = lambda: setattr(self, "status", WORKING)
        status, key = self.poll(30)
        self.assertEqual(status, "awaiting_idle")
        self.assertEqual([sample[1] for sample in self.observations[-2:]], [BARE, WORKING])
        self.assertEqual(self.harness.wire, [])
        self.assertEqual(self.harness.journal()["attempts"], 0)

        for offset, status, user, failure in (
            (40, WORKING, managed.RECIPIENT, False),
            (50, OFFLINE, managed.RECIPIENT, False),
            (60, "Status: active; online: Unknown", managed.RECIPIENT, False),
            (70, BARE, "WrongFixture", False),
            (80, BARE, managed.RECIPIENT, True),
        ):
            self.status, self.user, self.fail_read = status, user, failure
            self.waiting(offset)
        self.assertEqual(self.harness.wire, [])
        self.status, self.user, self.fail_read = BARE, managed.RECIPIENT, False
        provider.on_exchange = lambda: None
        self.waiting(90, 100, 110)

        def lose_response(document):
            response = provider.accept(document)
            self.assertEqual(response[0], 202)
            raise TimeoutError("Lose the synthetic response after carrier acceptance.")

        provider.on_event = lose_response
        self.assertEqual(self.poll(120), ("retry", key))
        frozen = self.harness.journal()["document"]
        self.assertEqual(self.harness.wire, [frozen])
        self.assertEqual(list(provider.accepted), [key])
        self.restart_gate()
        acknowledgments = []

        def dedupe(document):
            response = provider.accept(document)
            acknowledgments.append(response)
            return response

        provider.on_event = dedupe
        self.waiting(130, 140, 150)
        self.assertEqual(self.poll(160), ("accepted", key))
        self.assertEqual(acknowledgments, [(200, {"deduped": True}, {})])
        self.assertEqual(self.harness.wire, [frozen, frozen])
        self.assertEqual(self.harness.history(key)["acceptance"], "accepted")
        self.assert_ready_members(key, ready, returned)
        self.assertCountEqual([(row["kind"], row["source_event"]) for row in self.members(key)],
                              [("ready", ready["event"]), ("ready", returned["event"])])
        summary = provider.accepted[key]["summary"]
        self.assertNotIn(stalled, summary)
        self.assertNotIn(standing, summary)
        seen = {(row["key"], row["kind"]) for row in self.signed_ranked()}
        self.assertIn((stalled, "in_progress"), seen)
        self.assertIn((standing, "goal_explore"), seen)
        self.assertEqual(self.poll(170), ("idle", None))

        position = next(index for index, row in enumerate(self.members(key)) if row["ticket"] == ready["task"])
        reference = member_id(key, position)
        offered = self.signed("open-ready-wake", {"wake_member": reference}, write=True)
        self.assertEqual(offered["source_event_id"], ready["event"])
        started = self.start(ready["task"], wake_member=reference)
        self.assertEqual(started["wake_member"], reference)
        self.assertIsInstance(started["start_event_id"], int)
        self.acknowledge(returned["task"])
        self.assertEqual(self.signed("task", {"id": returned["task"]})["task"]["state"], "done")

    def test_signed_start_during_final_read_blocks_old_envelope(self):
        self.replay_signed_change("start")

    def test_signed_ack_during_final_read_blocks_old_envelope(self):
        self.replay_signed_change("acknowledge")

    def replay_signed_change(self, action):
        self.enable_bare_lane()
        ready = self.fixture.create()
        returned = self.returned_peer_result()
        self.waiting(0, 10, 20)

        def before_read():
            if sum(offset == 30 for offset, *_ in self.observations) == 1:
                self.before_read = lambda: None
                if action == "start":
                    self.start(ready["task"])
                else:
                    self.acknowledge(returned["task"])

        self.before_read = before_read
        self.assertEqual(self.poll(30), ("waiting", None))
        self.assertEqual(self.harness.wire, [])
        stale_envelope = self.harness.journal()
        self.assertEqual(stale_envelope["submitted"], 0)
        self.assertEqual(self.poll(40), ("batch_superseded", stale_envelope["event_key"]))
        self.assertIsNone(self.harness.history(stale_envelope["event_key"]))
        status, key = self.poll(50)
        self.assertEqual(status, "accepted")
        expected = ready if action == "acknowledge" else returned
        stale = returned if action == "acknowledge" else ready
        events = {row["source_event"] for row in self.members(key)}
        self.assertIn(expected["event"], events)
        self.assertNotIn(stale["event"], events)
        self.assertEqual(len(self.harness.wire), 1)

    def test_pause_blocks_bare_lane_after_three_accepted_envelopes(self):
        self.enable_bare_lane()
        ready = self.fixture.create()
        returned = self.returned_peer_result()
        with closing(open_sqlite(self.fixture.ledger)) as db, write(db):
            for tick in (-3, -2, -1):
                activity.record_acceptance(db, self.fixture.owner, None, f"fixture-prior:{tick}", self.harness.stamp(tick + 10))
            self.assertTrue(activity.status(db, self.fixture.owner, None)["paused"])
        for offset in (10, 20, 30, 40, 50):
            self.assertEqual(self.poll(offset), ("delivery_paused", None))
        self.assertEqual(self.harness.wire, [])
        self.assertIsNone(self.harness.journal())
        self.assertGreaterEqual({row["key"] for row in self.signed_ranked()}, {ready["task"], returned["task"]})


if __name__ == "__main__":
    unittest.main()
