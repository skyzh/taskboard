"""Replay durable delivery with signed fixture plans and fictional carriers."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from unittest.mock import patch
from uuid import UUID

from taskboard_server.inbox_wake import inbox_wake_items
from taskboard_server import wake_plan_receipts as receipts
from tasks_projects import register
from tasks_queries import BoardQueries
from tasks_ring1 import mark_private, set_member
from tasks_storage import write
import test_tasks_service as fixtures


def replay_wake_plan_receipts(test, fixture, app, open_board):
    owner, owner_id = fixture.login(app, "Avery")
    other, other_id = fixture.login(app, "Blake")
    _, human_id = fixture.login(app, "Sam")
    board_url = fixtures.ORIGIN + fixtures.BASE
    scope = receipts.Scope(board_url, "T", owner_id)
    at = "2030-01-01T12:00:00Z"
    expired = "2030-01-01T12:01:00Z"
    late = "2030-01-01T12:02:00Z"
    end = "2030-01-01T12:05:00Z"

    def make_plan(label, *, plan_scope=scope, lane="working", now=at, assignment=False):
        with patch("tasks_core.timestamp", return_value=now):
            ticket = fixture.action(other if assignment else owner, "create-task", {
                "project": plan_scope.project, "title": label, "step": "Read the sample.",
            })["receipt"].split()[0]
            if assignment:
                fixture.action(other, "handoff", {"id": ticket, "owner": owner_id, "note": "Check the sample."})
        with closing(open_board()) as db:
            board = BoardQueries(db, board_url, principal=owner_id)
            cue, = [item for item in inbox_wake_items(board, owner_id, project=plan_scope.project, wake_at=now)
                    if item.ticket == ticket]
        return receipts.Plan.from_selection({
            "board": plan_scope.board, "project": plan_scope.project, "recipient": plan_scope.recipient,
            "kind": "assignment" if assignment else cue.kind, "cue_kind": cue.kind, "cue_key": cue.key,
            "ticket": cue.ticket, "source_event_id": cue.source_event, "text": "Fictional carrier body for " + ticket,
        }, lane=lane)

    def reserve(plan, number, *, carrier="fixture-app", now=at, deadline=expired, limit=2, acting=None):
        def eligible(db, candidate, instant):
            board = BoardQueries(db, board_url, principal=candidate.scope.recipient)
            items = inbox_wake_items(board, candidate.scope.recipient, project=candidate.scope.project, wake_at=instant)
            return any((cue.kind, cue.key, cue.ticket, cue.source_event) ==
                       (candidate.cue_kind, candidate.cue_key, candidate.ticket, candidate.source_event) for cue in items)

        with closing(open_board()) as db:
            return receipts.reserve(db, acting or plan.scope, plan, eligible=eligible,
                                    attempt_id=str(UUID(int=number)), carrier=carrier,
                                    at=now, send_until=deadline, reconcile_until=end, attempts_allowed=limit)

    def inspect(plan, *, now=at, acting=None):
        with closing(open_board()) as db:
            return receipts.inspect(db, acting or plan.scope, plan.identity, now)

    def observe(plan, outcome, *, now=at, acting=None, acknowledge=False):
        operation = receipts.acknowledge if acknowledge else receipts.settle
        with closing(open_board()) as db:
            operation(db, acting or plan.scope, plan.identity, outcome, now)

    old = make_plan("Original signed offer")
    with patch("tasks_core.timestamp", return_value=at):
        offered = fixture.action(owner, "my-inbox-wake", query_string={"project": "T"})["work"]
        test.assertEqual((offered["key"], offered["source_event"]), (old.ticket, old.source_event))
        test.assertNotIn("work", fixture.action(other, "my-inbox-wake", query_string={"project": "T"}))

    test.assertIsNone(inspect(old))
    first = reserve(old, 1)
    test.assertEqual((first.cue_key, first.payload), (old.cue_key, old.payload))
    sent = [first]  # The adapter accepted the first send before its reply was lost.
    accepted = receipts.CarrierReceipt(old.cue_key, first.attempt_id, first.carrier, "fixture-queue-1", "accepted")
    with test.assertRaises(receipts.Conflict):
        observe(old, accepted, acknowledge=True)
    test.assertIsNone(reserve(old, 1))
    test.assertIsNone(reserve(old, 2, carrier="fixture-native"))
    test.assertEqual(inspect(old)["state"], "unknown")

    with patch("tasks_core.timestamp", return_value=expired):
        fixture.action(owner, "advance-task", {"id": old.ticket, "transition": "start", "note": "Read the sample."})
    test.assertIsNone(reserve(replace(old, cue_key="ready:stale"), 20))
    test.assertIsNone(reserve(old, 3, now=late))
    test.assertTrue(inspect(old, now=late)["may_inspect_carrier"])
    test.assertFalse(inspect(old, now=end)["may_inspect_carrier"])
    fresh = make_plan("Fresh offer while the old attempt is unknown", lane="idle", now=late)
    test.assertIsNotNone(reserve(fresh, 21, now=late, deadline="2030-01-01T12:04:00Z"))
    test.assertEqual(inspect(old, now=late)["state"], "unknown")
    with test.assertRaises(receipts.Conflict):
        observe(old, replace(accepted, cue_key="ready:wrong"), now=late)
    with test.assertRaises(receipts.Conflict):
        observe(old, replace(accepted, carrier="fixture-native"), now=late)
    observe(old, accepted, now=late)
    test.assertEqual(inspect(old, now=late)["state"], "accepted")
    test.assertIsNone(inspect(old, now=late)["attempt"]["acknowledged_at"])
    observe(old, accepted, now=late, acknowledge=True)
    confirmed = inspect(old, now=late)
    observe(old, accepted, now=end, acknowledge=True)
    observe(old, accepted, now=end)
    test.assertEqual(inspect(old, now=end), confirmed)
    observe(old, replace(accepted, outcome="delivered"), now=late)
    test.assertEqual(inspect(old, now=late)["state"], "delivered")
    test.assertEqual(inspect(old, now=late)["payload"], old.payload)
    test.assertEqual(len(sent), 1)

    retry = make_plan("Independent working offer", assignment=True)
    idle = make_plan("Independent idle offer", lane="idle")
    test.assertEqual(retry.cue_kind, "ready")
    initial = reserve(retry, 4)
    test.assertIsNotNone(reserve(idle, 5, limit=1))
    rejected = receipts.CarrierReceipt(retry.cue_key, initial.attempt_id, initial.carrier, "fixture-rejected-4", "rejected")
    observe(retry, rejected)
    with test.assertRaises(receipts.Conflict):
        reserve(replace(retry, lane="idle"), 24)
    with ThreadPoolExecutor(max_workers=2) as pool:
        contenders = list(pool.map(lambda number: reserve(retry, number, carrier="fixture-native"), (6, 7)))
    successor, = [claim for claim in contenders if claim is not None]
    test.assertEqual((successor.cue_key, successor.carrier, successor.payload), (retry.cue_key, "fixture-native", retry.payload))
    observe(retry, receipts.CarrierReceipt(retry.cue_key, successor.attempt_id, successor.carrier,
                                           "fixture-rejected-retry", "rejected"))
    test.assertIsNone(reserve(retry, 8, limit=50))
    test.assertEqual(inspect(retry)["attempt"]["ordinal"], 2)
    test.assertEqual(inspect(idle)["attempt"]["ordinal"], 1)
    test.assertEqual(inspect(idle, now=end)["state"], "unknown")
    test.assertFalse(inspect(idle, now=end)["may_inspect_carrier"])
    test.assertIsNone(inspect(idle, acting=replace(scope, recipient=other_id)))
    with test.assertRaises(PermissionError):
        reserve(idle, 9, acting=replace(scope, recipient=other_id))
    with test.assertRaises(PermissionError):
        inspect(idle, acting=replace(scope, recipient=human_id))
    with test.assertRaises(PermissionError):
        inspect(idle, acting=replace(scope, board="https://different.example.test/tasks"))

    stale = make_plan("Offer superseded after rejection")
    original = reserve(stale, 22)
    observe(stale, receipts.CarrierReceipt(stale.cue_key, original.attempt_id, original.carrier,
                                           "fixture-rejected-stale", "rejected"))
    with patch("tasks_core.timestamp", return_value="2030-01-01T12:00:30Z"):
        fixture.action(owner, "advance-task", {"id": stale.ticket, "transition": "start", "note": "Read the sample."})
    test.assertIsNone(reserve(stale, 23, now="2030-01-01T12:00:31Z"))
    test.assertEqual(inspect(stale)["attempt"]["ordinal"], 1)

    command = "command-inbox:fictional"
    unknown = make_plan("Command reservation awaiting a response")
    refused = make_plan("Command refusal with a future retry")
    exhausted = make_plan("Command refusal with no retries left")
    test.assertIsNotNone(reserve(unknown, 30, carrier=command))
    for plan, attempt, limit in ((refused, 31, 2), (exhausted, 32, 1)):
        claim = reserve(plan, attempt, carrier=command, limit=limit)
        observe(plan, receipts.CarrierReceipt(plan.cue_key, claim.attempt_id, command, "not-dispatched", "rejected"))

    due = "2030-01-01T12:00:15.000000+00:00"
    command_keys = {("ready", plan.cue_key) for plan in (unknown, refused, exhausted)}
    foreign_keys = {("ready", plan.cue_key) for plan in (old, fresh, retry, idle, stale)}
    with closing(open_board()) as db:
        status = receipts.command_status(db, scope, at, retry_delay=15)
        test.assertEqual([row["cue_key"] for row in status], [exhausted.cue_key, refused.cue_key, unknown.cue_key])
        test.assertEqual([(row["state"], row["next_retry_at"]) for row in status],
                         [("refused", None), ("refused", due), ("unknown", None)])
        test.assertEqual(status[-1], {"cue_kind": "ready", "cue_key": unknown.cue_key,
                                     "source_event_id": unknown.source_event, "state": "unknown", "next_retry_at": None,
                                     "external_event_id": "taskboard-inbox-command-" + unknown.identity})
        test.assertEqual(receipts.command_blocks(db, scope, at, retry_delay=15), command_keys | foreign_keys)
        test.assertEqual(receipts.command_blocks(db, scope, due, retry_delay=15),
                         (command_keys - {("ready", refused.cue_key)}) | foreign_keys)
        test.assertEqual(receipts.command_blocks(db, scope, expired, retry_delay=15), command_keys | foreign_keys)
        test.assertEqual(receipts.command_blocks(db, scope, at, retry_delay=60), command_keys | foreign_keys)
        test.assertEqual(receipts.command_claimed(db, owner_id, "T"), command_keys)
        test.assertFalse(receipts.command_claimed(db, owner_id, "LAB"))
        test.assertFalse(receipts.command_claimed(db, other_id))
        test.assertTrue(receipts.command_ready_claimed(db, owner_id, refused.source_event))
        test.assertFalse(receipts.command_ready_claimed(db, other_id, refused.source_event))
        test.assertFalse(receipts.command_ready_claimed(db, owner_id, retry.source_event))
        test.assertEqual(receipts.command_status(db, replace(scope, recipient=other_id), at, retry_delay=15), [])
        with test.assertRaises(PermissionError):
            receipts.command_status(db, replace(scope, recipient=human_id), at, retry_delay=15)

    changed_carrier = "command-inbox:changed-config"
    test.assertIsNone(reserve(unknown, 33, carrier=changed_carrier, now=due))
    claim = reserve(refused, 34, carrier=changed_carrier, now=due)
    observe(refused, receipts.CarrierReceipt(refused.cue_key, claim.attempt_id, changed_carrier,
                                             "accepted-after-refusal", "accepted"), now=due)
    with closing(open_board()) as db:
        latest, *_ = receipts.command_status(db, scope, due, retry_delay=15)
        test.assertEqual((latest["cue_key"], latest["state"], latest["next_retry_at"]),
                         (refused.cue_key, "accepted", None))
        test.assertEqual(receipts.command_blocks(db, scope, due, retry_delay=15), command_keys | foreign_keys)

    with closing(open_board()) as db, write(db):
        register(db, "LAB", "Restricted fixture", owner_id)
        mark_private(db, "LAB", [owner_id])
    secret = make_plan("Restricted offer", plan_scope=replace(scope, project="LAB"))
    test.assertIsNotNone(reserve(secret, 10))
    with test.assertRaises(PermissionError):
        inspect(secret, acting=replace(secret.scope, recipient=other_id))
    with closing(open_board()) as db, write(db):
        set_member(db, "LAB", owner_id, False)
    with test.assertRaises(PermissionError):
        inspect(secret)


class WakePlanReceiptTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.board.doCleanups)
        self.board.setUp()

    def test_command_guards_allow_old_ledger_without_receipt_schema(self):
        if not self.postgres_dsn:
            self.board.database.touch()
        with closing(self.board.connect()) as db:
            self.assertFalse(receipts.command_claimed(db, "fixture-agent", "T"))
            self.assertFalse(receipts.command_ready_claimed(db, "fixture-agent", 1))

    def test_signed_reconciliation(self):
        replay_wake_plan_receipts(self, self.board, self.board.app(portal_reader=True), self.board.connect)
