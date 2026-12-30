"""Check pause accounting against direct app receipts and real signed fixture work."""

from contextlib import closing, contextmanager, redirect_stdout
from datetime import datetime
from io import StringIO
import json
import os
from unittest.mock import Mock, patch

from taskboard_server.managed_ready import ManagedReadySender, SenderScope, initialize
from taskboard_server.managed_ready_operator import locked_state, main as operator
from taskboard_server.ready_wake import launch_ready_wake
from taskboard_server.sender_journal import Journal, scope_key
import tasks_app_wake_activity as activity
from tasks_storage import postgres_board_identity, read, write
from tasks_wake_subscriptions import OWNED_READY
from test_tasks_idle_offer import SignedBoard
import test_tasks_service as service


class AppWakeActivityTest(service.BackendTestCase):
    def setUp(self):
        self.fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        app = self.fixture.app(portal_reader=True)
        avery, self.owner = self.fixture.login(app, "Avery")
        blake, self.other = self.fixture.login(app, "Blake")
        self.avery = SignedBoard(self.fixture, avery)
        self.blake = SignedBoard(self.fixture, blake)
        self.recipient = self.fixture.provider.wake_recipient("Avery")
        self.now = "2030-04-01T19:00:00Z"
        self.enterContext(patch("tasks_core.timestamp", side_effect=lambda: self.now))
        self.microseconds = 0
        self.enterContext(patch("tasks_app_wake_activity.observation_at", side_effect=self.observation_at))
        self.avery.invoke("set-wake-subscription", {
            "project": "T", "event_type": OWNED_READY, "enabled": "true",
        }, write=True)
        # In PostgreSQL mode the ledger label binds the sender without creating a local file.
        self.ledger = self.fixture.scratch / "postgres-board" if self.postgres_dsn else self.fixture.database.resolve()
        self.scope = SenderScope(self.ledger, self.recipient.identity, "fixture-app")
        self.state = self.fixture.scratch / "managed-app-wake.sqlite"
        with closing(self.fixture.connect()) as db:
            if self.postgres_dsn:
                self.scope = SenderScope(postgres_board_identity(db), self.recipient.identity, "fixture-app")
                _, board, server, recipient, _, _ = self.scope.binding(db)
                self.key = scope_key(dict(board=board, server=server, recipient=recipient), self.scope.project)
                initialize(Journal(db, self.key), db, self.scope, sampled=True)
            else:
                initialize(self.state, db, self.scope, sampled=True)

    @contextmanager
    def sender_state(self):
        with closing(self.fixture.connect()) as db:
            if self.postgres_dsn:
                yield db, Journal(db, self.key)
                self.assertFalse(self.state.exists())
                self.assertFalse(self.ledger.exists())
            else:
                with locked_state(self.state, self.ledger) as state:
                    yield db, state

    def observation_at(self):
        self.microseconds += 1
        return self.now.replace("Z", f".{self.microseconds:06d}Z")

    def add(self, owner):
        ticket = owner.invoke("create-task", {
            "title": "Review the synthetic entry", "step": "Complete the fixture.",
        }, write=True)["receipt"].split()[0]
        return self.fixture.task_event(owner.client, ticket)

    def send(self, source, transport):
        with closing(self.fixture.connect()) as db:
            return launch_ready_wake(db, project="T", task=source["task"], event_id=source["event"],
                                     recipient=self.recipient, transport=transport)

    def status(self, owner=None, project="T"):
        with closing(self.fixture.connect(write_existing=False)) as db, read(db):
            return activity.status(db, owner or self.owner, project)

    def start(self, owner, ticket):
        owner.invoke("advance-task", {"id": ticket, "transition": "start", "note": "Verify the fixture."}, write=True)

    def assert_operator(self, command, expected, app="fixture-app"):
        identity = self.recipient.identity
        if self.postgres_dsn:
            plan = self.fixture.scratch / "sender-plan"
            plan.write_text(json.dumps({"ledger": "postgres", "server": identity.server_id}))
            plan.chmod(0o600)
            args = ["--postgres-plan", str(plan), "--shared-journal"]
        else:
            args = ["--db", str(self.ledger), "--state", str(self.state)]
        with redirect_stdout(StringIO()) as output, patch.dict(os.environ, TASKS_POSTGRES_DSN=self.fixture.postgres_dsn or ""):
            status = operator([*args, "--server-id", identity.server_id,
                               "--recipient-id", identity.subject, "--client-id", app, command])
        result = (1, {"status": "managed_sender_failed"}) if expected is None else (0, expected)
        self.assertEqual((status, json.loads(output.getvalue())), result)

    def test_three_unique_confirmations_pause_across_restart_and_native_signed_start_resumes(self):
        first, second, third, fourth = [self.add(self.avery) for _ in range(4)]
        replay = Mock(side_effect=[TimeoutError("The fixture lost the response."), (200, {"deduped": True})])
        self.assertEqual(self.send(first, replay), "unknown")
        self.assertEqual(self.status()["accepted_count"], 0)
        self.assertEqual(self.send(first, replay), "accepted")
        self.assertEqual([json.loads(call.args[0].data)["externalEventId"] for call in replay.call_args_list],
                         [json.loads(replay.call_args.args[0].data)["externalEventId"]] * 2)
        self.assertEqual(self.send(first, replay), "already_accepted")
        self.assertEqual(replay.call_count, 2)
        denial = Mock(return_value=(403, {"error": "not enough grant"}))
        self.assertEqual(self.send(second, denial), "unknown")
        self.assertEqual(self.status()["accepted_count"], 1)

        accepted = Mock(return_value=(202, {"status": "queued"}))
        self.now = "2030-04-01T19:01:00Z"
        self.assertEqual(self.send(second, accepted), "accepted")
        self.now = "2030-04-01T19:02:00Z"
        self.assertEqual(self.send(third, accepted), "accepted")
        paused = {"paused": True, "reason": activity.PAUSED_REASON, "accepted_count": 3, "paused_at": self.now,
                  "latest_recovery_at": None, "recovery_kind": None}
        self.assert_operator("delivery-status", paused)

        grant, idle = Mock(), Mock(status="idle")
        idle.eligible.return_value = True
        for _ in range(2):
            with self.sender_state() as (db, state):
                sender = ManagedReadySender(db, state, self.scope, grant, idle_gate=idle, sampled=True,
                                            clock=lambda: datetime.fromisoformat(self.now).timestamp())
                self.assertEqual(sender.tick(), ("delivery_paused", None))
        grant.token.assert_not_called()
        self.assertEqual(idle.reset.call_count, 2)
        self.avery.invoke("my-inbox-wake", {"scope": "all"})
        self.avery.invoke("my-queue", {"scope": "all"})
        self.start(self.blake, self.add(self.blake)["task"])
        self.assertEqual(self.status(), paused)
        self.assertEqual(self.status(self.other)["accepted_count"], 0)
        self.assertEqual(self.status(project="TINYLLM")["accepted_count"], 0)

        self.now = "2030-04-01T19:03:00Z"
        self.start(self.avery, first["task"])
        self.assertEqual(self.status(), {"paused": False, "reason": None, "accepted_count": 0,
                                         "paused_at": None, "latest_recovery_at": self.now,
                                         "recovery_kind": "signed_work"})
        with closing(self.fixture.connect(write_existing=False)) as db:
            evidence = db.execute("SELECT acceptance, delivery, next_result, start_event_id FROM wake_log "
                                  "WHERE source_event_id = ?", (first["event"],)).fetchone()
            self.assertEqual(tuple(evidence), ("accepted", None, None, None))
        self.assertEqual(self.fixture.task_event(self.avery.client, fourth["task"]), fourth)

    def test_operator_resume_requires_current_scoped_binding(self):
        accepted = Mock(return_value=(202, {"status": "queued"}))
        sources = [self.add(self.avery) for _ in range(3)]
        for source in sources:
            self.assertEqual(self.send(source, accepted), "accepted")
        self.assert_operator("resume-delivery", None, app="wrong-app")
        self.assertTrue(self.status()["paused"])
        self.assert_operator("resume-delivery", {
            "paused": False, "reason": None, "accepted_count": 0, "paused_at": None,
            "latest_recovery_at": self.now, "recovery_kind": "operator_resume",
        })
        self.assertEqual(self.send(sources[0], accepted), "already_accepted")
        self.assertEqual(self.status()["accepted_count"], 0)

    def test_only_fresh_signed_goal_completion_recovers(self):
        self.avery.invoke("save-goal", {"kind": "dated", "summary": "Check dated work.",
                                       "deadline": "2030-04-10"}, write=True)
        self.avery.invoke("set-goal-review-time", {"id": "T-1", "time": "09:00"}, write=True)

        def complete(key):
            return self.avery.invoke("complete-goal-occurrence", {
                "id": "T-1", "occurrence_key": key + ":T-1:2030-04-01", "note": "Checked the fixture work.",
                **({"force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path."} if key == "review" else {}),
            }, write=True)

        review = complete("review")
        accepted = Mock(return_value=(202, {"status": "queued"}))
        for _ in range(3):
            self.assertEqual(self.send(self.add(self.avery), accepted), "accepted")
        self.assertEqual(complete("review")["event_id"], review["event_id"])
        self.assertTrue(self.status()["paused"])
        self.assertNotEqual(complete("explore")["event_id"], review["event_id"])
        self.assertEqual(self.status()["accepted_count"], 0)
        self.assertEqual(self.status()["recovery_kind"], "signed_work")

    def test_multi_item_batch_counts_once_after_restart_and_allows_new_ready(self):
        accepted = Mock(return_value=(202, {"status": "queued"}))
        for _ in range(2):
            self.assertEqual(self.send(self.add(self.avery), accepted), "accepted")
        members = [self.add(self.avery) for _ in range(2)]
        grant, idle = Mock(), Mock(status="idle")
        grant.token.return_value = self.recipient.access_token
        grant.event_transport.return_value = (202, {"status": "queued"})
        grant.retry_delay.return_value = 0
        idle.eligible.return_value = True

        def make_sender(db, state):
            return ManagedReadySender(db, state, self.scope, grant, idle_gate=idle, sampled=True, inbox_batches=True,
                                      clock=lambda: datetime.fromisoformat(self.now).timestamp())

        with self.sender_state() as (db, state):
            sender = make_sender(db, state)
            with (patch.object(sender.inbox_batch, "_settle", side_effect=OSError("Fixture restart before recording.")),
                  self.assertRaises(OSError)):
                sender.tick()
        self.assertEqual(self.status()["accepted_count"], 2)
        waiting = self.add(self.avery)
        with self.sender_state() as (db, state):
            sender = make_sender(db, state)
            outcome, key = sender.tick()
            self.assertEqual(outcome, "accepted")
            self.assertEqual(sender.tick()[0], "accepted")
            refs = [db.execute("SELECT acceptance, receipt_ref FROM wake_log WHERE source_event_id = ?",
                               (item["event"],)).fetchone() for item in members]
            self.assertEqual([tuple(row) for row in refs], [("accepted", key.removeprefix("taskboard-inbox-"))] * 2)
            self.assertEqual(db.execute("SELECT acceptance FROM wake_log WHERE source_event_id = ?",
                                        (waiting["event"],)).fetchone()["acceptance"], "accepted")
        self.assertEqual(self.status()["accepted_count"], 2)
        self.assertFalse(self.status()["paused"])
        self.assertEqual(grant.event_transport.call_count, 2)

    def exercise_late_batch_settlement(self, *, same_second, legacy=False):
        members = [self.add(self.avery) for _ in range(2)]
        grant, idle = Mock(), Mock(status="idle")
        grant.token.return_value = self.recipient.access_token
        grant.event_transport.return_value = (202, {"status": "queued"})
        grant.retry_delay.return_value = 0
        idle.eligible.return_value = True

        def make_sender(db, state):
            return ManagedReadySender(db, state, self.scope, grant, idle_gate=idle, sampled=True, inbox_batches=True,
                                      clock=lambda: datetime.fromisoformat(self.now).timestamp())

        with self.sender_state() as (db, state):
            sender = make_sender(db, state)
            with (patch.object(sender.inbox_batch, "_settle", side_effect=OSError("Fixture restart before recording.")),
                  self.assertRaises(OSError)):
                sender.tick()
            accepted_at = (state.pending()["accepted_at"] if self.postgres_dsn else
                           state.execute("SELECT accepted_at FROM inbox_batch WHERE singleton = 1").fetchone()[0])
            self.assertEqual(accepted_at, "2030-04-01T19:00:00.000001Z")
            if legacy:
                accepted_at = self.now
                if self.postgres_dsn:
                    with write(db):
                        state._update(dict(state._get(), accepted_at=accepted_at))
                else:
                    with state:
                        state.execute("UPDATE inbox_batch SET accepted_at = ?", (accepted_at,))

        if not same_second:
            self.now = "2030-04-01T19:01:00Z"
        self.start(self.avery, members[0]["task"])
        boundary = self.fixture.task_event(self.avery.client, members[0]["task"])["at"]
        self.assertEqual(boundary, self.now)
        self.now = "2030-04-01T19:02:00Z"
        with self.sender_state() as (db, state):
            self.assertEqual(make_sender(db, state).tick()[0], "accepted")
            accepted = db.execute(
                "SELECT at FROM audit_events WHERE operation = 'accept-app-wake' AND actor = ?", (self.owner,),
            ).fetchone()
            self.assertEqual(accepted["at"], accepted_at)
            wake_at = db.execute("SELECT acceptance_at FROM wake_log WHERE source_event_id = ?",
                                 (members[1]["event"],)).fetchone()["acceptance_at"]
            self.assertEqual(wake_at, "2030-04-01T19:00:00.000000Z")
        self.assertEqual(self.status()["accepted_count"], 0)
        self.assertEqual(self.status()["latest_recovery_at"], boundary)
        self.assertEqual(self.status()["recovery_kind"], "signed_work")
        grant.event_transport.assert_called_once()

        accepted = Mock(return_value=(202, {"status": "queued"}))
        for _ in range(2):
            self.assertEqual(self.send(self.add(self.avery), accepted), "accepted")
        self.assertFalse(self.status()["paused"])
        self.assertEqual(self.status()["accepted_count"], 2)

    def test_signed_start_before_first_acceptance_audit_excludes_late_batch_settlement(self):
        self.exercise_late_batch_settlement(same_second=False)

    def test_same_second_confirmation_before_signed_start_stays_excluded_after_restart(self):
        self.exercise_late_batch_settlement(same_second=True)

    def test_legacy_whole_second_acceptance_does_not_cross_same_second_recovery(self):
        self.exercise_late_batch_settlement(same_second=True, legacy=True)

    def test_same_second_acceptance_after_recovery_counts(self):
        first, second = [self.add(self.avery) for _ in range(2)]
        accepted = Mock(return_value=(202, {"status": "queued"}))
        self.assertEqual(self.send(first, accepted), "accepted")
        self.start(self.avery, first["task"])
        self.assertEqual(self.status()["accepted_count"], 0)
        self.assertEqual(self.send(second, accepted), "accepted")
        self.assertEqual(self.status()["accepted_count"], 1)
