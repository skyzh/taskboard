"""Exercise sender loss around receiver acceptance using only a disposable App."""

from contextlib import closing
from dataclasses import replace
import json
from unittest.mock import patch

from taskboard_server import sender_journal
from taskboard_server.managed_ready import ManagedReadySender, SampledIdleGate
from tasks_storage import write
from tasks_ring1 import mark_private
import test_tasks_inbox_batch as batches
import test_tasks_service as service


class Interrupted(BaseException):
    """Exit without the normal failed-request cleanup."""


class TakeoverTest(service.BackendTestCase):
    def setUp(self):
        fixture = self.fixture = batches.InboxBatchTest.SenderFixture(self.postgres_dsn)
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        with closing(fixture.service.connect()) as db:
            sender_journal.initialize_state(None, db, fixture.scope, sampled=True)
        self.origin = fixture.now
        self.event = fixture.create()
        self.requests = []

    def poll(self, offset, *, before=False, after=False, overlap=False, token_at=None):
        fixture = self.fixture
        fixture.now = self.origin + offset
        grant = fixture.grant()
        transport = grant.event_transport
        token = grant.token

        def get_token(**options):
            result = token(**options)
            if token_at is not None:
                fixture.now = self.origin + token_at
            return result

        def receive(request, **options):
            self.requests.append(request.data)
            if before:
                raise Interrupted
            reply = transport(request, **options)
            if after:
                raise Interrupted
            if overlap:
                self.assertEqual(self.poll(5), "waiting")
                self.assertEqual(self.poll(300), "accepted")
            return reply

        with (closing(fixture.service.connect()) as db,
              sender_journal.state_factory(None, None, db=db, scope=fixture.scope) as state,
              patch.object(grant, "token", side_effect=get_token),
              patch.object(grant, "event_transport", side_effect=receive)):
            return ManagedReadySender(
                db, state, fixture.scope, grant, clock=lambda: fixture.now,
                idle_gate=SampledIdleGate(lambda: "idle", clock=lambda: fixture.now - self.origin),
                sampled=True, inbox_batches=True, app_delivery="inbox",
                enrollment_revision=0 if fixture.scope.board_wide else None,
                recovery_profile=getattr(self, "recovery_profile", None),
            ).tick()[0]

    def check_result(self, requests, admissions, status):
        self.assertEqual(self.poll(max(400, self.fixture.now - self.origin + 1)), "idle")
        self.assertEqual(self.requests, [self.requests[0]] * requests)
        key = json.loads(self.requests[0])["externalEventId"]
        self.assertEqual(list(self.fixture.provider.accepted), [key] * admissions)
        with closing(self.fixture.service.connect()) as db:
            journal = sender_journal.for_scope(db, self.fixture.scope)
            self.assertIsNone(journal.pending())
            self.assertEqual(journal.history(key)["acceptance"], status)
        self.assertEqual(self.fixture.outcomes(), [(self.event["event"], status)])

    def test_takeover_before_receiver_contact(self):
        with self.assertRaises(Interrupted):
            self.poll(0, before=True)
        self.assertEqual(self.poll(300), "accepted")
        self.check_result(2, 1, "accepted")

    def test_late_completion_cannot_overwrite_takeover_after_acceptance(self):
        self.assertEqual(self.poll(0, overlap=True), "waiting")
        self.check_result(2, 1, "accepted")

    def test_second_interruption_keeps_unknown(self):
        with self.assertRaises(Interrupted):
            self.poll(0, after=True)
        with self.assertRaises(Interrupted):
            self.poll(301, after=True)
        self.assertEqual(self.poll(311), "attempt_window_ended")
        self.check_result(2, 1, "unknown")

    def test_expired_normal_retry_is_not_a_takeover(self):
        def lost_reply(document):
            self.fixture.provider.accept(document)
            raise TimeoutError

        self.fixture.provider.on_event = lost_reply
        self.assertEqual(self.poll(0), "retry")
        self.assertEqual(self.poll(300), "attempt_window_ended")
        self.check_result(1, 1, "unknown")

    def test_changed_cue_cannot_be_replayed(self):
        with self.assertRaises(Interrupted):
            self.poll(0, before=True)
        self.fixture.board.invoke("advance-task", {
            "id": self.event["task"], "transition": "start", "note": "Start the sample.",
        }, write=True)
        self.assertEqual(self.poll(300), "batch_superseded")
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(self.fixture.provider.accepted)

    def test_age_limit_preserves_unconfirmed_receipt(self):
        with self.assertRaises(Interrupted):
            self.poll(0, before=True)
        self.assertEqual(self.poll(86400), "attempt_window_ended")
        self.check_result(1, 0, "unknown")

    def test_four_attempts_are_still_the_limit(self):
        for offset in (0, 10, 20, 30):
            with self.assertRaises(Interrupted):
                self.poll(offset, before=True)
        self.assertEqual(self.poll(300), "attempt_window_ended")
        self.check_result(4, 0, "unknown")

    def test_takeover_respects_pending_claim_across_deadline(self):
        with self.assertRaises(Interrupted):
            self.poll(0, before=True)
        with self.assertRaises(Interrupted):
            self.poll(299, after=True)
        self.assertEqual(self.poll(300), "waiting")
        self.assertEqual(self.poll(309), "accepted")
        self.check_result(3, 1, "accepted")

    def test_board_wide_privacy_change_blocks_takeover(self):
        fixture = self.fixture
        fixture.scope = replace(fixture.scope, board_wide=True)
        with self.assertRaises(Interrupted):
            self.poll(0, before=True)
        self.assertIn(self.event["task"], json.loads(self.requests[0])["summary"])
        with closing(fixture.service.connect()) as db, write(db):
            mark_private(db, "T", (fixture.owner,))
        self.assertEqual(self.poll(300), "batch_superseded")
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(fixture.provider.accepted)

    def test_recovery_uses_a_separate_identity_after_takeover(self):
        self.fixture.scope = replace(self.fixture.scope, board_wide=True)
        self.recovery_profile = "balanced"
        with self.assertRaises(Interrupted):
            self.poll(0, after=True)
        self.assertEqual(self.poll(300), "accepted")
        self.assertEqual(len(self.fixture.provider.accepted), 1)
        self.assertEqual(self.poll(350), "accepted")
        original, retry, recovery = self.requests
        self.assertEqual(original, retry)
        key = json.loads(recovery)["externalEventId"]
        self.assertNotEqual(key, json.loads(original)["externalEventId"])
        with closing(self.fixture.service.connect()) as db:
            row = sender_journal.for_scope(db, self.fixture.scope).history(key)
            self.assertEqual(row["lane"], "recovery")
            self.assertEqual(json.loads(row["members"])[0]["source_event"], self.event["event"])
        self.assertEqual(self.fixture.outcomes(), [(self.event["event"], "accepted")])

    def test_stale_reader_cannot_claim_again_after_takeover_lease_ends(self):
        with self.assertRaises(Interrupted):
            self.poll(0, before=True)
        with self.assertRaises(Interrupted):
            self.poll(300, after=True)
        with closing(self.fixture.service.connect()) as db:
            journal = sender_journal.for_scope(db, self.fixture.scope)
            key = json.loads(self.requests[0])["externalEventId"]
            self.assertIsNone(journal.claim(key, now=self.origin + 310, retry_at=self.origin + 320,
                                            expected_attempts=1))
        self.assertEqual(self.poll(310), "attempt_window_ended")
        self.check_result(2, 1, "unknown")

    def test_grant_delay_crosses_envelope_expiry(self):
        with self.assertRaises(Interrupted):
            self.poll(0, before=True)
        self.assertEqual(self.poll(86399, token_at=86401), "waiting")
        self.assertEqual(self.poll(86402), "attempt_window_ended")
        self.check_result(1, 0, "unknown")

    def test_grant_delay_crosses_ready_expiry_before_envelope_expiry(self):
        with self.assertRaises(Interrupted):
            self.poll(60, after=True)
        self.assertEqual(self.poll(86399, token_at=86400), "waiting")
        self.assertEqual(self.poll(86401), "attempt_window_ended")
        self.check_result(1, 1, "unknown")
