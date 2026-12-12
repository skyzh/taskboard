"""Drive the project owner API and independent scheduler with no carrier."""

from contextlib import closing
import json
from types import SimpleNamespace
from unittest.mock import patch

import tasks_core as ledger
import tasks_projects as projects
from taskboard_server import self_diagnostics as diagnostics
from tasks_storage import write
import test_tasks_service as service


class DeliveryDiagnosticsTest(service.BackendTestCase):
    def setUp(self):
        f = self.f = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        f.setUp()
        self.addCleanup(f.doCleanups)
        app = f.app(portal_reader=True, project_admin_subject=f.provider.people["Sam"]["sub"])
        self.owner, self.key = f.login(app, "Sam")
        self.writer, self.agent = f.login(app, "Avery")
        self.reader, self.other = f.login(app, "Blake")
        with closing(f.connect()) as db, write(db):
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
            return json.loads(ledger.save_task(db, None, args, [])).get("diagnostics", [])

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
        import tasks_agent_delivery as delivery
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
            db.execute("UPDATE projects SET dri = ? WHERE prefix = 'DEV'", (self.agent,))
        self.assertEqual(self.scan(20), [])
        self.f.call(self.owner, self.path, method="PUT", json=self.options, status=403)

    def test_signed_settings_and_readback(self):
        with closing(self.f.connect()) as db, write(db):
            for project in ("T", "DEV"):
                projects.set_owner(db, project, self.agent, True)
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
