"""Exercise restart on one board and two independent sender connections."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
from threading import Barrier

from taskboard_server import inbox_batch, managed_ready, sender_journal
import test_tasks_service as fixtures


def envelope(key, *, lane="quiet"):
    return {
        "singleton": 1, "event_key": key,
        "document": json.dumps({"externalEventId": key, "summary": "Read the task."}, indent=2).encode(),
        "members": '[{"kind":"ready","key":"T-1"}]', "ledger_tip": 22, "first_attempt": 100.25,
        "attempts": 0, "retry_at": 0, "renewed": 0, "submitted": 0, "accepted_at": None,
        "ready_order_at": None, "online_ready": 0, "lane": lane,
    }


class SenderJournalTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.board.doCleanups)
        self.board.setUp()
        self.board.app(portal_reader=True)
        self.saved = {"board": "https://board.example", "server": "server", "recipient": "recipient"}
        self.scope = sender_journal.scope_key(self.saved, None)

    def test_two_services_restart_retry_and_atomic_receipt(self):
        row = envelope("one")
        with closing(self.board.connect()) as db:
            journal = sender_journal.Journal(db, self.scope)
            journal.initialize(("board", self.saved["board"], "server", "recipient", "owner", "app", 1), 0, -2, None)
            self.assertTrue(journal.prepare(row))
            self.assertFalse(journal.prepare(envelope("two")))
            self.assertIsNone(sender_journal.Journal(db, "another").pending())

        barrier = Barrier(2)

        def claim(_):
            with closing(self.board.connect()) as db:
                journal = sender_journal.Journal(db, self.scope)
                barrier.wait(timeout=10)
                return journal.claim("one", now=101, retry_at=120)

        with ThreadPoolExecutor(2) as pool:
            first, = filter(None, pool.map(claim, range(2)))
        with closing(self.board.connect()) as db:
            journal = sender_journal.Journal(db, self.scope)
            self.assertTrue(journal.submitted(first, 102))
            self.assertTrue(journal.retry(first, retry_at=130, renewed=True))

        with closing(self.board.connect()) as db:
            journal = sender_journal.Journal(db, self.scope)
            self.assertIsNone(journal.claim("one", now=129, retry_at=140))
            second = journal.claim("one", now=130, retry_at=150)
            self.assertEqual(second["attempts"], 2)
            self.assertEqual(second["renewed"], 1)
            self.assertEqual(second["submitted_at"], 102)
            self.assertFalse(journal.retry(first, retry_at=300, renewed=False))
            self.assertFalse(journal.finish(first, acceptance="unknown", observed_at="old"))

            def fail(connection, _):
                connection.execute("DELETE FROM sender_journal")
                raise ValueError("fixture interrupted before commit")

            with self.assertRaisesRegex(ValueError, "fixture interrupted"):
                journal.finish(second, acceptance="accepted", observed_at="now", record=fail)
            self.assertEqual(journal.pending(), second)
            self.assertTrue(journal.finish(second, acceptance="accepted", observed_at="now"))
            self.assertFalse(journal.finish(second, acceptance="unknown", observed_at="later"))
        with closing(self.board.connect()) as db:
            journal = sender_journal.Journal(db, self.scope)
            self.assertFalse(journal.prepare(row))
            self.assertIsNone(journal.pending())
            receipt = journal.history("one")
            self.assertEqual(receipt["acceptance"], "accepted")
            for key in ("document", "members", "event_key", "first_attempt"):
                self.assertEqual(receipt[key], row[key])

    def test_import_legacy_with_suspended_recovery(self):
        with closing(sqlite3.connect(":memory:")) as state, closing(self.board.connect()) as db:
            state.row_factory = sqlite3.Row
            state.execute("CREATE TABLE pilot (event INTEGER)")
            state.execute("INSERT INTO pilot VALUES (-1)")
            for ddl in (managed_ready._SCHEMA, inbox_batch._SCHEMA, inbox_batch._HISTORY, inbox_batch._LANES,
                        inbox_batch._SCHEMA.replace("inbox_batch", "inbox_recovery_pending", 1)):
                state.execute(ddl)
            state.execute("""INSERT INTO sender
                          (singleton, ledger, board, server, recipient, owner, app, subscription, through_event)
                          VALUES (1, 'ledger', ?, 'server', 'recipient', 'Alice', 'app', 3, 20)""", (self.saved["board"],))
            row = envelope("frozen", lane="recovery")
            state.execute("""INSERT INTO inbox_recovery_pending
                (singleton, event_key, document, members, ledger_tip, first_attempt, attempts, retry_at, submitted)
                VALUES (1, 'frozen', ?, ?, 22, 100.25, 1, 120.5, 1)""", (row["document"], row["members"]))
            state.execute("INSERT INTO inbox_batch_lanes VALUES ('frozen', 'recovery', 12, 300, 102)")
            old = envelope("past")
            state.execute("INSERT INTO inbox_batch_history VALUES ('past', ?, ?, 'accepted', 'at')",
                          (old["document"], old["members"]))
            journal = sender_journal.Journal(db, self.scope)
            with self.assertRaisesRegex(ValueError, "scope"):
                sender_journal.Journal(db, "other").import_legacy(state, project=None)
            journal.import_legacy(state, project=None)
            self.assertEqual(journal.history("past")["document"], old["document"])
            self.assertEqual(journal.pending(recovery=True)["recovery_number"], 12)
            self.assertTrue(journal.move_recovery(suspend=False))
            self.assertIsNone(journal.pending(recovery=True))
            self.assertEqual(journal.pending()["document"], row["document"])
            self.assertTrue(journal.move_recovery(suspend=True))
            with self.assertRaisesRegex(ValueError, "replace"):
                journal.import_legacy(state, project=None)


class PortableBatchTest(fixtures.BackendTestCase):
    def setUp(self):
        from test_tasks_inbox_batch import InboxBatchTest
        self.fixture = InboxBatchTest.SenderFixture(self.postgres_dsn)
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.origin = self.fixture.now
        self.wire = []
        self.transport = lambda request: InboxBatchTest.transport(self, request)
        InboxBatchTest.restart(self)
        with closing(self.fixture.service.connect()) as db:
            scope = self.fixture.scope
            _, board, server, recipient, _, _ = scope.binding(db)
            self.scope = sender_journal.scope_key(dict(board=board, server=server, recipient=recipient), scope.project)

    def poll(self, offset, *, goals=False, **options):
        self.fixture.now = self.origin + offset
        with closing(self.fixture.service.connect()) as db:
            sender = managed_ready.ManagedReadySender(
                db, sender_journal.Journal(db, self.scope), self.fixture.scope, self.grant,
                clock=lambda: self.fixture.now, idle_gate=self.gate, sampled=True, inbox_batches=True, goal_occurrences=goals, **options,
            )
            return sender.tick()

    def test_staggered_ready_episodes_keep_independent_deadlines(self):
        from dataclasses import replace
        from unittest.mock import patch
        from datetime import datetime, timezone
        fixture = self.fixture
        self.origin = int(self.origin)
        fixture.provider.on_event = lambda event: (202, {"status": "queued", "delivery": event["delivery"]}, {})
        with closing(fixture.service.connect()) as db:
            managed_ready.initialize(sender_journal.Journal(db, self.scope), db, fixture.scope, sampled=True)
        fixture.scope = replace(fixture.scope, board_wide=True)
        self.gate.read_status = lambda: "idle"
        options = dict(enrollment_revision=0, app_delivery="inbox", recovery_profile="balanced")
        events = []
        for offset in (0, 30):
            stamp = datetime.fromtimestamp(self.origin + offset, timezone.utc).isoformat()
            with patch("tasks_core.timestamp", return_value=stamp):
                events.append(fixture.create()["event"])
            self.assertEqual(self.poll(offset, **options)[0], "accepted")
            self.assertEqual(json.loads(self.wire[-1])["delivery"], "inbox")
        for offset, index in ((300, 0), (330, 1), (480, 0), (510, 1)):
            self.assertEqual(self.poll(offset - 1, **options), ("idle", None))
            result, key = self.poll(offset, **options)
            self.assertEqual(result, "accepted")
            with closing(fixture.service.connect()) as db:
                member, = json.loads(sender_journal.Journal(db, self.scope).history(key)["members"])
                self.assertEqual(member["source_event"], events[index])

    def test_shared_factory_and_offline_import(self):
        from taskboard_server import managed_ready_service, worker_import
        fixture = self.fixture
        fixture.baseline(sampled=True)
        with closing(fixture.service.connect()) as db:
            args = dict(db=db, scope=fixture.scope)
            with self.assertRaises(FileNotFoundError):
                sender_journal.state_factory(None, None, **args)
            with self.assertRaisesRegex(ValueError, "Import the existing"):
                sender_journal.state_factory(fixture.state, None, **args)
            from dataclasses import replace
            wrong = replace(fixture.scope, project="TINYLLM")
            with self.assertRaisesRegex(ValueError, "different sampled project"):
                worker_import.import_worker(db, fixture.state, "sender", scope=wrong)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sender_journal_scopes").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM worker_imports").fetchone()[0], 0)
            worker_import.import_worker(db, fixture.state, "sender", scope=fixture.scope)
            with sender_journal.state_factory(None, None, **args) as state:
                self.assertEqual(state.scope, self.scope)
                self.assertEqual(managed_ready_service._progress(state), {"pending": False, "retry_at": 0})
            self.assertEqual(worker_import.import_worker(db, fixture.state, "sender", scope=fixture.scope), 0)

            moved = replace(fixture.scope, ledger_path="target-board")
            with self.assertRaisesRegex(ValueError, "source ledger"):
                worker_import.rebind_sender(db, moved, original_ledger="other")
            self.assertTrue(worker_import.rebind_sender(db, moved, original_ledger=fixture.scope.ledger_path))
            self.assertFalse(worker_import.rebind_sender(db, moved, original_ledger=fixture.scope.ledger_path))
            with sender_journal.state_factory(None, None, db=db, scope=moved) as state:
                self.assertEqual(state.sender()["ledger"], "target-board")

    def test_restart_between_carrier_acceptance_and_settlement(self):
        from unittest.mock import patch
        from test_tasks_inbox_batch import InboxBatchTest
        with closing(self.fixture.service.connect()) as db:
            managed_ready.initialize(sender_journal.Journal(db, self.scope), db, self.fixture.scope, sampled=True)
        self.fixture.create()
        for offset in (0, 10, 20):
            self.assertEqual(self.poll(offset), ("awaiting_idle", None))
        with patch.object(inbox_batch.InboxBatchDelivery, "_settle", side_effect=RuntimeError("crash")):
            with self.assertRaisesRegex(RuntimeError, "crash"):
                self.poll(30)
        self.assertEqual(len(self.wire), 1)
        key = json.loads(self.wire[0])["externalEventId"]
        self.assertFalse(self.fixture.state.exists())
        self.assertEqual([r["acceptance"] for r in self.fixture.receipts()], ["pending"])
        InboxBatchTest.restart(self)
        self.assertEqual(self.poll(40), ("accepted", key))
        self.assertEqual([r["acceptance"] for r in self.fixture.receipts()], ["accepted"])
        with closing(self.fixture.service.connect()) as db:
            journal = sender_journal.Journal(db, self.scope)
            self.assertIsNone(journal.pending())
            self.assertEqual(journal.history(key)["document"], self.wire[0])
        self.poll(50)
        self.assertEqual(len(self.wire), 1)

    def test_import_pending_pilot_retries_same_event_and_keeps_pin(self):
        from test_tasks_inbox_batch import InboxBatchTest
        fixture = self.fixture
        fixture.baseline(pilot=True)
        event = fixture.create()["event"]

        def lose_reply(document):
            fixture.provider.accept(document)
            raise TimeoutError("Fixture lost the reply")

        fixture.provider.on_event = lose_reply
        with closing(fixture.service.connect()) as db, closing(sqlite3.connect(fixture.state)) as state:
            state.row_factory = sqlite3.Row
            with state:
                state.execute("UPDATE pilot SET event = ?", (event,))
            sender = managed_ready.ManagedReadySender(
                db, state, fixture.scope, self.grant, clock=lambda: fixture.now, idle_gate=self.gate, event_id=event,
            )
            for offset in (0, 10, 20, 30):
                fixture.now = self.origin + offset
                result = sender.tick()
            self.assertEqual(result, ("retry", event))
            journal = sender_journal.Journal(db, self.scope)
            journal.import_legacy(state, project=fixture.scope.project)
            self.assertEqual(journal.sender()["attempt_event"], event)
            with self.assertRaisesRegex(ValueError, "pilot"):
                managed_ready.ManagedReadySender(db, journal, fixture.scope, self.grant,
                                                 idle_gate=self.gate, event_id=event + 1)
        fixture.provider.on_event = fixture.provider.accept
        InboxBatchTest.restart(self)
        for offset in (40, 50, 60, 70):
            fixture.now = self.origin + offset
            with closing(fixture.service.connect()) as db:
                journal = sender_journal.Journal(db, self.scope)
                sender = managed_ready.ManagedReadySender(
                    db, journal, fixture.scope, self.grant, clock=lambda: fixture.now, idle_gate=self.gate, event_id=event,
                )
                result = sender.tick()
        self.assertEqual(result, ("accepted", event))
        self.assertEqual(len(self.wire), 2)
        self.assertEqual(self.wire[0], self.wire[1])
        self.assertEqual(len(fixture.provider.accepted), 1)

    def test_racing_singleton_senders_only_one_submits(self):
        from taskboard_server.managed_ready_grant import ManagedReadyGrant
        from unittest.mock import patch
        fixture = self.fixture
        with closing(fixture.service.connect()) as db:
            managed_ready.initialize(sender_journal.Journal(db, self.scope), db, fixture.scope)
        event = fixture.create()["event"]
        barrier = Barrier(2)
        advance = sender_journal.Journal.advance

        def synchronized(journal, snapshot, **fields):
            if fields.get("attempt_event") == event:
                barrier.wait(timeout=10)
            return advance(journal, snapshot, **fields)

        def poll(_):
            grant = ManagedReadyGrant(
                "fixture-client", "fixture-secret", server_slug="fixture",
                identity=fixture.identity, transport=self.transport, clock=lambda: fixture.now, jitter=lambda: 0,
            )
            with closing(fixture.service.connect()) as db:
                return managed_ready.ManagedReadySender(
                    db, sender_journal.Journal(db, self.scope), fixture.scope, grant, clock=lambda: fixture.now,
                ).tick()

        with patch.object(sender_journal.Journal, "advance", synchronized), ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(poll, range(2)), [("waiting", None), ("accepted", event)])
        self.assertEqual(poll(0), ("idle", None))
        self.assertEqual(len(self.wire), 1)
        self.assertFalse(fixture.state.exists())

    def test_batch_reply_loss_freezes_members_and_bytes(self):
        from test_tasks_inbox_batch import InboxBatchTest
        fixture = self.fixture
        with closing(fixture.service.connect()) as db:
            managed_ready.initialize(sender_journal.Journal(db, self.scope), db, fixture.scope, sampled=True)
        first, second = fixture.create(), fixture.create()

        def lose_reply(document):
            fixture.provider.accept(document)
            raise TimeoutError("Fixture lost an accepted reply")

        fixture.provider.on_event = lose_reply
        for offset in (0, 10, 20, 30):
            status, key = self.poll(offset)
        self.assertEqual(status, "retry")
        with closing(fixture.service.connect()) as db:
            pending = sender_journal.Journal(db, self.scope).pending()
            self.assertEqual(pending["event_key"], key)
            self.assertEqual(pending["document"], self.wire[0])
            self.assertEqual([m["source_event"] for m in json.loads(pending["members"])],
                             [second["event"], first["event"]])
        fixture.provider.on_event = fixture.provider.accept
        InboxBatchTest.restart(self)
        for offset in (40, 50, 60, 70):
            outcome = self.poll(offset)
        self.assertEqual(outcome, ("accepted", key))
        self.assertEqual(self.wire, [pending["document"]] * 2)
        self.assertEqual(len(fixture.provider.accepted), 1)
        self.assertEqual([r["acceptance"] for r in fixture.receipts()], ["accepted", "accepted"])

    def test_two_services_claim_one_fresh_batch(self):
        from taskboard_server.managed_ready_grant import ManagedReadyGrant
        from unittest.mock import patch
        fixture = self.fixture
        with closing(fixture.service.connect()) as db:
            managed_ready.initialize(sender_journal.Journal(db, self.scope), db, fixture.scope, sampled=True)
        fixture.create()
        barrier = Barrier(2)
        prepare = sender_journal.Journal.prepare

        def synchronized(journal, row):
            barrier.wait(timeout=10)
            return prepare(journal, row)

        def poll(_):
            grant = ManagedReadyGrant(
                "fixture-client", "fixture-secret", server_slug="fixture",
                identity=fixture.identity, transport=self.transport, clock=lambda: fixture.now, jitter=lambda: 0,
            )
            with closing(fixture.service.connect()) as db:
                gate = managed_ready.SampledIdleGate(lambda: "idle", clock=lambda: fixture.now)
                sender = managed_ready.ManagedReadySender(
                    db, sender_journal.Journal(db, self.scope), fixture.scope, grant, clock=lambda: fixture.now,
                    idle_gate=gate, sampled=True, inbox_batches=True, app_delivery="inbox",
                )
                return sender.tick()[0]

        with patch.object(sender_journal.Journal, "prepare", synchronized), ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(poll, range(2)), ["waiting", "accepted"])
        self.assertEqual(len(self.wire), 1)
        self.assertEqual([r["acceptance"] for r in fixture.receipts()], ["accepted"])

    def test_lost_goal_reply_reconciles_under_original_key_after_batch_upgrade(self):
        from datetime import datetime, timezone
        from test_tasks_inbox_batch import InboxBatchTest
        from tasks_wake_subscriptions import GOAL_OCCURRENCES
        fixture = self.fixture
        self.origin = fixture.now = datetime(2030, 4, 1, 16, tzinfo=timezone.utc).timestamp()
        InboxBatchTest.restart(self)
        with closing(fixture.service.connect()) as db:
            managed_ready.initialize(sender_journal.Journal(db, self.scope), db, fixture.scope, sampled=True)
        fixture.board.invoke("set-wake-subscription", {
            "project": fixture.scope.project, "event_type": GOAL_OCCURRENCES, "enabled": "true",
        }, write=True)
        fixture.board.invoke("save-goal", {"kind": "standing", "summary": "Check the signed result."}, write=True)

        def lose_reply(document):
            fixture.provider.accept(document)
            raise TimeoutError("Fixture lost the reply")

        fixture.provider.on_event = lose_reply
        for offset in (0, 10, 20, 30):
            fixture.now = self.origin + offset
            with closing(fixture.service.connect()) as db:
                outcome, key = managed_ready.ManagedReadySender(
                    db, sender_journal.Journal(db, self.scope), fixture.scope, self.grant, clock=lambda: fixture.now,
                    idle_gate=self.gate, sampled=True, goal_occurrences=True,
                ).tick()
        self.assertEqual(outcome, "retry")
        fixture.provider.on_event = fixture.provider.accept
        InboxBatchTest.restart(self)
        for offset in (40, 50, 60, 70):
            outcome = self.poll(offset, goals=True)
        self.assertEqual(outcome, ("accepted", key))
        self.assertEqual(self.wire, [self.wire[0]] * 2)
        self.assertEqual(len(fixture.provider.accepted), 1)
