"""Replay the opted-in Ready and goal batch lanes against a disposable board."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from tempfile import TemporaryFile
from threading import local
import json
import os
import sqlite3
from unittest.mock import Mock, patch

from taskboard_cli.shared import shared_next
from taskboard_client.wake_text import APP_DELIVERY_GUIDANCE
from taskboard_server import inbox_batch
from taskboard_server.managed_ready import ManagedReadySender, SampledIdleGate
from taskboard_server.managed_ready_grant import ManagedReadyGrant
from taskboard_server import managed_ready_operator as operator
from taskboard_server.managed_ready_operator import locked_state
from taskboard_server.managed_ready_service import Enrollment, _config, _join_board_wide, _progress, _run_scope
from taskboard_server.sender_schedule import SchedulerCounts, SenderSchedule
import tasks_app_wake_activity as app_wake_activity
import tasks_decision_edits as answers
import tasks_goal_outcomes as outcomes
import tasks_goal_wake_receipts as goal_wakes
from tasks_goal_wake_receipts import receipt as goal_receipt
from tasks_ring1 import mark_private
from tasks_storage import ScheduleBoard, has_table, read, sender_board, write
import tasks_wake_members as wake_members
from tasks_wake_subscriptions import GOAL_OCCURRENCES
import tasks_workflow_settings as workflow_settings
from test_tasks_idle_offer import SignedBoard
import test_tasks_managed_ready as managed
import test_tasks_service as service


class InboxBatchTest(service.BackendTestCase):
    class SenderFixture(managed.ManagedSenderTest):
        def __init__(self, postgres_dsn):
            super().__init__()
            self.postgres_dsn = postgres_dsn

        def setUp(self):
            super().setUp()
            # The journal lock uses a local path. Service and operator restarts
            # must also match the actual board identity saved at enrollment.
            self.target = self.ledger.resolve()
            if self.postgres_dsn:
                self.target = ScheduleBoard(self.target, self.service.postgres_dsn)
            with sender_board(self.target, server=self.identity.server_id) as (_, binding):
                self.scope = replace(self.scope, ledger_path=binding)

    def setUp(self):
        self.fixture = self.SenderFixture(self.postgres_dsn)
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.fixture.baseline(sampled=True)
        self.origin = self.fixture.now
        self.wire = []
        self.restart()

    def restart(self):
        self.gate = SampledIdleGate(lambda: "idle", clock=lambda: self.fixture.now - self.origin,
                                    include_boundary=True)
        self.grant = ManagedReadyGrant(
            "fixture-client", "fixture-secret", server_slug="fixture",
            identity=self.fixture.identity, transport=self.transport, clock=lambda: self.fixture.now, jitter=lambda: 0,
        )

    def transport(self, request):
        if request.full_url.endswith("/agent-events"):
            self.wire.append(request.data)
        return self.fixture.provider(request)

    def stamp(self, offset):
        return datetime.fromtimestamp(self.origin + offset, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    def poll(self, offset, *, goals=False, batches=True, enrollment_revision=None, online_ready=None,
             app_delivery=None, recovery_profile=None, legacy_private_stalled=False):
        fixture = self.fixture
        fixture.now = self.origin + offset
        with (patch("tasks_core.timestamp", return_value=self.stamp(offset)),
              closing(fixture.service.connect()) as db, locked_state(fixture.state, fixture.ledger) as state):
            sender = ManagedReadySender(
                db, state, fixture.scope, self.grant, clock=lambda: fixture.now, idle_gate=self.gate, sampled=True,
                goal_occurrences=goals, inbox_batches=batches, enrollment_revision=enrollment_revision,
                online_ready=online_ready, app_delivery=app_delivery, recovery_profile=recovery_profile,
                legacy_private_stalled=legacy_private_stalled, pause_marker=getattr(self, "pause_marker", None),
            )
            result = sender.tick()
            self.scan = sender.inbox_batch.scan if sender.inbox_batch else None
            return result

    def journal(self):
        with closing(sqlite3.connect(self.fixture.state)) as state:
            state.row_factory = sqlite3.Row
            row = state.execute("SELECT * FROM inbox_batch").fetchone()
            return dict(row) if row is not None else None

    def history(self, key):
        with closing(sqlite3.connect(self.fixture.state)) as state:
            state.row_factory = sqlite3.Row
            row = state.execute("SELECT * FROM inbox_batch_history WHERE event_key = ?", (key,)).fetchone()
            return dict(row) if row is not None else None

    def established_idle(self, first=0, *, goals=False):
        for offset in (first, first + 10, first + 20):
            self.assertEqual(self.poll(offset, goals=goals), ("awaiting_idle", None))

    def age_stalled_fixture(self):
        self.origin += 120
        self.fixture.now = self.origin
        self.restart()

    def test_sender_skips_empty_owned_lanes_and_reads_new_ready_on_next_scan(self):
        fixture = self.fixture
        with closing(fixture.service.connect()) as db:
            board = inbox_batch.BoardQueries(db, "Fixture", principal=fixture.owner)

            def scan():
                with read(db):
                    return inbox_batch.inbox_wake_items(
                        board, fixture.owner, project=None, wake_at=self.stamp(10), sender_order=True,
                    )

            with (patch.object(board, "tasks", wraps=board.tasks) as tasks,
                  patch.object(board, "virtual_ticket_cues", wraps=board.virtual_ticket_cues) as waits):
                self.assertEqual(scan(), ())
                self.assertFalse(any(call.kwargs.get("dri") == fixture.owner for call in tasks.call_args_list))
                waits.assert_not_called()
                ticket = fixture.create()["task"]
                self.assertEqual([(item.kind, item.ticket) for item in scan()], [("ready", ticket)])

    def test_legacy_idle_stalled_member_waits_for_the_source_event_age(self):
        fixture = self.fixture
        self.origin = int(self.origin)
        with patch("tasks_core.timestamp", return_value=self.stamp(0)):
            ticket = fixture.create()["task"]
            fixture.board.invoke("advance-task", {
                "id": ticket, "transition": "start", "note": "Start the sample.",
            }, write=True)
        event = fixture.service.task_event(fixture.board.client, ticket)["event"]

        for offset in (17.775, 27.775, 37.775):
            self.poll(offset)
        self.assertEqual(self.poll(47.775), ("idle", None))
        for offset in (90, 100, 110):
            self.poll(offset)
        self.assertEqual(self.poll(119.999), ("idle", None))
        self.assertEqual(self.wire, [])
        status, key = self.poll(120)
        self.assertEqual(status, "accepted")
        member, = json.loads(self.history(key)["members"])
        self.assertEqual((member["kind"], member["ticket"], member["source_event"]), ("in_progress", ticket, event))
        self.restart()
        self.assertEqual(self.poll(130), ("idle", None))
        self.assertEqual(len(self.wire), 1)

    def test_app_wake_and_shared_cli_link_the_exact_ready_start(self):
        ready = self.fixture.create()
        reference, _ = self.deliver_ready()
        self.open_ready(ready["task"], reference)
        self.start_ready(ready["task"], ready["event"], reference)

    def test_corrected_answer_survives_app_delivery_until_signed_pickup(self):
        fixture = self.fixture
        service = fixture.service
        human, responder = service.login(service.app(portal_reader=True, decision_answer_edits=True), "Sam")
        ticket = fixture.create()["task"]
        fixture.board.invoke("advance-task", {
            "id": ticket, "transition": "start", "note": "Review the export.",
        }, write=True)
        fixture.board.invoke("advance-task", {
            "id": ticket, "transition": "assign-human", "on": responder, "note": "Which format?",
            "options": '["CSV", "JSON"]', "selection_mode": "single",
        }, write=True)
        path = f"/api/v1/tasks/{ticket}"
        request = service.call(human, path).json["task"]["decision_request_id"]
        service.call(human, path + "/decision", method="POST", json={
            "request_id": request, "choice": "CSV", "note": "Original export answer.",
        })
        receipt = f"{path}/decision/{request}"
        original = service.call(human, receipt).json["answer"]
        event = original["event_id"]
        change = {"answer_event_id": event, "generation": 1, "choice": "JSON", "note": "Corrected export answer."}
        edited = service.call(human, receipt, method="PATCH", json=change).json["answer"]
        self.assertEqual((edited["event_id"], edited["generation"], edited["can_edit"]), (event, 2, True))

        reference, summary = self.deliver_ready()
        self.assertNotIn(original["note"], summary)
        self.assertNotIn(edited["note"], summary)
        self.assertEqual(service.call(human, receipt).json["answer"], edited)

        # The App cue is answer-free. Signed next additionally fetches ticket details.
        offer = self.open_ready(ticket, reference)
        self.assertNotIn(original["note"], offer)
        self.assertIn(edited["note"], offer)
        with closing(service.connect()) as db:
            frozen = answers.current_answers(db, [event])[event]
            self.assertEqual((frozen["lock_reason"], frozen["generation"], frozen["note"]),
                             ("disclosure", 2, change["note"]))
        late = {**change, "generation": 2, "note": "Too late."}
        service.call(human, receipt, method="PATCH", status=409, json=late)
        self.start_ready(ticket, event, reference)
        service.call(human, receipt, method="PATCH", status=409, json=late)
        self.assertEqual(service.call(human, receipt).json["answer"], {**edited, "can_edit": False})
        activity = service.call(fixture.board.client, f"/api/v1/activity/{event}").json
        self.assertEqual((activity["id"], activity["note"], activity["context"]["choice"]),
                         (event, change["note"], "JSON"))

    def deliver_ready(self):
        fixture = self.fixture
        self.established_idle()
        status, envelope = self.poll(30)
        self.assertEqual(status, "accepted")
        reference = f"{envelope}:000000"
        summary = fixture.provider.accepted[envelope]["summary"]
        self.assertIn(f"tasks --shared next --wake-member {reference}", summary)
        return reference, summary

    def wake_cli(self, reference, *args):
        fixture = self.fixture
        client = fixture.board.client
        manifest = fixture.service.call(client, "/.well-known/raft-agent-manifest.json").json["actions"]
        with (
            patch.dict(os.environ, {"SLOCK_CURRENT_AGENT_ID": fixture.identity.subject,
                                    "TASKBOARD_URL": managed.test_tasks_service.ORIGIN + managed.test_tasks_service.BASE}),
            patch("taskboard_cli.shared.SharedBoard.action_manifest", return_value=manifest),
        ):
            return fixture.service.shared_cli(client, *args, "--wake-member", reference)

    def open_ready(self, ticket, reference):
        code, _, error = self.wake_cli(reference, "start", ticket, "Check the sample.")
        self.assertNotEqual(code, 0)
        self.assertIn(f"tasks --shared next --wake-member {reference}", error)
        code, offer, error = self.wake_cli(reference, "next")
        self.assertEqual((code, error), (0, ""))
        self.assertIn(f'start {ticket} "<current step>" --wake-member {reference}', offer)
        return offer

    def start_ready(self, ticket, source_event, reference):
        fixture = self.fixture
        client = fixture.board.client
        code, output, error = self.wake_cli(reference, "start", ticket, "Check the sample.")
        self.assertEqual((code, error), (0, ""))
        event = fixture.service.task_event(client, ticket)["event"]
        self.assertIn(f"Signed Start event: {event}", output)
        rows = fixture.service.call(client, "/api/v1/activity", query_string={
            "project": managed.PROJECT, "action": "wake", "wake_status": "all",
        }).json["items"]
        # Answered tickets also have a Ready row from creation.
        history, = (row for row in rows if row["id"] == source_event)
        self.assertEqual((history["start_event_id"], history["delivery"]), (event, None))

    def test_read_only_preview_matches_signed_watcher_and_accepted_app_members(self):
        fixture = self.fixture
        ready = [fixture.create(), fixture.create()]
        owner = fixture.owner
        original_receipts = fixture.outcomes()
        client = fixture.board.client
        args = {"recipient": owner, "scope": "all"}
        endpoint = "/api/v1/notifications/inbox-preview"
        signed = fixture.board.invoke("my-inbox-wake", {"scope": "all", "include_occurrences": "true"})
        first = fixture.service.call(client, endpoint, query_string=args)
        second = fixture.service.call(client, endpoint, query_string=args)
        self.assertEqual(first.status_code, 200, first.json)
        self.assertEqual(first.json, second.json)
        self.assertEqual(first.headers["Cache-Control"], "no-store")
        self.assertEqual(first.json["agent"]["id"], owner)
        self.assertEqual(first.json["app"]["state"], "pending")
        self.assertEqual(first.json["watcher"]["members"][0]["source_event_id"], signed["work"]["source_event"])
        self.assertEqual(self.wire, [])
        with closing(sqlite3.connect(fixture.state)) as state:
            self.assertFalse(has_table(state, "inbox_batch"))
        self.assertEqual(fixture.outcomes(), original_receipts)
        fixture.service.call(client, endpoint, status=404, query_string={
            **args, "recipient": "another-agent",
        })

        self.established_idle()
        status, envelope = self.poll(30)
        self.assertEqual(status, "accepted")
        delivered = json.loads(self.history(envelope)["members"])
        self.assertEqual([member["source_event"] for member in delivered],
                         [member["source_event_id"] for member in first.json["app"]["members"]])
        self.assertEqual({member["ticket"] for member in delivered}, {item["task"] for item in ready})
        accepted = fixture.service.call(client, "/api/v1/notifications/app-deliveries", query_string=args)
        self.assertEqual(accepted.status_code, 200, accepted.json)
        item, = accepted.json["items"]
        self.assertEqual((item["id"], item["recipient"]["id"]), (envelope, owner))
        self.assertEqual([member["ticket"] for member in item["members"]], [member["ticket"] for member in delivered])
        with closing(fixture.service.connect()) as db, write(db):
            db.execute("UPDATE audit_events SET at = ? WHERE actor = ? AND operation = 'accept-app-wake' AND record_id = ?",
                       (self.stamp(30), owner, envelope))
            db.execute(
                """INSERT INTO audit_events (scope, actor, operation, record_type, record_id, at)
                   SELECT scope, actor, operation, record_type, record_id, ? FROM audit_events
                   WHERE actor = ? AND operation = 'accept-app-wake' AND record_id = ?""",
                (self.stamp(31), owner, envelope),
            )
        for seconds, counts in ((30, [1, 1, 1]), (3630, [1, 1, 1]), (3631, [0, 1, 1]),
                                (86431, [0, 0, 1]), (604831, [0, 0, 0])):
            with self.subTest(seconds=seconds), patch("tasks_core.timestamp", return_value=self.stamp(seconds)):
                summary = fixture.service.call(client, "/api/v1/notifications/app-delivery-summary", query_string=args)
                self.assertEqual(summary.headers["Cache-Control"], "no-store")
                self.assertEqual([row["accepted"] for row in summary.json["windows"]], counts)
        remaining = fixture.service.call(client, endpoint, query_string=args)
        self.assertEqual(remaining.json["app"]["state"], "empty")
        self.assertEqual(remaining.json["watcher"]["members"], first.json["watcher"]["members"])

    def test_working_inbox_sends_one_cue_and_keeps_carrier_delivery_on_exact_pickup(self):
        fixture = self.fixture
        first, second, third = fixture.create(), fixture.create(), fixture.create()
        preview = fixture.service.call(
            fixture.board.client, "/api/v1/notifications/inbox-preview", query_string={"scope": "all"},
        ).json["app"]
        self.assertEqual([item["source_event_id"] for item in preview["members"]],
                         [third["event"], second["event"], first["event"]])
        self.assertEqual(self.wire, [])
        self.gate = SampledIdleGate(lambda: self.fail("Inbox must not sample presence"))
        replies = iter((
            (202, {"status": "queued", "delivery": "inbox"}, {}),
            (202, {"status": "queued", "delivery": "wake", "warnings": [
                "delivery inbox is not available for this agent yet: its raft CLI is too old to list app items",
                "Other carrier warning is not for signed Taskboard history.",
            ]}, {}),
            (200, {"deduped": True}, {}),
        ))
        fixture.provider.on_event = lambda _: next(replies)

        for offset, row, effective, warnings in (
            (0, third, "inbox", []), (10, second, "wake", ["agent_cli_old"]), (20, first, None, []),
        ):
            status, key = self.poll(offset, app_delivery="inbox")
            self.assertEqual(status, "accepted")
            document = json.loads(self.wire[-1])
            self.assertEqual(document["delivery"], "inbox")
            self.assertTrue(document["summary"].startswith("Taskboard notification · T · 1 item."))
            self.assertIn("Full queue in signed Inbox.", document["summary"])
            member, = json.loads(self.history(key)["members"])
            self.assertEqual(member["source_event"], row["event"])
            reference = f"{key}:000000"
            offered = fixture.board.invoke("open-ready-wake", {"wake_member": reference}, write=True)
            self.assertEqual((offered["work"]["key"], offered["source_event_id"]), (row["task"], row["event"]))
            fixture.board.invoke("advance-task", {
                "id": row["task"], "transition": "start", "note": "Check the exact cue.", "wake_member": reference,
            }, write=True)
            recorded, = fixture.board.invoke("my-ready-wake-history", {"project": "T", "id": row["task"]})["items"]
            self.assertEqual(
                (recorded["requested_delivery"], recorded["effective_delivery"], recorded["delivery_warnings"]),
                ("inbox", effective, warnings),
            )
            self.assertIsNone(recorded["presence_gate"])
            self.assertIsNone(recorded["presence_observed_at"])
            self.assertEqual(recorded["start_event_id"], fixture.service.task_event(fixture.board.client, row["task"])["event"])
            accepted = fixture.service.call(
                fixture.board.client, "/api/v1/notifications/app-deliveries", query_string={"scope": "all"},
            ).json["items"]
            envelope = next(item for item in accepted if item["id"] == key)
            self.assertEqual((envelope["requested_delivery"], envelope["effective_delivery"]), ("inbox", effective))

        self.assertEqual(len(self.wire), 3)

    def quiet_poll(self, offset):
        return self.poll(offset, goals=True, enrollment_revision=0, app_delivery="inbox", recovery_profile="balanced")

    def test_quiet_batch_retries_six_distinct_members_with_bounded_preview(self):
        self.start_goal_wake_day()
        fixture = self.fixture
        fixture.scope = replace(fixture.scope, board_wide=True)
        with patch("tasks_core.timestamp", return_value=self.stamp(0)):
            _, review, explore = self.save_due_goal()
            ready = [fixture.create() for _ in range(4)]

        def lose_reply(event):
            fixture.provider.accept(event)
            raise TimeoutError("Lost Inbox acceptance")

        fixture.provider.on_event = lose_reply
        status, key = self.quiet_poll(0)
        self.assertEqual(status, "retry")
        self.assertFalse(self.scan["empty"])
        self.assertCountEqual([(a["ticket"], a["event_id"]) for a in self.scan["attempts"]],
                              [(item["task"], item["event"]) for item in ready])
        self.assertNotIn("summary", str(self.scan))
        self.restart()
        fixture.provider.on_event = fixture.provider.accept
        self.assertEqual(self.quiet_poll(10), ("accepted", key))
        self.assertEqual(self.wire, [self.wire[0]] * 2)
        summary = json.loads(self.wire[0])["summary"]
        self.assertIn("6 items", summary)
        self.assertIn("and more", summary)
        self.assertLessEqual(len(summary.encode("utf-16-le")) // 2, 2000)
        members = json.loads(self.history(key)["members"])
        self.assertCountEqual([m["key"] for m in members],
                              [f"ready:{item['event']}" for item in ready] + [review, explore])
        with closing(fixture.service.connect()) as db:
            for cue in (review, explore):
                self.assertEqual(goal_receipt(db, fixture.owner, cue)["acceptance"], "accepted")
        with patch("tasks_core.timestamp", return_value=self.stamp(20)):
            self.assertEqual({item["key"] for item in fixture.board.invoke("my-goal-occurrences", {})["items"]},
                             {review, explore})
        self.assertEqual(self.quiet_poll(20), ("idle", None))

    def test_pending_quiet_singleton_retries_before_grouping_lower_priority_items(self):
        fixture = self.fixture
        fixture.scope = replace(fixture.scope, board_wide=True)
        first = fixture.create()
        fixture.board.invoke("set-priority", {"id": first["task"], "priority": "high"}, write=True)
        fixture.provider.on_event = Mock(side_effect=TimeoutError("Lost reply"))
        status, key = self.quiet_poll(0)
        self.assertEqual(status, "retry")
        later = [fixture.create()["task"] for _ in range(2)]
        self.restart()
        fixture.provider.on_event = lambda _: (202, {"status": "queued", "delivery": "inbox"}, {})
        self.assertEqual(self.quiet_poll(10), ("accepted", key))
        self.assertEqual(self.wire, [self.wire[0]] * 2)
        self.assertEqual([m["ticket"] for m in json.loads(self.history(key)["members"])], [first["task"]])
        status, group = self.quiet_poll(20)
        self.assertEqual(status, "accepted")
        self.assertCountEqual([m["ticket"] for m in json.loads(self.history(group)["members"])], later)

    def test_only_board_wide_service_uses_the_configuration_marker(self):
        fixture = self.fixture
        config = fixture.service.scratch / "sender.json"
        if self.postgres_dsn:
            self.enterContext(patch.dict(os.environ, TASKS_POSTGRES_DSN=fixture.service.postgres_dsn))
        for board_wide in (False, True):
            config.write_text(json.dumps({
                "server": fixture.identity.server_id, "slug": "fixture",
                "ledger": "postgres" if self.postgres_dsn else str(fixture.ledger),
                "board_wide": board_wide,
                "scopes": [{"recipient": fixture.identity.subject, "project": "T", "state": str(fixture.state),
                            "client": "fixture-client", "secret": None, "goals": True, "batches": True}],
            }))
            config.chmod(0o600)
            enrollment, = _config(config)[3]
            self.assertEqual(enrollment.pause_marker, config.with_name("sender.json.pause-T") if board_wide else None)

    def test_pause_reselects_mixed_batch_and_resumes_only_current_work(self):
        fixture = self.fixture
        fixture.scope = replace(fixture.scope, board_wide=True)
        fixture.service.cli("register-project", "LAB", "Fixture project", "--dri", fixture.owner)
        pending, stale, other = fixture.create(), fixture.create(), fixture.create("LAB")
        self.pause_marker = fixture.service.scratch / "sender.json.pause-T"
        fixture.provider.on_exchange = lambda: self.pause_marker.touch(mode=0o600)
        self.assertEqual(self.quiet_poll(0), ("waiting", None))
        self.assertFalse(self.journal()["submitted"])
        self.restart()
        fixture.provider.on_exchange = lambda: None
        self.assertEqual(self.quiet_poll(10)[0], "batch_superseded")
        self.assertFalse(self.wire)
        fixture.provider.on_event = lambda _: (202, {"status": "queued", "delivery": "inbox"}, {})
        status, key = self.quiet_poll(20)
        self.assertEqual(status, "accepted")
        self.assertEqual([m["ticket"] for m in json.loads(self.history(key)["members"])], [other["task"]])
        self.assertEqual(self.quiet_poll(30), ("idle", None))
        fixture.board.invoke("advance-task", {
            "id": stale["task"], "transition": "start", "note": "Picked up during the pause.",
        }, write=True)
        self.pause_marker.unlink()
        status, key = self.quiet_poll(40)
        self.assertEqual(status, "accepted")
        self.assertEqual([m["ticket"] for m in json.loads(self.history(key)["members"])], [pending["task"]])
        self.assertEqual(self.quiet_poll(50), ("idle", None))
        self.assertEqual(len(self.wire), 2)

    def test_pause_does_not_replay_an_uncertain_mixed_submission(self):
        fixture = self.fixture
        fixture.scope = replace(fixture.scope, board_wide=True)
        fixture.service.cli("register-project", "LAB", "Fixture project", "--dri", fixture.owner)
        fixture.create()
        fixture.create("LAB")
        self.pause_marker = fixture.service.scratch / "sender.json.pause-T"

        def lose_reply(event):
            fixture.provider.accept(event)
            raise TimeoutError("Lost Inbox acceptance")

        fixture.provider.on_event = lose_reply
        status, key = self.quiet_poll(0)
        self.assertEqual(status, "retry")
        self.pause_marker.touch(mode=0o600)
        self.assertEqual(self.quiet_poll(10), ("batch_superseded", key))
        self.assertEqual(self.history(key)["acceptance"], "unknown")
        self.assertEqual(self.quiet_poll(20), ("idle", None))
        self.pause_marker.unlink()
        self.assertEqual(self.quiet_poll(30), ("idle", None))
        self.assertEqual(len(self.wire), 1)

    def test_quiet_preflight_drops_stale_and_newly_hidden_items_before_post(self):
        fixture = self.fixture
        fixture.scope = replace(fixture.scope, board_wide=True)
        fixture.service.cli("register-project", "LAB", "Fixture project", "--dri", fixture.owner)
        _, other = fixture.service.login(fixture.service.app(portal_reader=True), "Blake")
        visible, stale, hidden = fixture.create(), fixture.create(), fixture.create("LAB")

        def change_queue():
            fixture.board.invoke("advance-task", {
                "id": stale["task"], "transition": "start", "note": "Already picked up.",
            }, write=True)
            with closing(fixture.service.connect()) as db, write(db):
                mark_private(db, "LAB", (other,))

        fixture.provider.on_exchange = change_queue
        self.assertEqual(self.quiet_poll(0), ("waiting", None))
        self.assertEqual(len(json.loads(self.journal()["members"])), 3)
        self.assertEqual(self.quiet_poll(10)[0], "batch_superseded")
        self.assertEqual(self.wire, [])
        fixture.provider.on_exchange = lambda: None
        fixture.provider.on_event = lambda _: (202, {"status": "queued", "delivery": "inbox"}, {})
        status, key = self.quiet_poll(20)
        self.assertEqual(status, "accepted")
        self.assertEqual([m["ticket"] for m in json.loads(self.history(key)["members"])], [visible["task"]])
        self.assertNotIn(hidden["task"], json.loads(self.wire[0])["summary"])

    def test_recovery_omits_ask_reads_but_quiet_keeps_due_fallback(self):
        fixture = self.fixture
        self.origin = datetime(2030, 4, 1, 16, tzinfo=timezone.utc).timestamp()
        fixture.now = self.origin
        human, recipient = fixture.service.login(fixture.service.app(portal_reader=True), "Sam")
        with patch("tasks_core.timestamp", return_value=self.stamp(-3600)):
            ticket = fixture.create()["task"]
            fixture.board.invoke("advance-task", {
                "id": ticket, "transition": "park", "review_after": "2030-04-02", "note": "Check tomorrow.",
            }, write=True)
            ask = fixture.board.invoke("raise-attention", {
                "id": ticket, "intent": "fyi", "recipient": recipient, "reason": "Check the format.",
            }, write=True)
            fixture.service.call(human, f"/api/v1/notifications/requests/{ask['id']}/reminder",
                                 method="PUT", json={"date": "2030-04-01"})
        with patch("tasks_core.timestamp", return_value=self.stamp(-300)):
            ready = fixture.create()["task"]

        def select(lane, offset=0):
            with closing(fixture.service.connect()) as db, read(db):
                items, *_ = inbox_batch.select_batch_members(
                    db, "Fixture", fixture.owner, None, self.stamp(offset), lane=lane, direct=True,
                    ready_recovery_age=300, allows_ready=lambda *_: True,
                    observed=lambda kind, key: lane == "quiet" and kind == "ready",
                )
                return [(item.kind, item.ticket) for item in items]

        with patch.object(inbox_batch.BoardQueries, "requested_asks", side_effect=AssertionError("unused Ask read")):
            self.assertEqual(select("recovery", -1), [])
            self.assertEqual(select("recovery"), [("ready", ready)])
        self.assertEqual(select("quiet"), [("ask_recheck", ticket)])

    def test_recovery_reset_keeps_exact_ready_episode_across_restart(self):
        fixture = self.fixture
        self.origin = int(self.origin)
        fixture.scope = replace(fixture.scope, board_wide=True)
        fixture.provider.on_event = lambda event: (202, {"status": "queued", "delivery": event["delivery"]}, {})

        def poll(offset):
            self.gate.read_status = lambda: "idle"
            with patch("tasks_app_wake_activity.observation_at", return_value=self.stamp(offset)):
                return self.poll(offset, enrollment_revision=0, app_delivery="inbox", recovery_profile="balanced")

        with patch("tasks_core.timestamp", return_value=self.stamp(0)):
            ready = fixture.create()
        self.assertEqual(poll(0)[0], "accepted")
        self.assertEqual(poll(300)[0], "accepted")
        with closing(fixture.service.connect()) as db, write(db):
            self.assertTrue(app_wake_activity.operator_resume(
                db, fixture.owner, "T", self.stamp(310), idle_recovery=True,
            ))
        self.restart()
        self.assertEqual(poll(500), ("idle", None))
        self.assertEqual(len(self.wire), 2)
        with patch("tasks_core.timestamp", return_value=self.stamp(510)):
            for transition, fields in (("start", {}), ("park", {"defer_until": self.stamp(1800)}), ("unpark", {})):
                fixture.board.invoke("advance-task", {
                    "id": ready["task"], "transition": transition, "note": "Recheck the ticket.", **fields,
                }, write=True)
        self.assertEqual(poll(511)[0], "accepted")
        status, key = poll(810)
        self.assertEqual(status, "accepted")
        member, = json.loads(self.history(key)["members"])
        self.assertEqual(member["ticket"], ready["task"])
        self.assertNotEqual(member["source_event"], ready["event"])
        self.assertEqual([json.loads(w)["delivery"] for w in self.wire], ["inbox", "wake", "inbox", "wake"])

    def test_signed_reset_only_recovers_new_ready_member(self):
        fixture = self.fixture
        self.origin = int(self.origin)
        fixture.scope = replace(fixture.scope, board_wide=True)
        fixture.provider.on_event = lambda event: (202, {"status": "queued", "delivery": event["delivery"]}, {})

        def poll(offset):
            self.gate.read_status = lambda: "idle"
            with patch("tasks_app_wake_activity.observation_at", return_value=self.stamp(offset)):
                return self.poll(offset, enrollment_revision=0, app_delivery="inbox", recovery_profile="balanced")

        with patch("tasks_core.timestamp", return_value=self.stamp(0)):
            original = fixture.create()
        self.assertEqual(poll(0)[0], "accepted")
        self.assertEqual(poll(300)[0], "accepted")
        with closing(fixture.service.connect()) as db, write(db):
            app_wake_activity.signed_recovery(db, fixture.owner, "T", original["event"], self.stamp(310))
        with patch("tasks_core.timestamp", return_value=self.stamp(320)):
            fresh = fixture.create()
        self.assertEqual(poll(320)[0], "accepted")
        status, key = poll(620)
        self.assertEqual(status, "accepted")
        member, = json.loads(self.history(key)["members"])
        self.assertEqual(member["source_event"], fresh["event"])
        self.assertEqual(json.loads(self.wire[-1])["delivery"], "wake")

    def test_overdue_inbox_fallback_paces_only_the_member_it_woke(self):
        fixture = self.fixture
        self.origin = int(self.origin)
        fixture.scope = replace(fixture.scope, board_wide=True)

        def poll(offset):
            self.gate.read_status = lambda: "idle"
            with patch("tasks_app_wake_activity.observation_at", return_value=self.stamp(offset)):
                return self.poll(offset, enrollment_revision=0, app_delivery="inbox", recovery_profile="balanced")

        with patch("tasks_core.timestamp", return_value=self.stamp(0)):
            ready = fixture.create()
        fixture.provider.on_event = lambda event: (202, {"status": "queued", "delivery": "wake"}, {})
        self.assertEqual(poll(400)[0], "accepted")
        self.assertEqual(json.loads(self.wire[-1])["delivery"], "inbox")
        self.restart()
        self.assertEqual(poll(401), ("idle", None))
        self.assertEqual(poll(579), ("idle", None))
        for offset in (580, 760):
            result, key = poll(offset)
            self.assertEqual(result, "accepted")
            member, = json.loads(self.history(key)["members"])
            self.assertEqual(member["source_event"], ready["event"])
        self.assertEqual(poll(940), ("idle", None))

    def test_general_acceptance_caps_unconfirmed_idle_series_without_blocking_new_work(self):
        fixture = self.fixture
        self.origin = int(self.origin)
        fixture.scope = replace(fixture.scope, board_wide=True)
        fixture.provider.on_event = lambda event: (202, {"status": "queued"}, {})

        def poll(offset):
            self.gate.read_status = lambda: "idle"
            with patch("tasks_app_wake_activity.observation_at", return_value=self.stamp(offset)):
                return self.poll(offset, enrollment_revision=0, app_delivery="inbox", recovery_profile="balanced")

        with patch("tasks_core.timestamp", return_value=self.stamp(0)):
            stalled = fixture.create()["task"]
            fixture.board.invoke("advance-task", {"id": stalled, "transition": "start", "note": "Check."}, write=True)
        for offset in (120, 300, 480):
            self.assertEqual(poll(offset)[0], "accepted")
            self.restart()
        with closing(fixture.service.connect()) as db:
            now = datetime.fromisoformat(self.stamp(660))
            self.assertEqual(app_wake_activity.recovery_attempts(db, fixture.owner, now=now), {})
            times, = app_wake_activity.wake_attempts(db, fixture.owner, now=now).values()
            self.assertEqual(len(times), 3)
        self.assertEqual(poll(660), ("idle", None))
        with patch("tasks_core.timestamp", return_value=self.stamp(661)):
            fresh = fixture.create()
        fixture.provider.on_event = lambda event: (202, {"status": "queued", "delivery": event["delivery"]}, {})
        for offset in (661, 961):
            result, key = poll(offset)
            self.assertEqual(result, "accepted")
            member, = json.loads(self.history(key)["members"])
            self.assertEqual(member["source_event"], fresh["event"])

    def test_exhausted_stalled_reminders_leave_one_paced_batch_for_23_new_ready_tickets(self):
        fixture = self.fixture
        self.origin = int(self.origin)
        fixture.scope = replace(fixture.scope, board_wide=True)
        fixture.provider.on_event = lambda event: (202, {"status": "queued", "delivery": event["delivery"]}, {})

        def poll(offset, presence="idle"):
            self.gate.read_status = lambda: presence
            with patch("tasks_app_wake_activity.observation_at", return_value=self.stamp(offset)):
                return self.poll(offset, enrollment_revision=0, app_delivery="inbox", recovery_profile="balanced")

        def accepted(offset, delivery, presence="idle"):
            status, key = poll(offset, presence)
            self.assertEqual(status, "accepted")
            self.assertEqual(json.loads(self.wire[-1])["delivery"], delivery)
            with closing(fixture.service.connect()) as db:
                return db.execute(
                    """SELECT id, ticket, source_event_id FROM inbox_wake_members
                       WHERE receipt_ref = ? AND acceptance = 'accepted'""", (key,),
                ).fetchall()

        with patch("tasks_core.timestamp", return_value=self.stamp(0)):
            stalled = fixture.create()["task"]
            fixture.board.invoke("advance-task", {"id": stalled, "transition": "start", "note": "Check."}, write=True)
        for offset in (120, 300, 480):
            member, = accepted(offset, "wake")
            self.assertEqual(member["ticket"], stalled)
        self.assertEqual(poll(660), ("idle", None))
        self.restart()

        with patch("tasks_core.timestamp", return_value=self.stamp(700)):
            ready = [fixture.create() for _ in range(23)]
        events = [item["event"] for item in ready]
        quiet = accepted(700, "inbox", "working")
        self.assertCountEqual([m["source_event_id"] for m in quiet], events)
        self.assertEqual(poll(999), ("idle", None))
        self.assertEqual(poll(1000, "working")[0], "awaiting_idle")
        self.assertEqual(poll(1010, None)[0], "awaiting_idle")
        for offset in (1020, 1200, 1380):
            members = accepted(offset, "wake")
            self.assertCountEqual([m["source_event_id"] for m in members], events)
            self.restart()
            self.assertEqual(poll(offset + 179), ("idle", None))
        self.assertEqual(poll(1560), ("idle", None))
        self.assertEqual(len(self.wire), 7)
        self.assertTrue(all(row["start_event_id"] is None for row in fixture.receipts()))

        with closing(fixture.service.connect()) as db:
            now = datetime.fromisoformat(self.stamp(1560))
            for helper in (app_wake_activity.wake_attempts, app_wake_activity.recovery_attempts):
                counts = helper(db, fixture.owner, now=now)
                self.assertEqual(len(counts), 24)
                self.assertEqual({len(times) for times in counts.values()}, {3})

        # A signed Start answers one member. Returning it to Ready creates a new episode.
        reference, ticket, source = members[0]
        with patch("tasks_core.timestamp", return_value=self.stamp(1600)):
            fixture.board.invoke("open-ready-wake", {"wake_member": reference}, write=True)
            for transition, fields in (("start", {"wake_member": reference}),
                                       ("park", {"defer_until": self.stamp(2400)}), ("unpark", {})):
                fixture.board.invoke("advance-task", {
                    "id": ticket, "transition": transition, "note": "Recheck.", **fields,
                }, write=True)
        with closing(fixture.service.connect()) as db:
            self.assertIsNotNone(wake_members.ready_member(db, reference, fixture.owner)["start_event_id"])
            now = datetime.fromisoformat(self.stamp(1601))
            for helper in (app_wake_activity.wake_attempts, app_wake_activity.recovery_attempts):
                self.assertEqual(helper(db, fixture.owner, now=now), {})
            visible = app_wake_activity.idle_recovery_status(db, fixture.owner, now=now, visible=lambda project: project == "T")
            self.assertIn(visible["last_exhausted"]["ticket"], [item["task"] for item in ready])
            self.assertEqual(datetime.fromisoformat(visible["last_exhausted"]["at"]), datetime.fromisoformat(self.stamp(1380)))
            hidden = app_wake_activity.idle_recovery_status(db, fixture.owner, now=now, visible=lambda project: False)
            self.assertNotIn("last_exhausted", hidden)
        fresh, = accepted(1601, "inbox")
        self.assertEqual(fresh["ticket"], ticket)
        self.assertNotEqual(fresh["source_event_id"], source)
        self.restart()
        wake, = accepted(1900, "wake")
        self.assertEqual(wake["source_event_id"], fresh["source_event_id"])

    def test_split_recovery_starts_on_first_idle_and_leaves_quiet_ready_available(self):
        fixture = self.fixture
        self.origin = int(self.origin)
        fixture.scope = replace(fixture.scope, board_wide=True)
        options = {"enrollment_revision": 0, "app_delivery": "inbox", "recovery_profile": "balanced"}
        availability = "working"
        self.gate.read_status = lambda: availability
        fixture.provider.on_event = lambda event: (202, {"status": "queued", "delivery": event["delivery"]}, {})

        def poll(offset):
            with patch("tasks_app_wake_activity.observation_at", return_value=self.stamp(offset)):
                return self.poll(offset, **options)

        def recovery(offset):
            with closing(fixture.service.connect()) as db:
                now = datetime.fromisoformat(self.stamp(offset))
                return app_wake_activity.idle_recovery_status(db, fixture.owner, now=now)

        with patch("tasks_core.timestamp", return_value=self.stamp(0)):
            ready = fixture.create()
        self.assertEqual(poll(0)[0], "accepted")
        quiet_key = json.loads(self.wire[-1])["externalEventId"]
        self.assertEqual(json.loads(self.wire[-1])["delivery"], "inbox")
        self.assertEqual(recovery(0)["attempts"], 0)
        self.assertEqual(poll(299)[0], "idle")
        self.assertEqual(poll(300)[0], "awaiting_idle")
        availability = "idle"
        first = poll(300)[1]
        self.assertTrue(first)
        self.assertEqual(recovery(300)["attempts"], 1)
        self.assertEqual(poll(479)[0], "idle")
        self.restart()
        self.gate.read_status = lambda: availability
        second = poll(480)[1]
        third = poll(660)[1]
        self.assertEqual(len({quiet_key, first, second, third}), 4)
        self.assertEqual([json.loads(wire)["delivery"] for wire in self.wire], ["inbox", "wake", "wake", "wake"])
        self.assertFalse(recovery(839)["paused"])
        self.assertTrue(recovery(840)["paused"])
        self.assertEqual(poll(840), ("idle", None))
        with patch("tasks_core.timestamp", return_value=self.stamp(850)):
            next_ready = fixture.create()
        availability = "working"
        self.assertEqual(poll(850)[0], "accepted")
        self.assertEqual(json.loads(self.wire[-1])["delivery"], "inbox")
        self.assertIn(next_ready["task"], json.loads(self.wire[-1])["summary"])
        self.assertEqual(fixture.board.invoke("open-ready-wake", {"wake_member": f"{third}:000000"}, write=True)
                         ["work"]["key"], ready["task"])

    def test_no_board_presence_on_empty_full_and_skipped_polls_then_cold_wake(self):
        fixture = self.fixture
        self.origin = fixture.now = int(self.origin // 60) * 60
        enrollment = Enrollment(fixture.identity.subject, fixture.scope.project, fixture.state,
                                "fixture-client", None, True, True, board_wide=True)
        samples = []
        counts = SchedulerCounts()
        clock = lambda: fixture.now
        schedule = SenderSchedule(10, clock=clock, wall=clock, counts=counts)
        stop, report, presence = Mock(), Mock(), Mock()
        stop.is_set.side_effect = lambda: fixture.now >= self.origin + 120

        def advance(seconds):
            fixture.now += seconds
            if fixture.now == self.origin + 80:
                fixture.create()

        def read(handle, subject, *, fresh=False, allow_online=False):
            self.assertEqual(subject, fixture.identity.subject)
            samples.append((fixture.now - self.origin, fresh))
            return "idle"

        presence.read.side_effect = read
        stop.wait.side_effect = advance
        with (patch("taskboard_server.managed_ready_service.monotonic", clock),
              patch("taskboard_server.managed_ready_service.ManagedReadySender",
                    side_effect=lambda *args, **kw: ManagedReadySender(*args, **kw, clock=clock))):
            _run_scope(fixture.target, fixture.identity.server_id, "fixture", enrollment, stop,
                       report, self.transport, "fixture-secret", lambda: "a" * 40, schedule=schedule,
                       presence=presence)
        self.assertEqual(samples, [(80, False), (90, False), (100, False), (110, False), (110, True)])
        self.assertEqual(len(self.wire), 1)
        self.assertGreater(counts.snapshot()["events"]["skips"], 0)

    def test_delivery_cpu_closes_on_retry_and_stop(self):
        fixture = self.fixture
        enrollment = Enrollment(fixture.identity.subject, fixture.scope.project, fixture.state,
                                "fixture-client", None, True, True, board_wide=True)
        counts = SchedulerCounts()
        schedule = SenderSchedule(10, clock=lambda: fixture.now, wall=lambda: fixture.now, counts=counts)
        stop, report = Mock(), Mock()
        stop.is_set.return_value = False
        waits = []

        def advance(seconds):
            waits.append(seconds)
            self.assertEqual(counts.snapshot()["events"]["delivery_cpu_in_flight"], 0)
            fixture.now += seconds
            stop.is_set.return_value = len(waits) > 2

        stop.wait.side_effect = advance
        with (
            patch("taskboard_server.managed_ready_service._recipient_status", return_value=lambda: "idle"),
            patch.object(ManagedReadySender, "tick", side_effect=[OSError(), ("grant_stopped", None)]),
            patch("taskboard_server.sender_schedule.thread_time_ns", side_effect=[10, OSError(), 20, 27]),
        ):
            _run_scope(fixture.target, fixture.identity.server_id, "fixture", enrollment, stop,
                       report, self.transport, "fixture-secret", lambda: "a" * 40, schedule=schedule)
        self.assertEqual(waits, [10])
        self.assertEqual([call.args[0] for call in report.call_args_list], ["starting", "retrying", "grant_stopped"])
        events = counts.snapshot()["events"]
        self.assertEqual((events["iterations"], events["ticks"], events["reset_transient"]), (2, 2, 1))
        self.assertEqual((events["delivery_cpu_completed"], events["delivery_cpu_missing"],
                          events["delivery_cpu_in_flight"], events["delivery_cpu_ns"]), (1, 1, 0, 7))

    def test_delivery_cpu_separates_concurrent_work_and_restarts(self):
        counts = SchedulerCounts()
        worker = local()
        worker.clock = 40
        process = Mock(return_value=0)

        def unrelated_work():
            process.return_value += 5000

        def second_scope():
            worker.clock = 100
            with counts.delivery_iteration():
                worker.clock += 11
                return counts.snapshot()["events"]

        with (
            patch("taskboard_server.sender_schedule.thread_time_ns", lambda: worker.clock),
            patch("taskboard_server.sender_schedule.process_time_ns", process),
            ThreadPoolExecutor(1) as pool,
        ):
            with counts.delivery_iteration():
                pool.submit(unrelated_work).result()
                midway = pool.submit(second_scope).result()
                self.assertEqual(midway["delivery_cpu_in_flight"], 2)
                worker.clock += 4
            snapshot = counts.snapshot()
        self.assertEqual(snapshot["parent_cpu_ns"], 5000)
        events = snapshot["events"]
        self.assertEqual((events["iterations"], events["delivery_cpu_completed"],
                          events["delivery_cpu_in_flight"], events["delivery_cpu_ns"]), (2, 2, 0, 15))
        with patch("taskboard_server.sender_schedule.thread_time_ns",
                   side_effect=[NotImplementedError(), 10, 20, 19]):
            for _ in range(2):
                with counts.delivery_iteration():
                    pass
        after = counts.snapshot()["events"]
        self.assertEqual((after["delivery_cpu_missing"], after["delivery_cpu_ns"]), (2, 15))
        self.assertEqual(SchedulerCounts().snapshot()["events"], {})

    def test_wake_counters_leave_shared_reads_and_cold_delivery_unchanged(self):
        def replay(fixture, counts):
            origin = fixture.now = int(fixture.now // 60) * 60
            clock = lambda: fixture.now
            server = fixture.identity.server_id
            enrollment = Enrollment(fixture.identity.subject, fixture.scope.project, fixture.state,
                                    "fixture-client", None, True, True, board_wide=True, app_delivery="wake")
            schedule = SenderSchedule(10, clock=clock, wall=clock, counts=counts)
            presence = operator.BoardPresence(server, "sender", "fixture", counts=counts, clock=clock)
            reads, posts = [], []
            stop = Mock()
            stop.is_set.side_effect = lambda: fixture.now >= origin + 120

            def fetch(route, key):
                reads.append((route, fixture.now - origin))
                return {"runtimeContext": {"agentId": "sender", "serverId": server},
                        "agents": [{"name": name, "id": subject, "status": "active",
                                    "activity": "online", "activityDetail": "Idle"}
                                   for name, subject in ((managed.RECIPIENT, fixture.identity.subject),
                                                         ("Other", "other"))]}

            def advance(seconds):
                end = fixture.now + seconds
                # Another scope refreshes the board after the empty scan at 60.
                if fixture.now - origin in (60, 70):
                    presence.read("Other", "other")
                if fixture.now < origin + 75 <= end:
                    fixture.now = origin + 75
                    fixture.create()
                fixture.now = end

            def transport(request):
                if request.full_url.endswith("/agent-events"):
                    posts.append((fixture.now - origin, json.loads(request.data)["delivery"]))
                return fixture.provider(request)

            stop.wait.side_effect = advance
            with (patch("taskboard_server.sender_presence._get", side_effect=fetch),
                  patch("taskboard_server.managed_ready_service.monotonic", clock),
                  patch("taskboard_server.managed_ready_service.ManagedReadySender",
                        side_effect=lambda *args, **kw: ManagedReadySender(*args, **kw, clock=clock))):
                _run_scope(fixture.target, server, "fixture", enrollment, stop, Mock(), transport,
                           "fixture-secret", lambda: "a" * 40, schedule=schedule, presence=presence)
            return reads, posts

        with patch("taskboard_server.sender_schedule.thread_time_ns") as clock:
            baseline = replay(self.fixture, None)
            clock.assert_not_called()
        self.assertEqual(baseline, ([("server", t) for t in (60, 70, 80, 90, 100, 110, 110)], [(110, "wake")]))
        measured = self.SenderFixture(self.postgres_dsn)
        self.addCleanup(measured.doCleanups)
        measured.setUp()
        measured.baseline(sampled=True)
        counts = SchedulerCounts()
        self.assertEqual(replay(measured, counts), baseline)
        events = counts.snapshot()["events"]
        self.assertEqual(events["wake_cold"], 1)
        self.assertEqual(events["wake_eligible"], 1)
        self.assertEqual(events["wake_potential_seconds"], 20)

    def test_unchanged_ready_samples_presence_until_eligible_then_reselects(self):
        fixture = self.fixture
        self.origin = fixture.now = int(self.origin // 60) * 60
        ready = fixture.create()
        enrollment = Enrollment(fixture.identity.subject, fixture.scope.project, fixture.state,
                                "fixture-client", None, True, True, board_wide=True)
        samples = []
        counts = SchedulerCounts()
        clock = lambda: fixture.now
        schedule = SenderSchedule(10, clock=clock, wall=clock, counts=counts)
        stop, report = Mock(), Mock()
        stop.is_set.side_effect = lambda: fixture.now >= self.origin + 100

        def advance(seconds):
            fixture.now += seconds

        def presence():
            offset = fixture.now - self.origin
            samples.append(offset)
            return "unknown" if offset < 60 else "idle"

        stop.wait.side_effect = advance
        with (
            patch("taskboard_server.managed_ready_service._recipient_status", return_value=presence),
            patch("taskboard_server.managed_ready_service.monotonic", clock),
            patch("taskboard_server.managed_ready_service.ManagedReadySender",
                  side_effect=lambda *args, **kw: ManagedReadySender(*args, **kw, clock=clock)),
        ):
            _run_scope(fixture.target, fixture.identity.server_id, "fixture", enrollment, stop,
                       report, self.transport, "fixture-secret", lambda: "a" * 40, schedule=schedule)

        self.assertEqual([call.args[0] for call in report.call_args_list],
                         ["starting"] + ["awaiting_idle"] * 9 + ["accepted"])
        self.assertEqual(samples, [*range(0, 100, 10), 90])
        self.assertEqual(len(self.wire), 1)
        receipt, = fixture.board.invoke("my-ready-wake-history", {"project": "T", "id": ready["task"]})["items"]
        self.assertEqual(receipt["source_event_id"], ready["event"])
        # Initial selection, minute reconciliation, then immediate eligibility.
        events = counts.snapshot()["events"]
        self.assertEqual((events["ticks"], events.get("skips", 0)), (3, 7))

    def test_scheduled_scope_delivers_new_quiet_work_after_skipping_unchanged_poll(self):
        fixture = self.fixture
        self.origin = fixture.now = int(self.origin // 60) * 60
        enrollment = Enrollment(fixture.identity.subject, fixture.scope.project, fixture.state,
                                "fixture-client", None, True, True, board_wide=True,
                                app_delivery="inbox", recovery_profile="balanced")
        fixture.provider.on_event = lambda _: (202, {"status": "queued", "delivery": "inbox"}, {})
        stop, report = Mock(), Mock()
        stop.is_set.side_effect = lambda: fixture.now >= self.origin + 40
        polls, tickets, history_reads, skipped_reads = [], [], [], []

        def advance(seconds):
            if fixture.now == self.origin + 10:
                tickets.append(fixture.create())
            fixture.now += seconds

        def sender_for_scope(*args, **options):
            sender = ManagedReadySender(*args, **options, clock=lambda: fixture.now)
            tick = sender.tick

            def record(statement):
                if fixture.now == self.origin + 10:
                    skipped_reads.append(statement)
                if "json_each(inbox_batch_history.members)" in statement:
                    history_reads.append(fixture.now - self.origin)

            sender.state.set_trace_callback(record)

            def poll():
                polls.append(fixture.now - self.origin)
                return tick()

            sender.tick = poll
            return sender

        stop.wait.side_effect = advance
        counts = SchedulerCounts()
        schedule = SenderSchedule(10, clock=lambda: fixture.now, wall=lambda: fixture.now, counts=counts)
        with (
            patch("taskboard_server.managed_ready_service.ManagedReadySender", side_effect=sender_for_scope),
            patch("taskboard_server.managed_ready_service._recipient_status", return_value=lambda: "working"),
            patch("taskboard_server.managed_ready_service.monotonic", side_effect=lambda: fixture.now),
        ):
            _run_scope(fixture.target, fixture.identity.server_id, "fixture", enrollment, stop,
                       report, self.transport, "fixture-secret", lambda: "a" * 40, schedule=schedule)

        self.assertEqual([call.args[0] for call in report.call_args_list],
                         ["starting", "idle", "idle", "accepted", "idle"])
        self.assertEqual(polls, [0, 20, 30])
        with closing(fixture.service.connect()) as db:
            scan = json.loads(db.execute("SELECT scan FROM agent_delivery_runtime WHERE owner = ?",
                                         (fixture.owner,)).fetchone()[0])
        self.assertEqual(datetime.fromisoformat(scan["at"]).timestamp(), self.origin + 30)
        self.assertTrue(scan["empty"])
        self.assertEqual(skipped_reads, [])
        self.assertEqual(report.call_args_list[2].kwargs, report.call_args_list[1].kwargs)
        # No history scan when empty, one across preflights, then a fresh
        # lookup after acceptance even though the ticket is still Ready.
        self.assertEqual(history_reads, [20, 30])
        events = counts.snapshot()["events"]
        self.assertEqual(events["delivery_cpu_completed"], 4)
        self.assertEqual((events["iterations"], events["ticks"], events["skips"]), (4, 3, 1))
        self.assertEqual((events["owner_change"], events["reset_non_idle"]), (1, 1))
        self.assertEqual(events["selector_calls"], events["selector_returns"])
        self.assertGreater(events["selector_calls"], events["ticks"])
        self.assertGreater(events["members"], 0)
        document, = map(json.loads, self.wire)
        self.assertEqual(document["delivery"], "inbox")
        reference = f"{document['externalEventId']}:000000"
        offered = fixture.board.invoke("open-ready-wake", {"wake_member": reference}, write=True)
        self.assertEqual((offered["work"]["key"], offered["source_event_id"]),
                         (tickets[0]["task"], tickets[0]["event"]))

    def test_scope_resumes_after_marker_removal_without_ledger_change(self):
        fixture = self.fixture
        fixture.create()
        marker = fixture.service.scratch / "sender.json.pause-T"
        marker.touch(mode=0o600)
        enrollment = Enrollment(fixture.identity.subject, fixture.scope.project, fixture.state,
                                "fixture-client", None, True, True, board_wide=True,
                                app_delivery="inbox", recovery_profile="balanced", pause_marker=marker)
        fixture.provider.on_event = lambda _: (202, {"status": "queued", "delivery": "inbox"}, {})
        stop, report = Mock(), Mock()
        stop.is_set.side_effect = lambda: fixture.now >= self.origin + 20

        def advance(seconds):
            if marker.exists():
                self.assertFalse(self.wire)
                marker.unlink()
            fixture.now += seconds

        stop.wait.side_effect = advance
        schedule = SenderSchedule(10, clock=lambda: fixture.now, wall=lambda: fixture.now)
        with (
            patch("taskboard_server.managed_ready_service.ManagedReadySender",
                  side_effect=lambda *args, **kw: ManagedReadySender(*args, **kw, clock=lambda: fixture.now)),
            patch("taskboard_server.managed_ready_service._recipient_status", return_value=lambda: "working"),
        ):
            _run_scope(fixture.target, fixture.identity.server_id, "fixture", enrollment, stop,
                       report, self.transport, "fixture-secret", lambda: "a" * 40, schedule=schedule)
        self.assertEqual([(call.args[0], call.kwargs.get("paused_project")) for call in report.call_args_list],
                         [("starting", None), ("idle", "T"), ("accepted", None)])
        self.assertEqual(len(self.wire), 1)

    def test_scope_sends_ready_backlog_cue_while_recipient_is_working(self):
        fixture = self.fixture
        fixture.now = self.origin
        for _ in range(4):
            fixture.create()
        enrollment = Enrollment(
            fixture.identity.subject, fixture.scope.project, fixture.state, "fixture-client", None, True, True,
            board_wide=True, app_delivery="wake",
        )
        fixture.provider.on_event = lambda _: (202, {"status": "queued", "delivery": "wake"}, {})
        report, stop = Mock(), Mock()
        running = True
        stop.is_set.side_effect = lambda: not running

        def stop_after_poll(_):
            nonlocal running
            running = False

        stop.wait.side_effect = stop_after_poll
        with (
            patch("taskboard_server.managed_ready_service.ManagedReadySender",
                  side_effect=lambda *args, **options: ManagedReadySender(*args, **options, clock=lambda: fixture.now)),
            patch("taskboard_server.managed_ready_service._recipient_status", return_value=lambda: "working"),
        ):
            _run_scope(fixture.target, fixture.identity.server_id, "fixture", enrollment, stop,
                       report, self.transport, "fixture-secret", lambda: "a" * 40)
        document, = (json.loads(wire) for wire in self.wire)
        self.assertTrue(document["externalEventId"].startswith("taskboard-ready-backlog-"))
        self.assertEqual(document["delivery"], "wake")
        self.assertNotIn("failed", [call.args[0] for call in report.call_args_list])
        with closing(fixture.service.connect()) as db:
            scan = json.loads(db.execute("SELECT scan FROM agent_delivery_runtime WHERE owner = ?",
                                         (fixture.owner,)).fetchone()[0])
            episode, = scan["backlog"]
            self.assertEqual(episode["project"], fixture.scope.project)
            self.assertEqual(datetime.fromisoformat(episode["accepted_at"]),
                             datetime.fromtimestamp(fixture.now, timezone.utc))
        with locked_state(fixture.state, fixture.ledger) as state:
            row, = state.execute("SELECT project, episode, accepted FROM ready_backlog_episodes").fetchall()
            self.assertEqual(tuple(row), (fixture.scope.project, 1, 1))
            self.assertFalse(_progress(state)["pending"])

    def test_scope_reports_bounded_poll_failure_after_two_quiet_ready_receipts(self):
        fixture = self.fixture
        self.origin = int(self.origin)
        fixture.now = self.origin
        first, second = fixture.create(), fixture.create()
        original = fixture.state.stat().st_ino
        enrollment = Enrollment(fixture.identity.subject, fixture.scope.project, fixture.state,
                                "fixture-client", None, True, True, board_wide=True,
                                app_delivery="inbox", recovery_profile="balanced")
        fixture.provider.on_event = lambda _: (202, {"status": "queued", "delivery": "inbox"}, {})
        report = Mock()
        stop = Mock()
        stop.is_set.return_value = False
        offsets = iter((39, 49, 59))

        def advance_clock(_):
            fixture.now = self.origin + next(offsets)

        stop.wait.side_effect = advance_clock
        fixture.now = self.origin + 26
        private_detail = "fictional exception body containing a fixture secret"

        def scoped_sender(*args, **options):
            sender = ManagedReadySender(*args, **options, clock=lambda: fixture.now)
            tick = sender.tick

            def poll():
                if fixture.now == self.origin + 59:
                    raise ValueError(private_detail)
                return tick()

            sender.tick = poll
            return sender

        with (
            patch("taskboard_server.managed_ready_service.ManagedReadySender", side_effect=scoped_sender),
            patch("taskboard_server.managed_ready_service._recipient_status", return_value=lambda: "working"),
            patch("taskboard_server.managed_ready_service.monotonic", side_effect=lambda: fixture.now),
        ):
            _run_scope(fixture.target, fixture.identity.server_id, "fixture", enrollment, stop,
                       report, self.transport, "fixture-secret", lambda: "a" * 40)

        self.assertEqual([call.args[0] for call in report.call_args_list],
                         ["starting", "accepted", "idle", "idle", "failed"])
        report.assert_called_with("failed", reason="sender_poll_failed", poll_step="delivery", error_type="ValueError")
        self.assertNotIn(private_detail, repr(report.call_args_list))
        self.assertEqual(fixture.state.stat().st_ino, original)
        with locked_state(fixture.state, fixture.ledger) as state:
            self.assertFalse(_progress(state)["pending"])
            self.assertEqual([tuple(row) for row in state.execute(
                "SELECT lane, ready_age FROM inbox_batch_lanes ORDER BY rowid",
            )], [("quiet", None)])
        document = json.loads(self.wire[0])
        for position, ready in enumerate((second, first)):
            fixture.now = self.origin + 65 + 8 * position
            reference = f"{document['externalEventId']}:{position:06d}"
            self.assertEqual(document["delivery"], "inbox")
            offered = fixture.board.invoke("open-ready-wake", {"wake_member": reference}, write=True)
            self.assertEqual((offered["work"]["key"], offered["source_event_id"]), (ready["task"], ready["event"]))
            fixture.board.invoke("advance-task", {
                "id": ready["task"], "transition": "start", "note": "Inspect the sample.", "wake_member": reference,
            }, write=True)
        fixture.scope = replace(fixture.scope, board_wide=True)
        self.assertEqual(self.poll(80, enrollment_revision=0), ("idle", None))
        self.assertEqual(len(self.wire), 1)
        self.assertEqual(fixture.state.stat().st_ino, original)

    def test_superseded_unsubmitted_quiet_batch_can_be_selected_again(self):
        fixture = self.fixture
        self.origin = int(self.origin)
        fixture.now = self.origin
        fixture.scope = replace(fixture.scope, board_wide=True)
        options = {"enrollment_revision": 0, "app_delivery": "inbox", "recovery_profile": "balanced"}
        fixture.provider.on_event = lambda _: (202, {"status": "queued", "delivery": "inbox"}, {})
        with patch("tasks_core.timestamp", return_value=self.stamp(0)):
            original = fixture.create()
        prepare = inbox_batch.InboxBatchDelivery._prepare

        def publish_higher_priority_after_prepare(delivery, *args, **kwargs):
            journal = prepare(delivery, *args, **kwargs)
            higher = fixture.create()
            fixture.board.invoke("set-priority", {"id": higher["task"], "priority": "high"}, write=True)
            return journal

        with patch.object(inbox_batch.InboxBatchDelivery, "_prepare", publish_higher_priority_after_prepare):
            self.assertEqual(self.poll(0, **options), ("waiting", None))
        abandoned = self.journal()
        self.assertEqual((abandoned["submitted"], abandoned["accepted_at"]), (0, None))
        key = abandoned["event_key"]
        with locked_state(fixture.state, fixture.ledger) as state, state:
            state.execute("""
                CREATE TRIGGER reject_batch_delete BEFORE DELETE ON inbox_batch
                BEGIN SELECT RAISE(ABORT, 'fixture batch delete failure'); END
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "fixture batch delete failure"):
            self.poll(10, **options)
        self.assertEqual(self.journal(), abandoned)
        with locked_state(fixture.state, fixture.ledger) as state, state:
            self.assertIsNotNone(state.execute("SELECT 1 FROM inbox_batch_lanes WHERE event_key = ?", (key,)).fetchone())
            state.execute("DROP TRIGGER reject_batch_delete")
        self.assertEqual(self.poll(10, **options), ("batch_superseded", key))
        self.assertIsNone(self.journal())
        with locked_state(fixture.state, fixture.ledger) as state:
            self.assertIsNone(state.execute("SELECT 1 FROM inbox_batch_lanes WHERE event_key = ?", (key,)).fetchone())
        self.assertEqual(self.wire, [])

        outcome, first = self.poll(20, **options)
        self.assertEqual(outcome, "accepted")
        self.assertNotEqual(first, key)
        members = json.loads(self.history(first)["members"])
        self.assertEqual(len(members), 2)
        self.assertEqual(members[1]["ticket"], original["task"])
        self.assertEqual(self.poll(30, **options), ("idle", None))
        self.assertEqual(len(self.wire), 1)

    def test_preexisting_orphaned_quiet_lane_is_reused_without_removing_other_rows(self):
        fixture = self.fixture
        self.origin = int(self.origin)
        fixture.now = self.origin
        fixture.scope = replace(fixture.scope, board_wide=True)
        options = {"enrollment_revision": 0, "app_delivery": "inbox", "recovery_profile": "balanced"}
        fixture.provider.on_event = lambda _: (202, {"status": "queued", "delivery": "inbox"}, {})
        with patch("tasks_core.timestamp", return_value=self.stamp(0)):
            original = fixture.create()
        with patch.object(inbox_batch.InboxBatchDelivery, "_attempt", return_value=("waiting", None)):
            self.assertEqual(self.poll(0, **options), ("waiting", None))
        key = self.journal()["event_key"]
        with locked_state(fixture.state, fixture.ledger) as state, state:
            # An older sender cleared the pending row and retained its lane record.
            state.execute("DELETE FROM inbox_batch WHERE singleton = 1")
            state.execute("INSERT INTO inbox_batch_lanes (event_key, lane) VALUES ('fixture-other', 'quiet')")
        self.assertEqual(self.wire, [])

        self.assertEqual(self.poll(10, **options), ("accepted", key))
        self.assertEqual(json.loads(self.history(key)["members"])[0]["ticket"], original["task"])
        self.assertEqual(self.poll(20, **options), ("idle", None))
        self.assertEqual(len(self.wire), 1)
        with locked_state(fixture.state, fixture.ledger) as state:
            self.assertEqual({row[0] for row in state.execute("SELECT event_key FROM inbox_batch_lanes")},
                             {key, "fixture-other"})

    def test_split_stalled_retry_rechecks_idle_and_keeps_its_identity_after_config_rollback(self):
        fixture = self.fixture
        self.origin = int(self.origin)
        fixture.scope = replace(fixture.scope, board_wide=True)
        with patch("tasks_core.timestamp", return_value=self.stamp(0)):
            stalled = fixture.create()["task"]
            fixture.board.invoke("advance-task", {"id": stalled, "transition": "start", "note": "Check it."}, write=True)

        def poll(offset, *, profile="balanced", delivery="inbox"):
            with patch("tasks_app_wake_activity.observation_at", return_value=self.stamp(offset)):
                return self.poll(offset, enrollment_revision=0, app_delivery=delivery, recovery_profile=profile)

        self.assertEqual(poll(119), ("idle", None))
        samples = iter(("idle", None))
        self.gate.read_status = lambda: next(samples)
        outcome, unsent = poll(120)
        self.assertEqual(outcome, "awaiting_idle")
        self.assertEqual(self.wire, [])
        with patch("tasks_core.timestamp", return_value=self.stamp(121)):
            ready = fixture.create()
        self.gate.read_status = lambda: "working"
        fixture.provider.on_event = lambda _: (202, {"status": "queued", "delivery": "inbox"}, {})
        self.assertEqual(poll(121)[0], "accepted")
        quiet = json.loads(self.wire[0])
        self.assertEqual(quiet["delivery"], "inbox")
        self.assertIn(ready["task"], quiet["summary"])

        def lose_response(_):
            raise TimeoutError("Transport receipt lost in the fixture.")

        fixture.provider.on_event = lose_response
        self.restart()
        outcome, key = poll(130)
        self.assertEqual(outcome, "retry")
        self.assertNotEqual(key, unsent)
        self.assertEqual(json.loads(self.wire[1])["delivery"], "wake")
        original = self.journal()
        with patch("tasks_core.timestamp", return_value=self.stamp(131)):
            another_ready = fixture.create()
        self.restart()
        self.gate.read_status = lambda: "working"
        fixture.provider.on_event = lambda _: (202, {"status": "queued", "delivery": "inbox"}, {})
        self.assertEqual(poll(131)[0], "accepted")
        self.assertIn(another_ready["task"], json.loads(self.wire[2])["summary"])
        with locked_state(fixture.state, fixture.ledger) as state:
            frozen = state.execute("SELECT * FROM inbox_recovery_pending").fetchone()
            self.assertEqual(dict(frozen), original)
            self.assertTrue(_progress(state)["pending"])
        fixture.provider.on_event = lambda _: (200, {"deduped": True}, {})
        self.restart()
        self.assertEqual(poll(140, profile=None, delivery=None), ("accepted", key))
        self.assertEqual(self.wire[3], self.wire[1])
        with locked_state(fixture.state, fixture.ledger) as state:
            self.assertFalse(_progress(state)["pending"])
        with closing(fixture.service.connect()) as db:
            recovery = app_wake_activity.idle_recovery_status(db, fixture.owner, now=datetime.fromisoformat(self.stamp(140)))
        self.assertEqual(recovery["attempts"], 0)
        self.assertEqual(poll(309), ("idle", None))
        fixture.provider.on_event = lambda _: (202, {"status": "queued", "delivery": "wake"}, {})
        outcome, another = poll(310)
        self.assertEqual(outcome, "accepted")
        self.assertNotEqual(another, key)

    def test_working_inbox_waits_for_stall_age_without_delaying_ready_or_signed_recovery(self):
        fixture = self.fixture
        board = fixture.board
        self.gate = SampledIdleGate(lambda: self.fail("Inbox must not sample presence"))
        with patch("tasks_core.timestamp", return_value=self.stamp(0)):
            active = fixture.create()["task"]
            finished = fixture.create()["task"]
            ready = fixture.create()
        with patch("tasks_core.timestamp", return_value=self.stamp(10)):
            for ticket in (active, finished):
                board.invoke("advance-task", {"id": ticket, "transition": "start", "note": "Start."}, write=True)
            board.invoke("advance-task", {"id": finished, "transition": "done", "note": "Finished."}, write=True)
        source = fixture.service.task_event(board.client, active)["event"]

        status, key = self.poll(17, app_delivery="inbox")
        self.assertEqual(status, "accepted")
        member, = json.loads(self.history(key)["members"])
        self.assertEqual((member["kind"], member["source_event"]), ("ready", ready["event"]))
        self.assertNotIn("Stalled In progress", json.loads(self.wire[-1])["summary"])
        signed = board.invoke("my-next", {"scope": "all"})
        self.assertTrue(any(item["key"] == active for item in signed["ranked_items"]))

        self.assertEqual(self.poll(129, app_delivery="inbox"), ("idle", None))
        status, key = self.poll(130, app_delivery="inbox")
        self.assertEqual(status, "accepted")
        member, = json.loads(self.history(key)["members"])
        self.assertEqual((member["kind"], member["source_event"], member["ticket"]),
                         ("in_progress", source, active))
        self.assertEqual(self.poll(140, app_delivery="inbox"), ("idle", None))
        self.assertEqual(len(self.wire), 2)

    def test_inbox_retries_original_wire_using_stored_delivery_and_legacy_unknown(self):
        fixture = self.fixture
        first, second = fixture.create(), fixture.create()
        self.gate = SampledIdleGate(lambda: self.fail("Direct retry must not sample presence"))

        def lose_first_reply(document):
            fixture.provider.accept(document)
            raise TimeoutError("Fixture lost a queued Inbox receipt.")

        fixture.provider.on_event = lose_first_reply
        status, key = self.poll(0, app_delivery="inbox")
        self.assertEqual(status, "retry")
        fixture.provider.on_event = lambda _: (200, {"deduped": True, "delivery": "wake"}, {})
        self.restart()
        self.gate = SampledIdleGate(lambda: self.fail("Saved Inbox mode must survive a configuration change"))
        self.assertEqual(self.poll(10, app_delivery="wake"), ("accepted", key))
        self.assertEqual(self.wire[:2], [self.wire[0]] * 2)

        fixture.provider.on_event = lambda _: (200, {"deduped": True}, {})
        self.assertEqual(self.poll(20, app_delivery="inbox")[0], "accepted")
        for row, effective in ((second, "wake"), (first, None)):
            receipt, = fixture.board.invoke("my-ready-wake-history", {"project": "T", "id": row["task"]})["items"]
            self.assertEqual((receipt["requested_delivery"], receipt["effective_delivery"]), ("inbox", effective))

    def test_explicit_wake_keeps_idle_gate_and_submits_the_existing_batch(self):
        ticket = self.fixture.create()["task"]
        self.fixture.create()
        self.fixture.provider.on_event = lambda _: (202, {"status": "queued", "delivery": "wake"}, {})
        for offset in (0, 10, 20):
            self.assertEqual(self.poll(offset, app_delivery="wake"), ("awaiting_idle", None))
        self.assertEqual(self.wire, [])
        status, key = self.poll(30, app_delivery="wake")
        self.assertEqual(status, "accepted")
        self.assertEqual(len(self.wire), 1)
        self.assertEqual(json.loads(self.wire[0])["delivery"], "wake")
        self.assertEqual(len(json.loads(self.history(key)["members"])), 2)
        receipt, = self.fixture.board.invoke("my-ready-wake-history", {"project": "T", "id": ticket})["items"]
        self.assertEqual(
            (receipt["requested_delivery"], receipt["effective_delivery"], receipt["presence_gate"]),
            ("wake", "wake", "idle"),
        )
        self.assertIsNotNone(receipt["presence_observed_at"])

    def test_inbox_delivery_receipt_survives_an_interrupted_board_write(self):
        fixture = self.fixture
        ticket = fixture.create()["task"]
        fixture.provider.on_event = lambda _: (202, {"status": "queued", "delivery": "inbox"}, {})
        params = {"project": "T", "id": ticket}
        with patch.object(wake_members, "record", side_effect=RuntimeError("interrupted settlement")):
            with self.assertRaisesRegex(RuntimeError, "interrupted settlement"):
                self.poll(0, app_delivery="inbox")
        self.assertEqual(fixture.board.invoke("my-ready-wake-history", params)["items"], [])
        accepted = self.journal()
        self.assertIsNotNone(accepted["accepted_at"])
        self.restart()
        self.assertEqual(self.poll(10, app_delivery="inbox"), ("accepted", accepted["event_key"]))
        self.assertEqual(len(self.wire), 1)
        receipt, = fixture.board.invoke("my-ready-wake-history", params)["items"]
        self.assertEqual((receipt["requested_delivery"], receipt["effective_delivery"]), ("inbox", "inbox"))

    def test_cold_online_ready_remains_pending_until_fresh_explicit_idle(self):
        fixture = self.fixture
        ready = fixture.create()
        observation = "Status: active; online"

        presence = operator.BoardPresence(fixture.identity.server_id, "sender", "fixture", clock=lambda: fixture.now)

        def raft_read(*args):
            return {"runtimeContext": {"agentId": "sender", "serverId": fixture.identity.server_id},
                    "agents": [{"name": managed.RECIPIENT, "id": fixture.identity.subject, "status": "active", "activity": "online",
                                "activityDetail": "Idle" if observation.endswith(": Idle") else None}]}

        with (patch.object(operator, "_verify_raft_server", return_value=presence),
              patch("taskboard_server.sender_presence._get", side_effect=raft_read), closing(fixture.service.connect()) as db):
            read_status = operator._pilot_status(db, fixture.identity, "fixture")
            self.gate = SampledIdleGate(read_status, clock=lambda: fixture.now - self.origin, include_boundary=True)
            self.assertEqual(read_status(), "unknown")
            for offset in (0, 10, 20, 30, 40):
                self.assertEqual(self.poll(offset), ("awaiting_idle", None))
            self.assertEqual(fixture.board.invoke("my-next", {"scope": "all"})["work"]["key"], ready["task"])
            self.assertEqual(self.wire, [])
            self.assertIsNone(self.journal())

            observation = "Status: active; online: Idle"
            self.established_idle(first=50)
            status, accepted = self.poll(80)
            self.assertEqual(status, "accepted")
            self.assertEqual([member["source_event"] for member in json.loads(self.history(accepted)["members"])],
                             [ready["event"]])
            self.assertEqual(len(self.wire), 1)

    def test_singleton_finds_ready_after_the_enrollment_cursor(self):
        self.replay_ready_after_cursor(batches=False)

    def test_batch_follows_signed_ready_order_across_the_legacy_cursor_and_age_limit(self):
        self.replay_ready_after_cursor(batches=True)

    def replay_ready_after_cursor(self, *, batches):
        fixture = self.fixture
        older = fixture.create()
        fixture.board.invoke("set-priority", {"id": older["task"], "priority": "high"}, write=True)
        if batches:
            old_time = datetime.fromtimestamp(fixture.now - 25 * 60 * 60, timezone.utc).isoformat(timespec="seconds")
            with closing(fixture.service.connect()) as db, write(db):
                db.execute("UPDATE events SET at = ? WHERE id = ?", (old_time, older["event"]))
        fixture.state = fixture.ledger.with_name("enrolled-sender.sqlite")
        cursor = fixture.baseline(sampled=True)
        self.assertGreaterEqual(cursor, older["event"])
        self.assertEqual(self.poll(0, batches=batches), ("awaiting_idle" if batches else "idle", None))
        self.assertEqual(self.wire, [])

        ready = [fixture.create()]
        if batches:
            ready.append(fixture.create())
        self.assertGreater(ready[0]["event"], cursor)
        self.assertEqual(fixture.board.invoke("my-next", {"scope": "all"})["work"]["key"], older["task"])
        source = None if batches else ready[0]["event"]
        for offset in (10, 20):
            self.assertEqual(self.poll(offset, batches=batches), ("awaiting_idle", source))
        status, accepted = self.poll(30, batches=batches)
        self.assertEqual(status, "accepted")
        pickup_order = (older, *reversed(ready))
        if batches:
            members = json.loads(self.history(accepted)["members"])
            self.assertEqual([item["source_event"] for item in members],
                             [item["event"] for item in pickup_order])
        else:
            self.assertEqual(accepted, ready[0]["event"])
        expected = [(older["event"], "accepted" if batches else "pending")]
        expected.extend((item["event"], "accepted") for item in ready)
        self.assertEqual(fixture.outcomes(), expected)

        self.restart()
        self.assertEqual(self.poll(40, batches=batches), ("idle", None))
        self.assertEqual(len(self.wire), 1)
        with closing(sqlite3.connect(fixture.state)) as state:
            self.assertEqual(state.execute("SELECT through_event FROM sender").fetchone(), (cursor,))

        for item in pickup_order:
            self.assertEqual(fixture.board.invoke("my-next", {"scope": "all"})["work"]["key"], item["task"])
            fixture.board.invoke("advance-task", {
                "id": item["task"], "transition": "start", "note": "Take the signed Inbox item.",
            }, write=True)

    def test_completed_public_blocker_in_another_project_wakes_the_enrolled_ticket(self):
        from tasks_ring1 import mark_private

        fixture = self.fixture
        blake, blake_id = fixture.service.login(fixture.service.app(portal_reader=True), "Blake")
        blake = SignedBoard(fixture.service, blake)
        fixture.service.cli("register-project", "OPS", "Fixture operations", "--dri", blake_id)
        blocker = blake.invoke("create-task", {
            "project": "OPS", "title": "Check the upstream dependency", "step": "Read the fixture.",
        }, write=True)["receipt"].split()[0]
        for transition in ("start", "done"):
            blake.invoke("advance-task", {"id": blocker, "transition": transition, "note": "Check the fixture."},
                         write=True)
        completion = fixture.service.task_event(blake.client, blocker)["event"]
        waiting = fixture.create()["task"]
        fixture.board.invoke("advance-task", {"id": waiting, "transition": "start", "note": "Check the fixture."},
                             write=True)
        fixture.board.invoke("advance-task", {
            "id": waiting, "transition": "wait", "note": "Check the dependency.", "blocked_by": blocker,
        }, write=True)
        wait = fixture.service.task_event(fixture.board.client, waiting)["event"]
        proof = {"id": waiting, "wait_event": wait, "blocker_event": completion, "note": "Verified completion."}
        signed = fixture.board.invoke("my-inbox-wake", {"scope": "all", "include_occurrences": "true"})["work"]
        self.assertEqual((signed["kind"], signed["key"], signed["wait_event"], signed["blocker_event"]),
                         ("resolved-wait", waiting, wait, completion))

        self.established_idle()
        status, key = self.poll(30)
        self.assertEqual(status, "accepted")
        member, = json.loads(self.history(key)["members"])
        self.assertEqual((member["ticket"], member["blocker_ticket"], member["wait_event"], member["blocker_event"]),
                         (waiting, blocker, wait, completion))
        summary = fixture.provider.accepted[key]["summary"]
        self.assertIn(f"{waiting} — Check the sample", summary)
        self.assertIn("A linked blocker finished. Confirm the blocker and resume in signed Inbox.", summary)
        self.assertNotIn(blocker, summary)
        self.assertNotIn("Check the upstream dependency", summary)
        self.restart()
        self.assertEqual(self.poll(40), ("idle", None))
        self.assertEqual(len(self.wire), 1)
        confirmed = fixture.board.invoke("confirm-blocker", proof, write=True)
        self.assertEqual(fixture.board.invoke("task", {"id": waiting})["task"]["state"], "ready")
        self.assertIsInstance(confirmed["event_id"], int)

        fixture.board.invoke("advance-task", {"id": waiting, "transition": "start", "note": "Recheck the fixture."},
                             write=True)
        fixture.board.invoke("advance-task", {
            "id": waiting, "transition": "wait", "note": "Recheck the dependency.", "blocked_by": blocker,
        }, write=True)
        proof["wait_event"] = fixture.service.task_event(fixture.board.client, waiting)["event"]
        with closing(fixture.service.connect()) as db, write(db):
            mark_private(db, "OPS", [blake_id])
        restricted = fixture.board.invoke("my-inbox-wake", {"scope": "all", "include_occurrences": "true"})
        self.assertNotIn(blocker, json.dumps(restricted))
        self.assertEqual(self.poll(50), ("idle", None))
        fixture.service.action(fixture.board.client, "confirm-blocker", proof, status=404)

    def test_reopened_old_blocker_does_not_hide_current_ready_work(self):
        fixture = self.fixture
        waiting = fixture.create()["task"]
        fixture.board.invoke("set-priority", {"id": waiting, "priority": "high"}, write=True)
        blake, _ = fixture.service.login(fixture.service.app(portal_reader=True), "Blake")
        blake = SignedBoard(fixture.service, blake)
        blocker = blake.invoke("create-task", {"title": "Finish the dependency", "step": "Read the fixture."},
                               write=True)["receipt"].split()[0]

        def advance(board, ticket, transition, **fields):
            board.invoke("advance-task", {
                "id": ticket, "transition": transition, "note": "Check the fixture.", **fields,
            }, write=True)

        advance(blake, blocker, "start")
        advance(fixture.board, waiting, "start")
        advance(fixture.board, waiting, "wait", blocked_by=blocker)
        advance(blake, blocker, "done")
        ready = fixture.service.task_event(fixture.board.client, waiting)
        other = fixture.create()
        blake.invoke("change-ownership", {"id": blocker, "action": "reopen", "reason": "Check a second sample."},
                     write=True)

        signed = fixture.board.invoke("my-inbox-wake", {"scope": "all", "include_occurrences": "true"})["work"]
        self.assertEqual((signed["kind"], signed["source_event"]), ("ready", ready["event"]))
        self.established_idle()
        status, key = self.poll(30)
        self.assertEqual(status, "accepted")
        members = json.loads(self.history(key)["members"])
        self.assertEqual([member["source_event"] for member in members], [ready["event"], other["event"]])
        self.assertTrue(all("blocker_event" not in member for member in members))
        self.assertNotIn(f"{blocker} finished", fixture.provider.accepted[key]["summary"])
        advance(fixture.board, waiting, "start")
        self.assertEqual(fixture.board.invoke("task", {"id": waiting})["task"]["state"], "in_progress")

    def test_auto_released_blocker_keeps_ready_pickup_and_rebinds_the_batch_after_reopen(self):
        fixture = self.fixture
        waiting = fixture.create()["task"]
        blake, _ = fixture.service.login(fixture.service.app(portal_reader=True), "Blake")
        blake = SignedBoard(fixture.service, blake)
        blocker = blake.invoke("create-task", {"title": "Finish the dependency", "step": "Read the fixture."},
                               write=True)["receipt"].split()[0]

        def advance(board, ticket, transition, **fields):
            board.invoke("advance-task", {
                "id": ticket, "transition": transition, "note": "Check the fixture.", **fields,
            }, write=True)

        advance(blake, blocker, "start")
        advance(fixture.board, waiting, "start")
        advance(fixture.board, waiting, "wait", blocked_by=blocker)
        wait = fixture.service.task_event(fixture.board.client, waiting)["event"]
        advance(blake, blocker, "done")
        first_done = fixture.service.task_event(blake.client, blocker)["event"]
        ready = fixture.service.task_event(fixture.board.client, waiting)
        self.assertEqual(fixture.board.invoke("task", {"id": waiting})["task"]["state"], "ready")
        signed = fixture.board.invoke("my-inbox-wake", {"scope": "all", "include_occurrences": "true"})["work"]
        self.assertEqual((signed["kind"], signed["source_event"]), ("ready", ready["event"]))

        def check_batch(key, completion):
            member, = json.loads(self.history(key)["members"])
            self.assertEqual(
                (member["kind"], member["ticket"], member["source_event"], member["wait_event"],
                 member["blocker_event"], member["blocker_ticket"]),
                ("ready", waiting, ready["event"], wait, completion, blocker),
            )
            summary = fixture.provider.accepted[key]["summary"]
            self.assertIn(f"{waiting} — Check the sample", summary)
            self.assertIn(f"{blocker} finished. Start or continue in signed Inbox.", summary)
            self.assertNotIn("://", summary)

        run = fixture.board.invoke("delegate", {
            "id": waiting, "worker": fixture.owner, "role": "build", "brief": "Check the resumed work.",
        }, write=True)["receipt"].split()[0]
        fixture.board.invoke("worker-handoff", {
            "run": run, "transition": "start", "handle": "fixture-run", "subagent": True,
        }, write=True)
        for offset in (0, 10, 20, 30):
            self.assertEqual(self.poll(offset), ("idle", None))
        self.assertEqual(self.wire, [])
        fixture.board.invoke("worker-handoff", {
            "run": run, "transition": "stop", "note": "Fixture work stopped.",
        }, write=True)
        self.restart()
        self.established_idle(40)
        status, first = self.poll(70)
        self.assertEqual(status, "accepted")
        check_batch(first, first_done)
        blake.invoke("change-ownership", {"id": blocker, "action": "reopen", "reason": "Verify a second sample."},
                     write=True)
        for offset in (80, 90, 100, 110):
            self.assertEqual(self.poll(offset), ("idle", None))
        self.assertEqual(len(self.wire), 1)
        advance(blake, blocker, "start")
        advance(blake, blocker, "done")
        second_done = fixture.service.task_event(blake.client, blocker)["event"]
        status, second = self.poll(120)
        self.assertEqual(status, "accepted")
        self.assertNotEqual(first, second)
        check_batch(second, second_done)
        self.assertEqual([row for row in fixture.outcomes() if row[0] == ready["event"]], [(ready["event"], "accepted")])
        fixture.service.action(fixture.board.client, "confirm-blocker", {
            "id": waiting, "wait_event": wait, "blocker_event": second_done, "note": "Already released.",
        }, status=409)
        advance(fixture.board, waiting, "start")
        self.assertEqual(fixture.board.invoke("task", {"id": waiting})["task"]["state"], "in_progress")

    def test_checklist_release_wakes_with_the_exact_completion_even_after_step_reopens(self):
        fixture = self.fixture
        waiting = fixture.create()["task"]
        client, _ = fixture.service.login(fixture.service.app(portal_reader=True), "Blake")
        maintainer = SignedBoard(fixture.service, client)
        blocker = maintainer.invoke("create-task", {"title": "Complete the rollout", "step": "Read the fixture."},
                                    write=True)["receipt"].split()[0]

        def advance(board, ticket, transition, **fields):
            board.invoke("advance-task", {
                "id": ticket, "transition": transition, "note": "Check the fixture.", **fields,
            }, write=True)

        advance(maintainer, blocker, "start", steps='["Verify the installed sender"]')
        advance(fixture.board, waiting, "start")
        advance(fixture.board, waiting, "wait", blocked_by=blocker, blocked_by_step=1)
        wait = fixture.service.task_event(fixture.board.client, waiting)["event"]
        for outcome in ("skip", "cancel"):
            maintainer.invoke("edit-checklist", {"id": blocker, "action": outcome, "position": 1}, write=True)
            still_waiting = fixture.board.invoke("task", {"id": waiting})["task"]
            self.assertEqual((still_waiting["state"], still_waiting["event_id"]), ("waiting", wait))
            maintainer.invoke("edit-checklist", {"id": blocker, "action": "reopen", "position": 1}, write=True)
        advance(maintainer, blocker, "update", checked="[1]")
        ready = fixture.board.invoke("task", {"id": waiting})["task"]
        completion = ready["context"]["blocker_completion_event"]
        maintainer.invoke("edit-checklist", {"id": blocker, "action": "reopen", "position": 1}, write=True)
        self.established_idle()
        status, key = self.poll(30)
        self.assertEqual(status, "accepted")
        member, = json.loads(self.history(key)["members"])
        self.assertEqual((member["ticket"], member["source_event"], member["wait_event"], member["blocker_event"]),
                         (waiting, ready["event_id"], wait, completion))
        self.assertIn(f"{blocker} met the checklist prerequisite.", fixture.provider.accepted[key]["summary"])
        self.assertEqual(self.poll(40), ("idle", None))
        self.assertEqual(len(self.wire), 1)

    def test_single_goal_sender_offers_dated_first_passes_before_standing_repeat(self):
        self.replay_goal_fairness(batches=False)

    def test_batch_orders_dated_first_passes_before_standing_repeat(self):
        self.replay_goal_fairness(batches=True)

    def replay_goal_fairness(self, *, batches):
        self.origin = datetime(2030, 4, 1, 16, tzinfo=timezone.utc).timestamp()
        self.fixture.now = self.origin
        self.restart()
        board = self.fixture.board

        def action(name, fields=None, *, write=False):
            with patch("tasks_core.timestamp", return_value=self.stamp(self.fixture.now - self.origin)):
                return board.invoke(name, fields or {}, write=write)

        def complete(ticket, key):
            return action("complete-goal-occurrence", {
                "id": ticket, "occurrence_key": key, "note": "Record verified fixture evidence.",
                **({"force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path."} if key.startswith("review:") else {}),
            }, write=True)["event_id"]

        def signed():
            return action("my-inbox-wake", {"scope": "all", "include_occurrences": "true"})

        def keys():
            return [item["key"] for item in signed()["goal_candidates"]]

        def dispatch(at):
            for offset in (at, at + 10, at + 20):
                self.assertEqual(self.poll(offset, goals=True, batches=batches)[0], "awaiting_idle")
            status, key = self.poll(at + 30, goals=True, batches=batches)
            self.assertEqual(status, "accepted")
            if batches:
                return [item["key"] for item in json.loads(self.history(key)["members"])]
            return key

        action("set-wake-subscription", {
            "project": "T", "event_type": GOAL_OCCURRENCES, "enabled": "true",
        }, write=True)
        action("save-goal", {"kind": "standing", "summary": "Review the standing work", "keep_exploring": True,
                             "stopping_criterion": "Finish the bounded set of standing samples."}, write=True)
        for label, deadline in (("Review the first dated goal", "2030-04-03"),
                                ("Review the second dated goal", "2030-04-04")):
            action("save-goal", {"kind": "dated", "summary": label, "deadline": deadline}, write=True)
        action("set-goal-exploration", {
            "id": "T-2", "keep_exploring": True, "stopping_criterion": "Finish the dated sample set.",
        }, write=True)
        action("set-goal-review-time", {"id": "T-1", "time": "09:00"}, write=True)
        standing, first_dated, second_dated = [f"explore:T-{number}:2030-04-01" for number in (1, 2, 3)]
        review = "review:T-1:2030-04-01"
        first = complete("T-1", standing)
        second = complete("T-1", f"{standing}:{first}")
        repeated_standing = f"{standing}:{second}"
        ordinary = action("create-task", {"title": "Check ordinary work", "step": "Check the sample."},
                          write=True)["receipt"].split()[0]
        self.assertNotIn("goal_candidates", signed())
        self.assertEqual(signed()["work"]["key"], ordinary)
        for transition in ("start", "done"):
            action("advance-task", {"id": ordinary, "transition": transition, "note": "Checked ordinary work."},
                   write=True)

        initial = keys()
        sent = dispatch(0)
        if batches:
            self.assertEqual(sent, [review, first_dated, second_dated, repeated_standing])
        else:
            self.assertEqual(sent, review)
        complete("T-1", review)
        if not batches:
            self.assertEqual(dispatch(40), first_dated)
        self.assertEqual(initial, [review, first_dated, second_dated, repeated_standing])
        observed = complete("T-2", first_dated)
        repeated_dated = f"{first_dated}:{observed}"
        self.assertEqual(keys(), [second_dated, repeated_standing, repeated_dated])
        if not batches:
            self.assertEqual(dispatch(80), second_dated)
        complete("T-3", second_dated)
        self.assertEqual(keys(), [repeated_standing, repeated_dated])
        if not batches:
            self.assertEqual(dispatch(120), repeated_standing)
        observed = complete("T-1", repeated_standing)
        self.assertEqual(keys(), [repeated_dated, f"{standing}:{observed}"])

    def test_operator_uses_full_inbox_for_direct_delivery_with_or_without_old_flag(self):
        fixture = self.fixture
        common = [*fixture.operator_board(), "--state", str(fixture.state),
                  "--server-id", fixture.identity.server_id, "--recipient-id", fixture.identity.subject]
        command = ["run-sampled", "--server-slug", "fixture"]
        with (patch.object(operator, "_pilot_status", return_value=lambda: "idle"),
              patch.object(operator, "_run", side_effect=lambda sender, _: int(
                  sender.inbox_batch is None or not sender.goal_occurrences)),
              TemporaryFile(dir=fixture.ledger.parent) as secret):
            secret.write(b"fixture-secret\n")
            for extra in ([], ["--inbox-batches", "--goal-occurrences"]):
                secret.seek(0)
                args = [*common, "--client-id", "fixture-client", *command,
                        "--secret-fd", str(os.dup(secret.fileno())), *extra]
                self.assertEqual(operator.main(args, transport=fixture.provider), 0)
        with self.assertRaises(SystemExit) as error:
            operator.main([*common, "--delivery-command", '["/fictional/only"]',
                           *command, "--inbox-batches"], transport=fixture.provider)
        self.assertEqual(error.exception.code, 2)
        self.assertEqual(fixture.calls(), [])

    def test_direct_upgrade_reconciles_pending_single_ready_then_uses_inbox(self):
        fixture = self.fixture
        ready = fixture.create()
        original = fixture.provider.accept

        def lose_reply(document):
            original(document)
            raise TimeoutError("Fixture lost the singleton acceptance reply.")

        fixture.provider.on_event = lose_reply
        for offset in (0, 10, 20):
            self.assertEqual(self.poll(offset, batches=False), ("awaiting_idle", ready["event"]))
        self.assertEqual(self.poll(30, batches=False), ("retry", ready["event"]))
        self.restart()
        fixture.provider.on_event = original
        for offset in (40, 50, 60):
            self.assertEqual(self.poll(offset), ("awaiting_idle", ready["event"]))
        self.assertEqual(self.poll(70), ("accepted", ready["event"]))
        self.assertEqual(self.wire, [self.wire[0]] * 2)
        self.assertEqual(fixture.outcomes(), [(ready["event"], "accepted")])

        fixture.board.invoke("advance-task", {
            "id": ready["task"], "transition": "start", "note": "Begin the fixture.",
        }, write=True)
        event = fixture.service.task_event(fixture.board.client, ready["task"])["event"]
        self.established_idle(190)
        status, key = self.poll(220)
        self.assertEqual(status, "accepted")
        member, = json.loads(self.history(key)["members"])
        self.assertEqual(member["key"], f"in_progress:{event}")
        self.assertEqual(len(fixture.provider.accepted), 2)

    def pending_single_goal(self):
        self.origin = datetime(2030, 4, 1, 16, tzinfo=timezone.utc).timestamp()
        self.restart()
        fixture = self.fixture
        with patch("tasks_core.timestamp", return_value=self.stamp(0)):
            fixture.board.invoke("set-wake-subscription", {
                "project": managed.PROJECT, "event_type": GOAL_OCCURRENCES, "enabled": "true",
            }, write=True)
            fixture.board.invoke("save-goal", {"kind": "standing", "summary": "Check the signed result."}, write=True)
        cue = "explore:T-1:2030-04-01"
        original = fixture.provider.accept

        def lose_reply(document):
            original(document)
            raise TimeoutError("Fixture lost the goal acceptance reply.")

        fixture.provider.on_event = lose_reply
        for offset in (0, 10, 20):
            self.assertEqual(self.poll(offset, goals=True, batches=False), ("awaiting_idle", cue))
        self.assertEqual(self.poll(30, goals=True, batches=False), ("retry", cue))
        self.restart()
        fixture.provider.on_event = original
        return cue

    def test_direct_upgrade_reconciles_pending_single_goal_under_its_original_key(self):
        fixture = self.fixture
        cue = self.pending_single_goal()
        for offset in (40, 50, 60):
            self.assertEqual(self.poll(offset, goals=True), ("awaiting_idle", cue))
        self.assertEqual(self.poll(70, goals=True), ("accepted", cue))
        self.assertEqual(self.wire, [self.wire[0]] * 2)
        self.assertEqual(len(fixture.provider.accepted), 1)
        self.assertIsNone(self.journal())
        with closing(fixture.service.connect()) as db:
            receipt = goal_receipt(db, fixture.owner, cue)
            self.assertEqual((receipt["acceptance"], receipt["attempts"]), ("accepted", 2))

    def check_pending_goal_coverage(self, veto):
        from taskboard_server.managed_ready_service import _delivery_gate

        def replay(case, counts):
            cue = case.pending_single_goal()
            fixture = case.fixture
            server = fixture.identity.server_id
            reads = []

            def clock():
                return fixture.now - case.origin

            def fetch(route, key):
                reads.append((route, clock()))
                busy = veto and clock() == 70 and reads.count(("server", 70)) == 2
                return {"runtimeContext": {"serverId": server, "agentId": "sender"},
                        "agents": [{"name": managed.RECIPIENT, "id": fixture.identity.subject,
                                    "status": "active", "activity": "online",
                                    "activityDetail": "Busy" if busy else "Idle"}]}

            presence = operator.BoardPresence(server, "sender", "fixture", counts, clock=clock)
            enrollment = Enrollment(fixture.identity.subject, fixture.scope.project, fixture.state,
                                    "fixture-client", None, True, True, board_wide=True, app_delivery="wake")
            end = 110 if veto else 70
            with (patch("taskboard_server.sender_presence._get", side_effect=fetch),
                  patch("taskboard_server.managed_ready_service.monotonic", clock),
                  closing(fixture.service.connect()) as db):
                case.gate = _delivery_gate(db, fixture.identity, enrollment, presence)
                for offset in range(40, end, 10):
                    self.assertEqual(case.poll(offset, goals=True, app_delivery="wake"), ("awaiting_idle", cue))
                    self.assertEqual(len(case.wire), 1)
                self.assertEqual(case.poll(end, goals=True, app_delivery="wake"), ("accepted", cue))
            self.assertEqual(case.wire, [case.wire[0]] * 2)
            self.assertEqual(len(fixture.provider.accepted), 1)
            return reads

        baseline = replay(self, None)
        expected = [40, 50, 60, 70, 70] + ([80, 90, 100, 110, 110] if veto else [])
        self.assertEqual(baseline, [("server", t) for t in expected])
        measured = InboxBatchTest()
        measured.postgres_dsn = self.postgres_dsn
        self.addCleanup(measured.doCleanups)
        measured.setUp()
        counts = SchedulerCounts()
        self.assertEqual(replay(measured, counts), baseline)
        self.assertEqual(counts.events["wake_cold"], 1)
        self.assertEqual(counts.events["wake_unknown"], 0)
        self.assertEqual(counts.events["wake_veto"], int(veto))
        self.assertEqual(counts.events["wake_eligible"], int(not veto))

    def test_pending_goal_counts_first_idle(self):
        self.check_pending_goal_coverage(False)

    def test_pending_goal_counts_first_veto_despite_later_acceptance(self):
        self.check_pending_goal_coverage(True)

    def test_ready_band_crossing_preserves_order_through_preflight_and_restart(self):
        fixture = self.fixture
        self.origin = int(self.origin)
        fixture.now = self.origin - 1765
        older = fixture.create()
        fixture.now = self.origin - 5
        newer = fixture.create()

        def cross_boundary_in_exchange():
            # At selection the older item is 29m55s old; it ages out before transport preflight.
            fixture.now = self.origin + 40

        def lose_reply(document):
            fixture.provider.accept(document)
            raise TimeoutError("Fixture lost the accepted Ready batch reply.")

        fixture.provider.on_exchange = cross_boundary_in_exchange
        fixture.provider.on_event = lose_reply
        self.established_idle()
        status, key = self.poll(30)
        self.assertEqual(status, "retry")
        journal = self.journal()
        self.assertEqual(journal["ready_order_at"], self.stamp(30))
        self.assertEqual([item["source_event"] for item in json.loads(journal["members"])],
                         [newer["event"], older["event"]])
        with patch("tasks_core.timestamp", return_value=self.stamp(40)):
            signed = fixture.board.invoke("my-next", {"scope": "all"})
        self.assertEqual(signed["work"]["key"], older["task"])

        self.restart()
        fixture.provider.on_exchange = lambda: None
        fixture.provider.on_event = fixture.provider.accept
        self.established_idle(50)
        self.assertEqual(self.poll(80), ("accepted", key))
        self.assertEqual(self.wire, [journal["document"]] * 2)
        self.assertEqual(self.history(key)["members"], journal["members"])
        self.assertEqual(fixture.outcomes(), [(older["event"], "accepted"), (newer["event"], "accepted")])

    def test_preupgrade_pending_ready_batch_keeps_its_original_fifo_envelope(self):
        fixture = self.fixture
        self.origin = int(self.origin)
        fixture.now = self.origin - 5
        older = fixture.create()
        fixture.now = self.origin
        newer = fixture.create()

        def lose_reply(document):
            fixture.provider.accept(document)
            raise TimeoutError("Fixture lost the accepted batch reply before upgrade.")

        select = inbox_batch.select_batch_members

        def legacy_selection(*args, **kwargs):
            return select(*args, **{**kwargs, "legacy_ready_order": True})

        fixture.provider.on_event = lose_reply
        self.established_idle()
        with patch.object(inbox_batch, "select_batch_members", side_effect=legacy_selection):
            status, key = self.poll(30)
        self.assertEqual(status, "retry")
        journal = self.journal()
        self.assertEqual([item["source_event"] for item in json.loads(journal["members"])],
                         [older["event"], newer["event"]])
        with closing(sqlite3.connect(fixture.state)) as state, state:
            state.execute("ALTER TABLE inbox_batch DROP COLUMN ready_order_at")
            state.execute("ALTER TABLE inbox_recovery_pending DROP COLUMN ready_order_at")
        self.restart()
        fixture.provider.on_event = fixture.provider.accept
        self.established_idle(40)
        self.assertEqual(self.poll(70), ("accepted", key))
        self.assertEqual(self.wire, [journal["document"]] * 2)
        self.assertEqual(self.history(key)["members"], journal["members"])

    def test_two_ready_events_retry_the_immutable_envelope_after_restart(self):
        first, second = self.fixture.create(), self.fixture.create()
        sent = []
        original = self.fixture.provider.on_event

        def lose_first_reply(document):
            self.assertEqual(document, json.loads(self.journal()["document"]))
            sent.append(document)
            response = original(document)
            if len(sent) == 1:
                raise TimeoutError("Fixture lost an accepted batch reply.")
            return response

        self.fixture.provider.on_event = lose_first_reply
        self.established_idle()
        self.assertEqual(self.fixture.calls(), [])
        status, key = self.poll(30)
        self.assertEqual(status, "retry")
        journal = self.journal()
        self.assertEqual(journal["event_key"], key)
        self.assertEqual([item["source_event"] for item in json.loads(journal["members"])],
                         [second["event"], first["event"]])
        self.assertEqual(self.fixture.outcomes(), [(first["event"], "pending"), (second["event"], "pending")])
        with self.assertRaisesRegex(ValueError, "Settle the pending Inbox batch"):
            self.poll(35, batches=False)
        self.fixture.board.invoke("edit-task-details", {
            "id": first["task"], "title": "Renamed after the first POST", "reason": "Verify immutable retries.",
        }, write=True)

        self.restart()
        self.established_idle(40)
        self.assertEqual(self.poll(70, app_delivery="inbox"), ("accepted", key))
        self.assertEqual(sent, [json.loads(journal["document"])] * 2)
        self.assertEqual(self.wire, [journal["document"]] * 2)
        self.assertEqual(len(self.fixture.provider.accepted), 1)
        self.assertIn(f"{first['task']} — Check the sample", sent[0]["summary"])
        self.assertIn(f"{second['task']} — Check the sample", sent[0]["summary"])
        self.assertNotIn("Renamed after the first POST", sent[0]["summary"])
        self.assertIn("Open signed Inbox. Check requests and Ready work by priority, urgency and age.", sent[0]["summary"])
        self.assertTrue(sent[0]["summary"].endswith(
            "Recheck signed Inbox after each outcome until actionable work is clear."
        ))
        self.assertNotIn("://", sent[0]["summary"])
        self.assertTrue(all("title" not in item for item in json.loads(journal["members"])))
        self.assertEqual(self.fixture.outcomes(), [(first["event"], "accepted"), (second["event"], "accepted")])
        self.assertTrue(all(row["start_event_id"] is None for row in self.fixture.receipts()))
        self.assertEqual((self.history(key)["document"], self.history(key)["members"]),
                         (journal["document"], journal["members"]))
        self.assertIsNone(self.journal())

    def test_oversized_signed_batch_retries_with_a_link_and_all_exact_members(self):
        fixture = self.fixture
        board = fixture.board
        project = "PROJECT8"
        fixture.service.cli("register-project", project, "Long-key fixture", "--dri", fixture.owner)
        fixture.scope = replace(fixture.scope, board_wide=True)
        fixture.service.call(board.client, f"/api/v1/agent-delivery/{fixture.owner}", method="PUT",
                             json={"mechanism": "raft_app", "revision": 0})

        def add(client, title):
            return client.invoke("create-task", {
                "project": project, "title": title, "step": "Check the sample.",
            }, write=True)["receipt"].split()[0]

        def advance(client, ticket, transition, **fields):
            return client.invoke("advance-task", {
                "id": ticket, "transition": transition, "note": "Check the sample.", **fields,
            }, write=True)

        seed = add(board, "Reserve the high historical ticket numbers.")
        advance(board, seed, "start")
        advance(board, seed, "done")
        with closing(fixture.service.connect()) as db, write(db):
            db.execute("UPDATE tasks SET project_number = ? WHERE project_prefix = ?", (10**18, project))
            db.execute("INSERT INTO board_settings (key, value) VALUES (?, ?)", (
                f"project:{project}:advanced_settings",
                json.dumps({"revision": 1, "settings": {"waiting_review_hours": 3}}),
            ))
        client, _ = fixture.service.login(fixture.service.app(portal_reader=True), "Blake")
        maintainer = SignedBoard(fixture.service, client)
        waiting = add(board, "Review the old handoff.")
        fixture.service.seed_legacy_wait(waiting, fixture.owner, "External input", "Check the result.")
        self.origin += 3 * 60 * 60
        fixture.now = self.origin
        self.restart()
        stalled = add(board, "Continue the active sample.")
        advance(board, stalled, "start")
        ready = []
        for index in range(3):
            blocker = add(maintainer, f"Verify sample {index + 1}")
            advance(maintainer, blocker, "start", steps='["Sign the sample"]')
            ticket = add(board, f"{index + 1} " + "状態🚀" * 20)
            advance(board, ticket, "start")
            advance(board, ticket, "wait", blocked_by=blocker, blocked_by_step=1)
            advance(maintainer, blocker, "update", checked="[1]")
            ready.append(fixture.service.task_event(board.client, ticket))
        preview = fixture.service.call(board.client, "/api/v1/notifications/inbox-preview",
                                       query_string={"scope": "all"}).json["app"]["members"]
        self.assertEqual([item["cue_kind"] for item in preview], ["ready"] * 3 + ["wait-review"])
        self.assertEqual({item["ticket"] for item in preview}, {waiting, *(item["task"] for item in ready)})

        def lose_first_reply(document):
            self.assertLessEqual(len(document["summary"].encode("utf-16-le")) // 2, 2000)
            response = fixture.provider.accept(document)
            if len(self.wire) == 1:
                raise TimeoutError("Fixture lost an accepted batch reply.")
            return response

        fixture.provider.on_event = lose_first_reply
        for offset in (0, 10, 20):
            self.assertEqual(self.poll(offset, enrollment_revision=1), ("awaiting_idle", None))
        status, key = self.poll(30, enrollment_revision=1)
        self.assertEqual(status, "retry")
        journal = self.journal()
        expected = [(item["cue_kind"], item["ticket"]) for item in preview]
        members = json.loads(journal["members"])
        self.assertEqual([(item["kind"], item["ticket"]) for item in members], expected)
        summary = json.loads(journal["document"])["summary"]
        self.assertIn("4 items.", summary)
        self.assertIn(service.ORIGIN + service.BASE + "/inbox", summary)
        self.assertEqual(board.invoke("my-next", {"project": project})["work"]["key"], expected[0][1])

        self.restart()
        for offset in (40, 50, 60):
            self.assertEqual(self.poll(offset, enrollment_revision=1), ("awaiting_idle", None))
        self.assertEqual(self.poll(70, enrollment_revision=1), ("accepted", key))
        self.assertEqual(self.wire, [journal["document"]] * 2)
        self.assertEqual(len(fixture.provider.accepted), 1)
        self.assertEqual(self.history(key)["members"], journal["members"])
        self.assertCountEqual(fixture.outcomes(), [(item["event"], "accepted") for item in ready])
        self.assertTrue(all(row["start_event_id"] is None for row in fixture.receipts()))

        for position, member in enumerate(members[:3]):
            ticket = member["ticket"]
            reference = f"{key}:{position:06d}"
            opened = board.invoke("open-ready-wake", {"wake_member": reference}, write=True)
            self.assertEqual(opened["work"]["key"], ticket)
            advance(board, ticket, "start", wake_member=reference)
            receipt, = board.invoke("my-ready-wake-history", {"id": ticket, "project": project})["items"]
            self.assertIsNotNone(receipt["start_event_id"])
            advance(board, ticket, "done")
        cue, = board.invoke("my-next", {"project": project})["wait_review"]
        self.assertEqual(cue["cue_key"], members[-1]["key"])
        board.invoke("record-checkpoint", {
            "id": waiting, "wait_review_key": cue["cue_key"], "note": "The dependency is still open.",
        }, write=True)
        remaining = board.invoke("my-next", {"project": project}).get("wait_review", [])
        self.assertNotIn(cue["cue_key"], [item["cue_key"] for item in remaining])

    def test_saved_project_prompt_is_used_for_new_batches_only(self):
        from tasks_guidance import APP_DELIVERY, set_agent_prompt

        first = self.fixture.create()
        self.fixture.create()
        custom = "Review the signed sample.\nRecord the verified result."
        original = self.fixture.provider.on_event
        with closing(self.fixture.service.connect()) as db, write(db):
            set_agent_prompt(db, "T", APP_DELIVERY, custom)
        sent = []

        def preserve_first(document):
            sent.append(document)
            result = original(document)
            if len(sent) == 1:
                raise TimeoutError("The fixture lost the response.")
            return result

        self.fixture.provider.on_event = preserve_first
        self.established_idle()
        status, key = self.poll(30)
        self.assertEqual(status, "retry")
        self.assertTrue(sent[0]["summary"].endswith("Review the signed sample. Record the verified result."))
        self.assertIn(first["task"], sent[0]["summary"])
        self.assertNotIn(APP_DELIVERY_GUIDANCE, sent[0]["summary"])
        with closing(self.fixture.service.connect()) as db, write(db):
            set_agent_prompt(db, "T", APP_DELIVERY, None)
        self.restart()
        self.established_idle(40)
        self.assertEqual(self.poll(70), ("accepted", key))
        self.assertEqual(sent[0], sent[1])

        self.fixture.create()
        self.established_idle(80)
        self.assertEqual(self.poll(110)[0], "accepted")
        self.assertTrue(sent[2]["summary"].endswith(APP_DELIVERY_GUIDANCE))

    def test_board_wide_single_public_project_uses_its_prompt(self):
        from tasks_guidance import APP_DELIVERY, set_agent_prompt

        fixture = self.fixture
        fixture.scope = replace(fixture.scope, board_wide=True)
        fixture.service.call(fixture.board.client, f"/api/v1/agent-delivery/{fixture.owner}", method="PUT",
                             json={"mechanism": "raft_app", "revision": 0})
        fixture.service.cli("register-project", "LAB", "Fixture project", "--dri", fixture.owner)
        custom = "Use the signed Project T checklist and drain actionable Inbox work."
        with closing(fixture.service.connect()) as db, write(db):
            set_agent_prompt(db, "T", APP_DELIVERY, custom)
        fixture.create()
        for offset in (0, 10, 20):
            self.assertEqual(self.poll(offset, enrollment_revision=1), ("awaiting_idle", None))
        status, key = self.poll(30, enrollment_revision=1)
        self.assertEqual(status, "accepted")
        self.assertTrue(fixture.provider.accepted[key]["summary"].endswith(custom))

        fixture.create()
        fixture.create("LAB")
        for offset in (40, 50, 60):
            self.assertEqual(self.poll(offset, enrollment_revision=1), ("awaiting_idle", None))
        status, key = self.poll(70, enrollment_revision=1)
        self.assertEqual(status, "accepted")
        self.assertTrue(fixture.provider.accepted[key]["summary"].endswith(APP_DELIVERY_GUIDANCE))

    def test_selection_uses_one_checked_tip_per_snapshot(self):
        fixture = self.fixture
        with closing(fixture.service.connect()) as db, locked_state(fixture.state, fixture.ledger) as state:
            if not self.postgres_dsn:
                db.execute("PRAGMA journal_mode=WAL").fetchone()
            sender = ManagedReadySender(db, state, fixture.scope, self.grant, clock=lambda: fixture.now,
                                        idle_gate=self.gate, sampled=True, inbox_batches=True)
            batch = sender.inbox_batch
            self.assertIs(batch.db, sender.db)
            saved = state.execute("SELECT * FROM sender WHERE singleton = 1").fetchone()
            check = sender._check_history

            def commit_after_check(*args):
                tip = check(*args)
                # A second connection commits while selection still holds its read snapshot.
                fixture.create()
                return tip

            statements = []
            if not self.postgres_dsn:
                db.set_trace_callback(statements.append)
            with patch.object(sender, "_check_history", side_effect=commit_after_check):
                members, _, tip, *_ = batch._selected(saved)
            if not self.postgres_dsn:
                db.set_trace_callback(None)
                self.assertEqual(statements.count("SELECT COALESCE(MAX(id), 0) FROM events"), 1)
            self.assertFalse(members)
            self.assertEqual(tip, saved["through_event"])
            members, _, newer, *_ = batch._selected(saved)
            self.assertTrue(members)
            self.assertGreater(newer, tip)
            with self.assertRaisesRegex(ValueError, "Ledger history is behind"):
                batch._selected(saved, newer + 1)

    def test_restored_ledger_behind_unconfirmed_journal_prevents_retry(self):
        self.fixture.create()
        self.fixture.create()
        self.established_idle()

        def lose_reply(document):
            self.fixture.provider.accept(document)
            raise TimeoutError("Fixture lost an accepted batch reply.")

        self.fixture.provider.on_event = lose_reply
        self.assertEqual(self.poll(30)[0], "retry")
        journal = self.journal()
        calls = self.fixture.calls()
        self.assertGreater(journal["ledger_tip"], 0)
        self.restart()
        with patch("taskboard_server.managed_ready._latest", return_value=journal["ledger_tip"] - 1):
            with self.assertRaisesRegex(ValueError, "Ledger history is behind"):
                self.poll(40)
        self.assertEqual(self.fixture.calls(), calls)
        self.assertEqual(self.journal(), journal)

    def test_changed_queue_suppresses_uncertain_members_without_touching_inbox(self):
        first, second = self.fixture.create(), self.fixture.create()
        provider = self.fixture.provider

        def lose_reply(document):
            provider.accept(document)
            raise TimeoutError("Fixture lost an accepted batch reply.")

        provider.on_event = lose_reply
        self.established_idle()
        status, previous = self.poll(30)
        self.assertEqual(status, "retry")
        third = self.fixture.create()
        self.assertEqual(self.poll(40), ("batch_superseded", previous))
        self.assertEqual(self.fixture.outcomes(), [
            (first["event"], "unknown"), (second["event"], "unknown"), (third["event"], "pending"),
        ])
        self.assertEqual(self.fixture.board.invoke("my-next", {"scope": "all"})["work"]["key"], third["task"])
        provider.on_event = provider.accept
        for offset in (50, 60):
            self.assertEqual(self.poll(offset), ("awaiting_idle", None))
        status, replacement = self.poll(70)
        self.assertEqual(status, "accepted")
        self.assertNotEqual(replacement, previous)
        self.assertIn(f"{third['task']} — Check the sample", provider.accepted[replacement]["summary"])
        self.assertNotIn(f"{first['task']} —", provider.accepted[replacement]["summary"])

    def test_rate_limit_rejection_does_not_suppress_the_remaining_item(self):
        first, second = self.fixture.create(), self.fixture.create()
        provider = self.fixture.provider
        provider.on_event = lambda _: (429, {}, {"Retry-After": "120"})
        self.established_idle()
        status, key = self.poll(30)
        self.assertEqual(status, "retry")
        self.assertEqual(self.journal()["submitted"], 0)
        self.fixture.board.invoke("advance-task", {
            "id": first["task"], "transition": "start", "note": "Start the first ticket manually.",
        }, write=True)
        self.assertEqual(self.poll(40), ("batch_superseded", key))
        self.assertIsNone(self.history(key))
        self.assertEqual(self.fixture.outcomes(), [(first["event"], "pending"), (second["event"], "pending")])
        provider.on_event = provider.accept
        self.restart()
        for offset in range(50, 150, 10):
            self.assertEqual(self.poll(offset), ("idle", None))
        self.assertEqual(self.fixture.calls().count("agent-events"), 1)
        status, retry = self.poll(150)
        self.assertEqual(status, "accepted")
        members = json.loads(self.history(retry)["members"])
        self.assertEqual([item["source_event"] for item in members if item["kind"] == "ready"], [second["event"]])

    def test_replacement_after_rate_limit_keeps_deadline_across_restart(self):
        first = self.fixture.create()
        provider = self.fixture.provider
        provider.on_event = lambda _: (429, {}, {"Retry-After": "120"})
        self.established_idle()
        self.assertEqual(self.poll(30)[0], "retry")
        second = self.fixture.create()
        self.assertEqual(self.poll(40)[0], "batch_superseded")

        provider.on_event = provider.accept
        self.restart()
        for offset in range(50, 150, 10):
            self.assertEqual(self.poll(offset), ("idle", None))
        self.assertEqual(self.fixture.calls().count("agent-events"), 1)
        status, key = self.poll(150)
        self.assertEqual(status, "accepted")
        self.assertEqual(self.fixture.calls().count("agent-events"), 2)
        self.assertEqual([item["source_event"] for item in json.loads(self.history(key)["members"])],
                         [second["event"], first["event"]])

    def test_visible_preview_is_capped_without_dropping_envelope_members(self):
        ready = [self.fixture.create() for _ in range(4)]
        for index, row in enumerate(ready, start=1):
            self.fixture.board.invoke("edit-task-details", {
                "id": row["task"], "title": f"Fixture   title {index} https://example.test/evidence",
                "reason": "Set signed fixture title.",
            }, write=True)
        self.established_idle()
        status, key = self.poll(30)
        self.assertEqual(status, "accepted")
        summary = self.fixture.provider.accepted[key]["summary"]
        self.assertLessEqual(len(summary.encode("utf-16-le")) // 2, 2000)
        for index in (4, 3, 2):
            self.assertIn(f"{ready[index - 1]['task']} — Fixture title {index}", summary)
        self.assertIn(", and more.", summary)
        self.assertNotIn("example.test", summary)
        self.assertNotIn(f"{ready[0]['task']} —", summary)
        self.assertEqual([item["source_event"] for item in json.loads(self.history(key)["members"])],
                         [row["event"] for row in reversed(ready)])
        self.assertEqual(self.fixture.outcomes(), [(row["event"], "accepted") for row in ready])

    def test_confirmed_receipts_roll_back_together_then_recover_without_another_post(self):
        first, second = self.fixture.create(), self.fixture.create()
        self.established_idle()
        original = inbox_batch.record_wake

        def fail_second(db, payload):
            if payload["source"]["event"] == second["event"]:
                raise RuntimeError("Fixture interrupts the receipt transaction.")
            return original(db, payload)

        with patch.object(inbox_batch, "record_wake", side_effect=fail_second):
            with self.assertRaisesRegex(RuntimeError, "interrupts the receipt"):
                self.poll(30)
        self.assertEqual(self.fixture.outcomes(), [(first["event"], "pending"), (second["event"], "pending")])
        journal = self.journal()
        self.assertIsNotNone(journal["accepted_at"])
        self.restart()
        scope = self.fixture.scope
        self.fixture.scope = replace(scope, app="other-app")
        with self.assertRaisesRegex(ValueError, "sender scope changed"):
            self.poll(40)
        self.fixture.scope = scope
        with patch("taskboard_server.managed_ready._latest", return_value=journal["ledger_tip"] - 1):
            with self.assertRaisesRegex(ValueError, "Ledger history is behind"):
                self.poll(40)
        self.assertEqual(self.fixture.outcomes(), [(first["event"], "pending"), (second["event"], "pending")])
        self.fixture.subscribe(False)
        self.assertEqual(self.poll(40), ("accepted", journal["event_key"]))
        self.assertEqual(self.fixture.calls().count("agent-events"), 1)
        self.assertEqual(self.fixture.outcomes(), [(first["event"], "accepted"), (second["event"], "accepted")])

    def test_mixed_ready_review_and_stalled_envelope_preserves_signed_order(self):
        fixture = self.fixture
        stalled = fixture.create()["task"]
        fixture.board.invoke("advance-task", {
            "id": stalled, "transition": "start", "note": "Start stalled fixture.",
        }, write=True)
        stalled_event = fixture.service.task_event(fixture.board.client, stalled)["event"]
        ready = fixture.create()
        blake, _ = fixture.service.login(fixture.service.app(portal_reader=True), "Blake")
        blake = SignedBoard(fixture.service, blake)
        review = blake.invoke("create-task", {
            "title": "Review fixture result", "step": "Read restricted fixture notes.",
        }, write=True)["receipt"].split()[0]
        run = blake.invoke("delegate", {
            "id": review, "worker": fixture.owner, "role": "review", "brief": "Review the sample.",
        }, write=True)["receipt"].split()[0]
        self.age_stalled_fixture()
        self.established_idle()
        status, key = self.poll(30)
        self.assertEqual(status, "accepted")
        history = self.history(key)
        self.assertEqual(history["acceptance"], "accepted")
        rows = json.loads(history["members"])
        self.assertEqual([(row["kind"], row["ticket"], row["key"]) for row in rows], [
            ("ready", ready["task"], f"ready:{ready['event']}"),
            ("review", review, f"review:{run.removeprefix('W-')}"),
            ("in_progress", stalled, f"in_progress:{stalled_event}"),
        ])
        summary = fixture.provider.accepted[key]["summary"]
        self.assertTrue(summary.startswith("Taskboard notification · T · 3 items."))
        self.assertIn("Still working until", summary)
        self.assertIn(f"{review} — Review fixture result", summary)
        self.assertNotIn("Read restricted fixture notes.", summary)
        self.assertEqual([row["source_event_id"] for row in fixture.receipts() if row["acceptance"] == "accepted"],
                         [ready["event"]])
        self.assertEqual(fixture.board.invoke("my-cue-pauses", {})["acknowledged_stalled"], {})
        with closing(fixture.service.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM goal_wake_receipts").fetchone()[0], 0)
        self.restart()
        for offset in (40, 50, 60, 70):
            self.assertEqual(self.poll(offset), ("idle", None))
        self.assertEqual(len(self.wire), 1)
        signed = fixture.board.invoke("acknowledge-stalled-cue", {
            "id": stalled, "event": str(stalled_event),
        }, write=True)
        self.assertIn("acknowledged", signed["receipt"])
        self.assertEqual(fixture.board.invoke("my-cue-pauses", {})["acknowledged_stalled"], {stalled: stalled_event})

    def test_accepted_stalled_context_does_not_add_another_batch_member(self):
        fixture = self.fixture
        stalled = fixture.create()["task"]
        fixture.board.invoke("advance-task", {
            "id": stalled, "transition": "start", "note": "Start the fixture.",
        }, write=True)
        self.age_stalled_fixture()
        self.established_idle()
        status, first = self.poll(30)
        self.assertEqual(status, "accepted")
        self.assertEqual(self.poll(40), ("idle", None))

        ready = fixture.create()["task"]
        self.assertEqual(fixture.board.invoke("my-inbox-wake", {})["stalled_context"],
                         {"tickets": [stalled], "more": False})
        accept = fixture.provider.on_event

        def lose_reply(_):
            raise OSError("Lost fixture response.")

        fixture.provider.on_event = lose_reply
        self.restart()
        self.established_idle(first=50)
        status, second = self.poll(80)
        self.assertEqual(status, "retry")
        frozen = self.journal()["document"]
        summary = json.loads(frozen)["summary"]
        self.assertIn(f"Stalled In progress: {stalled}. Check the owner and next runnable step.", summary)
        self.assertIn("wait on a named prerequisite with clearing evidence", summary)
        self.assertEqual([(member["kind"], member["ticket"]) for member in json.loads(self.journal()["members"])],
                         [("ready", ready)])
        self.assertNotEqual(first, second)
        event = fixture.service.task_event(fixture.board.client, stalled)["event"]
        fixture.board.invoke("acknowledge-stalled-cue", {"id": stalled, "event": str(event)}, write=True)
        self.assertNotIn("stalled_context", fixture.board.invoke("my-inbox-wake", {}))
        fixture.provider.on_event = accept
        self.restart()
        self.established_idle(first=90)
        self.assertEqual(self.poll(120), ("accepted", second))
        self.assertEqual(self.wire[-2:], [frozen, frozen])

    def test_context_only_project_uses_signed_inbox_even_before_privacy_change(self):
        fixture = self.fixture
        fixture.scope = replace(fixture.scope, board_wide=True)
        fixture.service.call(fixture.board.client, f"/api/v1/agent-delivery/{fixture.owner}", method="PUT",
                             json={"mechanism": "raft_app", "revision": 0})
        fixture.service.cli("register-project", "LAB", "Fixture project", "--dri", fixture.owner)
        stalled = fixture.create("LAB")["task"]
        fixture.board.invoke("advance-task", {
            "id": stalled, "transition": "start", "note": "Start the fixture.",
        }, write=True)
        self.age_stalled_fixture()
        for offset in (0, 10, 20):
            self.assertEqual(self.poll(offset, enrollment_revision=1), ("awaiting_idle", None))
        self.assertEqual(self.poll(30, enrollment_revision=1)[0], "accepted")
        ready = fixture.create()["task"]

        self.restart()
        for offset in (40, 50, 60):
            self.assertEqual(self.poll(offset, enrollment_revision=1), ("awaiting_idle", None))
        status, key = self.poll(70, enrollment_revision=1)
        self.assertEqual(status, "accepted")
        summary = fixture.provider.accepted[key]["summary"]
        self.assertIn(ready, summary)
        self.assertIn("Stalled In progress: see signed Inbox.", summary)
        self.assertIn("Resume, wait, or park for a revisit.", summary)
        self.assertNotIn(stalled, summary)
        self.assertEqual([member["ticket"] for member in json.loads(self.history(key)["members"])], [ready])

    def test_review_only_envelope_needs_no_ready_source_or_fabricated_pickup(self):
        fixture = self.fixture
        blake, _ = fixture.service.login(fixture.service.app(portal_reader=True), "Blake")
        blake = SignedBoard(fixture.service, blake)
        ticket = blake.invoke("create-task", {
            "title": "Private review subject", "step": "Read the sample.",
        }, write=True)["receipt"].split()[0]
        run = blake.invoke("delegate", {
            "id": ticket, "worker": fixture.owner, "role": "review", "brief": "Review the sample.",
        }, write=True)["receipt"].split()[0]
        self.established_idle()
        status, key = self.poll(30)
        self.assertEqual(status, "accepted")
        item, = json.loads(self.history(key)["members"])
        self.assertEqual((item["kind"], item["key"], item["source_event"]),
                         ("review", f"review:{run.removeprefix('W-')}", None))
        self.assertFalse(any(row["acceptance"] == "accepted" for row in fixture.receipts()))
        self.assertEqual(fixture.board.invoke("my-next", {"scope": "all"})["work"]["key"], ticket)
        fixture.board.invoke("worker-handoff", {
            "run": run, "transition": "start", "handle": "fictional-review-run",
        }, write=True)
        signed = fixture.board.invoke("task", {"id": ticket})["workers"]
        worker, = signed
        self.assertEqual((f"W-{worker['id']}", worker["worker"], worker["handle"]),
                         (run, fixture.owner, "fictional-review-run"))
        self.assertIsNotNone(worker["started_at"])
        self.assertEqual(json.loads(self.history(key)["members"]), [item])

    def test_team_answer_delivers_one_activity_link_without_answer_text(self):
        fixture, board = self.fixture, self.fixture.board
        human, _ = fixture.service.login(fixture.service.app(portal_reader=True), "Sam")
        ticket = fixture.create()["task"]
        board.invoke("advance-task", {"id": ticket, "transition": "start", "note": "Check formats."}, write=True)
        ask = board.invoke("raise-attention", {
            "id": ticket, "audience": "team", "reason": "Which format?", "request_key": "sample-format",
            "options": '["CSV", "JSON"]', "selection_mode": "single",
        }, write=True)
        path = f"/api/v1/tasks/{ticket}/requests/{ask['id']}/resolve"
        for _ in range(2):
            fixture.service.call(human, path, method="POST", json={"choice": "CSV", "answer": "Private format detail."})
        query = {"scope": "all", "timed_ask_rechecks": "true", "feedback_rechecks": "true"}
        cue, = [item["recheck"] for item in board.invoke("my-next", query)["ranked_items"] if item["kind"] == "ask_recheck"]
        self.assertEqual(cue["kind"], "team_answer")
        output = shared_next(board, managed.BOARD, {}, {"name": fixture.owner}, timed_ask_rechecks=True, feedback_rechecks=True)
        self.assertIn("Team Ask answered", output)
        self.assertIn("CSV · Private format detail.", output)
        self.established_idle()
        status, key = self.poll(30)
        self.assertEqual(status, "accepted")
        self.assertEqual([entry["key"] for entry in json.loads(self.history(key)["members"])], [cue["cue_key"]])
        summary = fixture.provider.accepted[key]["summary"]
        self.assertIn("Team Ask answered", summary)
        self.assertIn(f"/activity/events/{cue['request_id']}", summary)
        self.assertNotIn("Private format detail.", summary)
        self.assertEqual(self.poll(40), ("idle", None))
        board.invoke("acknowledge-ask-recheck", {"cue_key": cue["cue_key"]}, write=True)
        self.assertFalse(any(item["kind"] == "ask_recheck" for item in board.invoke("my-next", query)["ranked_items"]))

    def test_parked_goal_answer_notifies_original_asker_once(self):
        fixture = self.fixture
        board = fixture.board
        app = fixture.service.app(portal_reader=True)
        human, human_id = fixture.service.login(app, "Sam")
        other, other_id = fixture.service.login(app, "Blake")
        ticket = board.invoke("save-goal", {"kind": "standing", "summary": "Review exports"}, write=True)["ticket"]
        board.invoke("advance-task", {"id": ticket, "transition": "start", "note": "Check exports."}, write=True)
        board.invoke("advance-task", {"id": ticket, "transition": "assign-human", "on": human_id,
                                      "note": "Which format?", "selection_mode": "single",
                                      "options": '["JSON", "CSV"]'}, write=True)
        request_id = fixture.service.task_event(board.client, ticket)["event"]
        board.invoke("transfer-goal-owner", {"ticket": ticket, "owner": other_id, "expected_owner": fixture.owner,
                                             "note": "Hand over exports."}, write=True)
        before = board.invoke("goal-outcome", {"ticket": ticket})["runs"]
        path = f"/api/v1/tasks/{ticket}/decision/resolve"
        answer = {"request_id": request_id, "choice": "CSV", "note": "Private format detail."}
        for _ in range(2):
            fixture.service.call(human, path, method="POST", json=answer)
        current = board.invoke("task", {"id": ticket})["task"]
        self.assertEqual((current["state"], current["dri"]), ("parked", other_id))
        self.assertEqual(before, board.invoke("goal-outcome", {"ticket": ticket})["runs"])
        query = {"scope": "all", "timed_ask_rechecks": "true"}
        cue = board.invoke("my-next", query)["ask_recheck"]
        self.assertEqual((cue["kind"], cue["request_id"], cue["ticket"]), ("goal_answer", current["event_id"], ticket))
        self.assertIn("Private format detail.", cue["question"])
        self.assertIn(f"#event-{current['event_id']}-log", cue["source_url"])
        output = shared_next(board, managed.BOARD, {}, {"name": fixture.owner}, timed_ask_rechecks=True)
        self.assertEqual(output.count("Goal decision answered"), 1)
        self.assertIn("CSV · Private format detail.", output)
        exact = {"cue_key": cue["cue_key"]}
        self.assertNotIn("ask_recheck", fixture.service.action(other, "my-next", query_string=query))
        self.assertEqual(fixture.service.action(other, "my-requested-asks", query_string=exact)["items"], [])
        fixture.service.action(human, "my-next", query_string=query, status=403)
        fixture.service.action(other, "acknowledge-ask-recheck", exact, status=404)
        self.established_idle()
        status, key = self.poll(30)
        self.assertEqual(status, "accepted")
        self.assertEqual([entry["key"] for entry in json.loads(self.history(key)["members"])], [cue["cue_key"]])
        summary = fixture.provider.accepted[key]["summary"]
        self.assertIn("Goal decision answered", summary)
        self.assertIn(f"/activity/events/{current['event_id']}", summary)
        self.assertNotIn("Private format detail.", summary)
        self.assertEqual(self.poll(40), ("idle", None))
        board.invoke("acknowledge-ask-recheck", exact, write=True)
        self.assertNotIn("ask_recheck", board.invoke("my-next", query))
        self.assertEqual(before, board.invoke("goal-outcome", {"ticket": ticket})["runs"])

    def test_goal_answer_preserves_active_run_without_extra_recheck(self):
        fixture, board = self.fixture, self.fixture.board
        human, human_id = fixture.service.login(fixture.service.app(portal_reader=True), "Sam")
        ticket = board.invoke("save-goal", {"kind": "standing", "summary": "Review exports"}, write=True)["ticket"]
        fixture.service.call(board.client, f"/api/v1/tasks/{ticket}/goal/schedules", method="POST", json={
            "action": "review", "state": "active", "cadence": "interval", "time_zone": "UTC",
            "cadence_hours": 1, "anchor_at": self.stamp(10),
        })
        fixture.now = self.origin + 10
        with closing(fixture.service.connect()) as db, write(db):
            run, = outcomes.record_due(db, self.stamp(10), recorded_at=self.stamp(10), project="T")
        board.invoke("start-goal-run", {"ticket": ticket, "key": run["key"]}, write=True)
        board.invoke("advance-task", {"id": ticket, "transition": "start", "note": "Check exports."}, write=True)
        board.invoke("advance-task", {"id": ticket, "transition": "assign-human", "on": human_id,
                                      "note": "Which format?", "selection_mode": "single",
                                      "options": '["JSON", "CSV"]'}, write=True)
        request_id = fixture.service.task_event(board.client, ticket)["event"]
        before = board.invoke("goal-outcome", {"ticket": ticket})["runs"]
        fixture.service.call(human, f"/api/v1/tasks/{ticket}/decision", method="POST",
                             json={"request_id": request_id, "choice": "CSV"})
        result = board.invoke("my-next", {"timed_ask_rechecks": "true"})
        self.assertNotIn("ask_recheck", result)
        self.assertEqual(result["goal_runs"][0]["key"], run["key"])
        self.assertEqual(before, board.invoke("goal-outcome", {"ticket": ticket})["runs"])

    def test_due_ask_and_timed_goal_keep_their_exact_envelope_members(self):
        fixture = self.fixture
        self.origin = datetime(2030, 4, 1, 16, tzinfo=timezone.utc).timestamp()
        self.restart()
        sam, sam_id = fixture.service.login(fixture.service.app(portal_reader=True), "Sam")

        def advance(ticket, transition, **fields):
            return fixture.board.invoke("advance-task", {
                "id": ticket, "transition": transition, "note": "Record fixture work.", **fields,
            }, write=True)

        with patch("tasks_core.timestamp", return_value=self.stamp(-3600)):
            fixture.board.invoke("set-wake-subscription", {
                "project": managed.PROJECT, "event_type": GOAL_OCCURRENCES, "enabled": "true",
            }, write=True)
            fixture.board.invoke("save-goal", {
                "kind": "dated", "summary": "Private dated goal", "deadline": "2030-04-06",
            }, write=True)
            advance("T-1", "start")
            advance("T-1", "park", defer_until=self.stamp(0))
            ticket = fixture.create()["task"]
            advance(ticket, "park", review_after="2030-04-02")
            ask = fixture.board.invoke("raise-attention", {
                "intent": "fyi",
                "id": ticket, "recipient": sam_id, "reason": "Private question.",
            }, write=True)["id"]
            fixture.service.call(sam, f"/api/v1/notifications/requests/{ask}/reminder", method="PUT",
                                 json={"date": "2030-04-01"})
        cue = f"attention:{ask}:2030-04-01"
        self.established_idle(goals=True)
        status, key = self.poll(30, goals=True)
        self.assertEqual(status, "accepted")
        timed = f"timed:T-1:{self.stamp(0)}"
        items = json.loads(self.history(key)["members"])
        self.assertEqual([(item["kind"], item["key"]) for item in items], [
            ("ask_recheck", cue), ("goal_timed", timed), ("goal_explore", "explore:T-1:2030-04-01"),
        ])
        with patch("tasks_core.timestamp", return_value=self.stamp(35)):
            offered = fixture.board.invoke("my-inbox-wake", {"scope": "all", "include_occurrences": "true"})
            self.assertEqual(offered["ask_recheck"]["cue_key"], cue)
            fixture.board.invoke("acknowledge-ask-recheck", {"cue_key": cue}, write=True)
        self.restart()
        self.assertEqual(self.poll(40, goals=True), ("idle", None))
        self.assertEqual(len(self.wire), 1)
        with patch("tasks_core.timestamp", return_value=self.stamp(75)):
            fixture.service.action(fixture.board.client, "complete-goal-occurrence", {
                "id": "T-1", "occurrence_key": timed, "note": "Cannot use the exact Review action.",
            }, status=409)
        with closing(fixture.service.connect()) as db:
            self.assertIsNone(goal_receipt(db, fixture.owner, timed))

    def test_long_board_url_is_omitted_from_the_sent_preview(self):
        fixture = self.fixture
        with closing(fixture.service.connect()) as db, write(db):
            db.execute("UPDATE board_settings SET value = ? WHERE key = 'live_url'",
                       (managed.BOARD + "/" + "x" * 2000,))
        fixture.state = fixture.ledger.with_name("long-link-sender.sqlite")
        fixture.baseline(sampled=True)
        fixture.create()
        self.established_idle()
        status, key = self.poll(30)
        self.assertEqual(status, "accepted")
        summary = fixture.provider.accepted[key]["summary"]
        self.assertNotIn(managed.BOARD, summary)
        self.assertNotIn("://", summary)
        self.assertIsNone(self.journal())

    def test_goal_batch_records_review_and_explore_acceptance_without_completing_either(self):
        self.origin = datetime(2030, 4, 1, 16, tzinfo=timezone.utc).timestamp()
        self.restart()
        fixture = self.fixture
        with patch("tasks_core.timestamp", return_value=self.stamp(0)):
            fixture.board.invoke("set-wake-subscription", {
                "project": managed.PROJECT, "event_type": GOAL_OCCURRENCES, "enabled": "true",
            }, write=True)
            fixture.board.invoke("save-goal", {"kind": "standing", "summary": "Verify fictional goal progress"}, write=True)
            fixture.board.invoke("set-goal-review-time", {"id": "T-1", "time": "09:00"}, write=True)
            self.assertEqual(fixture.board.invoke("task", {"id": "T-1"})["task"]["state"], "parked")
        self.established_idle(goals=True)
        status, key = self.poll(30, goals=True)
        self.assertEqual(status, "accepted")
        review, explore = "review:T-1:2030-04-01", "explore:T-1:2030-04-01"
        summary = fixture.provider.accepted[key]["summary"]
        self.assertIn("T-1 — Verify fictional goal progress", summary)
        self.assertNotIn(review, summary)
        self.assertNotIn(explore, summary)
        with closing(fixture.service.connect()) as db:
            self.assertEqual([goal_receipt(db, fixture.owner, cue)["acceptance"] for cue in (review, explore)],
                             ["accepted", "accepted"])
        self.assertEqual(fixture.outcomes(), [])
        with patch("tasks_core.timestamp", return_value=self.stamp(40)):
            self.assertEqual({item["key"] for item in fixture.board.invoke("my-goal-occurrences", {})["items"]},
                             {review, explore})

    def start_goal_wake_day(self):
        self.origin = datetime(2030, 4, 1, 16, tzinfo=timezone.utc).timestamp()
        self.fixture.now = self.origin
        self.restart()
        self.fixture.board.invoke("set-wake-subscription", {
            "project": managed.PROJECT, "event_type": GOAL_OCCURRENCES, "enabled": "true",
        }, write=True)

    def save_due_goal(self):
        board = self.fixture.board
        board.invoke("save-goal", {"kind": "standing", "summary": "Improve fixture handoffs"}, write=True)
        ticket = board.invoke("my-goals", {})["standing_goal"]["ticket"]
        board.invoke("set-goal-review-time", {"id": ticket, "time": "09:00"}, write=True)
        return ticket, f"review:{ticket}:2030-04-01", f"explore:{ticket}:2030-04-01"

    def set_routine_explore_pause(self, paused):
        with closing(self.fixture.service.connect()) as db, write(db):
            current = workflow_settings.read(db, "T")
            workflow_settings.save(db, "T", current["revision"], {
                **current["settings"], "routine_explore_paused": paused,
            })

    def test_project_explore_pause_supersedes_unsent_mixed_batch_after_restart(self):
        self.start_goal_wake_day()
        fixture = self.fixture
        fixture.scope = replace(fixture.scope, board_wide=True)
        fixture.service.cli("register-project", "LAB", "Fixture project", "--dri", fixture.owner)
        _, review, explore = self.save_due_goal()
        other = fixture.board.invoke("save-goal", {
            "project": "LAB", "kind": "standing", "summary": "Review another project",
        }, write=True)["ticket"]
        other_explore = f"explore:{other}:2030-04-01"
        fixture.provider.on_exchange = lambda: self.set_routine_explore_pause(True)
        options = {"goals": True, "enrollment_revision": 0}
        for offset in (0, 10, 20):
            self.assertEqual(self.poll(offset, **options), ("awaiting_idle", None))
        self.assertEqual(self.poll(30, **options), ("waiting", None))
        abandoned = self.journal()
        self.assertEqual(abandoned["submitted"], 0)
        self.assertEqual({member["key"] for member in json.loads(abandoned["members"])},
                         {review, explore, other_explore})
        self.assertEqual(self.wire, [])

        self.restart()
        fixture.provider.on_exchange = lambda: None
        self.assertEqual(self.poll(40, **options), ("batch_superseded", abandoned["event_key"]))
        self.assertIsNone(self.history(abandoned["event_key"]))
        for offset in (50, 60):
            self.assertEqual(self.poll(offset, **options), ("awaiting_idle", None))
        status, key = self.poll(70, **options)
        self.assertEqual(status, "accepted")
        self.assertEqual([member["key"] for member in json.loads(self.history(key)["members"])],
                         [review, other_explore])
        self.assertEqual(len(self.wire), 1)
        with closing(fixture.service.connect()) as db:
            self.assertIsNone(goal_receipt(db, fixture.owner, explore))

        self.set_routine_explore_pause(False)
        for offset in (80, 90, 100):
            self.assertEqual(self.poll(offset, **options), ("awaiting_idle", None))
        status, key = self.poll(110, **options)
        self.assertEqual(status, "accepted")
        self.assertEqual([member["key"] for member in json.loads(self.history(key)["members"])], [explore])
        self.assertEqual(self.poll(120, **options), ("idle", None))
        self.assertEqual(len(self.wire), 2)

    def test_project_explore_pause_blocks_pending_single_goal_retry(self):
        self.start_goal_wake_day()
        fixture = self.fixture
        fixture.board.invoke("save-goal", {"kind": "standing", "summary": "Improve handoffs"}, write=True)
        explore = "explore:T-1:2030-04-01"

        def lose_reply(document):
            fixture.provider.accept(document)
            raise TimeoutError("Fixture lost the accepted goal reply.")

        fixture.provider.on_event = lose_reply
        for offset in (0, 10, 20):
            self.assertEqual(self.poll(offset, goals=True, batches=False), ("awaiting_idle", explore))
        self.assertEqual(self.poll(30, goals=True, batches=False), ("retry", explore))
        self.set_routine_explore_pause(True)
        self.restart()
        fixture.provider.on_event = fixture.provider.accept
        for offset in (40, 50, 60, 70):
            self.assertEqual(self.poll(offset, goals=True, batches=False), ("idle", None))
        self.assertEqual(len(self.wire), 1)
        with closing(fixture.service.connect()) as db:
            previous = goal_receipt(db, fixture.owner, explore)
            self.assertEqual((previous["acceptance"], previous["attempts"]), ("pending", 1))

        self.set_routine_explore_pause(False)
        self.assertEqual(self.poll(80, goals=True, batches=False), ("accepted", explore))
        self.assertEqual(self.wire, [self.wire[0]] * 2)
        self.assertEqual(len(fixture.provider.accepted), 1)

    def test_explore_pause_keeps_the_scheduled_advance_and_review_in_delivery(self):
        self.start_goal_wake_day()
        fixture, board = self.fixture, self.fixture.board
        goal, review, explore = self.save_due_goal()
        active = board.invoke("save-goal", {
            "kind": "dated", "summary": "Read the sample", "deadline": "2030-04-05",
        }, write=True)["ticket"]
        other = f"explore:{active}:2030-04-01"
        board.invoke("save-goal-schedule", {
            "ticket": goal, "action": "advance", "state": "active", "cadence": "interval",
            "time_zone": "UTC", "cadence_hours": 1, "anchor_at": self.stamp(10),
        }, write=True)
        fixture.now = self.origin + 20
        with closing(fixture.service.connect()) as db, write(db):
            issued, = outcomes.record_due(db, self.stamp(20), recorded_at=self.stamp(20), project="T")
        advance = issued["key"]
        expected = {("goal_advance", advance), ("goal_review", review), ("goal_explore", other)}

        def ranked():
            return {(row["kind"], row["occurrence_key"]) for row in board.invoke("my-next", {})["ranked_items"]}

        self.assertEqual(ranked(), expected | {("goal_explore", explore)})
        board.invoke("set-cue-pause", {
            "id": goal, "kind": "explore", "until": self.stamp(180), "reason": "Wait for receipts.",
        }, write=True)
        self.assertEqual(ranked(), expected)
        self.established_idle(first=20, goals=True)
        status, envelope = self.poll(50, goals=True)
        self.assertEqual(status, "accepted")
        members = json.loads(self.history(envelope)["members"])
        self.assertEqual({(row["kind"], row["key"]) for row in members}, expected)
        self.assertIn("(Scheduled Advance)", fixture.provider.accepted[envelope]["summary"])
        with closing(fixture.service.connect()) as db:
            self.assertIsNone(goal_receipt(db, fixture.owner, explore))
            history = goal_wakes.listing(db, "T", fixture.owner, before=None, limit=10, principal=fixture.owner)["items"]
            self.assertEqual(next(item["reason"] for item in history if item["id"].startswith(advance)), "goal_advance")

    def test_typed_due_runs_share_the_mixed_envelope_and_keep_exact_receipts(self):
        self.start_goal_wake_day()
        fixture, board = self.fixture, self.fixture.board
        goal, review, explore = self.save_due_goal()
        ready = fixture.create()
        with closing(fixture.service.connect()) as db, write(db):
            outcomes.migrate(db, "T", outcomes.migration_plan(db, "T")["digest"])
            db.execute("UPDATE goal_outcomes SET title = 'Typed goal outcome' WHERE goal_id = 'G-1'")

        for action, anchor, cutoff in (("advance", 10, None), ("review", 3600, 20)):
            fixture.service.call(board.client, "/api/v1/goals/G-1/schedules", method="POST", json={
                "action": action, "state": "active", "cadence": "interval", "time_zone": "UTC",
                "cadence_hours": 1, "anchor_at": self.stamp(anchor),
                **({"stop_after": self.stamp(cutoff)} if cutoff else {}),
            })
        fixture.now = self.origin + 20
        with closing(fixture.service.connect()) as db, write(db):
            issued = outcomes.record_due(db, self.stamp(20), recorded_at=self.stamp(20), project="T")
        advance, final = (next(item["key"] for item in issued if item["key"].startswith(prefix))
                          for prefix in ("advance:", "final-review:"))

        signed = board.invoke("my-next", {})
        self.assertEqual(signed["work"]["key"], ready["task"])
        self.assertEqual([run["key"] for run in signed["goal_runs"]], [final, advance])
        self.assertEqual([row["occurrence_key"] for row in signed["ranked_items"] if "occurrence_key" in row],
                         [review, final, explore, advance])
        self.assertEqual([item["key"] for item in board.invoke("my-goal-occurrences", {})["items"]], [explore, review])
        notifications = fixture.service.call(board.client, "/api/v1/notifications/work").json
        self.assertEqual(notifications["goal_runs"], signed["goal_runs"])
        text = shared_next(board, managed.BOARD, {}, {"name": managed.RECIPIENT})
        self.assertIn(f"{advance} · Signed action start-goal-run", text)

        self.established_idle(first=20, goals=True)
        status, envelope = self.poll(50, goals=True)
        self.assertEqual(status, "accepted")
        self.assertEqual([(member["kind"], member["key"]) for member in json.loads(self.history(envelope)["members"])], [
            ("ready", f"ready:{ready['event']}"), ("goal_review", review), ("goal_review", final),
            ("goal_explore", explore), ("goal_advance", advance),
        ])
        summary = fixture.provider.accepted[envelope]["summary"]
        self.assertIn(f"{goal} — Typed goal outcome", summary)
        self.assertIn(", and more.", summary)
        self.assertNotIn(final, summary)
        self.assertEqual(self.poll(60, goals=True), ("idle", None))

        args = {"goal_id": "G-1", "key": advance}
        board.invoke("start-goal-run", args, write=True)
        self.assertIn(f"{advance} · Signed action complete-goal-run", shared_next(
            board, managed.BOARD, {}, {"name": managed.RECIPIENT},
        ))
        completed = board.invoke("complete-goal-run", {**args, "note": "Verified typed run."}, write=True)
        with closing(fixture.service.connect()) as db:
            self.assertEqual([goal_receipt(db, fixture.owner, key)["acceptance"] for key in (review, final, explore, advance)],
                             ["accepted"] * 4)
            query = {"before": None, "limit": 10, "principal": fixture.owner}
            history = goal_wakes.listing(db, "T", fixture.owner, **query)["items"]
            self.assertEqual(next(item["goal_outcome"]["id"] for item in history if item["id"].startswith(advance)),
                             completed["event_id"])
            self.assertEqual(next(item["reason"] for item in history if item["id"].startswith(final)), "goal_review")
            batch = wake_members.listing(db, "T", fixture.owner, **query)["items"]
            self.assertEqual(next(item["disposition_event_id"] for item in batch if item["cue_key"] == advance),
                             completed["event_id"])
        outcome = board.invoke("goal-outcome", {"goal_id": "G-1"})
        finished = next(run for run in outcome["runs"] if run["key"] == advance)
        self.assertEqual((finished["delivered_at"], finished["completed_event_id"]), (None, completed["event_id"]))

    def test_owned_work_and_due_goals_share_one_ranked_wake(self):
        self.start_goal_wake_day()
        fixture = self.fixture
        board = fixture.board
        ready = board.invoke("create-task", {
            "title": "Check the new sample", "step": "Inspect the sample.",
        }, write=True)["receipt"].split()[0]
        ready_event = fixture.service.task_event(board.client, ready)["event"]
        running = board.invoke("create-task", {
            "title": "Finish the active sample", "step": "Inspect the sample.",
        }, write=True)["receipt"].split()[0]
        board.invoke("advance-task", {"id": running, "transition": "start", "note": "Check the fixture."}, write=True)
        running_event = fixture.service.task_event(board.client, running)["event"]
        goal, review, explore = self.save_due_goal()

        self.age_stalled_fixture()
        self.established_idle(goals=True)
        status, envelope = self.poll(30, goals=True)
        self.assertEqual(status, "accepted")
        members = json.loads(self.history(envelope)["members"])
        self.assertEqual([(member["kind"], member["ticket"], member["key"]) for member in members], [
            ("ready", ready, f"ready:{ready_event}"),
            ("in_progress", running, f"in_progress:{running_event}"),
            ("goal_review", goal, review),
            ("goal_explore", goal, explore),
        ])
        summary = fixture.provider.accepted[envelope]["summary"]
        self.assertTrue(summary.startswith("Taskboard notification · T · 4 items."))
        self.assertIn(", and more.", summary)
        labels = ("Check the new sample", "Finish the active sample", "Improve fixture handoffs")
        self.assertEqual([summary.count(label) for label in labels], [1, 1, 1])
        self.assertEqual([summary.index(label) for label in labels], sorted(map(summary.index, labels)))

        signed = board.invoke("my-next", {"scope": "all"})
        self.assertEqual((signed["work"]["kind"], signed["work"]["key"]), ("ready", ready))
        self.assertEqual([(item["kind"], item["key"], item.get("occurrence_key"))
                          for item in signed["ranked_items"]], [
            ("ready", ready, None), ("in_progress", running, None),
            ("goal_review", goal, review), ("goal_explore", goal, explore),
        ])
        url = managed.test_tasks_service.ORIGIN + managed.test_tasks_service.BASE
        output = shared_next(board, url, {"scope": "all"}, {"name": fixture.owner})
        self.assertIn("Also actionable", output)
        self.assertLess(output.index("Check the new sample"), output.index(review))
        self.assertLess(output.index(review), output.index(explore))
        reference = f"{envelope}:000000"
        self.assertIn(f"--wake-member {reference}", summary)
        offer = board.invoke("open-ready-wake", {"wake_member": reference}, write=True)
        self.assertEqual((offer["work"]["key"], offer["source_event_id"]), (ready, ready_event))
        started = board.invoke("advance-task", {
            "id": ready, "transition": "start", "note": "Take the exact Ready offer.", "wake_member": reference,
        }, write=True)
        self.assertEqual(started["start_event_id"], fixture.service.task_event(board.client, ready)["event"])
        board.invoke("complete-goal-occurrence", {
            "id": goal, "occurrence_key": review, "note": "Record the separate signed Review.",
            "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        }, write=True)
        remaining = board.invoke("my-goal-occurrences", {})["items"]
        self.assertEqual([item["key"] for item in remaining], [explore])

    def test_accepted_shared_ready_does_not_suppress_newly_due_goals(self):
        self.start_goal_wake_day()
        fixture = self.fixture
        board = fixture.board
        fixture.service.cli("register-project", managed.PROJECT, "Fixture board", "--dri", fixture.owner)
        ticket = fixture.create()["task"]
        board.invoke("change-ownership", {
            "id": ticket, "action": "unassign", "reason": "Leave the work in the shared project queue.",
        }, write=True)
        shared_event = fixture.service.task_event(board.client, ticket)["event"]
        self.established_idle(goals=True)
        status, first = self.poll(30, goals=True)
        self.assertEqual(status, "accepted")
        shared, = json.loads(self.history(first)["members"])
        self.assertEqual((shared["kind"], shared["ticket"], shared["key"]),
                         ("shared_ready", ticket, f"shared_ready:{shared_event}"))

        goal, review, explore = self.save_due_goal()
        self.restart()
        self.established_idle(first=40, goals=True)
        status, second = self.poll(70, goals=True)
        self.assertEqual(status, "accepted")
        members = json.loads(self.history(second)["members"])
        self.assertEqual([(member["kind"], member["ticket"], member["key"]) for member in members], [
            ("goal_review", goal, review),
            ("goal_explore", goal, explore),
        ])
        self.assertNotIn(ticket, fixture.provider.accepted[second]["summary"])
        self.assertEqual(board.invoke("task", {"id": ticket})["task"]["dri"], "")
        self.restart()
        self.assertEqual(self.poll(80, goals=True), ("idle", None))
        self.assertEqual(len(self.wire), 2)

    def test_rank_keeps_the_active_dated_goal_recommended_in_the_app(self):
        self.start_goal_wake_day()
        fixture = self.fixture
        board = fixture.board
        fixture.service.cli("register-project", managed.PROJECT, "Fixture board", "--dri", fixture.owner)
        board.invoke("save-goal", {
            "kind": "dated", "summary": "Finish the active dated goal", "deadline": "2030-04-10",
        }, write=True)
        active = "T-1"
        board.invoke("advance-task", {"id": active, "transition": "start", "note": "Continue the check."}, write=True)
        shared = fixture.create()["task"]
        board.invoke("change-ownership", {
            "id": shared, "action": "unassign", "reason": "Keep it in the project queue.",
        }, write=True)
        goal, review, explore = self.save_due_goal()

        signed = board.invoke("my-next", {"scope": "all"})
        self.assertEqual((signed["work"]["kind"], signed["work"]["key"]), ("in_progress", active))
        ranked = [(item["kind"], item["key"], item.get("occurrence_key")) for item in signed["ranked_items"]]
        self.assertEqual(ranked[:2], [("in_progress", active, None), ("shared_ready", shared, None)])
        self.assertIn(("goal_review", goal, review), ranked)
        self.assertIn(("goal_explore", goal, explore), ranked)

        self.age_stalled_fixture()
        self.established_idle(goals=True)
        status, envelope = self.poll(30, goals=True)
        self.assertEqual(status, "accepted")
        members = json.loads(self.history(envelope)["members"])
        self.assertEqual([
            (member["kind"], member["ticket"], member["key"] if member["kind"].startswith("goal_") else None)
            for member in members
        ], ranked)
        summary = fixture.provider.accepted[envelope]["summary"]
        self.assertLess(summary.index(active), summary.index(shared))

    def test_due_review_leads_its_stalled_standing_continuation_and_explore(self):
        self.origin = datetime(2030, 4, 1, 16, tzinfo=timezone.utc).timestamp()
        self.restart()
        fixture = self.fixture
        board = fixture.board
        with patch("tasks_core.timestamp", return_value=self.stamp(0)):
            board.invoke("set-wake-subscription", {
                "project": managed.PROJECT, "event_type": GOAL_OCCURRENCES, "enabled": "true",
            }, write=True)
            board.invoke("save-goal", {
                "kind": "standing", "summary": "Verify fictional goal progress", "keep_exploring": True,
            }, write=True)
            board.invoke("set-goal-review-time", {"id": "T-1", "time": "09:00"}, write=True)
            board.invoke("advance-task", {
                "id": "T-1", "transition": "start", "note": "Continue the fixture.",
            }, write=True)
            event = fixture.service.task_event(board.client, "T-1")["event"]

        self.age_stalled_fixture()
        self.established_idle(goals=True)
        status, key = self.poll(30, goals=True)
        self.assertEqual(status, "accepted")
        review, explore = "review:T-1:2030-04-01", "explore:T-1:2030-04-01"
        members = json.loads(self.history(key)["members"])
        self.assertEqual([(item["kind"], item["ticket"], item["key"]) for item in members], [
            ("goal_review", "T-1", review),
            ("in_progress", "T-1", f"in_progress:{event}"),
            ("goal_explore", "T-1", explore),
        ])
        with closing(fixture.service.connect()) as db:
            self.assertEqual([goal_receipt(db, fixture.owner, cue)["acceptance"] for cue in (review, explore)],
                             ["accepted", "accepted"])

        with patch("tasks_core.timestamp", return_value=self.stamp(40)):
            board.invoke("acknowledge-stalled-cue", {"id": "T-1", "event": str(event)}, write=True)
            signed = board.invoke("my-inbox-wake", {"scope": "all", "include_occurrences": "true"})
            self.assertEqual([cue["key"] for cue in signed["goal_candidates"]], [review, explore])
        self.restart()
        self.assertEqual(self.poll(40, goals=True), ("idle", None))
        self.assertEqual(len(self.wire), 1)

    def test_due_review_precedes_a_separate_keep_exploring_continuation(self):
        self.start_goal_wake_day()
        fixture = self.fixture
        board = fixture.board
        board.invoke("save-goal", {"kind": "standing", "summary": "Explore the running sample",
                                   "keep_exploring": True, "stopping_criterion": "Verify two samples."}, write=True)
        board.invoke("advance-task", {"id": "T-1", "transition": "start", "note": "Check the sample."}, write=True)
        board.invoke("save-goal", {"kind": "dated", "summary": "Review delivery results",
                                   "deadline": "2030-04-10"}, write=True)
        board.invoke("set-goal-review-time", {"id": "T-2", "time": "09:00"}, write=True)
        self.age_stalled_fixture()
        self.established_idle(goals=True)
        status, envelope = self.poll(30, goals=True)
        self.assertEqual(status, "accepted")
        members = json.loads(self.history(envelope)["members"])
        self.assertEqual([(item["kind"], item["ticket"]) for item in members[:2]], [
            ("goal_review", "T-2"), ("in_progress", "T-1"),
        ])
        signed = board.invoke("my-next", {"scope": "all"})
        self.assertEqual((signed["work"]["kind"], signed["work"]["key"]), ("goal_review", "T-2"))
        self.assertEqual([(item["kind"], item["key"]) for item in signed["ranked_items"]], [
            (item["kind"], item["ticket"]) for item in members
        ])
        summary = fixture.provider.accepted[envelope]["summary"]
        self.assertLess(summary.index("Review delivery results"), summary.index("Explore the running sample"))

    def test_stalled_ordinary_work_leads_keep_exploring_goal_in_pickup_and_app(self):
        fixture = self.fixture
        board = fixture.board
        ordinary = fixture.create()["task"]
        board.invoke("advance-task", {"id": ordinary, "transition": "start", "note": "Read the sample."}, write=True)
        board.invoke("save-goal", {"kind": "standing", "summary": "Explore next topics", "keep_exploring": True},
                     write=True)
        goal = "T-2"
        board.invoke("advance-task", {"id": goal, "transition": "start", "note": "Check the next topic."}, write=True)

        self.age_stalled_fixture()
        self.established_idle()
        status, key = self.poll(30)
        self.assertEqual(status, "accepted")
        signed_work = [board.invoke("my-next", query)["work"]["key"] for query in (
            {"scope": "all"}, {"scope": "all", "for_wake": "true"},
        )]
        self.assertEqual(signed_work, [ordinary, ordinary])
        signed = board.invoke("my-inbox-wake", {"scope": "all", "include_occurrences": "true"})
        self.assertEqual(signed["work"]["key"], ordinary)
        self.assertEqual([(item["kind"], item["ticket"]) for item in json.loads(self.history(key)["members"])],
                         [("in_progress", ordinary), ("in_progress", goal)])
        summary = fixture.provider.accepted[key]["summary"]
        self.assertLess(summary.index(ordinary), summary.index(goal))
        self.assertEqual(signed["stalled_context"], {"tickets": [goal, ordinary], "more": False})
        self.assertIn(f"Stalled In progress: {goal}, {ordinary}.", summary)
        self.assertEqual(self.poll(40), ("idle", None))

        self.set_routine_explore_pause(True)
        self.assertEqual(board.invoke("my-inbox-wake", {})["stalled_context"],
                         {"tickets": [ordinary], "more": False})

    def test_signed_wake_member_history_distinguishes_delivery_and_acknowledgment(self):
        fixture = self.fixture
        board = fixture.board
        ordinary = fixture.create()["task"]
        board.invoke("advance-task", {"id": ordinary, "transition": "start", "note": "Read the sample."}, write=True)
        event = fixture.service.task_event(board.client, ordinary)["event"]
        self.age_stalled_fixture()
        self.established_idle()
        status, key = self.poll(30)
        self.assertEqual(status, "accepted")
        endpoint = "/api/v1/notifications/wake-members"
        query = {"project": "T", "recipient": fixture.owner, "limit": 1}
        first, = fixture.service.call(board.client, endpoint, query_string=query).json["items"]
        self.assertEqual((first["acceptance"], first["ticket"], first["source_event_id"], first["receipt_ref"]),
                         ("accepted", ordinary, event, key))
        self.assertEqual(first["presence_gate"], "idle")
        self.assertEqual(datetime.fromisoformat(first["presence_observed_at"]),
                         datetime.fromtimestamp(self.origin + 30, timezone.utc))
        self.assertIsNone(first["disposition_at"])
        with patch("tasks_core.timestamp", return_value=self.stamp(40)):
            board.invoke("acknowledge-stalled-cue", {"id": ordinary, "event": str(event)}, write=True)
        after, = fixture.service.call(board.client, endpoint, query_string=query).json["items"]
        self.assertEqual(after["disposition_at"], self.stamp(40))
        self.assertAlmostEqual(datetime.fromisoformat(after["accepted_at"]).timestamp(), self.origin + 30, delta=1e-6)
        self.assertEqual(after["id"], first["id"])
        older = fixture.service.call(board.client, endpoint,
                                     query_string={**query, "before": json.dumps(after["sort_key"])}).json
        self.assertEqual(older, {"items": [], "next_cursor": None})

        from tasks_wake_members import import_confirmed

        with closing(fixture.service.connect()) as db, locked_state(fixture.state, fixture.ledger) as state:
            # A stock rollback can settle an already accepted envelope without reading the added journal fields.
            with write(db):
                db.execute("UPDATE inbox_wake_members SET presence_gate = NULL, presence_observed_at = NULL")
            self.assertEqual(import_confirmed(db, state, fixture.scope, key), (1, True))
            self.assertEqual(import_confirmed(db, state, fixture.scope, key), (1, False))
            restored, = fixture.service.call(board.client, endpoint, query_string=query).json["items"]
            self.assertEqual(restored, after)
            with write(db):
                db.execute("DELETE FROM inbox_wake_members")
            self.assertEqual(import_confirmed(db, state, fixture.scope, key), (1, True))
            self.assertEqual(import_confirmed(db, state, fixture.scope, key), (1, False))
            with self.assertRaisesRegex(ValueError, "original sender journal"):
                import_confirmed(db, state, fixture.scope, "taskboard-inbox-" + "0" * 64)
        restored, = fixture.service.call(board.client, endpoint, query_string=query).json["items"]
        self.assertEqual(restored, after)

        for retry in (True, False):
            with closing(fixture.service.connect()) as db, write(db):
                db.execute("DELETE FROM inbox_wake_stalled_dispositions")
            with patch("tasks_core.timestamp", return_value=self.stamp(60 if retry else 90)):
                if retry:
                    second_event = event
                else:
                    board.invoke("advance-task", {
                        "id": ordinary, "transition": "update", "note": "Continue checking.",
                    }, write=True)
                    second_event = fixture.service.task_event(board.client, ordinary)["event"]
                    self.assertNotEqual(second_event, event)
                board.invoke("acknowledge-stalled-cue", {"id": ordinary, "event": str(second_event)}, write=True)
            verified, = fixture.service.call(board.client, endpoint, query_string=query).json["items"]
            self.assertEqual(verified, after)

    def test_two_interval_reviews_get_separate_app_and_signed_outcome_receipts(self):
        self.origin = datetime(2030, 4, 1, 16, tzinfo=timezone.utc).timestamp()
        self.restart()
        fixture = self.fixture
        with patch("tasks_core.timestamp", return_value=self.stamp(0)):
            fixture.board.invoke("set-wake-subscription", {
                "project": managed.PROJECT, "event_type": GOAL_OCCURRENCES, "enabled": "true",
            }, write=True)
            fixture.board.invoke("save-goal", {"kind": "standing", "summary": "Check interval reviews."}, write=True)
            fixture.board.invoke("ticket-recurrence", {
                "id": "T-1", "change": "enable", "cadence_hours": 6, "next_at": self.stamp(0),
            }, write=True)

        envelopes, outcomes = [], []
        for offset in (0, 6 * 3600):
            self.established_idle(offset, goals=True)
            status, envelope = self.poll(offset + 30, goals=True)
            self.assertEqual(status, "accepted")
            envelopes.append(envelope)
            members = json.loads(self.history(envelope)["members"])
            review, = [item["key"] for item in members if item["kind"] == "goal_review"]
            self.assertEqual(review, f"review:T-1:{self.stamp(offset)}")
            with patch("tasks_core.timestamp", return_value=self.stamp(offset + 40)):
                for member in members:
                    receipt = fixture.board.invoke("complete-goal-occurrence", {
                        "id": member["ticket"], "occurrence_key": member["key"], "note": "Verified the signed slot.",
                        **({"force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path."} if member["kind"] == "goal_review" else {}),
                    }, write=True)
                    if member["kind"] == "goal_review":
                        outcomes.append(receipt["event_id"])
        self.assertEqual(len(set(envelopes)), 2)
        self.assertEqual(len(set(outcomes)), 2)

    def test_interval_review_paused_between_app_acceptance_and_batch_settlement(self):
        self.assert_late_interval_review_receipt(accepted_offset=30, pause_offset=30, missed=False)

    def test_expired_interval_review_paused_before_batch_settlement(self):
        self.assert_late_interval_review_receipt(accepted_offset=3599, pause_offset=3600, missed=True)

    def assert_late_interval_review_receipt(self, *, accepted_offset, pause_offset, missed):
        self.start_goal_wake_day()
        fixture = self.fixture
        board = fixture.board
        ticket = "T-1"
        due = self.stamp(0)
        key = f"review:{ticket}:{due}"
        board.invoke("save-goal", {"kind": "standing", "summary": "Check delayed Review delivery."}, write=True)

        def schedule(change, **fields):
            board.invoke("ticket-recurrence", {"id": ticket, "change": change, **fields}, write=True)

        schedule("enable", cadence_hours=1, next_at=due)
        self.established_idle(accepted_offset - 30, goals=True)
        provider = fixture.provider

        def accept_then_pause(request):
            response = provider(request)
            if request.full_url.endswith("/agent-events"):
                self.assertTrue(provider.accepted)
                with closing(fixture.service.connect()) as db:
                    self.assertIsNone(goal_receipt(db, fixture.owner, key))
                with patch("tasks_core.timestamp", return_value=self.stamp(pause_offset)):
                    schedule("pause")
            return response

        with patch.object(fixture, "provider", accept_then_pause):
            status, _ = self.poll(accepted_offset, goals=True)
        self.assertEqual(status, "accepted")
        accepted_at = self.stamp(accepted_offset)
        with closing(fixture.service.connect()) as db:
            receipt = goal_receipt(db, fixture.owner, key)
            self.assertEqual((receipt["acceptance"], receipt["observed_at"]), ("accepted", accepted_at))
        with patch("tasks_core.timestamp", return_value=self.stamp(pause_offset)):
            paused_history = board.invoke("goal-reviews", {"ticket": ticket})["items"]
            self.assertEqual([(row["key"], row["state"]) for row in paused_history],
                             [(key, "missed")] if missed else [])
            if missed:
                row, = paused_history
                self.assertEqual((row["due_at"], row["app_accepted_at"]), (due, accepted_at))
                self.assertIsNone(row["completed_at"])
                self.assertIsNone(row["missed_at"])
        with patch("tasks_core.timestamp", return_value=self.stamp(4 * 3600)):
            schedule("enable", cadence_hours=1, next_at=self.stamp(4 * 3600))
            items = board.invoke("my-goal-occurrences", {})["items"]
            self.assertEqual([item["due_at"] for item in items if item["kind"] == "review"], [self.stamp(4 * 3600)])
            self.assertEqual(board.invoke("goal-reviews", {"ticket": ticket})["items"], paused_history)

    def test_completed_interval_review_does_not_offer_its_goal_deadline(self):
        self.start_goal_wake_day()
        board = self.fixture.board
        ticket = "T-1"
        initial = f"review:{ticket}:{self.stamp(0)}"
        next_slot = self.stamp(6 * 3600)
        upcoming = f"review:{ticket}:{next_slot}"
        with patch("tasks_core.timestamp", return_value=self.stamp(-60)):
            board.invoke("save-goal", {
                "kind": "dated", "summary": "Check the deadline date.", "deadline": "2030-04-01",
            }, write=True)
            board.invoke("ticket-recurrence", {
                "id": ticket, "change": "enable", "cadence_hours": 6, "next_at": self.stamp(0),
            }, write=True)

        def assert_reviews(expected):
            occurrences = board.invoke("my-goal-occurrences", {})["items"]
            ranked = board.invoke("my-next", {})["ranked_items"]
            self.assertEqual([item["key"] for item in occurrences if item["kind"] == "review"], expected)
            self.assertEqual([item["occurrence_key"] for item in ranked if item["kind"] == "goal_review"], expected)

        self.established_idle(goals=True)
        status, envelope = self.poll(30, goals=True)
        self.assertEqual(status, "accepted")
        members = json.loads(self.history(envelope)["members"])
        self.assertEqual([item["key"] for item in members if item["kind"] == "goal_review"], [initial])
        completion = {"id": ticket, "occurrence_key": initial, "note": "Verified the current interval.",
                      "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path."}
        with patch("tasks_core.timestamp", return_value=self.stamp(40)):
            assert_reviews([initial])
            receipt = board.invoke("complete-goal-occurrence", completion, write=True)
            self.assertEqual(board.invoke("complete-goal-occurrence", completion, write=True), receipt)
            assert_reviews([])
            legacy = board.invoke("my-goal-cues", {})["cues"]
            self.assertEqual(legacy, [])
            goal = board.invoke("task", {"id": ticket})["goal"]
            self.assertEqual(goal["deadline"], "2030-04-01")
            self.assertEqual(goal["review_schedule"]["next_at"], next_slot)

        self.poll(60, goals=True)
        self.assertEqual(len(self.wire), 1)
        with patch("tasks_core.timestamp", return_value=next_slot):
            assert_reviews([upcoming])
            board.invoke("ticket-recurrence", {"id": ticket, "change": "pause"}, write=True)
            assert_reviews([])

    def test_board_wide_rechecks_private_preview_before_transport(self):
        fixture = self.fixture
        fixture.scope = replace(fixture.scope, board_wide=True)
        fixture.service.call(fixture.board.client, f"/api/v1/agent-delivery/{fixture.owner}", method="PUT",
                             json={"mechanism": "raft_app", "revision": 0})
        fixture.service.cli("register-project", "LAB", "Fixture project", "--dri", fixture.owner)
        ticket = fixture.create("LAB")["task"]

        def restrict_project():
            with closing(fixture.service.connect()) as db, write(db):
                mark_private(db, "LAB", (fixture.owner,))

        fixture.provider.on_exchange = restrict_project
        for offset in (0, 10, 20):
            self.assertEqual(self.poll(offset, enrollment_revision=1), ("awaiting_idle", None))
        self.assertEqual(self.poll(30, enrollment_revision=1), ("waiting", None))
        self.assertEqual(self.wire, [])
        self.assertIn(ticket, json.loads(self.journal()["document"])["summary"])
        self.assertEqual(self.poll(40, enrollment_revision=1)[0], "batch_superseded")
        outcome, key = self.poll(50, enrollment_revision=1)
        self.assertEqual(outcome, "accepted")
        summary = fixture.provider.accepted[key]["summary"]
        self.assertIn("Do not end your turn until Inbox is fully drained of actionable work.", summary)
        self.assertNotIn(ticket, summary)
        self.assertEqual(len(self.wire), 1)
        endpoint = "/api/v1/notifications/wake-members"
        private, = fixture.service.call(fixture.board.client, endpoint, query_string={"project": "LAB"}).json["items"]
        self.assertEqual((private["ticket"], private["receipt_ref"]), (ticket, key))
        quinn, _ = fixture.service.login(fixture.service.app(portal_reader=True), "Quinn")
        self.assertEqual(fixture.service.call(quinn, endpoint).json["items"], [])

    def test_board_wide_retries_frozen_private_summary_from_previous_release(self):
        fixture = self.fixture
        fixture.scope = replace(fixture.scope, board_wide=True)
        fixture.service.call(fixture.board.client, f"/api/v1/agent-delivery/{fixture.owner}", method="PUT",
                             json={"mechanism": "raft_app", "revision": 0})
        fixture.service.cli("register-project", "LAB", "Fixture project", "--dri", fixture.owner)
        fixture.create("LAB")
        with closing(fixture.service.connect()) as db, write(db):
            mark_private(db, "LAB", (fixture.owner,))
        accept = fixture.provider.on_event

        def lose_reply(_):
            raise OSError("Drop the first fixture send.")

        fixture.provider.on_event = lose_reply
        for offset in (0, 10, 20):
            self.assertEqual(self.poll(offset, enrollment_revision=1), ("awaiting_idle", None))
        old = "Open your signed Taskboard Inbox for the next actionable item."
        with patch("taskboard_server.inbox_batch._PRIVATE_SUMMARY", old):
            status, key = self.poll(30, enrollment_revision=1)
        self.assertEqual(status, "retry")
        original = self.journal()["document"]
        self.assertEqual(json.loads(original)["summary"], old)
        fixture.provider.on_event = accept
        for offset in (40, 50, 60):
            self.assertEqual(self.poll(offset, enrollment_revision=1), ("awaiting_idle", None))
        self.assertEqual(self.poll(70, enrollment_revision=1), ("accepted", key))
        self.assertEqual(self.wire, [original, original])

    def test_diagnostic_private_stalled_summary_survives_the_option_being_cleared(self):
        fixture = self.fixture
        fixture.scope = replace(fixture.scope, board_wide=True)
        fixture.service.call(fixture.board.client, f"/api/v1/agent-delivery/{fixture.owner}", method="PUT",
                             json={"mechanism": "raft_app", "revision": 0})
        fixture.service.cli("register-project", "LAB", "Private fixture", "--dri", fixture.owner)
        with closing(fixture.service.connect()) as db, write(db):
            mark_private(db, "LAB", (fixture.owner,))
        stalled = fixture.create("LAB")["task"]
        fixture.board.invoke("advance-task", {"id": stalled, "transition": "start", "note": "Start."}, write=True)
        ready = fixture.create("LAB")
        self.age_stalled_fixture()
        accept = fixture.provider.on_event

        def lose_reply(document):
            accept(document)
            raise OSError("Fixture lost the accepted reply.")

        fixture.provider.on_event = lose_reply
        status, key = self.poll(30, enrollment_revision=1, app_delivery="inbox", legacy_private_stalled=True)
        self.assertEqual(status, "retry")
        original = self.journal()
        summary = json.loads(original["document"])["summary"]
        self.assertTrue(summary.endswith(
            "Stalled In progress: see signed Inbox. Resume or Park with a reason and revisit."
        ))
        self.assertNotIn(stalled, summary)
        self.assertNotIn(ready["task"], summary)

        fixture.provider.on_event = accept
        self.restart()
        self.assertEqual(self.poll(90, enrollment_revision=1, app_delivery="inbox"), ("accepted", key))
        self.assertEqual(self.wire, [original["document"]] * 2)
        self.assertEqual(len(fixture.provider.accepted), 1)
        self.assertEqual(self.history(key)["members"], original["members"])
        self.assertIn((ready["event"], "accepted"), fixture.outcomes())

    def test_board_wide_never_retries_submitted_detail_after_privacy_changes(self):
        fixture = self.fixture
        fixture.scope = replace(fixture.scope, board_wide=True)
        fixture.service.call(fixture.board.client, f"/api/v1/agent-delivery/{fixture.owner}", method="PUT",
                             json={"mechanism": "raft_app", "revision": 0})
        fixture.service.cli("register-project", "LAB", "Fixture project", "--dri", fixture.owner)
        ticket = fixture.create("LAB")["task"]

        def lose_reply(document):
            fixture.provider.accept(document)
            raise OSError("Lost fixture reply.")

        fixture.provider.on_event = lose_reply
        for offset in (0, 10, 20):
            self.assertEqual(self.poll(offset, enrollment_revision=1), ("awaiting_idle", None))
        outcome, key = self.poll(30, enrollment_revision=1)
        self.assertEqual(outcome, "retry")
        self.assertIn(ticket, fixture.provider.accepted[key]["summary"])
        with closing(fixture.service.connect()) as db, write(db):
            mark_private(db, "LAB", (fixture.owner,))
        self.assertEqual(self.poll(40, enrollment_revision=1), ("batch_superseded", key))
        self.assertEqual(self.history(key)["acceptance"], "unknown")
        self.assertEqual(self.poll(50, enrollment_revision=1), ("idle", None))
        self.assertEqual(len(self.wire), 1)

    def test_board_wide_retains_accepted_members_from_each_original_journal(self):
        fixture = self.fixture
        primary_path, primary_scope = fixture.state, fixture.scope
        fixture.enroll_tinyllm()
        fixture.state = primary_path.with_name("retiring-tinyllm.sqlite")
        fixture.baseline(sampled=True)
        ticket = fixture.create(managed.TINYLLM)["task"]
        fixture.board.invoke("advance-task", {"id": ticket, "transition": "start", "note": "Read the sample."}, write=True)
        self.age_stalled_fixture()
        self.established_idle()
        outcome, old_key = self.poll(30)
        self.assertEqual(outcome, "accepted")
        retiring = fixture.state
        fixture.state = primary_path
        fixture.scope = replace(primary_scope, board_wide=True)
        compatible = Enrollment(fixture.identity.subject, managed.PROJECT, primary_path, "fixture-client", None,
                                False, True, True)
        fixture.service.call(fixture.board.client, f"/api/v1/agent-delivery/{fixture.owner}", method="PUT",
                             json={"mechanism": "raft_app", "revision": 0})
        self.restart()
        with closing(fixture.service.connect()) as db, locked_state(primary_path, fixture.ledger) as state:
            sender = ManagedReadySender(db, state, fixture.scope, self.grant, idle_gate=self.gate, sampled=True,
                                        inbox_batches=True, enrollment_revision=1)
            saved = state.execute("SELECT * FROM sender").fetchone()
            self.assertIsNotNone(sender.inbox_batch)
            with self.assertRaisesRegex(ValueError, "every retiring project journal"):
                _join_board_wide(db, state, compatible, saved, fixture.ledger)
            wrong = replace(compatible, retiring=((managed.TINYLLM, primary_path.with_name("absent.sqlite")),))
            with self.assertRaises(FileNotFoundError):
                _join_board_wide(db, state, wrong, saved, fixture.ledger)
            self.assertFalse(has_table(state, "board_wide_handover"))
            paired = replace(compatible, retiring=((managed.TINYLLM, retiring),))
            _join_board_wide(db, state, paired, saved, fixture.ledger)
            self.assertEqual({row[0] for row in state.execute("SELECT project FROM board_wide_handover")},
                             {managed.PROJECT, managed.TINYLLM})
        self.assertEqual(self.history(old_key)["acceptance"], "accepted")
        for offset in (40, 50, 60, 70):
            self.assertEqual(self.poll(offset, enrollment_revision=1), ("idle", None))
        self.assertEqual(len(self.wire), 1)

    def test_out_of_scope_leading_work_blocks_the_batch(self):
        fixture = self.fixture
        fixture.create()
        fixture.service.cli("register-project", "OTHER", "Fixture outside project", "--dri", fixture.owner)
        leading = fixture.create("OTHER")
        fixture.board.invoke("set-priority", {"id": leading["task"], "priority": "high"}, write=True)
        for offset in (0, 10, 20, 30):
            self.assertEqual(self.poll(offset), ("idle", None))
        self.assertEqual(fixture.calls(), [])

    def test_changed_signed_choice_during_grant_exchange_never_posts_the_old_batch(self):
        first, second = self.fixture.create(), self.fixture.create()
        self.established_idle()
        fixture = self.fixture

        def take_first():
            fixture.board.invoke("advance-task", {
                "id": first["task"], "transition": "start", "note": "Take the exact signed work.",
            }, write=True)

        fixture.provider.on_exchange = take_first
        self.assertEqual(self.poll(30), ("waiting", None))
        self.assertEqual(self.wire, [])
        self.assertEqual(self.journal()["submitted"], 0)
        self.assertEqual(self.poll(40)[0], "batch_superseded")
        self.assertEqual(fixture.outcomes(), [(first["event"], "pending"), (second["event"], "pending")])

    def watched_pull(self):
        from test_tasks_github_conflicts import link_ticket
        f = self.fixture
        author, _ = f.service.login(f.service.app(portal_reader=True), "Blake")
        self.pull_author = author
        ticket = link_ticket(f.service, author, "T")
        subscription = {"project": "T", "event_type": f"pull-conflict:{ticket}", "enabled": "true"}
        f.service.action(f.board.client, "set-wake-subscription", subscription, status=400)
        f.board.invoke("watch-task", {"id": ticket}, write=True)
        return ticket, subscription

    def observe_pull(self, mergeable, *, enabled=True):
        import test_tasks_github_conflicts as gh
        calls = []

        def transport(request):
            calls.append(request.full_url)
            if request.full_url == gh.METADATA:
                return 200, {}, {"state": "open", "merged": False, "mergeable": mergeable,
                                 "base": {"ref": "main"}, "head": {"sha": gh.HEAD}}
            if "check-runs" in request.full_url:
                return 200, {}, {"check_runs": []}
            return 200, {}, []

        rule = replace(gh.CONFIGURATION["T"][gh.EVENTS], report_conflicts=enabled)
        with closing(self.fixture.service.connect()) as db:
            result = gh.refresh(db, gh.GitHubReader(transport=transport), {"T": {gh.EVENTS: rule}},
                                board_url=service.ORIGIN + service.BASE)
        self.assertEqual(result["errors"], [])
        self.assertEqual(calls, [gh.API + "issues/4/timeline?per_page=20&page=1",
                                 gh.API + "pulls/4/reviews?per_page=20&page=1", gh.METADATA,
                                 gh.API + f"commits/{gh.HEAD}/check-runs?filter=all&per_page=100"])
        return result["activity"]

    def conflict_offer(self):
        return self.fixture.board.invoke("my-next", {
            "project": "T", "timed_ask_rechecks": "true", "feedback_rechecks": "true",
        }).get("ask_recheck")

    def test_watched_conflict_opt_in_and_episode_delivery(self):
        f = self.fixture
        ticket, sub = self.watched_pull()
        for state in (True, False):
            self.assertEqual(self.observe_pull(state, enabled=False), 0)
        self.observe_pull(True)
        self.assertEqual(self.observe_pull(False), 1)
        self.assertIsNone(self.conflict_offer())
        f.board.invoke("set-wake-subscription", sub, write=True)
        self.assertIsNone(self.conflict_offer())
        self.observe_pull(True)
        self.assertEqual(self.observe_pull(False), 1)
        f.board.invoke("set-wake-subscription", sub, write=True)
        first = self.conflict_offer()
        self.assertEqual((first["kind"], first["ticket"]), ("conflict", ticket))
        self.assertIn(f"#event-{first['request_id']}-log", first["source_url"])
        self.established_idle()
        self.assertEqual(self.poll(30)[0], "accepted")
        self.assertIn(f"/activity/events/{first['request_id']}", json.loads(self.wire[0])["summary"])
        for state in (None, False):
            self.assertEqual(self.observe_pull(state), 0)
        self.assertEqual(self.poll(40)[0], "idle")
        f.board.invoke("acknowledge-ask-recheck", {"cue_key": first["cue_key"]}, write=True)
        self.assertIsNone(self.conflict_offer())
        self.observe_pull(True)
        self.observe_pull(False)
        self.assertNotEqual(self.conflict_offer()["cue_key"], first["cue_key"])
        self.restart()
        self.established_idle(50)
        self.assertEqual(self.poll(80)[0], "accepted")
        f.board.invoke("set-wake-subscription", dict(sub, enabled="false"), write=True)
        self.assertIsNone(self.conflict_offer())
        self.observe_pull(True)
        self.observe_pull(False)
        self.assertEqual(self.poll(90)[0], "idle")
        self.assertTrue(f.service.call(f.board.client, f"/api/v1/tasks/{ticket}/watch").json["watching"])
        self.assertEqual(len(self.wire), 2)
        self.assertEqual(len(f.provider.accepted), 2)

    def test_watched_conflict_retry_and_unwatch(self):
        f = self.fixture
        ticket, sub = self.watched_pull()
        f.board.invoke("set-wake-subscription", sub, write=True)
        self.observe_pull(True)
        self.observe_pull(False)
        original = f.provider.on_event

        def lost(document):
            original(document)
            raise TimeoutError("Lost accepted response")

        f.provider.on_event = lost
        self.established_idle()
        status, key = self.poll(30)
        self.assertEqual(status, "retry")
        f.provider.on_event = original
        self.restart()
        self.established_idle(40)
        self.assertEqual(self.poll(70), ("accepted", key))
        self.assertEqual(len(self.wire), 2)
        self.assertEqual(self.wire[0], self.wire[1])
        self.assertEqual(len(f.provider.accepted), 1)
        f.board.invoke("watch-task", {"id": ticket, "watch": "false"}, write=True)
        self.assertIsNone(self.conflict_offer())
        f.board.invoke("watch-task", {"id": ticket}, write=True)
        self.observe_pull(True)
        self.observe_pull(False)
        self.assertIsNone(self.conflict_offer())

    def test_watched_conflict_access_revoked_during_exchange(self):
        f = self.fixture
        ticket, sub = self.watched_pull()
        f.board.invoke("set-wake-subscription", sub, write=True)
        self.observe_pull(True)
        self.observe_pull(False)
        self.established_idle()

        def revoke():
            with closing(f.service.connect()) as db, write(db):
                mark_private(db, "T", [])

        f.provider.on_exchange = revoke
        self.poll(30)
        self.assertEqual(self.wire, [])
        self.assertIsNone(f.board.invoke("my-next", {
            "scope": "all", "timed_ask_rechecks": "true", "feedback_rechecks": "true",
        }).get("ask_recheck"))

    def test_watched_conflict_schedule_and_ready_priority(self):
        from taskboard_server.sender_schedule import ScopeSchedule

        f = self.fixture
        ticket, sub = self.watched_pull()
        code, output, error = f.service.shared_cli(f.board.client, "wake-subscribe", sub["event_type"])
        self.assertEqual((code, error), (0, ""))
        self.assertIn(sub["event_type"], output)
        f.service.action(self.pull_author, "record-activity", {"id": ticket, "note": "Ordinary progress."})
        for state in (True, False):
            self.assertEqual(self.observe_pull(state, enabled=False), 0)
        self.observe_pull(True)
        self.assertIsNone(self.conflict_offer())
        self.assertEqual(self.poll(0), ("idle", None))
        self.assertEqual(self.wire, [])
        now = int(f.now // 60) * 60
        scope = ScopeSchedule(SenderSchedule(10, clock=lambda: now, wall=lambda: now), f.owner)
        with closing(f.service.connect()) as db:
            self.assertTrue(scope.poll(db))
            now += 10
            self.assertFalse(scope.poll(db))
            self.observe_pull(False)
            now += 10
            self.assertTrue(scope.poll(db))
        offer = self.conflict_offer()
        self.assertIn("conflicts with main", offer["question"])
        code, output, error = f.service.shared_cli(f.board.client, "next")
        self.assertEqual((code, error), (0, ""))
        self.assertIn("Watched PR conflict", output)
        self.assertIn(offer["source_url"], output)
        ready = f.create()
        selected = f.board.invoke("my-next", {
            "project": "T", "timed_ask_rechecks": "true", "feedback_rechecks": "true",
        })
        self.assertEqual(selected["work"]["key"], ready["task"])
        self.assertEqual(selected["ranked_items"][0]["key"], ready["task"])
        self.observe_pull(True)
        f.board.invoke("advance-task", {
            "id": ready["task"], "transition": "start", "note": "Take ordinary work.",
        }, write=True)
        self.assertIsNone(self.conflict_offer())

    def test_watched_conflict_quiet_delivery_and_pending_opt_out(self):
        f = self.fixture
        f.scope = replace(f.scope, board_wide=True)
        options = {"enrollment_revision": 0, "app_delivery": "inbox", "recovery_profile": "balanced"}
        ticket, sub = self.watched_pull()
        f.board.invoke("set-wake-subscription", sub, write=True)
        self.observe_pull(True)
        self.observe_pull(False)
        event = self.conflict_offer()["request_id"]
        f.provider.on_event = lambda _: (202, {"status": "queued", "delivery": "inbox"}, {})
        self.assertEqual(self.poll(0, **options)[0], "accepted")
        self.assertEqual(self.poll(10, **options)[0], "idle")
        document, = map(json.loads, self.wire)
        self.assertEqual(document["delivery"], "inbox")
        self.assertIn(ticket, document["summary"])
        self.assertIn(f"/activity/events/{event}", document["summary"])
        self.observe_pull(True)
        self.observe_pull(False)
        f.provider.on_event = Mock(side_effect=TimeoutError("Lost reply"))
        self.assertEqual(self.poll(20, **options)[0], "retry")
        f.board.invoke("set-wake-subscription", dict(sub, enabled="false"), write=True)
        self.assertEqual(self.poll(30, **options)[0], "batch_superseded")
        self.assertEqual(self.poll(40, **options)[0], "idle")
        self.assertEqual(len(self.wire), 2)
