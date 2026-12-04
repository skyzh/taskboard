"""Exercise project Advanced settings and the signed workflow limits."""

from contextlib import closing
import json
from unittest.mock import patch

import tasks_projects as projects
import tasks_ring1 as ring1
from tasks_storage import write
from tasks_workflow_settings import DEFAULTS
import test_tasks_service as fixtures


class WorkflowSettingsTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.app = self.board.app(portal_reader=True)
        self.owner, owner = self.board.login(self.app, "Avery")
        self.reader, self.reader_key = self.board.login(self.app, "Blake")
        with closing(self.board.connect()) as db, write(db):
            projects.set_owner(db, "T", owner, True)
            projects.register(db, "LAB", "A private sample", owner)
            ring1.mark_private(db, "LAB", [owner])
        self.path = "/api/v1/projects/T/advanced-settings"

    def save(self, revision=0, **settings):
        return self.board.call(
            self.owner, self.path, method="PUT", json={"revision": revision, "settings": {**DEFAULTS, **settings}},
        ).json

    def test_versioned_settings_are_visible_and_manager_editable_in_scope(self):
        initial = {"project": "T", "editable": True, "revision": 0, "settings": DEFAULTS}
        self.assertEqual(self.board.call(self.owner, self.path).json, initial)
        self.board.call(self.app.test_client(), self.path, status=401)
        self.board.call(self.reader, "/api/v1/projects/LAB/advanced-settings", status=404)
        self.assertEqual(self.board.call(self.reader, self.path).json, {**initial, "editable": False})
        self.board.call(self.reader, self.path, method="PUT", json={
            "revision": 0, "settings": DEFAULTS,
        }, status=403)
        self.board.call(self.owner, self.path, method="PUT", json={
            "revision": 0, "settings": {**DEFAULTS, "ask_warning_count": True},
        }, status=400)
        for invalid in (
            {"ready_backlog_enabled": 1}, {"ready_backlog_threshold": 0},
            {"park_advisory_hours": -1}, {"waiting_review_hours": 1.5},
        ):
            self.board.call(self.owner, self.path, method="PUT", json={
                "revision": 0, "settings": {**DEFAULTS, **invalid},
            }, status=400)

        saved = self.save(ask_warning_count=4, ask_warning_days=14, recipient_ask_limit=2,
                          writing_recommendation=3200, max_park_days=7, ready_backlog_enabled=False,
                          ready_backlog_threshold=6, park_advisory_hours=3, waiting_review_hours=3)
        self.assertEqual(saved["revision"], 1)
        self.assertEqual(self.board.call(self.owner, self.path).json, saved)
        self.assertEqual(self.board.call(self.owner, "/api/v1/projects/LAB/advanced-settings").json["settings"], DEFAULTS)
        self.board.call(self.owner, self.path, method="PUT", json={
            "revision": 0, "settings": DEFAULTS,
        }, status=409)
        fields = self.board.action(self.owner, "field-guidance", query_string={"project": "T"})
        self.assertEqual(fields["writing_recommendation"], 3200)
        machine = self.board.action(self.owner, "project-advanced-settings", query_string={"project": "T"})
        self.assertEqual({key: machine[key] for key in saved}, saved)
        restored = self.board.action(self.owner, "set-project-advanced-settings", {
            "project": "T", "revision": "1", "settings": DEFAULTS,
        })
        self.assertEqual((restored["revision"], restored["settings"]), (2, DEFAULTS))

    def test_hourly_inventory_applies_advanced_grace_at_the_exact_boundary(self):
        args = {"project": "T"}
        with patch("tasks_core.timestamp", return_value="2030-04-01T17:00:00Z"):
            for title in ("Sample Park", "Sample Ready"):
                self.board.action(self.owner, "create-task", {"title": title, "step": "Read the sample."})
            self.board.action(self.owner, "advance-task", {
                "id": "T-1", "transition": "park", "note": "Review later.",
                "defer_until": "2030-04-01T17:05:00Z",
            })
            self.board.action(self.owner, "handoff", {
                "id": "T-2", "owner": self.reader_key, "note": "Review the sample.",
            })
        self.save(ready_pickup_grace_minutes=10, park_overdue_grace_minutes=5)

        for now, expected in (("2030-04-01T17:09:59Z", "pending"), ("2030-04-01T17:10:00Z", "met")):
            with patch("tasks_core.timestamp", return_value=now):
                for scope, ticket, due in (("ready", "T-2", "17:10:00"), ("parked", "T-1", "17:05:00")):
                    item, = self.board.action(self.owner, "hourly-alert-inventory", query_string={
                        **args, "scope": scope, "ticket": ticket,
                    })["items"]
                    self.assertEqual(item["state"], scope)
                    self.assertEqual(item["condition"]["status"], expected)
                    self.assertEqual(item["condition"]["due_at"], f"2030-04-01T{due}+00:00")

    def test_writing_recommendation_reaches_create_edit_and_start(self):
        self.save(writing_recommendation=80)
        detail = "a" * 81
        task = {"title": "Check the sample", "brief": detail, "step": "Run the fixture."}
        rejected = self.board.action(self.owner, "create-task", task, status=400)
        self.assertEqual((rejected["code"], rejected["limit"]), ("TEXT_LENGTH_CONFIRMATION_REQUIRED", 80))
        accepted = self.board.action(self.owner, "create-task", {**task, "force_text": True})
        ticket = accepted["receipt"].split()[0]
        edit = {"id": ticket, "reason": "Revise the example.", "brief": detail + "b"}
        self.assertEqual(self.board.action(self.owner, "edit-task-details", edit, status=400)["limit"], 80)
        self.board.action(self.owner, "edit-task-details", {**edit, "force_text": True})
        start = {"id": ticket, "transition": "start", "note": detail}
        self.assertEqual(self.board.action(self.owner, "advance-task", start, status=400)["limit"], 80)
        self.board.call(self.owner, f"/api/v1/tasks/{ticket}/transition", method="POST", json={
            "transition": "start", "note": detail, "force_text": True,
        })
        inherited = self.board.action(self.owner, "create-task", {**task, "project": "LAB"})
        self.assertTrue(inherited["receipt"].startswith("LAB-"))

    def test_maximum_park_time_blocks_changes_and_preserves_existing_schedules(self):
        now = "2030-04-01T18:00:00Z"
        with patch("tasks_core.timestamp", return_value=now):
            for title in ("Existing", "Exact boundary", "Later"):
                self.board.action(self.owner, "create-task", {"title": title, "step": "Read the fixture."})

            def advance(ticket, transition, status=200, **fields):
                return self.board.action(self.owner, "advance-task", {
                    "id": ticket, "transition": transition, "note": "Check the sample.", **fields,
                }, status=status)

            previous = "2030-04-10T18:00:00Z"
            advance("T-1", "park", defer_until=previous)
            self.save(max_park_days=2)
            retained = self.board.action(self.owner, "task", query_string={"id": "T-1"})
            self.assertEqual(retained["task"]["context"]["defer_until"], previous)
            advance("T-1", "park", defer_until=previous)
            advance("T-1", "remind", status=409, defer_until="2030-04-11T18:00:00Z")
            advance("T-2", "park", defer_until="2030-04-03T18:00:00Z")
            advance("T-3", "park", status=409, defer_until="2030-04-03T18:00:01Z")
            self.board.call(self.owner, "/api/v1/tasks/T-3/parking", method="POST",
                            json={"note": "Check later.", "review_after": "2030-04-04"}, status=409)
            advance("T-1", "unpark")


    def test_previous_settings_document_preserves_both_revisit_settings(self):
        saved = self.save(park_advisory_hours=3, waiting_review_hours=3)
        previous_shape = {key: value for key, value in DEFAULTS.items()
                          if key not in ("park_advisory_hours", "waiting_review_hours")}
        updated = self.board.call(self.owner, self.path, method="PUT", json={
            "revision": saved["revision"],
            "settings": {**previous_shape, "park_overdue_grace_minutes": 30},
        }).json
        self.assertEqual(updated["settings"], {**saved["settings"], "park_overdue_grace_minutes": 30})

    def test_park_advisory_uses_the_same_exact_boundary_in_the_browser_and_signed_actions(self):
        now, latest = "2030-04-01T18:00:00Z", "2030-04-01T21:00:00Z"
        self.save(park_advisory_hours=3, max_park_days=2)
        with patch("tasks_core.timestamp", return_value=now):
            for title in ("Below", "At", "After", "Remind", "Date only", "Beyond hard cap"):
                self.board.action(self.owner, "create-task", {"title": title, "step": "Read the fixture."})

            def park(ticket, at, status=200, **fields):
                return self.board.call(self.owner, f"/api/v1/tasks/{ticket}/parking", method="POST", json={
                    "at": at, "time_zone": "America/Los_Angeles", "note": "Review the sample.", **fields,
                }, status=status).json

            def advance(ticket, transition, status=200, **fields):
                return self.board.action(self.owner, "advance-task", {
                    "id": ticket, "transition": transition, "note": "Review the sample.", **fields,
                }, status=status)

            def task(ticket):
                return self.board.action(self.owner, "task", query_string={"id": ticket})["task"]

            park("T-1", "2030-04-01T13:59:59")
            advance("T-2", "park", defer_until=latest)
            previous = task("T-3")
            warning = park("T-3", "2030-04-01T14:00:01", status=409)
            signed_warning = advance("T-3", "park", status=409, defer_until="2030-04-01T21:00:01Z")
            self.assertEqual(warning, signed_warning)
            self.assertEqual(warning["code"], "PARK_ADVISORY_CONFIRMATION_REQUIRED")
            self.assertEqual(warning["suggested_latest_at"], latest)
            self.assertEqual(warning["feedback"][0]["override"], "confirm_long_park")
            self.assertEqual(task("T-3")["event_id"], previous["event_id"])
            park("T-3", "2030-04-01T14:00:01", confirm_long_park=True)
            self.assertEqual(task("T-3")["context"]["defer_until"], "2030-04-01T21:00:01Z")
            advance("T-3", "park", defer_until="2030-04-01T21:00:01Z")

            due = "2030-04-01T22:00:00Z"
            reminder_path = "/api/v1/tasks/T-4/reminder"
            reminder = {"at": "2030-04-01T15:00:00", "time_zone": "America/Los_Angeles"}
            warned = self.board.call(self.owner, reminder_path, method="PUT", json=reminder, status=409).json
            self.assertEqual(warned, warning)
            code, _, error = self.board.shared_cli(self.owner, "remind", "T-4", "--until", due)
            self.assertNotEqual(code, 0)
            self.assertIn(latest, error)
            self.assertIn("--confirm-long-park", error)
            summarized = json.dumps({"ok": False, "error": {
                "fault_domain": None,
                "message": f"service action answered HTTP 409 {warning['code']}:\n  • {warning['error']}",
            }})
            code, _, error = self.board.shared_cli(
                self.owner, "remind", "T-4", "--until", due, carrier_errors={"advance-task": summarized},
            )
            self.assertEqual(code, 1)
            self.assertIn(latest, error)
            self.assertIn("--confirm-long-park", error)
            self.assertNotIn("outcome unknown", error)
            code, output, error = self.board.shared_cli(self.owner, "remind", "T-4", "--until", due, "--confirm-long-park")
            self.assertEqual((code, error), (0, ""))
            self.assertIn("Reminder updated", output)
            self.assertEqual(task("T-4")["context"]["defer_until"], due)

            self.assertEqual(advance("T-5", "park", status=409, review_after="2030-04-02"), warning)
            code, _, error = self.board.shared_cli(self.owner, "park", "T-5", "Review the sample.",
                                                   "--review-after", "2030-04-02", "--confirm-long-park")
            self.assertEqual((code, error), (0, ""))
            self.assertEqual(task("T-5")["context"]["defer_until"], "2030-04-02T07:00:00Z")
            rejected = advance("T-6", "park", status=409, defer_until="2030-04-04T18:00:00Z",
                               confirm_long_park=True)
            self.assertIn("no more than 2 days", rejected["error"])
