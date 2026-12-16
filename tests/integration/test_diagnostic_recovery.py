"""An unanswered pickup escalation belongs to one investigation and its Ready episodes."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from threading import Barrier
from unittest.mock import patch

import tasks_core as ledger
import tasks_projects as projects
import tasks_ring1 as ring1
from taskboard_server import self_diagnostics as diagnostics
from tasks_storage import write
import test_self_diagnostics as fixtures


class DiagnosticRecoveryTest(fixtures.DiagnosticsFixture):
    sqlite_only = {}

    def decisions(self):
        return self.f.call(self.owner, "/api/v1/notifications/decisions?project=DEV").json["items"]

    def start_source(self, ticket, minute=21):
        with patch("tasks_core.timestamp", return_value=self.time(minute)):
            self.f.action(self.writer, "advance-task", {"id": ticket, "transition": "start", "note": "Started."})

    def actions(self, ticket="DEV-1"):
        with closing(self.f.connect()) as db:
            return [row[0] for row in db.execute(
                "SELECT action FROM events WHERE task_id = ? ORDER BY id", (projects.resolve(db, ticket),))]

    def escalate(self, count=1, *, immediate=False):
        self.save(investigator=self.agent if immediate else self.other)
        keys = [self.create() for _ in range(count)]
        self.assertEqual(self.scan(10), ["DEV-1"])
        if not immediate:
            self.assertEqual(self.decisions(), [])
            self.assertEqual(self.scan(20), [])
        question, = self.decisions()
        return keys, question["event_id"]

    def test_six_starts_only_withdraw_after_last_verified_pickup(self):
        tickets, request = self.escalate(6)
        for ticket in tickets[:-1]:
            self.start_source(ticket)
        self.assertEqual(self.scan(22), [])
        self.assertEqual([item["event_id"] for item in self.decisions()], [request])
        self.start_source(tickets[-1], 23)
        for minute in (24, 24, 25):
            self.assertEqual(self.scan(minute), [])
            self.assertEqual(self.decisions(), [])
        self.assertEqual(self.actions(), ["add", "assign-human", "log", "log", "withdraw-decision"])
        case = self.f.call(self.owner, "/api/v1/tasks/DEV-1").json["task"]
        self.assertEqual((case["state"], case["dri"]), ("ready", self.other))
        self.assertEqual(case["context"]["request_event_id"], request)

    def test_immediate_escalation_recovers_on_signed_project_tick(self):
        self.grant_tick_access()
        (ticket,), _ = self.escalate(immediate=True)
        self.start_source(ticket, 11)
        with patch("tasks_core.timestamp", return_value=self.time(12)):
            self.assertEqual(self.project_tick(), [])
            self.assertEqual(self.project_tick(), [])
        self.assertEqual(self.decisions(), [])
        self.assertEqual(self.actions().count("withdraw-decision"), 1)

    def test_answer_before_reconciliation_is_preserved(self):
        (ticket,), request = self.escalate()
        self.start_source(ticket)
        self.f.call(self.owner, "/api/v1/tasks/DEV-1/decision", method="POST", json={
            "request_id": request, "note": "Review the sender's receipt.",
        })
        self.assertEqual(self.scan(22), [])
        self.assertEqual(self.actions(), ["add", "assign-human", "decide", "log"])
        self.assertEqual(self.decisions(), [])

    def test_new_decision_on_the_same_investigation_survives(self):
        (ticket,), request = self.escalate()
        self.f.call(self.owner, "/api/v1/tasks/DEV-1/decision", method="POST", json={
            "request_id": request, "note": "Continue the investigation.",
        })
        self.f.action(self.reader, "advance-task", {"id": "DEV-1", "transition": "start", "note": "Checking."})
        self.f.action(self.reader, "advance-task", {
            "id": "DEV-1", "transition": "assign-human", "on": self.key, "note": "Review the worker settings?",
            "options": '["Review","Keep"]',
        })
        replacement, = self.decisions()
        self.assertNotEqual(replacement["event_id"], request)
        self.start_source(ticket)
        self.assertEqual(self.scan(22), [])
        self.assertEqual(self.decisions(), [replacement])
        self.assertNotIn("withdraw-decision", self.actions())

    def test_later_incident_keeps_its_own_pending_request(self):
        (first,), request = self.escalate(immediate=True)
        self.save(investigator=self.agent, open_limit=2)
        with patch("tasks_core.timestamp", return_value=self.time(11)):
            second = self.create()
        self.assertEqual(self.scan(21), ["DEV-2"])
        other, = [item for item in self.decisions() if item["event_id"] != request]
        self.start_source(first, 22)
        self.assertEqual(self.scan(23), [])
        self.assertEqual(self.decisions(), [other])
        self.start_source(second, 24)
        self.assertEqual(self.scan(25), [])
        self.assertEqual(self.decisions(), [])

    def test_boundary_change_blocks_reconciliation(self):
        (ticket,), _ = self.escalate()
        self.start_source(ticket)
        before = self.actions()
        with closing(self.f.connect()) as db, write(db):
            ring1.mark_private(db, "DEV", [self.key, self.agent, self.other])
        self.assertEqual(self.scan(22), [])
        self.assertEqual(self.actions(), before)

    def test_destination_owner_change_blocks_reconciliation(self):
        (ticket,), _ = self.escalate()
        self.start_source(ticket)
        before = self.actions()
        with closing(self.f.connect()) as db, write(db):
            db.execute("UPDATE projects SET dri = ? WHERE prefix = 'DEV'", (self.replacement,))
        self.assertEqual(self.scan(22), [])
        self.assertEqual(self.actions(), before)

    def test_legacy_pickup_logged_before_upgrade(self):
        (ticket,), request = self.escalate()
        self.start_source(ticket)
        with closing(self.f.connect()) as db, write(db):
            # Earlier ticks removed the matched event IDs and only appended a pickup log.
            saved = diagnostics.load(db, "T")
            case, = saved["cases"]
            saved["cases"] = [dict(id=case["id"], event=case["event"], project="DEV", events=[])]
            diagnostics.store(db, "T", saved)
            db.execute("UPDATE events SET context = ? WHERE id = ?",
                       (json.dumps({"human_wait": True, "choices": []}), request))
            ledger.record(db, case["id"], "log", "Taskboard", "human_review",
                          f"Pickup confirmed for {ticket}.", None, [], at=self.time(22))
        for minute in (23, 24):
            self.assertEqual(self.scan(minute), [])
        self.assertEqual(self.decisions(), [])
        self.assertEqual(self.actions(), ["add", "assign-human", "log", "withdraw-decision"])

    def test_stats_escalation_is_not_an_empty_pickup_group(self):
        self.grant_tick_access()
        self.save()
        expected = [{"project": "T", "agent_subject": self.f.provider.people["Avery"]["sub"]}]
        with patch.dict("os.environ", TASKS_DIAGNOSTIC_ENROLLMENTS=json.dumps(expected)):
            self.assertEqual(self.scan(10), ["DEV-1"])
            self.assertEqual(self.scan(20), [])
            question, = self.decisions()
            self.assertIn("Stats", question["title"])
            self.assertEqual(self.scan(21), [])
            self.assertEqual(self.decisions(), [question])

    def test_new_owner_start_is_a_different_ready_episode(self):
        (ticket,), request = self.escalate()
        with patch("tasks_core.timestamp", return_value=self.time(21)):
            self.f.action(self.writer, "handoff", {"id": ticket, "owner": self.other, "note": "Take over."})
            self.f.action(self.reader, "advance-task", {"id": ticket, "transition": "start", "note": "Started."})
        self.assertEqual(self.scan(22), [])
        self.assertEqual([item["event_id"] for item in self.decisions()], [request])
        self.assertEqual(self.actions(), ["add", "assign-human"])

    def test_concurrent_project_and_board_ticks_withdraw_once(self):
        self.grant_tick_access()
        (ticket,), _ = self.escalate()
        self.start_source(ticket)
        gate = Barrier(2, timeout=10)

        def run(project):
            gate.wait()
            return self.project_tick() if project else self.scan(22)

        with patch("tasks_core.timestamp", return_value=self.time(22)), ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(run, (True, False))), [[], []])
        self.assertEqual(self.decisions(), [])
        self.assertEqual(self.actions(), ["add", "assign-human", "log", "withdraw-decision"])

    def test_legacy_empty_group_without_pickup_evidence_stays_open(self):
        _, request = self.escalate()
        with closing(self.f.connect()) as db, write(db):
            saved = diagnostics.load(db, "T")
            case, = saved["cases"]
            case.pop("escalation", None)
            case["events"] = []
            diagnostics.store(db, "T", saved)
        self.scan(22)
        self.assertEqual([item["event_id"] for item in self.decisions()], [request])

    def test_signed_ready_guidance_covers_group_recovery(self):
        self.create()
        prompt = self.f.action(self.writer, "my-next")["next_step"]
        self.assertIn("configured pickup window", prompt)
        self.assertIn("Keep partial groups open", prompt)
