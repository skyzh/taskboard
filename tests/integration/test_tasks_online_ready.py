"""Replay the strict Idle and Online Ready paths against disposable signed fixtures."""

from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
import json
import os
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from taskboard_server.managed_ready import OnlineReadyTrial, SampledIdleGate
from taskboard_server import managed_ready_operator as operator
from taskboard_server.managed_ready_service import _config, _delivery_gate, _worker_observation
import tasks_app_wake_activity as activity
from tasks_storage import open_sqlite, table_columns, write
from tasks_wake_members import member_id
from test_tasks_idle_offer import SignedBoard
import test_tasks_inbox_batch as baseline
import test_tasks_managed_ready as managed
import test_tasks_service as service


BARE = "Status: active; online"
IDLE = "Status: active; online: Idle"
WORKING = "Status: active; online: Working"
OFFLINE = "Status: active; offline"


class BareOnlineReplay(service.BackendTestCase):
    sqlite_only = {
        "test_removing_default_inbox_setting_restores_idle_on_same_journal":
            "Reloads managed sender configuration bound to the original SQLite ledger and journal.",
    }

    def setUp(self):
        self.harness = baseline.InboxBatchTest()
        self.harness.postgres_dsn = self.postgres_dsn
        self.addCleanup(self.harness.doCleanups)
        self.harness.setUp()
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
        self.trial = None
        self.enrollment_revision = 1
        self.observations = []
        self.presence = operator.BoardPresence(self.fixture.identity.server_id, "sender", "fixture",
                                               clock=lambda: self.fixture.now)
        self.enterContext(patch("taskboard_server.sender_presence._get", side_effect=self.raft_read))
        self.restart_gate()

    def raft_read(self, route, key):
        self.assertEqual(route, "server")
        self.before_read()
        offset = int(self.fixture.now - self.harness.origin)
        self.observations.append((offset, self.status, self.user, self.fail_read))
        if self.fail_read:
            raise TimeoutError
        state, activity = self.status.removeprefix("Status: ").split("; ")
        activity, _, detail = activity.partition(": ")
        return {"runtimeContext": {"agentId": "sender", "serverId": self.fixture.identity.server_id},
                "agents": [{"name": self.user, "id": self.fixture.identity.subject, "status": state, "activity": activity, "activityDetail": detail}]}

    def test_named_idle_with_separate_carrier_detail(self):
        db = self.enterContext(closing(self.fixture.service.connect()))
        read = operator._recipient_status(db, self.fixture.identity, allow_online=True, presence=self.presence)
        for self.status, expected in ((IDLE, "idle"), (IDLE + "\nextra", "unknown"), (WORKING, "unknown"),
                                      (BARE, "online"), (OFFLINE, "unknown")):
            self.assertEqual(read(fresh=True), expected)
        self.user = "Elsewhere"
        self.assertEqual(read(fresh=True), "unknown")

    def restart_gate(self):
        self.harness.restart()
        db = self.enterContext(closing(self.fixture.service.connect()))
        self.presence.until = 0
        read = operator._recipient_status(db, self.fixture.identity, allow_online=self.trial is not None, presence=self.presence)
        self.harness.gate = SampledIdleGate(
            read, clock=lambda: self.fixture.now - self.harness.origin, include_boundary=True, board_presence=True,
        )

    def enable_bare_lane(self, *, expires=600):
        self.trial = OnlineReadyTrial(1, self.harness.origin + expires)
        self.restart_gate()

    def poll(self, offset):
        return self.harness.poll(offset, goals=True, enrollment_revision=self.enrollment_revision, online_ready=self.trial)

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
            "id": source, "transition": "create", "recipient": recipient, "force_delivery": True, "force_delivery_reason": "Deliver this fixture request.",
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

    def service_gate(self):
        db = self.enterContext(closing(self.fixture.service.connect()))
        self.harness.gate = _delivery_gate(db, self.fixture.identity,
                                           SimpleNamespace(board_wide=True, online_ready=self.trial), self.presence)
        self.harness.gate.clock = lambda: self.fixture.now - self.harness.origin

    def test_managed_expired_trial_returns_to_ordinary_delivery(self):
        self.enable_bare_lane(expires=15)
        self.service_gate()
        self.enterContext(patch("taskboard_server.managed_ready.time", side_effect=lambda: self.fixture.now))
        self.fixture.create()
        self.waiting(0, 10, 20)
        status, key = self.poll(30)
        self.assertEqual(status, "accepted")
        self.assertEqual(len(self.members(key)), 1)

    def test_managed_restart_with_expired_trial(self):
        self.enable_bare_lane(expires=-1)
        self.enterContext(patch("taskboard_server.managed_ready.time", side_effect=lambda: self.fixture.now))
        self.check_online_pickup()

    def test_managed_online_wake_records_real_presence_and_start(self):
        self.check_online_pickup()

    def check_online_pickup(self):
        self.service_gate()
        ready = self.fixture.create()
        self.waiting(0, 10, 20)
        status, key = self.poll(30)
        self.assertEqual(status, "accepted")
        reference = member_id(key, 0)
        self.signed("open-ready-wake", {"wake_member": reference}, write=True)
        started = self.start(ready["task"], wake_member=reference)
        history, = self.signed("my-ready-wake-history", {"id": ready["task"], "project": "T"})["items"]
        self.assertEqual((history["presence_gate"], history["source_event_id"], history["start_event_id"]),
                         ("online", ready["event"], started["start_event_id"]))
        for offset in (40, 50, 60, 70):
            self.poll(offset)
        self.assertEqual(len(self.harness.wire), 1)

    def test_managed_online_rechecks_before_dispatch_and_recovers_on_idle(self):
        self.service_gate()
        self.fixture.create()
        self.waiting(0, 10, 20)
        self.fixture.provider.on_exchange = lambda: setattr(self, "status", WORKING)
        self.assertEqual(self.poll(30)[0], "awaiting_idle")
        self.fixture.provider.on_exchange = lambda: None
        for offset, state in enumerate((WORKING, BARE + ": Thinking", BARE + ": Error", OFFLINE,
                                        BARE + ": Unknown", "Status: inactive; online"), 4):
            self.status = state
            self.waiting(offset * 10)
        self.status = BARE
        self.fail_read = True
        self.waiting(100)
        self.fail_read = False
        self.status = IDLE
        self.waiting(110, 120, 130)
        self.assertEqual(self.harness.wire, [])
        self.assertEqual(self.poll(140)[0], "accepted")
        self.assertEqual(len(self.harness.wire), 1)

    def test_current_sender_waits_under_sustained_bare_online(self):
        ready = self.fixture.create()
        returned = self.returned_peer_result()
        standing = self.set_goal()
        self.waiting(0, 10, 20, 30, 40)
        self.assertEqual(self.harness.wire, [])
        self.assertIsNone(self.harness.journal())
        with closing(open_sqlite(self.fixture.state)) as journal:
            self.assertNotIn("online_ready", table_columns(journal, "inbox_batch"))
        self.assertGreaterEqual({row["key"] for row in self.signed_ranked()}, {ready["task"], returned["task"]})

        self.status = IDLE
        self.waiting(50, 60, 70)
        status, key = self.poll(80)
        self.assertEqual(status, "accepted")
        self.assert_ready_members(key, ready, returned)
        self.assertIn((standing, "goal_explore"), {(row["ticket"], row["kind"]) for row in self.members(key)})
        self.assertEqual([sample[0] for sample in self.observations], [0, 10, 20, 30, 40, 50, 60, 70, 80, 80])
        receipts = self.signed("my-ready-wake-history", {"id": ready["task"], "project": "T"})["items"]
        self.assertEqual(receipts[0]["presence_gate"], "idle")
        self.assertEqual(receipts[0]["presence_observed_at"], "2030-04-01T16:01:20.000000Z")

    def test_fresh_online_acceptance_keeps_one_gate_with_the_signed_start(self):
        self.enable_bare_lane()
        ready = self.fixture.create()
        self.waiting(0, 10, 20)
        observed = "2030-04-01T16:00:30.000000Z"
        accepted = "2030-04-01T16:00:30.234567Z"
        with patch.object(activity, "observation_at", return_value=accepted):
            status, key = self.poll(30)
        self.assertEqual(status, "accepted")
        with closing(open_sqlite(self.fixture.state)) as journal:
            row = journal.execute("SELECT gate, observed_at FROM inbox_batch_presence WHERE event_key = ?", (key,)).fetchone()
            self.assertEqual(tuple(row), ("online", observed))
        reference = member_id(key, 0)
        self.signed("open-ready-wake", {"wake_member": reference}, write=True)
        started = self.start(ready["task"], wake_member=reference)
        history, = self.signed("my-ready-wake-history", {"id": ready["task"], "project": "T"})["items"]
        self.assertEqual((history["id"], history["source_event_id"], history["start_event_id"]),
                         (reference, ready["event"], started["start_event_id"]))
        self.assertEqual((history["presence_gate"], history["presence_observed_at"], history["accepted_at"]),
                         ("online", observed, accepted))

    def test_bare_online_rechecks_presence_then_dedupes_frozen_retry(self):
        self.enable_bare_lane()
        ready = self.fixture.create()
        returned = self.returned_peer_result()
        standing = self.set_goal()
        self.fixture.service.cli("register-project", "COURSE", "Course fixture", "--dri", self.fixture.owner)
        outside = self.fixture.create(project="COURSE")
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
        self.assertNotIn(outside["task"], summary)
        seen = {(row["key"], row["kind"]) for row in self.signed_ranked()}
        self.assertIn((stalled, "in_progress"), seen)
        self.assertIn((standing, "goal_explore"), seen)
        self.assertEqual(self.poll(170), ("awaiting_idle", None))

        position = next(index for index, row in enumerate(self.members(key)) if row["ticket"] == ready["task"])
        reference = member_id(key, position)
        offered = self.signed("open-ready-wake", {"wake_member": reference}, write=True)
        self.assertEqual(offered["source_event_id"], ready["event"])
        started = self.start(ready["task"], wake_member=reference)
        self.assertEqual(started["wake_member"], reference)
        self.assertIsInstance(started["start_event_id"], int)
        history, = self.signed("my-ready-wake-history", {"id": ready["task"], "project": "T"})["items"]
        self.assertIsNone(history["presence_gate"])
        self.assertIsNone(history["presence_observed_at"])
        self.acknowledge(returned["task"])
        self.assertEqual(self.signed("task", {"id": returned["task"]})["task"]["state"], "done")

    def test_signed_start_during_final_read_blocks_old_envelope(self):
        self.replay_signed_change("start")

    def test_signed_ack_during_final_read_blocks_old_envelope(self):
        self.replay_signed_change("acknowledge")

    def test_expiry_during_final_presence_read_waits_for_idle(self):
        self.enable_bare_lane(expires=31)
        self.service_gate()
        self.enterContext(patch("taskboard_server.managed_ready.time", side_effect=lambda: self.fixture.now))
        ready = self.fixture.create()
        self.set_goal()
        self.waiting(0, 10, 20)

        def cross_expiry():
            if sum(offset == 30 for offset, *_ in self.observations) == 1:
                self.fixture.now = self.harness.origin + 31
                self.before_read = lambda: None

        self.before_read = cross_expiry
        status, key = self.poll(30)
        self.assertEqual(status, "awaiting_idle")
        frozen = self.harness.journal()
        self.assertEqual((frozen["event_key"], frozen["online_ready"], frozen["attempts"]), (key, 1, 0))
        self.assertEqual(self.harness.wire, [])
        self.waiting(40, 50, 60, 70)
        self.assertEqual(self.harness.journal(), frozen)
        self.status = IDLE
        self.waiting(80, 90, 100)
        self.assertEqual(self.poll(110), ("accepted", key))
        self.assertEqual(self.harness.wire, [frozen["document"]])
        self.assertEqual([item["source_event"] for item in self.members(key)], [ready["event"]])

    def test_removed_authorization_recovers_only_through_idle_after_reply_loss(self):
        self.enable_bare_lane()
        ready = self.fixture.create()
        self.set_goal()
        provider = self.fixture.provider

        def lose_response(document):
            self.assertEqual(provider.accept(document)[0], 202)
            raise TimeoutError("Lose the synthetic response after carrier acceptance.")

        provider.on_event = lose_response
        self.waiting(0, 10, 20)
        status, key = self.poll(30)
        self.assertEqual(status, "retry")
        frozen = self.harness.journal()
        self.assertEqual(list(provider.accepted), [key])
        self.trial = None
        self.restart_gate()
        self.waiting(40, 50, 60, 70)
        self.assertEqual(self.harness.journal(), frozen)
        self.assertEqual(self.harness.wire, [frozen["document"]])
        provider.on_event = provider.accept
        self.status = IDLE
        self.waiting(80, 90, 100)
        self.assertEqual(self.poll(110), ("accepted", key))
        self.assertEqual(self.harness.wire, [frozen["document"], frozen["document"]])
        self.assertEqual(list(provider.accepted), [key])
        self.assertEqual([item["source_event"] for item in self.members(key)], [ready["event"]])

    def test_online_does_not_replay_a_pending_strict_idle_batch(self):
        self.enable_bare_lane()
        self.fixture.create()
        goal = self.set_goal()
        provider = self.fixture.provider

        def lose_response(document):
            self.assertEqual(provider.accept(document)[0], 202)
            raise TimeoutError("Lose the synthetic response after carrier acceptance.")

        provider.on_event = lose_response
        self.status = IDLE
        self.waiting(0, 10, 20)
        status, key = self.poll(30)
        self.assertEqual(status, "retry")
        frozen = self.harness.journal()
        self.assertEqual(frozen["online_ready"], 0)
        self.assertIn(goal, provider.accepted[key]["summary"])
        self.status = BARE
        self.waiting(40, 50, 60, 70)
        self.assertEqual(self.harness.journal(), frozen)
        self.assertEqual(self.harness.wire, [frozen["document"]])
        provider.on_event = provider.accept
        self.status = IDLE
        self.waiting(80, 90, 100)
        self.assertEqual(self.poll(110), ("accepted", key))
        self.assertEqual(self.harness.wire, [frozen["document"], frozen["document"]])

    def test_idle_sample_and_missed_poll_each_restart_the_eligible_online_streak(self):
        self.enable_bare_lane()
        self.fixture.create()
        self.waiting(0, 10)
        self.status = IDLE
        self.waiting(20)
        self.status = BARE
        self.waiting(30, 40, 60, 70, 80)
        self.assertEqual(self.harness.wire, [])
        self.assertIsNone(self.harness.journal())
        self.assertEqual(self.poll(90)[0], "accepted")
        self.assertEqual([sample[0] for sample in self.observations], [0, 10, 20, 30, 40, 60, 70, 80, 90, 90])

    def test_signed_opt_out_and_reenrollment_disable_the_configured_revision(self):
        self.enable_bare_lane()
        self.fixture.create()
        self.waiting(0, 10, 20)
        action = f"/api/v1/agent-delivery/{self.fixture.owner}"
        for revision, mechanism in ((1, "off"), (2, "raft_app")):
            self.fixture.service.call(self.fixture.board.client, action, method="PUT",
                                      json={"mechanism": mechanism, "revision": revision})
        self.assertEqual(self.poll(30), ("enrollment_changed", None))
        self.enrollment_revision = 3
        self.waiting(40, 50, 60, 70)
        self.assertEqual(self.harness.wire, [])
        self.assertIsNone(self.harness.journal())
        self.status = IDLE
        self.waiting(80, 90, 100)
        self.assertEqual(self.poll(110)[0], "accepted")

    def test_only_one_board_wide_project_t_trial_may_be_configured(self):
        path = self.fixture.ledger.with_name("notifications.json")
        scope = {"recipient": self.fixture.identity.subject, "project": "T", "state": str(self.fixture.state),
                 "client": "fixture", "secret": None, "goals": True, "batches": True}
        if self.postgres_dsn:
            self.enterContext(patch.dict(os.environ, TASKS_POSTGRES_DSN=self.fixture.service.postgres_dsn))
        config = {"ledger": "postgres" if self.postgres_dsn else str(self.fixture.ledger), "server": self.fixture.identity.server_id,
                  "slug": "fixture", "board_wide": True}

        def parse(scopes, **updates):
            path.write_text(json.dumps({**config, "scopes": scopes, **updates}))
            path.chmod(0o600)
            return _config(path)[3]

        self.assertIsNone(parse([scope])[0].online_ready)
        self.assertIsNone(parse([scope])[0].app_delivery)
        self.assertEqual(parse([scope], app_delivery="inbox")[0].app_delivery, "inbox")
        self.assertEqual(parse([{**scope, "batches": False}], app_delivery="inbox")[0].app_delivery, "inbox")
        self.assertEqual(parse([{**scope, "app_delivery": "wake"}], app_delivery="inbox")[0].app_delivery, "wake")
        options = {"revision": 1, "expires_at": "2030-04-08T16:00:00Z"}
        authorized = {**scope, "online_ready": options}
        self.assertEqual(parse([authorized])[0].online_ready, OnlineReadyTrial(1, self.harness.origin + 7 * 86400))
        for invalid, updates in (
            ([authorized], {"board_wide": False}),
            ([scope], {"app_delivery": "wake"}),
            ([scope], {"app_delivery": "inbox", "board_wide": False}),
            ([{**scope, "app_delivery": None}], {}),
            ([{**authorized, "project": "TINYLLM"}], {}),
            ([{**authorized, "online_ready": {**options, "revision": 0}}], {}),
            ([{**authorized, "online_ready": {**options, "expires_at": "2030-04-08T16:00:00"}}], {}),
            ([authorized, {**authorized, "recipient": "00000000-0000-4000-8000-000000000001"}], {}),
        ):
            with self.assertRaises(ValueError):
                parse(invalid, **updates)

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
        with closing(self.fixture.service.connect()) as db, write(db):
            for tick in (-3, -2, -1):
                activity.record_acceptance(db, self.fixture.owner, None, f"fixture-prior:{tick}", self.harness.stamp(tick + 10))
            self.assertTrue(activity.status(db, self.fixture.owner, None)["paused"])
        for offset in (10, 20, 30, 40, 50):
            self.assertEqual(self.poll(offset), ("delivery_paused", None))
        self.assertEqual(self.harness.wire, [])
        self.assertIsNone(self.harness.journal())
        self.assertGreaterEqual({row["key"] for row in self.signed_ranked()}, {ready["task"], returned["task"]})

    def test_inbox_still_respects_board_wide_pause_and_signed_off(self):
        self.fixture.create()
        with closing(self.fixture.service.connect()) as db, write(db):
            for tick in (0, 1, 2):
                activity.record_acceptance(db, self.fixture.owner, None, f"fixture-prior:{tick}", self.harness.stamp(tick))
        options = {"app_delivery": "inbox", "enrollment_revision": self.enrollment_revision}
        self.assertEqual(self.harness.poll(10, **options), ("delivery_paused", None))
        self.fixture.service.call(self.fixture.board.client, f"/api/v1/agent-delivery/{self.fixture.owner}",
                                  method="PUT", json={"mechanism": "off", "revision": self.enrollment_revision})
        self.assertEqual(self.harness.poll(20, **options), ("enrollment_changed", None))
        self.assertEqual(self.harness.wire, [])
        self.assertEqual(self.observations, [])

    def test_quiet_inbox_defers_at_six_then_pauses_at_third_grace_boundary(self):
        self.status = WORKING
        candidates = [self.fixture.create() for _ in range(7)]
        self.fixture.provider.on_event = lambda _: (202, {"status": "queued", "delivery": "inbox"}, {})
        options = {"app_delivery": "inbox", "enrollment_revision": self.enrollment_revision}
        for offset, source in zip((0, 11.65, 23.69, 30, 40, 50), reversed(candidates[1:]), strict=True):
            result, key = self.harness.poll(offset, **options)
            self.assertEqual(result, "accepted")
            member, = self.members(key)
            self.assertEqual(member["source_event"], source["event"])
        self.assertEqual(self.harness.poll(51, **options), ("quiet_inbox_deferred", None))
        with closing(self.fixture.service.connect()) as db:
            now = datetime.fromtimestamp(self.harness.origin + 51, timezone.utc)
            status = activity.status(db, self.fixture.owner, None, now=now, quiet_inbox=True)
            self.assertFalse(status["paused"])
            self.assertIsNone(status["paused_at"])
            self.assertEqual(status["accepted_count"], 6)
        self.assertEqual(self.harness.poll(323.689, **options), ("quiet_inbox_deferred", None))
        self.assertEqual(len(self.harness.wire), 6)
        self.assertIsNone(self.harness.journal())
        pending = candidates[0]
        self.assertEqual(self.signed("task", {"id": pending["task"]})["task"]["state"], "ready")
        self.assertEqual(self.harness.poll(323.69, **options), ("delivery_paused", None))
        with patch("tasks_core.timestamp", return_value=self.harness.stamp(340)):
            self.fixture.now = self.harness.origin + 340
            self.start(candidates[-1]["task"])
        outcome, key = self.harness.poll(341, **options)
        self.assertEqual(outcome, "accepted")
        member, = self.members(key)
        self.assertEqual(member["source_event"], pending["event"])
        self.assertEqual(self.observations, [])

    def test_wake_fallback_and_unknown_count_immediately_with_quiet_grace(self):
        for _ in range(4):
            self.fixture.create()
        responses = iter((
            (202, {"status": "queued", "delivery": "inbox"}, {}),
            (202, {"status": "queued", "delivery": "wake"}, {}),
            (200, {"deduped": True}, {}),
        ))
        self.fixture.provider.on_event = lambda _: next(responses)
        options = {"app_delivery": "inbox", "enrollment_revision": self.enrollment_revision}
        for offset in (0, 11, 23):
            self.assertEqual(self.harness.poll(offset, **options)[0], "accepted")
        with closing(self.fixture.service.connect()) as db, write(db):
            key = json.loads(self.harness.wire[0])["externalEventId"]
            activity.record_acceptance(db, self.fixture.owner, None, key, self.harness.stamp(30))
            before = datetime.fromtimestamp(self.harness.origin + 299.999, timezone.utc)
            at = datetime.fromtimestamp(self.harness.origin + 300, timezone.utc)
            status = activity.status(db, self.fixture.owner, None, now=before, quiet_inbox=True)
            self.assertEqual(status["accepted_count"], 3)
            self.assertFalse(status["paused"])
            self.assertTrue(activity.status(db, self.fixture.owner, None, now=at, quiet_inbox=True)["paused"])
        self.assertEqual(self.harness.poll(300, **options), ("delivery_paused", None))
        self.assertEqual(len(self.harness.wire), 3)

    def test_removing_default_inbox_setting_restores_idle_on_same_journal(self):
        self.status = WORKING
        candidates = [self.fixture.create() for _ in range(4)]
        remaining = candidates[0]
        expected = list(reversed(candidates[1:]))
        self.fixture.provider.on_event = lambda _: (202, {"status": "queued", "delivery": "inbox"}, {})
        path = self.fixture.ledger.with_name("notifications.json")
        scope = {"recipient": self.fixture.identity.subject, "project": "T", "state": str(self.fixture.state),
                 "client": "fixture", "secret": None, "goals": True, "batches": True}
        config = {"ledger": str(self.fixture.ledger), "server": self.fixture.identity.server_id, "slug": "fixture",
                  "board_wide": True, "scopes": [scope], "app_delivery": "inbox"}

        def configured_poll(offset):
            path.write_text(json.dumps(config))
            path.chmod(0o600)
            mode = _config(path)[3][0].app_delivery
            result = self.harness.poll(offset, app_delivery=mode, enrollment_revision=self.enrollment_revision)
            with (patch("taskboard_server.managed_ready_service._observed_at", return_value=self.harness.stamp(offset)),
                  closing(self.fixture.service.connect()) as db):
                _worker_observation(db, self.fixture.owner, {"revision": self.enrollment_revision},
                                    "fixture-build", "running", quiet_inbox=mode == "inbox")
            return result

        def board_delivery(offset):
            with patch("tasks_core.timestamp", return_value=self.harness.stamp(offset)):
                return self.fixture.service.call(
                    self.fixture.board.client, f"/api/v1/agent-delivery/{self.fixture.owner}",
                ).json["delivery"]["state"]

        receipts = []
        for offset, source in zip((0, 10, 20), expected, strict=True):
            result, key = configured_poll(offset)
            self.assertEqual(result, "accepted")
            self.assertEqual(self.members(key)[0]["source_event"], source["event"])
            receipts.append(key)
        self.assertEqual(board_delivery(20), "enabled")
        del config["app_delivery"]
        self.restart_gate()
        self.fixture.provider.on_event = lambda _: (202, {"status": "queued", "delivery": "wake"}, {})
        self.assertEqual(configured_poll(30), ("delivery_paused", None))
        self.assertEqual(board_delivery(30), "paused")
        self.assertEqual(len(self.harness.wire), 3)
        with patch("tasks_core.timestamp", return_value=self.harness.stamp(31)):
            self.fixture.now = self.harness.origin + 31
            self.start(expected[0]["task"])
        self.assertEqual(configured_poll(40), ("awaiting_idle", None))
        self.assertEqual(board_delivery(40), "enabled")
        self.status = IDLE
        for offset in (50, 60, 70):
            self.assertEqual(configured_poll(offset), ("awaiting_idle", None))
        result, gated = configured_poll(80)
        self.assertEqual(result, "accepted")
        self.assertIn(remaining["event"], {member["source_event"] for member in self.members(gated)})
        self.assertEqual([self.members(key)[0]["source_event"] for key in receipts],
                         [source["event"] for source in expected])
        self.assertNotIn("delivery", json.loads(self.harness.wire[-1]))


if __name__ == "__main__":
    unittest.main()
