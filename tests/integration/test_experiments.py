"""Signed experiment receipts and independent timer runs."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
from unittest.mock import patch
from types import SimpleNamespace
import tasks_goals

import tasks_core as ledger
import tasks_ring1 as ring1
from tasks_storage import write
import test_self_diagnostics as fixtures


class ExperimentTest(fixtures.DiagnosticsFixture):
    sqlite_only = {}

    def setUp(self):
        super().setUp()
        self.root = self.create()
        self.source = self.f.task_event(self.writer, self.root)["event"]
        self.start = dict(metric="Total CPU", unit="%", direction="lower", reviewer=self.other,
                          conditions="Pi, four cores, delivery on, same traffic over 60 s",
                          targets={"quiet": 5, "busy": 20}, baseline={"quiet": 12, "busy": 25},
                          cost_percent={"children": 75, "parent": 20, "unknown": 5},
                          remove="Remove polling.", alternative="Only check pending work.",
                          tradeoff="Measure delay before changing freshness.")

    def post(self, action, status=200, **fields):
        return self.f.action(self.writer, "record-experiment", {
            "id": self.root, "entry": {"action": action, "evidence": self.source, **fields},
        }, status=status)

    def read(self):
        return self.f.action(self.writer, "experiment", query_string={"id": self.root})

    def review(self, run):
        self.f.action(self.reader, "worker-handoff", {
            "run": str(run), "transition": "start", "handle": "Reviewing.",
        })
        self.f.action(self.reader, "worker-handoff", {
            "run": str(run), "transition": "report", "result": "completed", "note": "Verified.",
        })

    def result(self, key, quiet=12, busy=25, status=200, **extra):
        self.f.action(self.writer, "record-activity", {"id": self.root, "note": f"Measurement {key}."})
        with closing(self.f.connect()) as db:
            evidence = db.execute("SELECT MAX(id) FROM events WHERE task_id = ?",
                                  (ledger.projects.resolve(db, self.root),)).fetchone()[0]
        entry = dict(round=key, evidence=evidence, hypothesis="Reduce polling", remove="Remove polling", reason="Measured",
                     conditions=self.start["conditions"], outcome="measured", live=True, guardrails=True,
                     values={"quiet": quiet, "busy": busy})
        return self.post("result", status, **{**entry, **extra})

    def handoff(self):
        self.post("start", **self.start)
        ticket = self.create()
        self.post("watch", ticket=ticket)
        self.f.action(self.writer, "handoff", {"id": ticket, "owner": self.other, "note": "Measure."})
        return ticket

    def task(self, ticket):
        return self.f.call(self.writer, f"/api/v1/tasks/{ticket}").json["task"]

    def test_handoff_timeout(self):
        ticket = self.handoff()
        transfer = self.task(ticket)["event_id"]
        self.scan(29)
        self.assertEqual(self.task(ticket)["dri"], self.other)
        self.scan(30)
        returned = self.task(ticket)
        self.assertEqual(returned["dri"], self.agent)
        self.assertEqual(returned["context"]["experiment_return"], transfer)
        self.scan(31)
        self.assertEqual(self.task(ticket)["event_id"], returned["event_id"])

    def test_flat_rounds_and_restart(self):
        self.review(self.post("start", **self.start)["review"])
        self.result("A", 16)
        self.result("A", 16)
        self.assertEqual(self.read()["metrics"]["quiet"]["flat"], 1)
        saved = self.result("B", 13)
        self.assertEqual(len(saved["episodes"]), 1)
        self.review(saved["review"])
        self.post("restart", episode=saved["stalled"], decision="Change the approach.", approach="Remove polling.")
        self.assertNotIn("stalled", self.read())
        self.assertEqual(self.result("C", 10, 22)["metrics"]["quiet"]["best"], 10)

    def tick_at(self, at):
        with closing(self.f.connect()) as db:
            ledger.save_task(db, SimpleNamespace(command="recurring-tick", project=None,
                             as_of=at, deferrals_only=False), [])

    def test_timeout_without_baseline_and_replay(self):
        self.start.pop("baseline")
        self.post("start", **self.start)
        self.tick_at("2030-04-02T15:59:59Z")
        self.assertNotIn("stalled", self.read())
        self.tick_at("2030-04-02T16:00:00Z")
        self.tick_at("2030-04-03T16:00:00Z")
        saved = self.read()
        self.assertEqual(len(saved["episodes"]), 1)
        self.assertEqual(len(saved["reviews"]), 2)
        self.assertIn("2030-04-02T16:00:00", saved["episodes"][0]["due"][0])
        with closing(self.f.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM attention_requests").fetchone()[0], 1)
            number = ledger.projects.resolve(db, self.root)
            self.assertTrue(tasks_goals.exploration_pauses(db, self.agent, self.time(1))("T", number))

    def test_accepted_transfer_or_reply_survives(self):
        ticket = self.handoff()
        self.f.action(self.reader, "record-activity", {"id": ticket, "note": "I will take this."})
        self.scan(31)
        self.assertEqual(self.task(ticket)["dri"], self.other)
        self.f.action(self.reader, "advance-task", {"id": ticket, "transition": "start", "note": "Started."})
        self.scan(32)
        self.assertEqual(self.task(ticket)["state"], "in_progress")

    def test_scope_and_access(self):
        ticket = self.handoff()
        self.f.action(self.reader, "experiment", query_string={"id": self.root}, status=403)
        with closing(self.f.connect()) as db, write(db):
            ring1.mark_private(db, "T", [self.key, self.agent])
        self.scan(31)
        self.tick_at("2030-04-02T16:01:00Z")
        self.assertEqual(self.task(ticket)["dri"], self.other)
        self.assertNotIn("stalled", self.read())

    def test_no_gain_from_proxy_or_missing_review(self):
        run = self.post("start", **self.start)["review"]
        self.result("A", status=400)
        self.review(run)
        self.result("A", live=False, status=400)
        self.result("A", conditions="different host", status=400)
        self.assertEqual(self.read()["rounds"], {})
        self.result("A", 10, 26)
        saved = self.result("B", 9, 27)
        self.assertEqual(saved["metrics"]["quiet"]["best"], 9)
        self.assertIn("busy", saved["episodes"][0]["due"][0])
        self.assertEqual(len(saved["episodes"][0]["due"]), 1)

    def test_later_transfer_is_not_the_watched_handoff(self):
        ticket = self.handoff()
        self.f.action(self.reader, "handoff", {"id": ticket, "owner": self.agent, "note": "Returning."})
        self.scan(31)
        self.assertEqual(self.task(ticket)["dri"], self.agent)

    def test_linked_worker_pickup(self):
        ticket = self.handoff()
        self.f.action(self.reader, "delegate", {"id": ticket, "worker": self.other, "role": "build",
                                               "brief": "Measure the sample."})
        self.f.action(self.reader, "worker-handoff", {"run": "W-2", "transition": "start", "handle": "Measuring."})
        self.scan(31)
        self.assertEqual(self.task(ticket)["dri"], self.other)

    def test_racing_result_and_tick_issue_one_summary(self):
        self.review(self.post("start", **self.start)["review"])
        gate = Barrier(2, timeout=10)
        due = "2030-04-02T16:00:00Z"

        def timer():
            gate.wait()
            self.tick_at(due)

        with patch("tasks_core.timestamp", return_value=due), ThreadPoolExecutor(1) as pool:
            future = pool.submit(timer)
            gate.wait()
            response = self.result("racing", quiet=4, busy=18)
            self.assertIn("stalled", response)
            self.assertNotIn("racing", response["rounds"])
            future.result()
        self.tick_at(due)
        saved = self.read()
        self.assertEqual(len(saved["episodes"]), 1)
        self.assertEqual(len(saved["reviews"]), 2)

    def test_pending_fyi_survives(self):
        self.post("start", **self.start)
        with closing(self.f.connect()) as db, write(db):
            number = ledger.projects.resolve(db, self.root)
            db.execute("""INSERT INTO attention_requests(task_id, sender, recipient, reason, links, raised_at, intent)
                          VALUES (?, ?, ?, 'Unrelated', '[]', ?, 'fyi')""", (number, self.other, self.agent, self.time(0)))
        self.tick_at("2030-04-03T16:00:00Z")
        self.tick_at("2030-04-03T16:01:00Z")
        with closing(self.f.connect()) as db:
            self.assertEqual([row[0] for row in db.execute("SELECT reason FROM attention_requests")], ["Unrelated"])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks WHERE title LIKE 'Choose a new approach%'").fetchone()[0], 1)

    def test_signed_start_before_expiry_survives_restart(self):
        ticket = self.handoff()
        self.f.action(self.reader, "advance-task", {"id": ticket, "transition": "start", "note": "Started."})
        self.scan(30)
        self.scan(59)
        self.assertEqual(self.task(ticket)["state"], "in_progress")

    def test_unwatched_and_ended_tickets_are_untouched(self):
        ticket = self.handoff()
        self.post("end")
        self.scan(31)
        self.tick_at("2030-04-04T16:00:00Z")
        self.assertEqual(self.task(ticket)["dri"], self.other)
        self.assertNotIn("stalled", self.read())

    def test_gain_resets_only_its_own_clock_and_respects_guardrails(self):
        self.review(self.post("start", **self.start)["review"])
        with patch("tasks_core.timestamp", return_value=self.time(22)):
            saved = self.result("A", 8, 25)
        self.assertEqual(saved["metrics"]["quiet"]["first_gain"], self.time(22))
        self.assertEqual(saved["metrics"]["busy"]["since"], self.time(0))
        self.result("B", 4, 15, guardrails=False)
        saved = self.read()
        self.assertEqual(saved["metrics"]["quiet"]["best"], 8)
        self.assertEqual(saved["metrics"]["busy"]["best"], 25)
        self.assertEqual(len(saved["episodes"]), 1)
