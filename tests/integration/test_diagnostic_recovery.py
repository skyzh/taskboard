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
        self.save(resume_investigations=True)
        self.report_activity(21)
        self.scan(22)
        self.assertEqual(self.questions(), [])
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

    def report_activity(self, minute, *, state="running", signed=True):
        with closing(self.f.connect()) as db, write(db):
            diagnostics.delivery.report(db, self.other, 0, revision="fixture", state=state,
                                        observed_at=self.time(minute))
        if signed:
            with patch("tasks_app_wake_activity.observation_at", return_value=self.time(minute)):
                key = self.f.action(self.reader, "create-task", {
                    "project": "DEV", "title": "Signed work", "step": "Check delivery.",
                })["receipt"].split()[0]
                self.f.action(self.reader, "advance-task", {"id": key, "transition": "start", "note": "Checking."})

    def questions(self):
        return self.f.call(self.owner, "/api/v1/notifications/requests?project=DEV").json["items"]

    def test_legacy_escalation_returns_once_and_question_survives_start(self):
        _, original = self.escalate()
        with closing(self.f.connect()) as db, write(db):
            saved = diagnostics.load(db, "T")
            saved["cases"][0].pop("escalation")
            diagnostics.store(db, "T", saved)
        self.report_activity(21)
        self.scan(22)
        self.assertEqual(self.decisions()[0]["event_id"], original)
        self.save(resume_investigations=True)
        self.scan(23)
        self.scan(24)
        self.assertEqual(self.decisions(), [])
        question, = self.questions()
        task = self.f.call(self.owner, "/api/v1/tasks/DEV-1").json["task"]
        self.assertEqual((task["state"], task["dri"]), ("ready", self.other))
        self.assertEqual(task["context"]["following_request_id"], question["id"])
        public = self.owner.application.test_client()
        public_detail = self.f.call(public, "/api/v1/tasks/DEV-1").json
        self.assertEqual(public_detail["task"]["state"], "ready")
        self.assertNotIn(question["reason"], json.dumps(public_detail))
        self.f.call(public, "/api/v1/notifications/requests?project=DEV", status=401)
        self.f.action(self.reader, "advance-task", {"id": "DEV-1", "transition": "start", "note": "Checking."})
        self.scan(25)
        self.assertEqual(self.questions()[0]["id"], question["id"])
        route = f"/api/v1/notifications/requests/{question['id']}/answer"
        reply = {"answer": "Check the receiver.", "other": True}
        self.f.call(self.owner, route, method="POST", json=reply)
        self.scan(26)
        self.assertEqual(self.questions(), [])
        self.assertEqual(self.actions(), ["add", "assign-human", "withdraw-decision", "start"])

    def test_requires_recent_signed_work_and_current_delivery(self):
        _, original = self.escalate()
        self.save(resume_investigations=True)
        self.report_activity(19)
        self.report_activity(21, signed=False)
        self.scan(22)
        self.report_activity(23, state="stopped")
        self.scan(24)
        self.scan(28)
        self.report_activity(35, signed=False)
        self.scan(36)
        self.assertEqual(self.decisions()[0]["event_id"], original)
        self.assertEqual(self.questions(), [])

    def test_changed_investigator_and_invalid_setting(self):
        _, original = self.escalate()
        self.f.call(self.owner, self.path, method="PUT", status=400,
                    json={**self.options, "resume_investigations": "yes"})
        self.save(resume_investigations=True, investigator=self.agent)
        self.report_activity(21)
        self.scan(22)
        self.assertEqual(self.decisions()[0]["event_id"], original)
        self.assertEqual(self.questions(), [])

    def test_reply_and_recovery_serialize(self):
        _, original = self.escalate()
        self.save(resume_investigations=True)
        self.report_activity(21)
        gate = Barrier(2, timeout=10)

        def reply():
            api = fixtures.service
            gate.wait()
            return self.owner.open(api.BASE + "/api/v1/tasks/DEV-1/decision", method="POST",
                                   base_url=api.ORIGIN, headers={api.PORTAL_HEADER: api.PORTAL_FIXTURE},
                                   json={"request_id": original, "note": "Check delivery."})

        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(reply)
            gate.wait()
            self.scan(22)
            response = future.result()
        self.scan(23)
        if response.status_code == 200:
            self.assertEqual(self.actions(), ["add", "assign-human", "decide"])
            self.assertEqual(self.questions(), [])
        else:
            self.assertIn(response.status_code, (400, 409), response.data[:200])
            self.assertEqual(self.actions(), ["add", "assign-human", "withdraw-decision"])
            self.assertEqual(len(self.questions()), 1)

    def test_opt_in_respects_destination_permissions_and_old_clients(self):
        _, original = self.escalate()
        self.save(resume_investigations=True)
        legacy = dict(self.options)
        legacy.pop("resume_investigations")
        self.assertTrue(self.f.call(self.owner, self.path, method="PUT", json=legacy).json["resume_investigations"])
        self.f.call(self.reader, self.path, method="PUT", json=self.options, status=403)
        self.report_activity(21)
        with closing(self.f.connect()) as db, write(db):
            ring1.mark_private(db, "DEV", [self.key, self.agent])
        self.scan(22)
        self.assertEqual(self.decisions()[0]["event_id"], original)
        self.assertEqual(self.questions(), [])

    def test_stalled_in_progress_source_and_signed_recovery(self):
        self.save(resume_investigations=True)
        source = self.create()
        self.start_source(source, 1)
        self.assertEqual(self.scan(31), ["DEV-1"])
        self.scan(41)
        self.assertEqual(len(self.decisions()), 1)
        self.report_activity(42, signed=False)
        with patch("tasks_app_wake_activity.observation_at", return_value=self.time(42)):
            other = self.f.action(self.reader, "create-task", {
                "project": "DEV", "title": "Another job", "step": "Check delivery.",
            })["receipt"].split()[0]
            self.f.action(self.reader, "advance-task", {"id": other, "transition": "start", "note": "Checking."})
        self.scan(43)
        self.assertEqual(self.actions(), ["add", "assign-human", "withdraw-decision"])
        self.assertEqual(len(self.questions()), 1)
        self.assertEqual(self.actions(source), ["add", "start"])

    def test_private_work_does_not_reveal_recovery_on_public_investigation(self):
        _, original = self.escalate()
        self.save(resume_investigations=True)
        with closing(self.f.connect()) as db, write(db):
            projects.register(db, "PRIVATE", "Private", self.key)
            ring1.mark_private(db, "PRIVATE", [self.key, self.other])
        self.report_activity(21, signed=False)
        with patch("tasks_app_wake_activity.observation_at", return_value=self.time(21)):
            private = self.f.action(self.reader, "create-task", {
                "project": "PRIVATE", "title": "Private work", "step": "Check the sample.",
            })["receipt"].split()[0]
            self.f.action(self.reader, "advance-task", {"id": private, "transition": "start", "note": "Checking."})
        self.scan(22)
        self.assertEqual(self.actions(), ["add", "assign-human"])
        self.assertEqual(self.decisions()[0]["event_id"], original)
        self.assertEqual(self.questions(), [])
