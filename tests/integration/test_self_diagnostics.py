"""Drive the project owner API and independent scheduler with no carrier."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from postgres_plan import query_plan
from datetime import datetime
import json
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch

import tasks_agent_delivery as delivery
import tasks_core as ledger
import tasks_projects as projects
import tasks_ring1 as ring1
from taskboard_server import self_diagnostics as diagnostics
from tasks_storage import write
import test_tasks_service as service


class DiagnosticsFixture(service.BackendTestCase):
    monitor_stats = False

    def setUp(self):
        f = self.f = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        f.setUp()
        self.addCleanup(f.doCleanups)
        enrollments = {"T": {f.provider.people["Avery"]["sub"]}} if self.monitor_stats else {}
        app = f.app(portal_reader=True, project_admin_subject=f.provider.people["Sam"]["sub"],
                    runtime_enrollments=enrollments)
        self.owner, self.key = f.login(app, "Sam")
        _, self.replacement = f.login(app, "Quinn")
        self.writer, self.agent = f.login(app, "Avery")
        self.reader, self.other = f.login(app, "Blake")
        with closing(f.connect()) as db, write(db):
            delivery.report(db, self.agent, 0, revision="fixture", state="running", observed_at=self.time(0))
            projects.set_owner(db, "T", self.key, True)
            projects.register(db, "DEV", "DevProd", self.key)
        self.path = "/api/v1/projects/T/self-diagnostics"
        self.options = dict(diagnostics.defaults("T"), investigator=self.other, enabled=True, destination_project="DEV")
        self.enterContext(patch("tasks_core.timestamp", return_value=self.time(0)))

    def time(self, minute):
        return f"2030-04-01T16:{minute:02d}:00Z"

    def create(self):
        return self.f.action(self.writer, "create-task", {"project": "T", "title": "Stalled work",
                                                        "step": "Verify the result."})["receipt"].split()[0]

    def save(self, **changes):
        return self.f.call(self.owner, self.path, method="PUT", json={**self.options, **changes}).json

    def scan(self, minute):
        with closing(self.f.connect()) as db:
            args = SimpleNamespace(command="recurring-tick", project=None, as_of=self.time(minute), deferrals_only=False)
            return json.loads(ledger.save_task(db, args, [])).get("diagnostics", [])

    def grant_tick_access(self):
        with closing(self.f.connect()) as db, write(db):
            for project in ("T", "DEV"):
                projects.set_owner(db, project, self.agent, True)

    def project_tick(self, project="T"):
        return self.f.action(self.writer, "recurring-tick", {"project": project}).get("diagnostics", [])


class StatsDiagnosticsTest(DiagnosticsFixture):
    monitor_stats = True

    def monitor_pair(self):
        self.grant_tick_access()
        with closing(self.f.connect()) as db, write(db):
            projects.set_owner(db, "T", self.other, True)
        expected = [{"project": "T", "agent_subject": self.f.provider.people[name]["sub"]}
                    for name in ("Avery", "Blake")]
        self.enterContext(patch.dict("os.environ", TASKS_DIAGNOSTIC_ENROLLMENTS=json.dumps(expected)))

    def test_switching_selected_reporter_does_not_suppress_new_outage(self):
        self.monitor_pair()
        self.save(agent_scope="selected", selected_agents=[self.agent])
        self.assertEqual(self.scan(0), ["DEV-1"])
        for transition in ("start", "done"):
            self.f.action(self.reader, "advance-task",
                          {"id": "DEV-1", "transition": transition, "note": "Checked."})
        self.assertEqual(self.scan(1), [])
        self.save(agent_scope="selected", selected_agents=[self.other])
        self.assertEqual(self.scan(2), ["DEV-2"])
        self.assertEqual(self.scan(3), [])

    def check_recovery_scope(self, *, signed):
        import tasks_runtime_observations as runtime

        self.monitor_pair()
        self.save()
        with closing(self.f.connect()) as db, write(db):
            runtime.record(db, "T", self.agent, self.time(0), "first", "idle")
        self.assertEqual(self.scan(0), ["DEV-1"])
        if signed:
            self.assertEqual(self.project_tick(), [])
        else:
            self.save(agent_scope="selected", selected_agents=[self.agent])
            self.assertEqual(self.scan(1), [])
            self.save()
        self.assertEqual(self.scan(1), [])
        with closing(self.f.connect()) as db, write(db):
            number = projects.resolve(db, "DEV-1")
            logs = "SELECT COUNT(*) FROM events WHERE task_id = ? AND action = 'log'"
            self.assertEqual(db.execute(logs, (number,)).fetchone()[0], 0)
            runtime.record(db, "T", self.other, self.time(2), "second", "idle")
        self.assertEqual(self.scan(2), [])
        with closing(self.f.connect()) as db:
            self.assertEqual(db.execute(logs, (number,)).fetchone()[0], 1)

    def test_narrower_selection_cannot_confirm_recovery(self):
        self.check_recovery_scope(signed=False)

    def test_narrower_web_enrollment_cannot_confirm_timer_recovery(self):
        self.check_recovery_scope(signed=True)

    def test_open_stats_ticket_records_each_recurrence_and_recovery_once(self):
        import tasks_runtime_observations as runtime

        self.monitor_pair()
        self.save(agent_scope="selected", selected_agents=[self.agent], ready_minutes=30)
        self.assertEqual(self.scan(0), ["DEV-1"])
        for minute in (1, 6):
            with closing(self.f.connect()) as db, write(db):
                runtime.record(db, "T", self.agent, self.time(minute), "sample", "idle")
            self.assertEqual(self.scan(minute), [])
            self.assertEqual(self.scan(minute + 1), [])
            if minute == 1:
                with patch("tasks_core.timestamp", return_value=self.time(4)):
                    self.assertEqual(self.project_tick(), [])
                self.assertEqual(self.scan(5), [])
        with closing(self.f.connect()) as db:
            logs = [row[0] for row in db.execute(
                "SELECT note FROM events WHERE task_id = ? AND action = 'log' ORDER BY id",
                (projects.resolve(db, "DEV-1"),))]
        self.assertEqual(len(logs), 3)
        self.assertEqual(logs[0], logs[2])
        self.assertIn("current again", logs[0])
        self.assertIn("1 stale", logs[1])
        self.assertNotIn(self.agent, logs[1])

    def test_stats_timer_uses_expected_enrollments_and_recovers_on_idle(self):
        import tasks_runtime_observations as runtime

        self.grant_tick_access()
        self.save(open_limit=3, ready_minutes=30)
        subject = self.f.provider.people["Avery"]["sub"]
        expected = json.dumps([{"project": "T", "agent_subject": subject}])
        with patch.dict("os.environ", TASKS_DIAGNOSTIC_ENROLLMENTS=expected, TASKS_RUNTIME_ENROLLMENTS="[]"):
            with closing(self.f.connect()) as db, write(db):
                runtime.record(db, "DEV", self.agent, self.time(9), "first", "working")
            self.assertEqual(self.scan(10), ["DEV-1"])
            self.assertEqual(self.scan(11), [])
            with closing(self.f.connect()) as db, write(db):
                task = ledger.get_task(db, projects.resolve(db, "DEV-1"))
                self.assertIn("Stats", task["title"])
                self.assertIn("1 missing", task["brief"])
                self.assertNotIn(self.agent, task["brief"])
                runtime.record(db, "T", self.agent, self.time(12), "second", "idle")
            self.assertEqual(self.scan(12), [])
            self.assertEqual(self.scan(13), [])
            with closing(self.f.connect()) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE task_id = ? AND action = 'log'",
                                            (task["id"],)).fetchone()[0], 1)
            self.assertEqual(self.scan(20), [])
            self.f.action(self.reader, "advance-task", {"id": "DEV-1", "transition": "start", "note": "Verify."})
            self.f.action(self.reader, "advance-task", {"id": "DEV-1", "transition": "done", "note": "Checked."})
            self.assertEqual(self.scan(21), [])
            with closing(self.f.connect()) as db, write(db):
                runtime.record(db, "T", self.agent, self.time(22), "third", "idle")
            self.assertEqual(self.scan(22), [])
            self.assertEqual(self.scan(25), ["DEV-2"])
            with closing(self.f.connect()) as db:
                self.assertIn("1 stale", ledger.get_task(db, projects.resolve(db, "DEV-2"))["brief"])

    def test_stats_signed_project_tick_preserves_scope_and_privacy(self):
        self.grant_tick_access()
        self.assertEqual(self.project_tick(), [])
        self.save(enabled=False)
        self.assertEqual(self.project_tick(), [])
        self.save(agent_scope="selected", selected_agents=[self.other])
        self.assertEqual(self.project_tick(), [])
        self.save(agent_scope="selected", selected_agents=[self.agent])
        self.assertEqual(self.project_tick("DEV"), [])
        self.assertEqual(self.project_tick(), ["DEV-1"])
        self.assertEqual(self.project_tick(), [])

    def test_fresh_unknown_is_a_sample_and_private_destination_blocks_alerts(self):
        import tasks_runtime_observations as runtime

        self.grant_tick_access()
        self.save()
        with closing(self.f.connect()) as db, write(db):
            runtime.record(db, "T", self.agent, self.time(0), "fixture", "unknown")
        self.assertEqual(self.project_tick(), [])
        with closing(self.f.connect()) as db, write(db):
            ring1.mark_private(db, "DEV", [self.key, self.agent, self.other])
        with patch("tasks_core.timestamp", return_value=self.time(15)):
            self.assertEqual(self.project_tick(), [])


class DeliveryDiagnosticsTest(DiagnosticsFixture):
    def test_project_tick_only_checks_its_enabled_source(self):
        self.grant_tick_access()
        self.create()
        self.save()
        with patch("tasks_core.timestamp", return_value=self.time(10)):
            self.f.action(self.reader, "recurring-tick", {"project": "T"}, status=403)
            with patch.object(diagnostics, "scan", wraps=diagnostics.scan) as scan:
                self.assertEqual(self.project_tick("DEV"), [])
                scan.assert_not_called()
            self.assertEqual(self.project_tick(), ["DEV-1"])
            self.assertEqual(self.project_tick(), [])
            self.assertEqual(self.scan(10), [])

    def test_project_tick_rechecks_destination_and_disabled_setting(self):
        self.grant_tick_access()
        self.create()
        self.save(enabled=False)
        with patch("tasks_core.timestamp", return_value=self.time(10)):
            self.assertEqual(self.project_tick(), [])
            self.save()
            with closing(self.f.connect()) as db, write(db):
                db.execute("UPDATE projects SET dri = ? WHERE prefix = 'DEV'", (self.replacement,))
            self.assertEqual(self.project_tick(), [])

    def test_project_tick_rechecks_private_boundary(self):
        self.grant_tick_access()
        self.create()
        self.save()
        with closing(self.f.connect()) as db, write(db):
            ring1.mark_private(db, "DEV", [self.key, self.agent, self.other])
        with patch("tasks_core.timestamp", return_value=self.time(10)):
            self.assertEqual(self.project_tick(), [])
            self.assertEqual(self.scan(10), [])

    def test_concurrent_project_and_board_ticks_share_investigation(self):
        self.grant_tick_access()
        self.create()
        self.save(open_limit=3)
        gate = Barrier(2, timeout=10)

        def run(project):
            gate.wait()
            return self.project_tick() if project else self.scan(10)

        with patch("tasks_core.timestamp", return_value=self.time(10)), ThreadPoolExecutor(2) as pool:
            results = list(pool.map(run, (True, False)))
        self.assertEqual(sorted(results), [[], ["DEV-1"]])
        with closing(self.f.connect()) as db:
            self.assertEqual(diagnostics.load(db, "T")["count"], 1)

    def test_grouped_offline_incident_escalates_once(self):
        self.assertFalse(self.f.call(self.owner, self.path).json["enabled"])
        self.create()
        self.create()
        self.assertEqual(self.scan(10), [])
        self.assertEqual(self.save(), {**self.options, "can_edit": True})
        self.assertEqual(self.scan(9), [])
        self.assertEqual(self.scan(10), ["DEV-1"])
        for minute in (10, 19, 20, 40):
            self.assertEqual(self.scan(minute), [])
        question, = self.f.call(self.owner, "/api/v1/notifications/decisions?project=DEV").json["items"]
        self.assertIn("investigation", question["note"])
        with closing(self.f.connect()) as db:
            case = ledger.get_task(db, projects.resolve(db, "DEV-1"))
            self.assertEqual((case["state"], case["waiting_on"], case["dri"]), ("human_review", self.key, self.other))
            self.assertIn("No recent scan confirmed", case["title"])
            self.assertIn("T-1", case["brief"])
            self.assertIn("T-2", case["brief"])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE task_id = ?", (case["id"],)).fetchone()[0], 2)

        self.f.call(self.owner, "/api/v1/tasks/DEV-1/decision", method="POST", json={
            "request_id": question["event_id"], "note": "Resume investigation after restoring the sender.",
        })
        self.assertEqual(self.scan(45), [])
        self.assertEqual(self.f.call(self.owner, "/api/v1/notifications/decisions?project=DEV").json["items"], [])
        self.assertEqual(self.f.call(self.owner, "/api/v1/tasks/DEV-1").json["task"]["state"], "ready")

    def test_owner_only_and_limits(self):
        self.f.call(self.reader, self.path, method="PUT", json=self.options, status=403)
        self.assertFalse(self.f.call(self.reader, self.path).json["can_edit"])
        for override in ({"daily_limit": 0}, {"ready_minutes": True}, {"investigator": None}):
            self.f.call(self.owner, self.path, method="PUT", json={**self.options, **override}, status=400)
        self.save(destination_project="T", investigator=self.agent, open_limit=2, daily_limit=1)
        self.create()
        self.assertEqual(self.scan(10), ["T-2"])
        self.create()
        self.assertEqual(self.scan(25), [])

    def test_progress_threshold(self):
        self.save()
        key = self.create()
        self.f.action(self.writer, "advance-task", {"id": key, "transition": "start", "note": "Started."})
        self.assertEqual(self.scan(29), [])
        self.assertEqual(self.scan(30), ["DEV-1"])

    def test_no_recursion_or_second_escalation(self):
        self.save(destination_project="T", open_limit=5, daily_limit=5)
        self.create()
        self.assertEqual(self.scan(10), ["T-2"])
        for minute in (19, 20, 31, 50):
            self.assertEqual(self.scan(minute), [])
        self.assertEqual(len(self.f.call(self.owner, "/api/v1/notifications/decisions").json["items"]), 1)

    def test_disabled_and_paused_work_stays_quiet(self):
        import tasks_cue_pauses as pauses

        self.save()
        self.create()
        with closing(self.f.connect()) as db, write(db):
            delivery.save(db, self.agent, "off", 0)
        self.assertEqual(self.scan(10), [])
        with closing(self.f.connect()) as db, write(db):
            delivery.save(db, self.agent, "raft_app", 1)
            pauses.save(db, projects.resolve(db, "T-1"), self.agent, "goal", "Pause", self.time(30))
        self.assertEqual(self.scan(20), [])
        self.save(enabled=False)
        self.assertEqual(self.scan(35), [])
        self.save()
        self.assertEqual(self.scan(40), ["DEV-1"])

    def test_signed_pickup_prevents_a_spurious_case(self):
        self.save()
        ticket = self.create()
        self.f.action(self.writer, "advance-task", {"id": ticket, "transition": "start", "note": "Work"})
        self.assertEqual(self.scan(10), [])
        self.f.action(self.writer, "advance-task", {"id": ticket, "transition": "done", "note": "Checked"})
        self.assertEqual(self.scan(45), [])

    def test_accepted_offer_without_start_has_separate_evidence(self):
        import tasks_wake_members as wakes

        self.save()
        ticket = self.create()
        with closing(self.f.connect()) as db, write(db):
            task = ledger.get_task(db, projects.resolve(db, ticket))
            member = SimpleNamespace(task_id=task["id"], ticket=ticket, kind="ready", key="fixture",
                                     source_event=task["event_id"])
            wakes.record(db, recipient=self.agent, envelope="test", members=[member],
                         acceptance="accepted", at=self.time(1))
        self.assertEqual(self.scan(10), ["DEV-1"])
        with closing(self.f.connect()) as db:
            self.assertIn("Accepted without pickup", ledger.get_task(db, projects.resolve(db, "DEV-1"))["title"])

    def test_project_permissions_are_rechecked(self):
        self.save()
        self.create()
        with closing(self.f.connect()) as db, write(db):
            db.execute("UPDATE projects SET dri = ? WHERE prefix = 'DEV'", (self.replacement,))
        self.assertEqual(self.scan(20), [])
        self.f.call(self.owner, self.path, method="PUT", json=self.options, status=403)

    def test_signed_settings_and_readback(self):
        self.grant_tick_access()
        self.options.update(agent_scope="selected", selected_agents=[self.agent])
        request = {"project": "T", "settings": json.dumps(self.options)}
        self.f.action(self.reader, "set-project-self-diagnostics", request, status=403)
        self.f.action(self.writer, "set-project-self-diagnostics", request)
        readback = self.f.action(self.writer, "project-self-diagnostics", query_string={"project": "T"})
        for key, value in self.options.items():
            self.assertEqual(readback[key], value)

    def test_source_recovers_before_escalation(self):
        self.save()
        ticket = self.create()
        self.assertEqual(self.scan(10), ["DEV-1"])
        self.f.action(self.writer, "advance-task", {"id": ticket, "transition": "start", "note": "Started."})
        self.assertEqual(self.scan(20), [])
        self.assertEqual(self.f.call(self.owner, "/api/v1/notifications/decisions?project=DEV").json["items"], [])

    def test_open_limit_independent_of_daily_budget(self):
        self.save()
        self.create()
        self.assertEqual(self.scan(10), ["DEV-1"])
        self.create()
        self.assertEqual(self.scan(20), [])
        self.save(open_limit=2)
        self.assertEqual(self.scan(21), ["DEV-2"])
        self.assertEqual(self.scan(22), [])

    def test_worker_heartbeat_alone_does_not_prove_a_scan(self):
        from tasks_storage import table_columns

        self.save()
        self.create()
        with closing(self.f.connect()) as db, write(db):
            if "scan" not in table_columns(db, "agent_delivery_runtime"):
                db.execute("ALTER TABLE agent_delivery_runtime ADD COLUMN scan TEXT")
            delivery.report(db, self.agent, 0, revision="fixture", state="running", observed_at=self.time(9))
            status = delivery.status(db, {"agent_id": self.agent}, can_edit=False, now=datetime.fromisoformat(self.time(9)))
            self.assertIsNone(diagnostics.scan_time(db, self.agent, status))
            db.execute("UPDATE agent_delivery_runtime SET scan = ? WHERE owner = ?",
                       (json.dumps({"at": self.time(9)}), self.agent))
        self.assertEqual(self.scan(10), ["DEV-1"])
        with closing(self.f.connect()) as db:
            self.assertIn("Scanned without confirmed delivery", ledger.get_task(db, projects.resolve(db, "DEV-1"))["title"])

    def test_previous_destination_loses_authority_before_escalation(self):
        self.save()
        self.create()
        self.assertEqual(self.scan(10), ["DEV-1"])
        with closing(self.f.connect()) as db, write(db):
            db.execute("UPDATE projects SET dri = ? WHERE prefix = 'DEV'", (self.replacement,))
        self.save(destination_project="T")
        self.scan(20)
        with closing(self.f.connect()) as db:
            self.assertEqual(ledger.get_task(db, projects.resolve(db, "DEV-1"))["state"], "ready")

    def test_each_start_updates_the_original_case_once(self):
        self.save()
        first, second = self.create(), self.create()
        self.assertEqual(self.scan(10), ["DEV-1"])
        for minute, key in ((11, first), (22, second)):
            with patch("tasks_core.timestamp", return_value=self.time(minute)):
                self.f.action(self.writer, "advance-task", {"id": key, "transition": "start", "note": "Work"})
            self.assertEqual(self.scan(minute), [])
            self.assertEqual(self.scan(minute + 1), [])
            if key == first:
                self.assertEqual(self.scan(20), [])
        with closing(self.f.connect()) as db:
            number = projects.resolve(db, "DEV-1")
            self.assertEqual(ledger.get_task(db, number)["state"], "ready")
            notes = [r[0] for r in db.execute(
                "SELECT note FROM events WHERE task_id = ? AND action = 'log' ORDER BY id", (number,))]
            self.assertEqual(len(notes), 2)
            self.assertIn(first, notes[0])
            self.assertIn(second, notes[1])

    def mixed_work(self, owner):
        ready, active = self.create(), self.create()
        self.f.action(self.writer, "advance-task", {"id": active, "transition": "start", "note": "Started."})
        with closing(self.f.connect()) as db, write(db):
            for ticket in (ready, active):
                db.execute("UPDATE tasks SET dri = ? WHERE id = ?", (owner, projects.resolve(db, ticket)))

    def test_human_and_watcher_only_never_trigger_either_state(self):
        self.mixed_work(self.key)
        self.mixed_work(self.other)
        self.save(open_limit=8)
        self.assertEqual(self.scan(31), [])
        self.save(agent_scope="selected", selected_agents=[self.other], open_limit=8)
        self.assertEqual(self.scan(32), [])

    def test_selected_only_survives_new_coverage_and_old_clients(self):
        self.mixed_work(self.agent)
        self.mixed_work(self.other)
        self.save(agent_scope="selected", selected_agents=[], open_limit=8)
        self.assertEqual(self.scan(31), [])
        self.save(agent_scope="selected", selected_agents=[self.agent], open_limit=8)
        with closing(self.f.connect()) as db, write(db):
            delivery.save(db, self.other, "raft_app", 0)
        legacy = {k: v for k, v in self.options.items() if k not in ("agent_scope", "selected_agents")}
        self.f.call(self.owner, self.path, method="PUT", json={**legacy, "open_limit": 8})
        current = self.f.call(self.owner, self.path).json
        self.assertEqual((current["agent_scope"], current["selected_agents"]), ("selected", [self.agent]))
        self.assertEqual(self.scan(32), ["DEV-1", "DEV-2"])
        with closing(self.f.connect()) as db:
            for i in (1, 2):
                self.assertIn(f"T-{i} since", ledger.get_task(db, projects.resolve(db, f"DEV-{i}"))["brief"])
        self.save(open_limit=8, daily_limit=8)
        self.assertEqual(self.scan(33), ["DEV-3", "DEV-4"])

    def test_selected_does_not_override_off_or_pause(self):
        import tasks_cue_pauses as pauses

        self.mixed_work(self.agent)
        self.save(agent_scope="selected", selected_agents=[self.agent])
        with closing(self.f.connect()) as db, write(db):
            delivery.save(db, self.agent, "off", 0)
        self.assertEqual(self.scan(31), [])
        with closing(self.f.connect()) as db, write(db):
            delivery.save(db, self.agent, "raft_app", 1)
            for key in ("T-1", "T-2"):
                pauses.save(db, projects.resolve(db, key), self.agent, "goal", "Pause", self.time(40))
        self.assertEqual(self.scan(32), [])
        self.assertEqual(self.scan(41), ["DEV-1"])

    def test_invalid_selection_is_rejected(self):
        for changes, code in (({"agent_scope": "unknown"}, 400), ({"selected_agents": "bad"}, 400),
                              ({"selected_agents": [self.key]}, 404), ({"selected_agents": ["missing"]}, 404)):
            self.f.call(self.owner, self.path, method="PUT",
                        json={**self.options, "agent_scope": "selected", **changes}, status=code)

    def test_diagnostic_exclusion_does_not_rescan_creations_per_ticket(self):
        for _ in range(3):
            self.create()
        with closing(self.f.connect()) as db:
            if self.postgres_dsn:
                at = self.time(15)
                _, plan = query_plan(db, lambda: list(diagnostics.candidates(
                    db, "T", self.options, datetime.fromisoformat(at), at)), "$.diagnostic_project")
                lookups = [node for node in plan if node.get("Alias") == "e"]
                self.assertEqual([node["Actual Loops"] for node in lookups], [1], plan)
                return
            statements = []
            db.set_trace_callback(statements.append)
            at = self.time(15)
            list(diagnostics.candidates(db, "T", self.options, datetime.fromisoformat(at), at))
            db.set_trace_callback(None)
            query, = (sql for sql in statements if "$.diagnostic_project" in sql)
            plan = db.execute("EXPLAIN QUERY PLAN " + query).fetchall()
            parents = {row[0]: row[3] for row in plan}
            # The installed planner chose events_action before checking current state.
            # No diagnostic creation lookup should depend on the outer ticket.
            lookups = [row for row in plan if row[3].startswith(("SEARCH e ", "SCAN e "))]
            self.assertTrue(lookups)
            for row in lookups:
                self.assertNotIn("CORRELATED", parents.get(row[1], ""))


class PickupAlertTest(DiagnosticsFixture):
    def test_ready_deadline_groups_arrivals_across_restarts_and_rearms(self):
        self.save(ready_minutes=90, in_progress_minutes=90, open_limit=5)
        tickets = [self.create() for _ in range(23)]
        self.assertEqual(self.scan(29), [])
        self.assertEqual(self.scan(30), ["DEV-1"])
        with closing(self.f.connect()) as db:
            case = ledger.get_task(db, projects.resolve(db, "DEV-1"))
            self.assertEqual(case["dri"], self.other)
            self.assertIn("23 affected", case["brief"])
            self.assertNotIn("Stalled work", case["brief"])
        tickets.append(self.create())
        self.assertEqual(self.scan(31), [])
        self.assertEqual(self.scan(32), [])
        for key in tickets:
            self.f.action(self.writer, "advance-task", {"id": key, "transition": "start", "note": "Picked up."})
        self.assertEqual(self.scan(33), [])
        self.create()
        self.assertEqual(self.scan(34), ["DEV-2"])

    def test_earlier_diagnostic_covers_the_same_ready_alert(self):
        self.save(open_limit=5)
        self.create()
        self.assertEqual(self.scan(10), ["DEV-1"])
        self.create()
        self.assertEqual(self.scan(30), [])
        self.assertEqual(self.scan(31), [])

    def test_no_new_alert_for_investigator_off_selection_or_private_boundary(self):
        self.create()
        self.save(ready_minutes=60, investigator=self.agent)
        self.assertEqual(self.scan(30), [])
        self.save(ready_minutes=60, agent_scope="selected", selected_agents=[])
        self.assertEqual(self.scan(31), [])
        self.save(ready_minutes=60)
        with closing(self.f.connect()) as db, write(db):
            delivery.save(db, self.agent, "off", 0)
        self.assertEqual(self.scan(32), [])
        with closing(self.f.connect()) as db, write(db):
            delivery.save(db, self.agent, "raft_app", 1)
            ring1.mark_private(db, "T", [self.key, self.agent])
        self.assertEqual(self.scan(33), [])

    def accept(self, ticket, kind, minute, *, idle=False, quiet=False, review=None, suffix=""):
        import tasks_app_wake_activity as activity
        import tasks_wake_members as wakes

        with closing(self.f.connect()) as db, write(db):
            task = ledger.get_task(db, projects.resolve(db, ticket))
            event = task["event_id"] if review is None else None
            cue = f"{kind}:{event if review is None else review}{suffix}"
            ref = f"receipt-{ticket}-{cue}-{minute}"
            member = SimpleNamespace(task_id=task["id"], ticket=ticket, kind=kind, key=cue, source_event=event)
            mode = "inbox" if quiet else "wake"
            wakes.record(db, recipient=self.agent, envelope=ref, members=[member], acceptance="accepted",
                         delivery=(mode, mode, "[]"), at=self.time(minute))
            if idle:
                activity.record_idle_recovery(db, self.agent, ref, self.time(minute))
            else:
                activity.record_acceptance(db, self.agent, None, ref, self.time(minute))

    def test_quiet_and_unrelated_receipts_do_not_exhaust_the_current_ready_item(self):
        self.save(ready_minutes=60, open_limit=4)
        ticket = self.create()
        for minute in (1, 2, 3):
            self.accept(ticket, "ready", minute, quiet=True)
        for minute in (4, 5):
            self.accept(ticket, "ready", minute)
        other = self.create()
        self.accept(other, "ready", 6)
        self.assertEqual(self.scan(7), [])
        self.accept(ticket, "ready", 8)
        self.assertEqual(self.scan(8), ["DEV-1"])
        self.assertEqual(self.scan(9), [])
        with closing(self.f.connect()) as db:
            self.assertIn("Reminder limit", ledger.get_task(db, projects.resolve(db, "DEV-1"))["title"])

    def test_idle_reminder_limit_and_ready_deadline_share_one_case(self):
        self.save(ready_minutes=60, open_limit=4)
        self.create()
        ticket = self.create()
        self.f.action(self.writer, "advance-task", {"id": ticket, "transition": "start", "note": "Check."})
        for minute in (22, 25, 28):
            self.accept(ticket, "in_progress", minute, idle=True)
        self.assertEqual(self.scan(30), ["DEV-1"])
        self.assertEqual(self.scan(33), [])
        with closing(self.f.connect()) as db:
            case = ledger.get_task(db, projects.resolve(db, "DEV-1"))
            self.assertIn("Reminder limit", case["title"])
            self.assertIn("2 affected", case["brief"])

    def test_only_outstanding_review_can_exhaust(self):
        self.save(ready_minutes=90)
        ticket = self.f.action(self.reader, "create-task", {
            "title": "Review sample", "step": "Read.", "project": "T",
        })["receipt"].split()[0]
        for number in (1, 2):
            self.f.action(self.reader, "delegate", {
                "id": ticket, "worker": self.agent, "role": "review", "brief": "Check output.",
            })
            for minute in (1, 4, 7):
                self.accept(ticket, "review", minute, idle=True, review=number)
            if number == 1:
                self.f.action(self.reader, "worker-handoff", {
                    "run": "W-1", "transition": "stop", "note": "Withdraw request.",
                })
                self.assertEqual(self.scan(8), [])
        self.assertEqual(self.scan(10), ["DEV-1"])
        self.assertEqual(self.scan(11), [])

    def test_reset_history_and_overlapping_counts_are_not_new_alerts(self):
        import tasks_app_wake_activity as activity

        self.save(ready_minutes=60)
        ticket = self.create()
        for minute in (1, 4):
            self.accept(ticket, "ready", minute, idle=True)
        self.assertEqual(self.scan(5), [])
        self.accept(ticket, "ready", 7, idle=True)
        with closing(self.f.connect()) as db, write(db):
            event = ledger.get_task(db, projects.resolve(db, ticket))["event_id"]
            activity.signed_recovery(db, self.agent, "T", event, self.time(8))
            status = activity.idle_recovery_status(db, self.agent, now=datetime.fromisoformat(self.time(9)),
                                                   visible=lambda project: project == "T")
            self.assertIn("last_exhausted", status)
        self.assertEqual(self.scan(9), [])

    def test_dependency_completion_cue_uses_the_current_blocker_event(self):
        self.save(ready_minutes=90)
        ticket = self.create()
        blocker = self.f.action(self.reader, "create-task", {
            "title": "Finish review", "step": "Check.", "project": "T",
        })["receipt"].split()[0]

        def advance(client, key, transition, **fields):
            self.f.action(client, "advance-task", {
                "id": key, "transition": transition, "note": "Check.", **fields,
            })
            with closing(self.f.connect()) as db:
                return ledger.get_task(db, projects.resolve(db, key))["event_id"]

        advance(self.reader, blocker, "start")
        advance(self.writer, ticket, "start")
        wait = advance(self.writer, ticket, "wait", blocked_by=blocker)
        done = advance(self.reader, blocker, "done")
        for minute in (1, 4, 7):
            self.accept(ticket, "ready", minute, suffix=f":{wait}:{done}")
        self.assertEqual(self.scan(8), ["DEV-1"])
