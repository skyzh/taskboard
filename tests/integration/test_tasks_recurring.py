"""Run the recurring workflow with a disposable ledger and explicit UTC clock."""

from tools.checkout import ROOT

from argparse import Namespace
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from PIL import Image
from legacy_parking import seed_legacy_park
from taskboard_cli import main as tasks_main
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool
from taskboard_server.migrate import PROFILE_SHORT_ROLE, DROP_CREATE_RECEIPTS, migrate, postgres_engine
from taskboard_server.ready_wake import ReadyWakeEventChanged, launch_ready_wake
import tasks_core
import tasks_maintenance
import tasks_projects
from tasks_queries import BoardQueries
import tasks_recurring
import tasks_ring1
from tasks_storage import SCHEMA_REVISION_TABLE, write
import test_tasks_service as service_fixture


ZERO = "2026-11-20T00:00:00Z"
FOUR = "2026-11-20T04:00:00Z"
EIGHT = "2026-11-20T08:00:00Z"
TWELVE = "2026-11-20T12:00:00Z"
SIXTEEN = "2026-11-20T16:00:00Z"
TWENTY = "2026-11-20T20:00:00Z"


def replay_project_tick(test, fixture, app, open_board):
    manager, manager_key = fixture.login(app, "Avery")
    cookie = manager.get_cookie(
        "raft_board_session", domain=urlsplit(service_fixture.ORIGIN).hostname, path=service_fixture.BASE + "/",
    )
    duplicate = app.test_client()
    duplicate.set_cookie(cookie.key, cookie.value, domain=cookie.domain, path=cookie.path)
    owner, owner_key = fixture.login(app, "Blake")
    with open_board() as db, write(db):
        tasks_projects.register(db, "OPS", "Operations", manager_key)
        tasks_projects.register(db, "LAB", "Lab", owner_key)
        schedule = Namespace(maintenance_next_at=FOUR, maintenance_hours=4)
        tasks_maintenance.seed(db, "OPS", manager_key, schedule, ZERO, live=True)
        tasks_maintenance.seed(db, "LAB", owner_key, schedule, ZERO, live=True)
        tasks_recurring.create_definition(
            db, manager_key, "legacy", "Legacy review", "Read the sample.", 4, FOUR, ZERO,
        )

    definition = {
        "key": "sample", "title": "Review the sample", "step": "Read the sample.",
        "cadence_hours": 4, "next_at": FOUR,
    }
    with patch("tasks_core.timestamp", return_value=ZERO):
        result = fixture.action(owner, "recurring-add", {**definition, "project": "OPS"})
        bound = result["receipt"].split()[0]
        test.assertEqual(result["ticket"], "OPS-1")
        test.assertTrue(result["receipt"].endswith(" · OPS-1"))
        schedule = fixture.action(owner, "recurring-show", query_string={"id": bound})
        canonical = fixture.action(owner, "recurring-show", query_string={"ticket": result["ticket"]})
        test.assertEqual(canonical, schedule)
        test.assertEqual((schedule["project"], schedule["reusable_ticket"]["key"]), ("OPS", "OPS-1"))
        parked = fixture.action(owner, "task", query_string={"id": "OPS-1"})
        test.assertEqual((parked["task"]["state"], parked["task"]["action"]), ("parked", "add"))
        retry = fixture.action(owner, "recurring-add", {**definition, "project": "OPS"})
        test.assertEqual(retry["ticket"], result["ticket"])
        test.assertTrue(retry["receipt"].startswith(f"{bound} · Existing recurrence"))
        test.assertIsNone(parked["task"]["reminder"])
        fixture.action(owner, "recurring-add", {**definition, "project": "LAB"}, status=409)
        fixture.action(owner, "recurring-add", {**definition, "key": "lab", "project": "LAB"})

    def run_tick(client):
        return fixture.action(client, "recurring-tick", {"project": "OPS"})

    with patch("tasks_core.timestamp", return_value=EIGHT):
        fixture.action(owner, "recurring-tick", {"project": "OPS"}, status=403)
        fixture.action(manager, "recurring-tick", {"project": "LAB"}, status=403)
        fixture.action(manager, "recurring-tick", {"project": "OPS", "as_of": TWELVE}, status=400)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = sorted(pool.map(run_tick, (manager, duplicate)), key=lambda result: result["issued"])
        test.assertEqual(
            [{key: result[key] for key in ("project", "as_of", "expected", "issued", "unissued")} for result in results],
            [
                {"project": "OPS", "as_of": EIGHT, "expected": 0, "issued": 0, "unissued": 0},
                {"project": "OPS", "as_of": EIGHT, "expected": 4, "issued": 2, "unissued": 2},
            ],
        )
        status, output, errors = fixture.shared_cli(manager, "recurring-tick", "--project", "OPS")
        test.assertEqual((status, errors), (0, ""))
        test.assertEqual(json.loads(output)["issued"], 0)

        schedules = "/api/v1/schedules"
        selection = {"project": "OPS"}
        own_list = fixture.call(owner, schedules, query_string=selection).json
        self_schedule, = own_list["recurring"]
        test.assertEqual(self_schedule["id"], bound)
        test.assertIsNone(own_list["maintenance"]["schedule"])
        test.assertEqual(fixture.call(owner, schedules, query_string={"project": "T"}).json["recurring"], [])
        managed_list = fixture.call(manager, schedules, query_string=selection).json
        test.assertEqual(managed_list["recurring"], [])
        managed = managed_list["maintenance"]["schedule"]
        self_detail = fixture.call(owner, f"{schedules}/{bound}").json
        test.assertEqual((self_detail["project"], self_detail["kind"], self_detail["schedule"], self_detail["owner_choices"]),
                         ("OPS", "recurring", self_schedule, []))
        first_run, missed_run = self_detail["runs"]
        test.assertEqual((first_run["task_key"], first_run["due_at"], first_run["issued_at"], first_run["state"]),
                         ("OPS-1", EIGHT, EIGHT, "issued"))
        test.assertEqual((missed_run["task_key"], missed_run["due_at"], missed_run["state"]), (None, FOUR, "missed"))
        managed_detail = fixture.call(manager, f"{schedules}/{managed['id']}", query_string=selection).json
        test.assertEqual((managed_detail["project"], managed_detail["kind"], managed_detail["schedule"]),
                         ("OPS", "maintenance", managed))
        test.assertEqual(managed_detail["owner_choices"], managed_list["maintenance"]["owner_choices"])
        test.assertTrue(managed_detail["editable"])
        test.assertTrue(self_detail["editable"])
        peer_detail = fixture.call(manager, f"{schedules}/{bound}", query_string=selection).json
        test.assertEqual(peer_detail["runs"], self_detail["runs"])
        test.assertFalse(peer_detail["editable"])
        for client, identifier, request_scope in (
            (owner, managed["id"], selection),
            (owner, bound, {"project": "LAB"}),
            (owner, "R-9999", selection),
        ):
            fixture.call(client, f"{schedules}/{identifier}", query_string=request_scope, status=404)
        anonymous = app.test_client()
        public_detail = fixture.call(anonymous, f"{schedules}/{bound}").json
        test.assertEqual(public_detail["runs"], self_detail["runs"])
        test.assertFalse(public_detail["editable"])
        test.assertFalse(public_detail["schedule"]["can_complete_review"])
        test.assertIn("step", self_detail["schedule"])
        test.assertNotIn("step", public_detail["schedule"])
        fixture.call(anonymous, f"{schedules}/{managed['id']}", status=404)
        for viewer, other_viewer, task, identifier in (
            (manager, owner, "OPS-2", managed["id"]), (owner, manager, "OPS-1", bound),
        ):
            detail = fixture.call(viewer, f"/api/v1/tasks/{task}").json["recurring_runs"]
            test.assertEqual((detail["schedule_id"], detail["project"]), (identifier, "OPS"))
            test.assertNotIn("recurring_runs", fixture.call(other_viewer, f"/api/v1/tasks/{task}").json)

        with open_board() as db:
            test.assertEqual([tuple(row) for row in db.execute(
                "SELECT project_prefix, dri FROM tasks ORDER BY id",
            )], [("OPS", owner_key), ("LAB", owner_key), ("OPS", manager_key)])
            test.assertEqual([tuple(row) for row in db.execute(
                "SELECT next_at, COUNT(*) FROM recurring_definitions GROUP BY next_at ORDER BY next_at",
            )], [(FOUR, 3), (TWELVE, 2)])
            test.assertEqual([tuple(row) for row in db.execute(
                "SELECT scope, actor FROM audit_events WHERE operation = 'recurring-tick' ORDER BY id",
            )], [("private", manager_key), ("private", manager_key)])
            operator = Namespace(command="recurring-tick", as_of=EIGHT, deferrals_only=False)
            test.assertEqual(json.loads(tasks_core.save_task(db, operator, []))["issued"], 3)
            test.assertEqual([tuple(row) for row in db.execute(
                "SELECT project_prefix, COUNT(*) FROM tasks GROUP BY project_prefix ORDER BY project_prefix",
            )], [("LAB", 2), ("OPS", 2), ("T", 1)])


def replay_ticket_recurrence(test, fixture, app, open_board):
    owner, key = fixture.login(app, "Avery")
    peer, peer_key = fixture.login(app, "Blake")
    with open_board() as db, write(db):
        tasks_projects.register(db, "COURSE", "Sample Course", key)
        tasks_projects.register(db, "LAB", "Sample Lab", key)
    created = fixture.action(owner, "create-task", {
        "project": "COURSE", "title": "Review sample", "step": "Check the sample.",
        "label": "Initial sample", "url": "https://example.test/initial-sample",
    })
    ticket = created["receipt"].split()[0]
    path = f"/api/v1/tasks/{ticket}"

    def bound_schedule(viewer, reference, project=None):
        with open_board() as db:
            queries = BoardQueries(db, service_fixture.ORIGIN + service_fixture.BASE, principal=viewer)
            return queries.schedule_detail_for_ticket(tasks_projects.resolve(db, reference), viewer, project)

    enabled = {"change": "enable", "cadence_hours": 4, "next_at": FOUR}
    test.assertTrue(fixture.call(owner, path).json["can_enable_recurrence"])
    test.assertNotIn("can_enable_recurrence", fixture.call(peer, path).json)
    with patch("tasks_core.timestamp", return_value=ZERO):
        fixture.call(peer, path + "/recurrence", method="POST", json=enabled, status=403)
        code, output, errors = fixture.shared_cli(
            owner, "ticket-recurrence", ticket, "enable", "--cadence-hours", "4", "--next-at", FOUR,
        )
        test.assertEqual((code, errors), (0, ""))
        test.assertIn("Recurrence enabled", output)
        fixture.action(owner, "ticket-recurrence", {"id": ticket, **enabled}, status=409)
        test.assertEqual(fixture.action(owner, "recurring-tick", {"project": "COURSE"})["issued"], 0)
        fixture.action(owner, "edit-task-details", {
            "id": ticket, "title": "Review the updated sample", "brief": "Use the revised fixture format.",
            "reason": "Update the instructions.", "label": "Edit evidence", "url": "https://example.test/edit",
        })
    record = fixture.call(owner, path).json
    test.assertEqual(record["task"]["state"], "parked")
    test.assertEqual(record["recurrence"]["next_at"], FOUR)
    schedule_path = f"/api/v1/schedules/{record['recurrence']['id']}"
    with patch("tasks_core.timestamp", return_value=ZERO):
        detail = fixture.call(peer, schedule_path).json
        test.assertEqual(bound_schedule(peer_key, ticket), detail)
        test.assertEqual(detail["schedule"]["ticket"], ticket)
        team = fixture.call(peer, "/api/v1/schedules", query_string={"view": "team", "project": "COURSE"}).json
        test.assertEqual(team["recurring"][0]["ticket"], ticket)
    test.assertNotIn("unpark", record["transition_actions"])
    test.assertFalse(record["can_edit_parking"])
    test.assertFalse(record["can_close"])
    test.assertIn("Cancel recurrence", record["move_block_reason"])
    test.assertIn("Cancel recurrence", record["ownership_block_reason"])
    test.assertNotIn("move_destinations", record)
    test.assertFalse(record["ownership_actions"])
    fixture.action(owner, "close-task", {"id": ticket, "reason": "Close early."}, status=409)
    fixture.action(owner, "move-task", {"id": ticket, "project": "LAB"}, status=409)
    fixture.action(owner, "change-ownership", {"id": ticket, "action": "unassign", "reason": "Clear owner."}, status=409)
    fixture.action(owner, "change-ownership", {
        "id": ticket, "action": "reassign", "owner": peer_key, "reason": "Change owner.",
    }, status=409)
    for transition, arguments in (("unpark", {}), ("remind", {"defer_until": FOUR})):
        fixture.action(owner, "advance-task", {
            "id": ticket, "transition": transition, "note": "Early return.", **arguments,
        }, status=409)
    test.assertFalse(fixture.call(peer, path).json["recurrence"]["editable"])
    schedule = record["recurrence"]["id"]
    for references in ({}, {"id": schedule, "ticket": ticket}):
        fixture.action(owner, "recurring-state", {"change": "pause", **references}, status=400)
        fixture.action(owner, "complete-recurring-review", {"note": "Sample passed.", **references}, status=400)
    fixture.action(owner, "recurring-state", {"ticket": ticket, "change": "adopt"}, status=400)
    fixture.action(peer, "recurring-state", {"ticket": ticket, "change": "pause"}, status=403)
    with patch("tasks_core.timestamp", return_value=EIGHT):
        tick = fixture.action(owner, "recurring-tick", {"project": "COURSE"})
        test.assertEqual((tick["issued"], tick["unissued"]), (1, 1))
        test.assertEqual(fixture.action(owner, "recurring-tick", {"project": "COURSE"})["issued"], 0)
        first = fixture.action(owner, "task", query_string={"id": ticket})
        work = first["task"]
        test.assertEqual((work["title"], first["brief"], work["note"]),
                         ("Review the updated sample", "Use the revised fixture format.", "Check the sample."))
        initial_link = {"label": "Initial sample", "url": "https://example.test/initial-sample", "unavailable": False}
        test.assertEqual(work["links"], [initial_link])
        issued = fixture.action(owner, "task-activity", query_string={"id": ticket})["items"][0]
        test.assertEqual((issued["id"], issued["note"], issued["links"]),
                         (work["event_id"], "Recurring review is due.", [initial_link]))
        fixture.action(owner, "handoff", {"id": ticket, "owner": peer_key, "note": "Hand off review."}, status=409)
        fixture.action(owner, "advance-task", {"id": ticket, "transition": "start", "note": "Review the sample."})
        ready_to_complete = fixture.call(owner, path).json
        test.assertNotIn("done", ready_to_complete["transition_actions"])
        fixture.action(owner, "advance-task", {
            "id": ticket, "transition": "done", "note": "Sample passed.",
        }, status=409)
        test.assertTrue(fixture.call(owner, path).json["recurrence"]["can_complete_review"])
        completion = {"ticket": ticket, "note": "Sample passed."}
        fixture.action(peer, "complete-recurring-review", completion, status=403)
        completed = fixture.action(owner, "complete-recurring-review", completion)
        test.assertEqual(completed["receipt"], f"{ticket} · Recurring review recorded")
        fixture.action(owner, "complete-recurring-review", completion, status=409)
        paused = fixture.call(owner, path + "/recurrence", method="POST", json={"change": "pause"}).json
        test.assertEqual(paused["receipt"], f"{ticket} · Paused")
        test.assertEqual(
            fixture.action(owner, "recurring-state", {"ticket": ticket, "change": "pause"})["receipt"],
            paused["receipt"],
        )
        resumed = fixture.call(owner, path + "/recurrence", method="POST", json={
            "change": "resume", "cadence_hours": 6, "next_at": TWELVE,
        }).json
        test.assertEqual(resumed["receipt"], f"{ticket} · Active")
        fixture.action(owner, "recurring-state", {"ticket": ticket, "change": "resume", "next_at": TWELVE}, status=409)
    record = fixture.call(owner, path).json
    test.assertEqual((record["task"]["state"], record["recurrence"]["last_reviewed_at"],
                      record["recurrence"]["cadence_hours"]), ("parked", EIGHT, 6))
    with patch("tasks_core.timestamp", return_value=EIGHT):
        report = fixture.call(owner, f"/api/v1/schedules/{record['recurrence']['id']}").json["schedule"]
    completed, missed = report["recent_occurrences"]
    test.assertEqual(report["owner_profile"]["id"], key)
    test.assertEqual((completed["actor"], completed["actor_profile"]["id"]), (key, key))
    test.assertNotIn("actor", missed)
    test.assertNotIn("actor_profile", missed)
    activity = fixture.action(owner, "task-activity", query_string={"id": ticket})
    test.assertEqual([run["state"] for run in activity["recurrence_runs"]], ["completed", "missed"])
    test.assertEqual(sum(item["action"] == "unpark" for item in activity["items"]), 1)
    with patch("tasks_core.timestamp", return_value=EIGHT):
        for change in ("pause", "cancel"):
            hint = f"Recurrence {change} does not accept a note."
            note = {"change": change, "note": "Keep the reason in Activity."}
            for action, reference in (("ticket-recurrence", {"id": ticket}),
                                      ("recurring-state", {"ticket": ticket}), ("recurring-state", {"id": schedule})):
                rejected = fixture.action(owner, action, {**reference, **note}, status=400)
                message = rejected["feedback"][0]["message"]
                test.assertIn(hint, message)
                test.assertIn("--cadence-hours and --next-at", message)
            code, _, errors = fixture.shared_cli(owner, "ticket-recurrence", ticket, change, "--note", note["note"])
            test.assertEqual(code, 1)
            test.assertIn(hint, errors)
            test.assertEqual(fixture.call(owner, path).json["recurrence"], record["recurrence"])
            test.assertEqual(fixture.action(owner, "task-activity", query_string={"id": ticket}), activity)
        code, output, errors = fixture.shared_cli(owner, "ticket-recurrence", ticket, "cancel")
        test.assertEqual((code, errors), (0, ""))
        test.assertIn(f"{ticket} · Canceled", output)
        test.assertEqual(
            fixture.action(owner, "recurring-state", {"ticket": ticket, "change": "cancel"})["receipt"],
            f"{ticket} · Canceled",
        )
        legacy = {"id": schedule, "change": "cancel"}
        mirrored = fixture.action(owner, "recurring-state", legacy, query_string={"id": schedule})
        test.assertEqual(mirrored["receipt"], f"{schedule} · Canceled")
    with patch("tasks_core.timestamp", return_value=TWELVE):
        test.assertEqual(fixture.action(owner, "recurring-tick", {"project": "COURSE"})["issued"], 0)
    test.assertEqual(fixture.call(owner, path).json["recurrence"]["state"], "canceled")
    fixture.action(owner, "change-ownership", {
        "id": ticket, "action": "reassign", "owner": peer_key, "reason": "Change owner after cancellation.",
    })
    moved = fixture.action(owner, "move-task", {"id": ticket, "project": "LAB"})["key"]
    test.assertTrue(moved.startswith("LAB-"))
    moved_activity = fixture.action(peer, "task-activity", query_string={"id": moved})
    test.assertEqual([run["state"] for run in moved_activity["recurrence_runs"]], ["completed", "missed"])
    test.assertEqual(moved_activity["recurrence_runs"][0]["task_key"], moved)
    with patch("tasks_core.timestamp", return_value=TWELVE):
        detail = bound_schedule(peer_key, moved, project="COURSE")
        test.assertEqual(detail, fixture.call(peer, schedule_path, query_string={"project": "COURSE"}).json)
        test.assertEqual(detail["schedule"]["ticket"], moved)
        test.assertIsNone(bound_schedule(peer_key, moved, project="LAB"))
    dependent = fixture.action(owner, "create-task", {
        "project": "COURSE", "title": "Check dependent sample", "step": "Wait for sample.",
    })["receipt"].split()[0]
    dependent_path = f"/api/v1/tasks/{dependent}"
    with open_board() as db, write(db):
        seed_legacy_park(db, dependent, ticket, "Wait for the earlier sample.", "Wait for its outcome.")
    before = fixture.call(owner, dependent_path).json
    test.assertNotIn("can_enable_recurrence", before)
    fixture.call(owner, dependent_path + "/recurrence", method="POST", json=enabled, status=409)
    test.assertEqual(fixture.call(owner, dependent_path).json["task"]["context"], before["task"]["context"])
    test.assertIsNone(bound_schedule(key, dependent))
    with open_board() as db, write(db):
        tasks_ring1.mark_private(db, "LAB", [key])
    test.assertIsNone(bound_schedule(peer_key, moved))
    test.assertIsNone(bound_schedule(None, moved))
    test.assertEqual(bound_schedule(key, moved)["schedule"]["ticket"], moved)
    hidden_anchor = fixture.call(peer, schedule_path).json
    test.assertNotIn("ticket", hidden_anchor["schedule"])
    test.assertIsNone(hidden_anchor["schedule"]["reusable_ticket"])
    with open_board() as db, write(db):
        tasks_ring1.set_member(db, "LAB", peer_key, True)
        tasks_ring1.mark_private(db, "COURSE", [key])
    fixture.call(peer, f"/api/v1/tasks/{moved}")
    fixture.call(peer, schedule_path, status=404)
    test.assertIsNone(bound_schedule(peer_key, moved))


def replay_ticket_recurrence_reversal(test, fixture, app, open_board):
    owner, owner_key = fixture.login(app, "Avery")
    peer, peer_key = fixture.login(app, "Blake")
    with open_board() as db, write(db):
        tasks_projects.set_owner(db, "T", owner_key, True)
    fixture.action(owner, "set-wake-subscription", {"event_type": "owned-ready", "enabled": "true"})

    def create(title):
        return fixture.action(owner, "create-task", {
            "title": title, "step": "Read the sample.",
        })["receipt"].split()[0]

    def recurrence(ticket, change, **fields):
        return fixture.action(owner, "ticket-recurrence", {"id": ticket, "change": change, **fields})["receipt"]

    def lookup(ticket, key="ticket"):
        return fixture.action(owner, "recurring-show", query_string={key: ticket})

    def detail(ticket):
        return fixture.call(owner, f"/api/v1/tasks/{ticket}").json

    def advance(ticket, change, note, **fields):
        return fixture.action(owner, "advance-task", {"id": ticket, "transition": change, "note": note, **fields})

    def tick():
        return fixture.action(owner, "recurring-tick", {"project": "T"})

    for case in ("before-first", "issued", "expired", "started", "reviewed", "already-canceled"):
        with test.subTest(case=case), patch("tasks_core.timestamp", return_value=ZERO) as clock:
            ticket = create(f"Review sample in {case} case")
            unrelated = create(f"Recheck unrelated sample in {case} case")
            advance(unrelated, "park", "Check the independent timing.", defer_until=TWELVE)
            original = detail(ticket)["task"]
            test.assertEqual(original["dri"], owner_key)
            old = recurrence(ticket, "enable", cadence_hours=4, next_at=FOUR).split()[-1]
            test.assertEqual(lookup(ticket)["id"], old)
            if case != "before-first":
                clock.return_value = FOUR
                tick()
            if case in ("started", "reviewed"):
                advance(ticket, "start", "Read the first scheduled sample.")
                recurrence(ticket, "complete", note="The checked sample passed.", details="Two independent results.")
            if case == "reviewed":
                advance(ticket, "update", "Waiting for the next scheduled sample.")
                fixture.action(owner, "record-checkpoint", {"id": ticket, "note": "Report delivered."})
            if case == "started":
                clock.return_value = EIGHT
                tick()
            if case == "expired":
                clock.return_value = EIGHT
                expired, = lookup(old, key="id")["recent_occurrences"]
                test.assertEqual((expired["due_at"], expired["status"]), (FOUR, "missed"))
            before = detail(ticket)["task"]
            if case == "started":
                advance(ticket, "start", "Continue reading the second sample.")
            elif case == "already-canceled":
                recurrence(ticket, "cancel")
                advance(ticket, "start", "Read the sample before its independent revisit.")
                advance(ticket, "park", "Keep the independent revisit.", defer_until=TWENTY)
            task_path = f"/api/v1/tasks/{ticket}"
            fixture.call(peer, task_path + "/recurrence", method="POST", json={"change": "disable"}, status=403)
            activity_params = {"id": ticket}
            activity = fixture.action(owner, "task-activity", query_string=activity_params)["items"]
            with open_board() as db:
                key = tasks_projects.resolve(db, ticket)
                run_count = db.execute("SELECT COUNT(*) FROM recurring_definitions").fetchone()[0]
            if case == "before-first":
                result, output, errors = fixture.shared_cli(owner, "ticket-recurrence", ticket, "disable")
                test.assertEqual((result, errors), (0, ""))
                test.assertIn(f"{ticket} · Recurrence disabled", output)
            else:
                test.assertEqual(recurrence(ticket, "disable"), f"{ticket} · Recurrence disabled")
            replacement = detail(ticket)
            test.assertNotIn("recurrence", replacement)
            task = replacement["task"]
            test.assertEqual((task["id"], task["dri"], task["title"]),
                             (original["id"], original["dri"], original["title"]))
            test.assertEqual(task["state"], {"started": "in_progress", "already-canceled": "parked"}.get(case, "ready"))
            test.assertEqual(task["note"], {
                "started": "Continue reading the second sample.",
                "reviewed": "Read the first scheduled sample.",
                "already-canceled": "Keep the independent revisit.",
            }.get(case, "Read the sample."))
            test.assertEqual(recurrence(ticket, "disable"), f"{ticket} · Recurrence disabled")
            test.assertEqual(detail(ticket), replacement)
            test.assertEqual(fixture.action(owner, "task-activity", query_string=activity_params)["items"][1:], activity)
            test.assertEqual(detail(unrelated)["task"]["reminder"]["at"], TWELVE)
            fixture.action(owner, "recurring-show", query_string={"ticket": ticket}, status=404)
            archived = fixture.call(owner, f"/api/v1/schedules/{old}").json
            test.assertNotIn("ticket", archived["schedule"])
            test.assertEqual((archived["schedule"]["state"], archived["schedule"]["former_ticket"]["key"],
                              archived["schedule"]["can_complete_review"]), ("canceled", ticket, False))
            expected_states = {"before-first": [], "expired": ["missed", "missed"],
                               "started": ["canceled", "completed"], "reviewed": ["completed"]}
            test.assertEqual([run["state"] for run in archived["runs"]], expected_states.get(case, ["canceled"]))
            if case == "expired":
                test.assertEqual([run["status"] for run in lookup(old, key="id")["recent_occurrences"]],
                                 ["missed", "missed"])
            if case == "started":
                canceled, completed = archived["runs"]
                test.assertEqual((canceled["started_at"], canceled["terminal_at"]), (EIGHT, EIGHT))
                test.assertEqual(completed["outcome"]["note"], "The checked sample passed.")
                fixture.action(owner, "complete-recurring-review", {"id": old, "note": "Record another outcome."},
                               status=409)
                advance(ticket, "done", "Ordinary sample review finished.")
            if case == "issued":
                test.assertNotEqual(task["event_id"], before["event_id"])
                with open_board() as db:
                    transport = Mock()
                    with test.assertRaises(ReadyWakeEventChanged):
                        launch_ready_wake(db, project="T", task=ticket, event_id=before["event_id"],
                                          recipient=fixture.provider.wake_recipient("Avery"), transport=transport)
                    transport.assert_not_called()
                    test.assertIsNone(db.execute("SELECT 1 FROM wake_log WHERE source_event_id = ?",
                                                 (task["event_id"],)).fetchone())
            if case == "already-canceled":
                test.assertEqual(task["reminder"]["at"], TWENTY)
            if case in ("before-first", "issued"):
                new = recurrence(ticket, "enable", cadence_hours=6, next_at=TWELVE).split()[-1]
                test.assertNotEqual(new, old)
                test.assertEqual(lookup(ticket)["id"], new)
                fixture.action(peer, "ticket-recurrence", {"id": ticket, "change": "disable"}, status=403)
                fixture.action(owner, "ticket-recurrence", {
                    "id": ticket, "change": "enable", "cadence_hours": 6, "next_at": TWELVE,
                }, status=409)
                test.assertEqual(detail(ticket)["recurrence"]["id"], new)
                test.assertEqual(lookup(old, key="id")["former_ticket"]["key"], ticket)
                recurrence(ticket, "disable")
            clock.return_value = TWELVE
            test.assertEqual(tick()["issued"], 0)
            with open_board() as db:
                counts = db.execute("SELECT COUNT(*) FROM recurring_definitions").fetchone()[0]
                test.assertEqual(counts, run_count + int(case in ("before-first", "issued")))
                test.assertEqual(db.execute("""
                    SELECT COUNT(*) FROM recurring_review_retirements WHERE task_id = ?
                """, (key,)).fetchone()[0], 2 if case in ("before-first", "issued") else 1)
                test.assertIsNone(db.execute("""
                    SELECT 1 FROM recurring_review_tickets WHERE task_id = ?
                """, (key,)).fetchone())

    with patch("tasks_core.timestamp", return_value=TWELVE):
        reassigned = create("Resume a canceled prior owner’s schedule as ordinary work")
        original = recurrence(reassigned, "enable", cadence_hours=4, next_at=SIXTEEN).split()[-1]
        recurrence(reassigned, "cancel")
        fixture.action(owner, "change-ownership", {
            "id": reassigned, "action": "reassign", "owner": peer_key, "reason": "Blake now owns this work.",
        })
        change = {"id": reassigned, "change": "disable"}
        fixture.action(owner, "ticket-recurrence", change, status=403)
        fixture.action(peer, "ticket-recurrence", change)
        test.assertEqual(detail(reassigned)["task"]["state"], "ready")
        test.assertEqual(lookup(original, key="id")["former_ticket"]["key"], reassigned)
        new = fixture.action(peer, "ticket-recurrence", {
            "id": reassigned, "change": "enable", "cadence_hours": 8, "next_at": SIXTEEN,
        })
        test.assertNotEqual(new["receipt"].split()[-1], original)


def replay_team_schedules(test, fixture, app, open_board):
    first, first_key = fixture.login(app, "Avery")
    second, second_key = fixture.login(app, "Blake")
    manager, manager_key = fixture.login(app, "Sam")
    reader, _ = fixture.login(app, "Quinn")

    def avatar(client, color):
        photo = BytesIO()
        Image.new("RGB", (8, 8), color).save(photo, format="PNG")
        return fixture.action(client, "set-profile", {
            "photo_base64": b64encode(photo.getvalue()).decode(),
        })["actor"]["avatar_url"]

    first_avatar = avatar(first, "#236790")
    second_avatar = avatar(second, "#783614")
    with open_board() as db, write(db):
        for project, owner in (("T", first_key), ("OPS", manager_key), ("LAB", manager_key)):
            tasks_projects.register(db, project, project, owner)
        tasks_ring1.mark_private(db, "LAB", [manager_key, second_key])
        tasks_maintenance.seed(db, "OPS", second_key,
                               Namespace(maintenance_next_at=TWELVE, maintenance_hours=4), ZERO, live=True)
        personal, _ = tasks_recurring.create_definition(
            db, manager_key, "personal", "Human schedule", "Check the sample.", 4, TWELVE, ZERO, project="T",
        )
        personal = f"R-{personal}"

    def define(owner, project, key, next_at=TWELVE):
        with patch("tasks_recurring.enable_reviews"):
            return fixture.action(owner, "recurring-add", {
                "project": project, "key": key, "title": f"Run {key}", "step": "Check the sample.",
                "cadence_hours": 4, "next_at": next_at,
            })["receipt"].split()[0]

    with patch("tasks_core.timestamp", return_value=ZERO):
        public = define(first, "T", "public", FOUR)
        operations = define(second, "OPS", "operations")
        restricted = define(second, "LAB", "restricted")
    for when in (FOUR, EIGHT):
        with patch("tasks_core.timestamp", return_value=when):
            fixture.action(first, "recurring-tick", {"project": "T"})
    with open_board() as db, write(db):
        tasks_core.record(db, 1, "done", manager_key, "done", "Restricted completion.", None, [], at=EIGHT)
        tasks_core.record(db, 2, "done", second_key, "done", "First completion.", None, [], at=EIGHT)
        tasks_core.record(db, 2, "done", manager_key, "done", "Duplicate historical completion.", None, [], at=EIGHT)
        tasks_projects.move(db, db.execute("SELECT * FROM tasks WHERE id = 1").fetchone(), "LAB")

    path = "/api/v1/schedules"

    def team(client, **scope):
        return fixture.call(client, path, query_string={"view": "team", **scope}).json["recurring"]

    with patch("tasks_core.timestamp", return_value=EIGHT):
        all_visible = team(reader, scope="all")
        test.assertEqual([(item["id"], item["owner"], item["project"], item["editable"]) for item in all_visible],
                         [(personal, manager_key, "T", False), (public, first_key, "T", False),
                          (operations, second_key, "OPS", False)])
        test.assertEqual([item["id"] for item in team(second, scope="all")],
                         [personal, public, operations, restricted])
        scoped = team(first, project="T")
        test.assertEqual([item["id"] for item in scoped], [personal, public])
        public_summary = scoped[1]
        test.assertTrue(public_summary["editable"])
        test.assertEqual(public_summary["expected"], 1)
        visible_run, = public_summary["recent_occurrences"]
        test.assertEqual((visible_run["task_id"], visible_run["actor"], visible_run["actor_profile"]["id"]),
                         (2, second_key, second_key))
        test.assertEqual(public_summary["owner_profile"]["id"], first_key)
        test.assertEqual(public_summary["owner_profile"]["avatar_url"], first_avatar)
        test.assertEqual(visible_run["actor_profile"]["avatar_url"], second_avatar)
        detail = fixture.call(reader, f"{path}/{public}", query_string={"project": "T"}).json
        test.assertFalse(detail["editable"])
        test.assertEqual([run["task_key"] for run in detail["runs"]], ["T-2"])
        test.assertNotIn("ticket", detail["schedule"])
        with open_board() as db:
            queries = BoardQueries(db, service_fixture.ORIGIN + service_fixture.BASE, principal=first_key)
            test.assertIsNone(queries.recurring_number_for_ticket(tasks_projects.resolve(db, "T-2"), first_key))
        visible_to_manager = fixture.call(manager, f"{path}/{public}").json
        test.assertEqual([run["task_key"] for run in visible_to_manager["runs"]], ["T-2", "LAB-1"])
        test.assertEqual([run["actor"] for run in visible_to_manager["schedule"]["recent_occurrences"]],
                         [second_key, manager_key])
        test.assertFalse(visible_to_manager["editable"])
        human = fixture.call(reader, f"{path}/{personal}").json
        test.assertEqual(human["schedule"]["owner"], manager_key)
        test.assertFalse(human["editable"])
        managed = fixture.call(manager, path, query_string={"view": "team", "scope": "all"}).json
        test.assertEqual([item["project"] for item in managed["project_maintenance"]], ["OPS"])
        own = fixture.call(manager, path, query_string={"project": "T"}).json["recurring"]
        test.assertEqual([item["id"] for item in own], [personal])
        fixture.call(first, f"{path}/{public}/state", method="POST", json={"change": "pause"})
    with patch("tasks_core.timestamp", return_value=TWELVE):
        with open_board() as db, write(db):
            tasks_projects.set_owner(db, "OPS", second_key, True)
        # The old report must still show the historical actor for a ticket
        # issued before managed schedules switched to reusable Reviews.
        with patch("tasks_recurring.enable_reviews"):
            fixture.action(second, "recurring-tick", {"project": "OPS"})
        with open_board() as db, write(db):
            for definition, actor in (
                (tasks_maintenance.find(db, project="OPS")["id"], manager_key),
                (int(operations.removeprefix("R-")), "Unknown historical actor"),
            ):
                task_id = db.execute("""
                    SELECT task_id FROM recurring_occurrences WHERE definition_id = ? AND due_at = ?
                """, (definition, TWELVE)).fetchone()["task_id"]
                tasks_core.record(db, task_id, "done", actor, "done", "Completed fixture.", None, [], at=TWELVE)
        managed = fixture.call(manager, path, query_string={"project": "OPS"}).json["maintenance"]["schedule"]
        test.assertEqual(managed["owner_profile"]["id"], second_key)
        maintenance_run, = managed["recent_occurrences"]
        test.assertEqual((maintenance_run["actor"], maintenance_run["actor_profile"]["id"]),
                         (manager_key, manager_key))
        unknown, = team(reader, project="OPS")[0]["recent_occurrences"]
        test.assertEqual(unknown["completed_at"], TWELVE)
        test.assertNotIn("actor", unknown)
        test.assertNotIn("actor_profile", unknown)
    fixture.call(reader, f"{path}/{public}/state", method="POST", json={"change": "pause"}, status=409)
    fixture.call(reader, path, query_string={"view": "team", "project": "LAB"}, status=404)
    fixture.call(reader, f"{path}/{restricted}", status=404)
    fixture.call(reader, f"{path}/{public}", query_string={"project": "OPS"}, status=404)
    fixture.call(reader, f"/schedules/{restricted}", status=404)
    anonymous = app.test_client()
    with patch("tasks_core.timestamp", return_value=TWELVE):
        visible = fixture.call(anonymous, path, query_string={"view": "team", "scope": "all"}).json
    test.assertIn(public, [item["id"] for item in visible["recurring"]])
    test.assertNotIn(restricted, [item["id"] for item in visible["recurring"]])
    test.assertTrue(all(not item["editable"] and "step" not in item for item in visible["recurring"]))
    public_row = next(item for item in visible["recurring"] if item["id"] == public)
    test.assertEqual(public_row["owner_profile"]["id"], first_key)
    test.assertEqual(public_row["owner_profile"]["avatar_url"], first_avatar)
    public_occurrence, = public_row["recent_occurrences"]
    test.assertNotIn("actor", public_occurrence)
    test.assertNotIn("actor_profile", public_occurrence)
    test.assertFalse(visible["project_maintenance"])
    public_project = fixture.call(anonymous, path, query_string={"view": "team", "project": "T"}).json
    test.assertIn(public, [item["id"] for item in public_project["recurring"]])
    test.assertTrue(all("step" not in item for item in public_project["recurring"]))
    fixture.call(anonymous, f"{path}/{restricted}", status=404)
    fixture.call(anonymous, path, query_string={"view": "team", "project": "LAB"}, status=404)
    fixture.call(anonymous, f"{path}/{public}/state", method="POST", json={"change": "pause"}, status=401)

    with open_board() as db, write(db):
        legacy_number, _ = tasks_recurring.create_definition(
            db, first_key, "legacy-discovery", "Legacy recurring sample", "Check the owned sample.", 4, TWELVE, ZERO,
        )
    legacy_id = f"R-{legacy_number}"
    action = "my-recurring-schedules"
    project_all = {"scope": "all", "limit": 1}
    with patch("tasks_core.timestamp", return_value=EIGHT):
        first_page = fixture.action(second, action, query_string=project_all)
        item, = first_page["items"]
        test.assertEqual((item["id"], item["owner"], item["project"]), (restricted, second_key, "LAB"))
        cursor = first_page["next_cursor"]
        test.assertIsInstance(cursor, int)
        second_page = fixture.action(second, action, query_string={**project_all, "before": cursor})
        test.assertEqual([item["id"] for item in second_page["items"]], [operations])
        test.assertIsNone(second_page["next_cursor"])
        for empty in (fixture.action(second, action), fixture.action(first, action, query_string={"project": "OPS"})):
            test.assertEqual((empty["items"], empty["next_cursor"]), ([], None))

        legacy, = fixture.action(first, action, query_string={"limit": 1})["items"]
        test.assertEqual((legacy["id"], legacy["owner"], legacy["step"], legacy["reusable_ticket"]),
                         (legacy_id, first_key, "Check the owned sample.", None))
        test.assertNotIn("key", legacy)
        browser = fixture.call(first, path, query_string={"project": "T"}).json["recurring"]
        test.assertEqual(legacy, {**next(item for item in browser if item["id"] == legacy_id), "project": "T"})
        # Signed discovery keeps the known-ID owner authorization and denies peer lookups.
        fixture.action(second, "recurring-show", query_string={"id": legacy_id}, status=404)
        fixture.action(anonymous, action, status=401)
        fixture.action(reader, action, status=403)
        fixture.action(first, action, query_string={"project": "LAB"}, status=404)
        fixture.action(second, action, query_string={"project": "OPS", **project_all}, status=400)

        with open_board() as db, write(db):
            tasks_ring1.set_member(db, "LAB", second_key, False)
        test.assertEqual(fixture.action(second, action, query_string=project_all), second_page)
        fixture.action(second, action, query_string={"project": "LAB"}, status=404)


def replay_reusable_upgrade(test, fixture, restart, open_board, engine):
    app = restart()
    manager, manager_key = fixture.login(app, "Avery")
    owner, owner_key = fixture.login(app, "Blake")
    with open_board() as db, write(db):
        tasks_projects.register(db, "T", "Taskboard", manager_key)
        number, _ = tasks_recurring.create_definition(
            db, owner_key, "legacy-check", "Review an older sample", "Read the outcome.", 4, FOUR, ZERO, project="T",
        )
    schedule = f"R-{number}"
    path = f"/api/v1/schedules/{schedule}"

    def tick(at):
        with patch("tasks_core.timestamp", return_value=at):
            return fixture.action(manager, "recurring-tick", {"project": "T"})

    def change(state, at, **fields):
        with patch("tasks_core.timestamp", return_value=at):
            return fixture.action(owner, "recurring-state", {"id": schedule, "change": state, **fields})

    def advance(ticket, transition, at):
        with patch("tasks_core.timestamp", return_value=at):
            return fixture.action(owner, "advance-task", {"id": ticket, "transition": transition, "note": "Check the sample."})

    test.assertEqual(tick(FOUR)["issued"], 1)
    preview = fixture.action(owner, "recurring-show", query_string={"id": schedule})["adoption"]
    test.assertEqual((preview["project"], preview["open_tickets"], preview["can_adopt"]), ("T", ["T-1"], False))
    advance("T-1", "start", "2026-11-20T05:00:00Z")
    advance("T-1", "done", "2026-11-20T06:00:00Z")
    change("pause", "2026-11-20T06:00:00Z")
    # Only the predecessor tables contain data before the upgrade.
    with open_board() as db, write(db):
        db.execute("DROP TABLE watched_fyi_receipts")
        db.execute("DROP TABLE watched_fyi_preferences")
        db.execute("DROP TABLE agent_api_usage")
        db.execute("DROP TABLE recurring_review_runs")
        db.execute("DROP TABLE recurring_review_tickets")
        db.execute(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = ?", (PROFILE_SHORT_ROLE,))
    test.assertEqual(migrate(engine)["recognized_revision"], PROFILE_SHORT_ROLE)
    test.assertEqual(migrate(engine, apply=True)["applied_revision"], DROP_CREATE_RECEIPTS)

    app = restart()
    manager, _ = fixture.login(app, "Avery")
    owner, _ = fixture.login(app, "Blake")
    before = fixture.call(owner, path).json
    test.assertIsNone(before["schedule"]["reusable_ticket"])
    test.assertEqual([(run["task_key"], run["state"]) for run in before["runs"]], [("T-1", "completed")])
    test.assertEqual(before["adoption"], {
        "project": "T", "saved_next_at": EIGHT, "last_recorded_due_at": FOUR,
        "open_tickets": [], "can_adopt": True,
    })
    test.assertTrue(change("adopt", "2026-11-20T07:00:00Z")["receipt"].endswith(" · T-2"))
    test.assertIn("Already uses", change("adopt", "2026-11-20T07:00:00Z")["receipt"])
    test.assertEqual(fixture.action(owner, "task", query_string={"id": "T-2"})["task"]["state"], "parked")
    change("resume", "2026-11-20T07:00:00Z", next_at=EIGHT)
    test.assertEqual((tick(EIGHT)["issued"], tick(EIGHT)["issued"]), (1, 0))
    issued = fixture.call(owner, path).json
    reusable = issued["schedule"]["reusable_ticket"]
    test.assertEqual(reusable, {"id": 2, "key": "T-2"})
    test.assertEqual(issued["runs"][-1], before["runs"][0])
    test.assertFalse(issued["schedule"]["can_complete_review"])

    advance("T-2", "start", "2026-11-20T09:00:00Z")
    fixture.action(owner, "record-checkpoint", {"id": "T-2", "note": "Partial sample read."})
    active = fixture.call(owner, path).json
    test.assertEqual(active["runs"][0]["state"], "started")
    test.assertIsNone(active["schedule"]["last_reviewed_at"])
    test.assertTrue(active["schedule"]["can_complete_review"])
    test.assertFalse(fixture.call(manager, path).json["schedule"]["can_complete_review"])
    fixture.action(manager, "complete-recurring-review", {"id": schedule, "note": "Not my review."}, status=409)
    test.assertEqual(tick(TWELVE)["issued"], 0)
    next_step = "Read the next sample using the updated checks."
    handoff_link = {"label": "Next sample", "url": "https://example.test/next-sample", "unavailable": False}
    with patch("tasks_core.timestamp", return_value=TWELVE):
        fixture.action(owner, "advance-task", {
            "id": "T-2", "transition": "update", "note": next_step,
            "label": handoff_link["label"], "url": handoff_link["url"],
        })
        fixture.action(owner, "edit-task-details", {
            "id": "T-2", "brief": "Use the new fixture format.", "reason": "Update the instructions.",
        })
    completed_at = "2026-11-20T12:15:00Z"
    with patch("tasks_core.timestamp", return_value=completed_at):
        fixture.call(owner, path + "/complete-review", method="POST", json={
            "note": "Recorded the reviewed outcome.", "details": "Two samples matched.",
            "label": "Review evidence", "url": "https://example.test/recurring-review",
        })
        fixture.action(owner, "complete-recurring-review", {"id": schedule, "note": "Recorded the reviewed outcome."},
                       query_string={"id": schedule}, status=409)
    parked = fixture.action(owner, "task", query_string={"id": "T-2"})
    test.assertEqual(parked["task"]["state"], "parked")
    activity_params = {"id": "T-2"}
    completed = fixture.action(owner, "task-activity", query_string=activity_params)["items"][0]
    test.assertEqual(completed["id"], parked["task"]["event_id"])
    test.assertEqual(completed["links"][0]["url"], "https://example.test/recurring-review")
    reviewed = fixture.call(owner, path).json
    test.assertEqual(reviewed["schedule"]["last_reviewed_at"], completed_at)
    test.assertEqual([run["state"] for run in reviewed["runs"]], ["missed", "completed", "completed"])
    test.assertEqual(reviewed["runs"][1]["outcome"], {
        "event_id": parked["task"]["event_id"], "note": "Recorded the reviewed outcome.", "details": "Two samples matched.",
    })
    signed = fixture.action(owner, "recurring-show", query_string={"id": schedule})
    test.assertEqual((signed["last_reviewed_at"], signed["reusable_ticket"]), (completed_at, reusable))

    app = restart()
    manager, _ = fixture.login(app, "Avery")
    owner, _ = fixture.login(app, "Blake")
    fixture.action(owner, "set-wake-subscription", {"event_type": "owned-ready", "enabled": "true"})
    catchup = tick(TWENTY)
    test.assertEqual((catchup["expected"], catchup["issued"], catchup["unissued"]), (2, 1, 1))
    test.assertEqual(tick(TWENTY)["issued"], 0)
    detail = fixture.action(owner, "task", query_string=activity_params)
    ready = detail["task"]
    test.assertEqual((ready["id"], ready["state"], ready["action"]), (2, "ready", "unpark"))
    activity = fixture.action(owner, "task-activity", query_string=activity_params)["items"]
    issued, prior = activity[:2]
    test.assertEqual((issued["id"], issued["actor"], issued["at"], issued["note"], issued["links"]),
                     (ready["event_id"], "Taskboard", TWENTY, "Recurring review is due.", [handoff_link]))
    test.assertEqual((issued["context"]["recurring"], issued["context"]["due_at"]), (schedule, TWENTY))
    test.assertEqual(prior, completed)
    test.assertEqual((ready["note"], ready["links"], detail["brief"]),
                     (next_step, [handoff_link], "Use the new fixture format."))
    outcome_url = completed["links"][0]["url"]
    test.assertEqual([item["id"] for item in activity if any(link["url"] == outcome_url for link in item["links"])],
                     [completed["id"]])
    with patch("tasks_core.timestamp", return_value=TWENTY):
        inbox = fixture.action(owner, "my-inbox-wake", query_string={"scope": "all", "include_occurrences": "true"})
        test.assertEqual((inbox["work"]["key"], inbox["work"]["source_event"]), ("T-2", ready["event_id"]))
    transport = Mock(return_value=(202, {"status": "queued"}))
    with open_board() as db:
        proof = db.execute("""
            SELECT run.ready_event_id, wake.acceptance
            FROM recurring_review_runs AS run JOIN wake_log AS wake ON wake.source_event_id = run.ready_event_id
            WHERE run.definition_id = ? AND run.due_at = ?
        """, (number, TWENTY)).fetchone()
        test.assertEqual(tuple(proof), (ready["event_id"], "pending"))
        wake = {"project": "T", "task": "T-2", "event_id": ready["event_id"],
                "recipient": fixture.provider.wake_recipient("Blake"), "transport": transport}
        test.assertEqual((launch_ready_wake(db, **wake), launch_ready_wake(db, **wake)), ("accepted", "already_accepted"))
        transport.assert_called_once()
        test.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 2)
        test.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE task_id = 2 AND action = 'unpark'").fetchone()[0], 2)

    latest = fixture.call(owner, path).json
    test.assertEqual([(run["task_key"], run["state"]) for run in latest["runs"]], [
        ("T-2", "issued"), (None, "missed"), (None, "missed"), ("T-2", "completed"), ("T-1", "completed"),
    ])
    advance("T-2", "start", "2026-11-20T20:10:00Z")
    final_at = "2026-11-20T20:15:00Z"
    with patch("tasks_core.timestamp", return_value=final_at):
        code, output, errors = fixture.shared_cli(owner, "complete-recurring-review", schedule, "The second sample passed.")
    test.assertEqual((code, errors), (0, ""))
    test.assertIn("T-2 · Recurring review recorded", output)
    final = fixture.call(owner, path).json
    test.assertEqual(final["schedule"]["last_reviewed_at"], final_at)
    test.assertEqual(final["runs"][0]["outcome"]["note"], "The second sample passed.")


def replay_review_start_window(test, fixture, app, open_board):
    owner, key = fixture.login(app, "Avery")
    with open_board() as db, write(db):
        tasks_projects.register(db, "LAB", "Sample Lab", key)
    start_cases = (
        ("early", "2026-11-20T07:59:59Z", False),
        ("at due", EIGHT, True),
        ("in window", "2026-11-20T11:59:59Z", True),
        ("at deadline", TWELVE, False),
    )
    for label, started_at, valid in start_cases:
        with test.subTest(start=label):
            with patch("tasks_core.timestamp", return_value=ZERO):
                result = fixture.action(owner, "create-task", {
                    "project": "LAB", "title": f"Review {label}", "step": "Read evidence.",
                })
                ticket = result["receipt"].split()[0]
                fixture.action(owner, "advance-task", {
                    "id": ticket, "transition": "start", "note": "Ordinary work before enabling recurrence.",
                })
                with open_board() as db, write(db):
                    number = tasks_projects.resolve(db, ticket)
                    tasks_core.record(db, number, "park", key, "parked", "Ready to enable recurrence.",
                                      None, [], at=ZERO)
                fixture.action(owner, "ticket-recurrence", {
                    "id": ticket, "change": "enable", "cadence_hours": 4, "next_at": FOUR,
                })
            path = f"/api/v1/tasks/{ticket}"
            schedule = fixture.call(owner, path).json["recurrence"]["id"]
            with patch("tasks_core.timestamp", return_value=EIGHT):
                tick = fixture.action(owner, "recurring-tick", {"project": "LAB"})
                test.assertEqual((tick["issued"], tick["unissued"]), (1, 1))
                test.assertEqual(fixture.action(owner, "recurring-tick", {"project": "LAB"})["issued"], 0)
            schedule_path = f"/api/v1/schedules/{schedule}"
            before = fixture.call(owner, schedule_path).json
            test.assertEqual([run["state"] for run in before["runs"]], ["issued", "missed"])
            test.assertIsNone(before["runs"][0]["started_at"])

            with patch("tasks_core.timestamp", return_value=started_at):
                fixture.action(owner, "advance-task", {
                    "id": ticket, "transition": "start", "note": "Read the sample.",
                }, status=200 if valid else 409)
            if not valid:
                detail = fixture.call(owner, path).json
                test.assertEqual(detail["task"]["state"], "ready")
                test.assertEqual(detail["task"]["note"], "Ready to enable recurrence.")
            if label == "at deadline":
                # Simulate a late Start recorded by an older server before the guard.
                with open_board() as db, write(db):
                    number = tasks_projects.resolve(db, ticket)
                    tasks_core.record(db, number, "start", key, "in_progress", "Legacy late Start.",
                                      None, [], at=started_at)
            started = fixture.call(owner, schedule_path).json
            test.assertEqual(started["runs"][0]["started_at"], started_at if valid else None)
            test.assertEqual(started["runs"][0]["state"], "started" if valid else "issued")
            test.assertEqual(started["runs"][1], before["runs"][1])
            test.assertEqual(started["schedule"]["can_complete_review"], valid)

            completed_at = "2026-11-20T12:15:00Z"
            with patch("tasks_core.timestamp", return_value=completed_at):
                args = {"id": ticket, "change": "complete", "note": "The sample passed."}
                if valid:
                    fixture.action(owner, "ticket-recurrence", args)
                fixture.action(owner, "ticket-recurrence", args, status=409)
            after = fixture.call(owner, schedule_path).json
            test.assertEqual(after["runs"][0]["terminal_at"], completed_at if valid else None)
            test.assertEqual(after["runs"][1], before["runs"][1])
            if not valid:
                with patch("tasks_core.timestamp", return_value=SIXTEEN):
                    fixture.action(owner, "recurring-tick", {"project": "LAB"})
                    test.assertEqual(fixture.action(owner, "recurring-tick", {"project": "LAB"})["issued"], 0)
                    issued = fixture.call(owner, schedule_path).json["runs"]
                    test.assertEqual([(run["due_at"], run["state"]) for run in issued[:3]], [
                        (SIXTEEN, "issued"), (TWELVE, "missed"), (EIGHT, "missed"),
                    ])
                    task = fixture.call(owner, path).json["task"]
                    test.assertEqual((task["state"], task["note"]), ("ready", "Ready to enable recurrence."))
                    fixture.action(owner, "advance-task", {
                        "id": ticket, "transition": "start", "note": "Read the successor.",
                    })
                    fixture.action(owner, "ticket-recurrence", {
                        "id": ticket, "change": "complete", "note": "The successor passed.",
                    })


class RecurringFixtureTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None
    sqlite_only = {
        "test_local_operators_without_sqlalchemy": "Runs the standalone SQLite operator commands.",
        "test_parallel_local_replay_issues_one_task": "Uses two operator processes writing the same SQLite file.",
        "test_scheduler_requires_explicit_local_database": "Checks argument guards for the SQLite operator.",
        "test_project_setup_retry_and_schedule_edits_preserve_occurrence_ids": "Checks SQLite maintenance commands.",
        "test_browser_schedules_scope_reads_and_share_cli_transitions": "Compares SQLite maintenance-show with the browser.",
    }

    def signed_board(self):
        fixture = service_fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        return fixture

    def test_signed_project_tick(self):
        fixture = self.signed_board()
        app = fixture.app(portal_reader=True)
        replay_project_tick(self, fixture, app, lambda: closing(fixture.connect()))

    def test_signed_ticket_recurrence(self):
        fixture = self.signed_board()
        app = fixture.app(portal_reader=True)
        replay_ticket_recurrence(self, fixture, app, lambda: closing(fixture.connect()))

    def test_recurring_parked_handoff_update_preserves_the_next_review(self):
        fixture = self.signed_board()
        app = fixture.app(portal_reader=True)
        owner, key = fixture.login(app, "Avery")
        peer, _ = fixture.login(app, "Blake")
        with closing(fixture.connect()) as db, write(db):
            tasks_projects.register(db, "LAB", "Sample Lab", key)
        created = fixture.action(owner, "create-task", {
            "project": "LAB", "title": "Review the sample", "step": "Compare the fixture.",
        })
        ticket = created["receipt"].split()[0]
        path = f"/api/v1/tasks/{ticket}"

        def tick():
            return fixture.action(owner, "recurring-tick", {"project": "LAB"})["issued"]

        def read():
            return fixture.call(owner, path).json

        def activity():
            return fixture.action(owner, "task-activity", query_string={"id": ticket})

        with patch("tasks_core.timestamp", return_value=ZERO):
            fixture.action(owner, "ticket-recurrence", {
                "id": ticket, "change": "enable", "cadence_hours": 4, "next_at": FOUR,
            })
        planned_step = "Compare the next sample."
        with patch("tasks_core.timestamp", return_value=FOUR):
            self.assertEqual(tick(), 1)
            fixture.action(owner, "advance-task", {
                "id": ticket, "transition": "start", "note": planned_step,
                "label": "Work evidence", "url": "https://example.test/recurring-work",
            })
            fixture.action(owner, "ticket-recurrence", {"id": ticket, "change": "complete", "note": "Sample passed."})

        response = {"transition": "update", "note": "The fixture is ready for the next scheduled check."}
        with patch("tasks_core.timestamp", return_value="2026-11-20T07:59:59Z"):
            before, history = read(), activity()["recurrence_runs"]
            self.assertEqual(before["transition_actions"], ["update"])
            self.assertFalse(before["can_edit_parking"])
            self.assertEqual(fixture.call(peer, path).json["transition_actions"], [])
            fixture.call(peer, path + "/transition", method="POST", json=response, status=403)
            fixture.call(owner, path + "/transition", method="POST", json=response)
            note = "The fixture is ready and the report is filed."
            code, output, errors = fixture.shared_cli(owner, "update", ticket, note)
            self.assertEqual((code, errors), (0, ""))
            self.assertIn("Parked handoff updated", output)
            parked = read()
            self.assertEqual((parked["task"]["state"], parked["task"]["note"]), ("parked", note))
            self.assertEqual(parked["recurrence"], before["recurrence"])
            self.assertEqual(activity()["recurrence_runs"], history)
            self.assertEqual(activity()["items"][0]["note"], note)
            fixture.action(owner, "advance-task", {
                "id": ticket, "transition": "update", "note": "Adjust estimate only.", "eta": EIGHT,
            })
            updated = read()
            self.assertEqual(updated["task"], {**parked["task"], "eta": EIGHT})
            self.assertEqual(updated["recurrence"], before["recurrence"])
            self.assertEqual(activity()["recurrence_runs"], history)
            code, output, errors = fixture.shared_cli(owner, "show", ticket)
            self.assertEqual((code, errors), (0, ""))
            self.assertIn(note, output)
        with patch("tasks_core.timestamp", return_value=EIGHT):
            self.assertEqual((tick(), tick()), (1, 0))
            ready = read()["task"]
            self.assertEqual((ready["state"], ready["note"]), ("ready", planned_step))
            self.assertEqual([link["label"] for link in ready["links"]], ["Work evidence"])
            self.assertEqual(activity()["recurrence_runs"][1:], history)

    def test_project_maintenance_reuses_ticket_and_preserves_run_ownership(self):
        fixture = self.signed_board()
        app = fixture.app(portal_reader=True)
        manager, manager_key = fixture.login(app, "Avery")
        owner, owner_key = fixture.login(app, "Blake")
        human, human_key = fixture.login(app, "Sam")
        with closing(fixture.connect()) as db, write(db):
            tasks_projects.register(db, "LAB", "Sample Lab", manager_key)
            tasks_maintenance.seed(db, "LAB", manager_key, Namespace(
                maintenance_owner=owner_key, maintenance_hours=4, maintenance_next_at=ZERO,
            ), ZERO, live=True)
            definition = tasks_maintenance.find(db, project="LAB")
            # Restore the pre-upgrade one-ticket-per-occurrence representation.
            tasks_recurring.record_due(db, definition, tasks_recurring.utc(ZERO),
                                       lambda row, due: tasks_core.issue_recurring_task(db, row, due, ZERO))
            legacy_id = tasks_projects.resolve(db, "LAB-1")
        schedule = f"/api/v1/schedules/R-{definition['id']}"

        def tick(clock):
            with patch("tasks_core.timestamp", return_value=clock):
                return fixture.action(manager, "recurring-tick", {"project": "LAB"})

        def start(client, clock):
            with patch("tasks_core.timestamp", return_value=clock):
                fixture.action(client, "advance-task", {
                    "id": "LAB-2", "transition": "start", "note": "Review the maintenance findings.",
                })

        path = "/api/v1/tasks/LAB-2"
        legacy_open = fixture.call(manager, "/api/v1/tasks/LAB-1/activity").json
        self.assertEqual((tick(FOUR)["issued"], tick(FOUR)["issued"]), (0, 0))
        self.assertEqual(fixture.call(manager, "/api/v1/tasks/LAB-1/activity").json, legacy_open)
        fixture.call(manager, path, status=404)
        with closing(fixture.connect()) as db, write(db):
            tasks_core.record(db, legacy_id, "done", owner_key, "done", "Legacy check complete.", None, [],
                              at="2026-11-20T04:15:00Z")
        legacy = fixture.call(manager, "/api/v1/tasks/LAB-1/activity").json
        first = fixture.call(manager, schedule).json["runs"][-1]

        self.assertEqual((tick(EIGHT)["issued"], tick(EIGHT)["issued"]), (1, 0))
        ready = fixture.call(owner, path).json
        first_ready = ready["task"]["event_id"]
        self.assertFalse(ready["recurrence"]["editable"])
        self.assertIn("change the maintenance schedule owner", ready["ownership_block_reason"])
        self.assertIn("No maintenance issues", ready["brief"])
        fixture.call(owner, schedule, status=404)
        fixture.call(owner, path + "/recurrence", method="POST", json={"change": "pause"}, status=409)
        start(owner, "2026-11-20T08:05:00Z")
        with patch("tasks_core.timestamp", return_value="2026-11-20T08:15:00Z"):
            fixture.action(owner, "advance-task", {
                "id": "LAB-2", "transition": "assign-human", "note": "Is the listed ownership correct?",
                "on": human_key, "options": '["Continue"]',
            })
        question = fixture.call(owner, path).json["task"]["event_id"]
        with patch("tasks_core.timestamp", return_value="2026-11-20T08:30:00Z"):
            fixture.action(manager, "maintenance-update", {"project": "LAB", "owner": manager_key})

        self.assertEqual((tick(TWELVE)["issued"], tick(TWELVE)["issued"]), (0, 0))
        self.assertEqual(fixture.call(owner, path).json["task"]["state"], "human_review")
        with patch("tasks_core.timestamp", return_value="2026-11-20T12:02:00Z"):
            fixture.call(human, path + "/decision", method="POST", json={
                "request_id": question, "selected_choices": ["Continue"], "note": "The owners are correct.",
            })
        self.assertIn("start", fixture.call(owner, path).json["transition_actions"])
        start(owner, "2026-11-20T12:05:00Z")
        started = fixture.call(owner, path).json
        self.assertEqual((started["task"]["state"], started["task"]["dri"]), ("in_progress", owner_key))
        self.assertEqual(started["recurrence"]["review_ready_event_id"], first_ready)
        outcome = {"change": "complete", "note": "Reviewed the original findings.", "review_ready_event_id": first_ready}
        fixture.call(manager, path + "/recurrence", method="POST", json=outcome, status=403)
        with patch("tasks_core.timestamp", return_value="2026-11-20T12:10:00Z"):
            status, output, errors = fixture.shared_cli(
                owner, "ticket-recurrence", "LAB-2", "complete", "--note", outcome["note"],
                "--review-ready-event-id", str(first_ready),
            )
            self.assertEqual((status, errors), (0, ""))
            self.assertIn("Recurring review recorded", output)
            with closing(fixture.connect()) as db, write(db):
                tasks_core.create_task_record(db, Namespace(
                    project="LAB", title="Unassigned sample", step="Set an owner.", brief=None, dri="", by=manager_key,
                ), [])

        self.assertEqual((tick(SIXTEEN)["issued"], tick(SIXTEEN)["issued"]), (1, 0))
        next_ready = fixture.call(manager, path).json
        self.assertEqual((next_ready["task"]["state"], next_ready["task"]["dri"]), ("ready", manager_key))
        self.assertIn("Unassigned work — LAB-3", next_ready["brief"])
        history = fixture.call(manager, path + "/activity").json["items"]
        issued = {item["context"]["due_at"]: item for item in history
                  if item["action"] in ("add", "unpark") and item["context"].get("due_at")}
        self.assertEqual(set(issued), {EIGHT, SIXTEEN})
        self.assertIn("No maintenance issues", issued[EIGHT]["details"])
        self.assertIn("Unassigned work — LAB-3", issued[SIXTEEN]["details"])
        self.assertEqual((issued[EIGHT]["context"]["maintenance_owner"], issued[SIXTEEN]["context"]["maintenance_owner"]),
                         (owner_key, manager_key))
        self.assertEqual(fixture.call(manager, "/api/v1/tasks/LAB-1/activity").json, legacy)
        expected = [(SIXTEEN, "LAB-2", "issued"), (TWELVE, None, "missed"), (EIGHT, "LAB-2", "completed"),
                    (FOUR, None, "missed"), (ZERO, "LAB-1", "completed")]
        with patch("tasks_core.timestamp", return_value=SIXTEEN):
            runs = fixture.call(manager, schedule).json
        self.assertEqual([(run["due_at"], run["task_key"], run["state"]) for run in runs["runs"]], expected)
        self.assertEqual(runs["runs"][-1], first)
        self.assertEqual(runs["schedule"]["next_at"], TWENTY)
        start(manager, "2026-11-20T16:05:00Z")
        with patch("tasks_core.timestamp", return_value="2026-11-20T16:06:00Z"):
            fixture.action(manager, "advance-task", {
                "id": "LAB-2", "transition": "wait", "note": "Wait for the sample.", "blocked_by": "LAB-3",
            })
            with closing(fixture.connect()) as db, write(db):
                tasks_core.record(db, tasks_projects.resolve(db, "LAB-3"), "done", manager_key,
                                  "done", "Set the owner.", None, [])
        self.assertIn("start", fixture.call(manager, path).json["transition_actions"])
        start(manager, "2026-11-20T16:09:00Z")
        with patch("tasks_core.timestamp", return_value="2026-11-20T16:10:00Z"):
            fixture.call(manager, path + "/recurrence", method="POST", json={
                "change": "complete", "note": "The unassigned work was verified.",
                "review_ready_event_id": next_ready["task"]["event_id"],
            })
        self.assertEqual(fixture.call(manager, path).json["task"]["state"], "parked")
        fixture.call(manager, "/api/v1/tasks/LAB-4", status=404)

    def test_started_review_resumes_after_wait_recheck_or_answer(self):
        for interrupt in ("wait", "decision", "dependency"):
            with self.subTest(interrupt=interrupt):
                self.recover_started_review(interrupt)

    def recover_started_review(self, interrupt):
        fixture = self.signed_board()
        app = fixture.app(portal_reader=True)
        owner, owner_key = fixture.login(app, "Avery")
        with closing(fixture.connect()) as db, write(db):
            tasks_projects.set_owner(db, "T", owner_key, True)
        human, human_key = fixture.login(app, "Sam")
        peer, _ = fixture.login(app, "Blake")
        with patch("tasks_core.timestamp", return_value=ZERO):
            ticket = fixture.action(owner, "recurring-add", {
                "project": "T", "key": "sample", "title": "Review sample", "step": "Read the sample.",
                "cadence_hours": 4, "next_at": FOUR,
            })["ticket"]
        path = f"/api/v1/tasks/{ticket}"

        def wakes(at, observed=None):
            from taskboard_server.inbox_batch import select_batch_members

            with closing(fixture.connect()) as db:
                _, items, _, _, _ = select_batch_members(
                    db, "https://example.test/tasks", owner_key, "T", at,
                    observed=lambda kind, key: key == observed, allows_ready=lambda event: True,
                )
                return [item.key for item in items if item.kind == "wait-review" and item.ticket == ticket]

        def reminders(client, at):
            with patch("tasks_core.timestamp", return_value=at):
                return [item for item in fixture.action(client, "my-next", query_string={"project": "T"})
                        .get("wait_review", []) if item["key"] == ticket and item.get("due_at")]

        def tick(at):
            with patch("tasks_core.timestamp", return_value=at):
                return fixture.action(owner, "recurring-tick", {"project": "T"})["issued"]

        def start():
            fixture.action(owner, "advance-task", {"id": ticket, "transition": "start", "note": "Read the sample."})

        self.assertEqual(tick(FOUR), 1)
        original = fixture.call(owner, path).json["task"]["event_id"]
        with patch("tasks_core.timestamp", return_value="2026-11-20T04:05:00Z"):
            start()
            if interrupt == "dependency":
                fixture.action(peer, "create-task", {"title": "Check input", "step": "Verify."})
                fixture.action(owner, "advance-task", {
                    "id": ticket, "transition": "wait", "blocked_by": "T-2", "note": "Need the input.",
                })
            elif interrupt == "wait":
                fixture.action(owner, "advance-task", {
                    "id": ticket, "transition": "wait", "on": "Vendor support", "note": "Check reply.",
                    "force": True, "force_reason": "Vendor replies outside this project.", "recheck_at": TWELVE,
                })
            else:
                fixture.action(owner, "advance-task", {
                    "id": ticket, "transition": "assign-human", "note": "Continue?", "on": human_key,
                    "options": '["Continue"]',
                })
        self.assertEqual(reminders(owner, "2026-11-20T07:59:59Z"), [])
        self.assertEqual(tick(EIGHT), 0)
        self.assertEqual(tick(EIGHT), 0)
        self.assertEqual(reminders(peer, EIGHT), [])
        if interrupt == "wait":
            self.assertEqual(reminders(owner, EIGHT), [])
        else:
            reminder, = reminders(owner, EIGHT)
            self.assertEqual(reminder["due_at"], EIGHT)
            self.assertEqual(wakes(EIGHT), [reminder["cue_key"]])
            self.assertFalse(reminder["may_resume"])
            self.assertEqual(tick(TWELVE), 0)
            self.assertEqual(reminders(owner, TWELVE), [reminder])
            self.assertEqual(wakes(TWELVE, reminder["cue_key"]), [])
            if interrupt == "dependency":
                with patch("tasks_core.timestamp", return_value=TWELVE):
                    fixture.action(owner, "record-checkpoint", {
                        "id": ticket, "wait_review_key": reminder["cue_key"], "note": "Still waiting for input.",
                    })
                self.assertEqual(reminders(owner, TWELVE), [])
        with patch("tasks_core.timestamp", return_value="2026-11-20T12:05:00Z"):
            if interrupt == "wait":
                with closing(fixture.connect()) as db, write(db):
                    self.assertEqual(tasks_core.release_due_deferrals(db, TWELVE), [ticket])
            elif interrupt == "dependency":
                self.assertEqual(fixture.call(owner, path).json["task"]["state"], "waiting")
                for step in ("start", "done"):
                    fixture.action(peer, "advance-task", {"id": "T-2", "transition": step, "note": "Verified.",
                                   **({"verified_by": "Input checked.", "remaining": "None"} if step == "done" else {})})
            else:
                question = fixture.call(owner, path).json["task"]["event_id"]
                fixture.call(human, path + "/decision", method="POST", json={
                    "request_id": question, "selected_choices": ["Continue"], "note": "Confirmed.",
                })
            self.assertEqual(reminders(owner, "2026-11-20T12:05:00Z"), [])
            self.assertIn("start", fixture.call(owner, path).json["transition_actions"])
            start()
            self.assertEqual(fixture.call(owner, path).json["recurrence"]["review_ready_event_id"], original)
            result = {"change": "complete", "note": "Checked.", "review_ready_event_id": original}
            for _ in range(2):
                fixture.call(owner, path + "/recurrence", method="POST", json=result)
        following = "2026-11-20T16:00:00Z"
        self.assertEqual((tick(following), tick(following)), (1, 0))
        self.assertNotEqual(fixture.call(owner, path).json["task"]["event_id"], original)

    def test_started_review_after_peer_handback(self):
        for resume in (False, True):
            with self.subTest(resume=resume):
                self.review_after_peer_handback(resume)

    def review_after_peer_handback(self, resume):
        fixture = self.signed_board()
        app = fixture.app(portal_reader=True)
        owner, key = fixture.login(app, "Avery")
        peer, recipient = fixture.login(app, "Blake")
        with closing(fixture.connect()) as db, write(db):
            tasks_projects.set_owner(db, "T", key, True)
        with patch("tasks_core.timestamp", return_value=ZERO):
            ticket = fixture.action(owner, "recurring-add", {
                "project": "T", "key": "sample", "title": "Review sample", "step": "Read the sample.",
                "cadence_hours": 4, "next_at": FOUR,
            })["ticket"]
        path = f"/api/v1/tasks/{ticket}"
        start = {"id": ticket, "transition": "start", "note": "Read the sample."}
        with patch("tasks_core.timestamp", return_value=FOUR):
            fixture.action(owner, "recurring-tick", {"project": "T"})
            original = fixture.call(owner, path).json["task"]["event_id"]
            fixture.action(owner, "advance-task", start)
            request = fixture.action(owner, "peer-ask", {
                "id": ticket, "transition": "create", "recipient": recipient, "note": "Verify the sample.",
                "force_delivery": True, "force_delivery_reason": "Deliver the fixture request.",
            })["receipt"].split()[0]
            fixture.action(peer, "advance-task", {**start, "id": request})
            fixture.action(peer, "peer-ask", {"id": request, "transition": "result", "note": "Verified."})
            result = {"change": "complete", "note": "Checked.", "review_ready_event_id": original}
            fixture.call(owner, path + "/recurrence", method="POST", json=result, status=409)
        with patch("tasks_core.timestamp", return_value=EIGHT):
            self.assertEqual(fixture.action(owner, "recurring-tick", {"project": "T"})["issued"], 0)
            fixture.action(owner, "peer-ask", {"id": request, "transition": "acknowledge", "note": "Accepted."})
            ready = fixture.call(owner, path).json
            self.assertEqual(ready["task"]["state"], "ready")
            if resume:
                fixture.action(owner, "advance-task", start)
                self.assertIn("start", ready["transition_actions"])
            else:
                fixture.call(owner, path + "/recurrence", method="POST", json={"change": "complete", "note": "Checked."},
                             status=409)
                fixture.call(owner, path + "/recurrence", method="POST",
                             json={**result, "review_ready_event_id": original + 1}, status=409)
            for _ in range(2):
                fixture.call(owner, path + "/recurrence", method="POST", json=result)
            self.assertEqual(ready["recurrence"]["review_ready_event_id"], original)
            self.assertEqual(fixture.call(owner, path).json["task"]["state"], "parked")
        with patch("tasks_core.timestamp", return_value=TWELVE):
            for count in (1, 0):
                self.assertEqual(fixture.action(owner, "recurring-tick", {"project": "T"})["issued"], count)

    def test_started_review_survives_legacy_park_and_exact_retry(self):
        fixture = self.signed_board()
        app = fixture.app(portal_reader=True)
        owner, owner_key = fixture.login(app, "Avery")
        peer, _ = fixture.login(app, "Blake")
        with closing(fixture.connect()) as db, write(db):
            tasks_projects.register(db, "LAB", "Sample Lab", owner_key)
        with patch("tasks_core.timestamp", return_value=ZERO):
            created = fixture.action(owner, "recurring-add", {
                "project": "LAB", "key": "sample", "title": "Review sample", "step": "Read the sample.",
                "cadence_hours": 4, "next_at": FOUR,
            })
        ticket = created["ticket"]
        schedule = created["receipt"].split()[0]
        path = f"/api/v1/tasks/{ticket}"

        def tick(at):
            with patch("tasks_core.timestamp", return_value=at):
                return fixture.action(owner, "recurring-tick", {"project": "LAB"})

        def start(at):
            with patch("tasks_core.timestamp", return_value=at):
                fixture.action(owner, "advance-task", {"id": ticket, "transition": "start", "note": "Read the sample."})

        self.assertEqual(tick(FOUR)["issued"], 1)
        start("2026-11-20T04:05:00Z")
        active = fixture.call(owner, path).json
        ready_event = active["recurrence"]["review_ready_event_id"]
        self.assertFalse(active["can_edit_parking"])
        with patch("tasks_core.timestamp", return_value="2026-11-20T04:10:00Z"):
            for transition in ("park", "remind"):
                fixture.action(owner, "advance-task", {
                    "id": ticket, "transition": transition, "note": "Resume the sample later.",
                    "defer_until": "2026-11-20T04:40:00Z",
                }, status=409)
        self.assertEqual(fixture.call(owner, path).json["task"]["event_id"], active["task"]["event_id"])

        # Restore the timeline an older server could have persisted during an interrupted review.
        with closing(fixture.connect()) as db, write(db):
            number = tasks_projects.resolve(db, ticket)
            parked_event = tasks_core.record(
                db, number, "park", owner_key, "parked", "Resume the sample later.", None, [],
                {"defer_until": "2026-11-20T04:40:00Z"}, at="2026-11-20T04:10:00Z",
            )
            self.assertEqual(tasks_core.release_due_deferrals(db, EIGHT), [])
        fixture.provider = service_fixture.FixtureRaft()
        owner, _ = fixture.login(fixture.app(portal_reader=True), "Avery")
        self.assertEqual(tick(EIGHT)["issued"], 0)
        parked = fixture.call(owner, path).json
        self.assertEqual(parked["task"]["state"], "parked")
        self.assertEqual(parked["recurrence"]["review_ready_event_id"], ready_event)
        self.assertNotIn("review_ready_event_id", fixture.call(peer, path).json.get("recurrence", {}))
        note = "Recovered the review and matched the sample."
        payload = {"change": "complete", "note": note, "review_ready_event_id": ready_event}
        fixture.call(owner, path + "/recurrence", method="POST", json={"change": "complete", "note": note}, status=409)
        fixture.call(owner, path + "/recurrence", method="POST", json={**payload, "review_ready_event_id": ready_event + 1},
                     status=409)
        # An older scheduler might also have released the ordinary reminder.
        with closing(fixture.connect()) as db, write(db):
            tasks_core.record(db, number, "unpark", "Taskboard", "ready", "Resume the sample later.", None, [],
                              {"deferred_event_id": parked_event}, at="2026-11-20T08:01:00Z")
        recovery = fixture.call(owner, path).json
        self.assertNotIn("start", recovery["transition_actions"])
        self.assertEqual(recovery["recurrence"]["review_ready_event_id"], ready_event)
        fixture.action(owner, "advance-task", {"id": ticket, "transition": "start", "note": "Start again."}, status=409)
        with patch("tasks_core.timestamp", return_value="2026-11-20T08:15:00Z"):
            code, output, errors = fixture.shared_cli(
                owner, "ticket-recurrence", ticket, "complete", "--note", note,
                "--review-ready-event-id", str(ready_event),
            )
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("Recurring review recorded", output)
        completed = fixture.call(owner, path).json
        self.assertEqual(completed["recurrence"]["last_reviewed_at"], "2026-11-20T08:15:00Z")
        self.assertEqual(completed["recurrence"]["next_at"], TWELVE)

        self.assertEqual(tick(TWELVE)["issued"], 1)
        start("2026-11-20T12:05:00Z")
        next_run = fixture.call(owner, path).json
        next_event = next_run["recurrence"]["review_ready_event_id"]
        self.assertNotEqual(next_event, ready_event)
        retry = fixture.call(owner, path + "/recurrence", method="POST", json=payload).json
        self.assertIn("already recorded", retry["receipt"])
        fixture.call(owner, path + "/recurrence", method="POST", json={**payload, "note": "Different outcome."},
                     status=409)
        self.assertEqual(fixture.call(owner, path).json["task"]["event_id"], next_run["task"]["event_id"])
        with patch("tasks_core.timestamp", return_value="2026-11-20T12:15:00Z"):
            fixture.call(owner, f"/api/v1/schedules/{schedule}/complete-review", method="POST",
                         json={"note": "The next sample matched.", "review_ready_event_id": next_event})
            summary = fixture.action(owner, "recurring-show", query_string={"ticket": ticket})
        self.assertEqual(summary["next_at"], SIXTEEN)
        self.assertEqual([(row["due_at"], row["status"]) for row in summary["recent_occurrences"]],
                         [(TWELVE, "completed_on_time"), (EIGHT, "missed"), (FOUR, "completed_late")])

    def test_signed_ticket_recurrence_reversal(self):
        fixture = self.signed_board()
        app = fixture.app(portal_reader=True)
        replay_ticket_recurrence_reversal(self, fixture, app, lambda: closing(fixture.connect()))

    def test_recurring_state_does_not_change_a_goal_review_clock(self):
        fixture = self.signed_board()
        owner, _ = fixture.login(fixture.app(portal_reader=True), "Avery")
        goal = fixture.action(owner, "save-goal", {"kind": "standing", "summary": "Review the sample."})["ticket"]
        fixture.action(owner, "ticket-recurrence", {"id": goal, "change": "enable", "review_time": "09:00"})
        before = fixture.action(owner, "my-goals")["review_schedules"][goal]
        fixture.action(owner, "recurring-state", {"ticket": goal, "change": "cancel"}, status=409)
        fixture.action(owner, "complete-recurring-review", {"ticket": goal, "note": "Review passed."}, status=409)
        self.assertEqual(fixture.action(owner, "my-goals")["review_schedules"][goal], before)

    def test_review_start_window(self):
        fixture = self.signed_board()
        replay_review_start_window(self, fixture, fixture.app(portal_reader=True),
                                   lambda: closing(fixture.connect()))

    def test_signed_team_schedules_filter_projects_and_linked_runs(self):
        fixture = self.signed_board()
        app = fixture.app(portal_reader=True)
        replay_team_schedules(self, fixture, app, lambda: closing(fixture.connect()))

    def test_upgrade_reuses_ticket_and_preserves_review_history(self):
        fixture = self.signed_board()

        def restart():
            fixture.provider = service_fixture.FixtureRaft()
            return fixture.app(portal_reader=True)

        if fixture.postgres_dsn:
            engine = postgres_engine(fixture.postgres_dsn)
        else:
            engine = create_engine("sqlite+pysqlite://", creator=fixture.connect, poolclass=NullPool)
        self.addCleanup(engine.dispose)
        replay_reusable_upgrade(self, fixture, restart, lambda: closing(fixture.connect()), engine)

    def operator(self, fixture, *args, now=ZERO):
        out, errors = StringIO(), StringIO()
        with (
            fixture.operator_args() as options,
            patch("tasks_core.timestamp", return_value=now),
            redirect_stdout(out),
            redirect_stderr(errors),
        ):
            self.assertEqual(tasks_main([*options, *args]), 0, errors.getvalue())
        return out.getvalue()

    def setup_schedule_board(self):
        self.fixture = self.signed_board()
        self.app = self.fixture.app(portal_reader=True)
        self.avery, self.avery_key = self.fixture.login(self.app, "Avery")
        self.blake, self.blake_key = self.fixture.login(self.app, "Blake")

    def signed(self, *args, now=ZERO, status=0, client=None):
        with patch("tasks_core.timestamp", return_value=now):
            code, output, errors = self.fixture.shared_cli(client or self.avery, *args)
        self.assertEqual(code, status, errors or output)
        return output if status == 0 else errors

    def define(self):
        self.setup_schedule_board()
        args = ("recurring-add", "four-hour", "Check sample",
                "--cadence-hours", "4", "--next-at", ZERO, "--step", "Verify the sample.")
        self.assertIn("Recurrence created", self.signed(*args))
        self.assertIn("Existing recurrence", self.signed(*args, now=EIGHT))
        incompatible = list(args)
        incompatible[incompatible.index("4")] = "5"
        self.assertIn("different settings", self.signed(*incompatible, status=1))

    def tick(self, when):
        return json.loads(self.operator(self.fixture, "recurring-tick", "--as-of", when))

    def report(self, when):
        return json.loads(self.signed("recurring-show", "R-1", now=when))

    def test_disposable_four_hour_loop_replay_and_late_completion(self):
        with patch("tasks_recurring.enable_reviews"):
            self.define()
        self.assertEqual((self.tick(ZERO)["issued"], self.tick(ZERO)["issued"]), (1, 0))
        visible = self.signed("next")
        self.assertIn("T-1 · Ready", visible)
        self.assertIn("Verify the sample.", visible.split("Recent activity")[0])
        self.signed("start", "T-1", "Started checking.", now="2026-11-20T01:00:00Z")
        self.signed("done", "T-1", "Sample passed.", now="2026-11-20T02:00:00Z")

        self.assertEqual((self.tick(FOUR)["issued"], self.tick(FOUR)["issued"]), (1, 0))
        self.signed("start", "T-2", "Started checking.", now="2026-11-20T05:00:00Z")
        ongoing = self.report(EIGHT)
        self.assertEqual([ongoing[key] for key in ("expected", "completed", "missed", "pending")], [3, 1, 1, 1])
        self.assertEqual(ongoing["unmaterialized"], 1)
        self.assertEqual(self.tick(EIGHT)["issued"], 1)
        self.signed("done", "T-2", "Late sample passed.", now=EIGHT)
        observed = self.report("2026-11-20T08:31:00Z")
        self.assertEqual([observed[key] for key in ("expected", "completed", "completed_on_time", "completed_late",
                                                   "missed", "pending")], [3, 2, 1, 1, 1, 1])
        self.assertEqual([row["task_id"] for row in observed["recent_occurrences"]], [3, 2, 1])
        self.assertEqual([row["status"] for row in observed["recent_occurrences"]],
                         ["pending", "completed_late", "completed_on_time"])

        catchup = self.tick(TWENTY)
        self.assertEqual([catchup[key] for key in ("expected", "issued", "unissued")], [3, 1, 2])
        self.assertEqual(self.tick(TWENTY)["issued"], 0)
        result = self.report(TWENTY)
        self.assertEqual([result[key] for key in ("expected", "completed", "completed_late", "missed", "pending")],
                         [6, 2, 1, 4, 1])
        self.assertEqual([item["task_id"] for item in result["recent_occurrences"]], [4, None, None, 3, 2, 1])
        with closing(self.fixture.connect()) as db:
            contexts = [json.loads(row[0]) for row in db.execute("SELECT context FROM events WHERE action = 'add' ORDER BY id")]
        self.assertEqual(contexts, [{"recurring": "R-1", "due_at": due} for due in (ZERO, FOUR, EIGHT, TWENTY)])

    def test_pause_resume_cancel_preserve_history_and_owner_boundary(self):
        with patch("tasks_recurring.enable_reviews"):
            self.define()
        self.tick(ZERO)
        self.assertIn("No recurring definition", self.signed("recurring-pause", "R-1", client=self.blake, status=1))
        self.assertIn("No recurring definition", self.signed("recurring-show", "R-1", client=self.blake, status=1))
        self.signed("recurring-pause", "R-1", now=FOUR)
        self.assertEqual(self.tick(TWELVE)["issued"], 0)
        paused = self.report(TWELVE)
        self.assertEqual([paused.get(key) for key in ("state", "next_at", "expected", "missed")],
                         ["paused", None, 2, 2])
        self.assertIsNone(paused["recent_occurrences"][0]["task_id"])
        self.signed("recurring-resume", "R-1", "--next-at", SIXTEEN, now=TWELVE)
        self.assertEqual(self.tick(SIXTEEN)["issued"], 1)
        self.signed("recurring-cancel", "R-1", now=SIXTEEN)
        self.assertEqual(self.tick(TWENTY)["issued"], 0)
        self.assertIn("Resume a paused definition", self.signed(
            "recurring-resume", "R-1", "--next-at", TWENTY, now=SIXTEEN, status=1,
        ))
        finished = self.report(TWENTY)
        self.assertEqual((finished["state"], finished["expected"], finished["missed"]), ("canceled", 3, 3))

    def test_local_operators_without_sqlalchemy(self):
        self.define()
        with TemporaryDirectory() as directory:
            # The operator environment has Pillow but no server migration stack.
            (Path(directory) / "sqlalchemy.py").write_text("raise ImportError('unexpected SQLAlchemy import')\n")
            sources = [directory, *(str(ROOT / "packages" / name / "src") for name in ("server", "client"))]

            def run(script, *args):
                return subprocess.run(
                    [sys.executable, "-B", str(ROOT / script), "--db", str(self.fixture.database), *args],
                    env={**os.environ, "PYTHONPATH": os.pathsep.join(sources)},
                    check=True, text=True, capture_output=True, timeout=15,
                ).stdout

            run("tools/release/main_ci_extension.py", "--help")
            deferred = run("tasks", "recurring-tick", "--deferrals-only", "--as-of", ZERO)
            self.assertEqual(json.loads(deferred)["released_deferrals"], [])
            self.assertEqual(json.loads(run("tasks", "recurring-tick", "--as-of", ZERO))["issued"], 1)

    def test_parallel_local_replay_issues_one_task(self):
        self.define()
        args = [sys.executable, "-B", str((ROOT / "tasks")),
                "--db", str(self.fixture.database), "recurring-tick", "--as-of", ZERO]

        def run_tick(_):
            result = subprocess.run(args, check=True, text=True, capture_output=True, timeout=15)
            return json.loads(result.stdout)["issued"]

        with ThreadPoolExecutor(max_workers=2) as work:
            self.assertEqual(sorted(work.map(run_tick, range(2))), [0, 1])
        self.assertEqual(self.report(ZERO)["expected"], 1)

    def test_scheduler_requires_explicit_local_database(self):
        script = str((ROOT / "tasks"))
        for mode, message in (
            ([], "requires --db or --postgres"),
            (["--shared"], "requires an operator connection"),
        ):
            result = subprocess.run(
                [sys.executable, "-B", script, *mode, "recurring-tick", "--as-of", ZERO],
                text=True, capture_output=True, timeout=10,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn(message, result.stderr)

    def test_deferral_only_tick_leaves_due_recurring_definitions_untouched(self):
        self.define()
        self.signed("add", "Check the scheduled sample", "--step", "Verify the result.")
        self.signed("remind", "T-2", "--until", FOUR)

        def deferrals(when):
            result = self.operator(self.fixture, "recurring-tick", "--deferrals-only", "--as-of", when)
            return json.loads(result)["released_deferrals"]

        before = self.report(FOUR)
        self.assertEqual(deferrals(ZERO), [])
        self.assertEqual(deferrals(FOUR), ["T-2"])
        self.assertEqual(deferrals(FOUR), [])
        self.assertEqual(self.report(FOUR), before)
        self.assertIn("T-2 · Ready", self.signed("next"))
        self.assertEqual(self.tick(FOUR)["issued"], 1)

    def test_project_setup_retry_and_schedule_edits_preserve_occurrence_ids(self):
        self.setup_schedule_board()
        self.signed("add", "Existing backlog", "--step", "Check the backlog.")
        self.operator(self.fixture, "register-project", "T", "Taskboard", "--dri", self.avery_key)
        fallback = json.loads(self.operator(self.fixture, "maintenance-show", "T", "--by", self.avery_key))
        self.assertIsNone(fallback["schedule"])
        registration = (
            "register-project", "COURSE", "Course project", "--dri", self.avery_key,
            "--maintenance-cadence-hours", "4", "--maintenance-next-at", FOUR,
        )
        initially = json.loads(self.operator(self.fixture, *registration).splitlines()[-1])["schedule"]
        self.assertEqual((initially["owner"], initially["next_at"]), (self.avery_key, FOUR))
        self.assertEqual(self.tick(FOUR)["issued"], 1)
        self.assertEqual(self.tick(FOUR)["issued"], 0)
        occurrence = self.signed("show", "COURSE-1")
        self.assertIn("COURSE-1 · Ready", occurrence)
        self.assertIn("No maintenance issues found", occurrence)
        self.assertIn("Set a project roster", occurrence)
        self.assertNotIn("Review project maintenance", self.signed("list", "--project", "T"))
        self.operator(self.fixture, "maintenance-update", "COURSE", "--by", self.avery_key, "--state", "paused", now=EIGHT)
        self.assertEqual(self.tick(TWELVE)["issued"], 0)
        retry = json.loads(self.operator(self.fixture, *registration, now=TWELVE).splitlines()[-1])["schedule"]
        self.assertEqual((retry["id"], retry["state"]), (initially["id"], "paused"))
        self.operator(self.fixture, "maintenance-update", "COURSE", "--by", self.avery_key, "--state", "active",
                      "--owner", self.blake_key, "--cadence-hours", "8", "--next-at", SIXTEEN, now=TWELVE)
        self.assertEqual(self.tick(SIXTEEN)["issued"], 1)
        self.assertIn("COURSE-1 · Ready · Blake", self.signed("show", "COURSE-1"))
        self.signed("show", "COURSE-2", status=1)
        payload = json.loads(self.signed("recurring-show", initially["id"], client=self.blake, now=SIXTEEN))
        self.assertEqual([item.get("task_key") for item in payload["recent_occurrences"]],
                         ["COURSE-1", None, "COURSE-1"])

    def test_project_manager_controls_shared_schedule_with_verified_identity(self):
        fixture = self.signed_board()
        app = fixture.app(portal_reader=True)
        manager, manager_key = fixture.login(app, "Avery")
        owner, owner_key = fixture.login(app, "Blake")
        self.operator(fixture, "register-project", "COURSE", "Course project", "--dri", manager_key)
        payload = fixture.action(manager, "maintenance-show", query_string={"project": "COURSE"})["schedule"]
        self.assertEqual((payload["owner"], payload["cadence_hours"], payload["state"]),
                         (manager_key, 168, "active"))
        fixture.action(owner, "maintenance-show", query_string={"project": "COURSE"}, status=403)
        fixture.action(owner, "maintenance-update", {"project": "COURSE", "state": "paused"}, status=403)
        fixture.action(manager, "maintenance-update", {"project": "COURSE", "owner": "unknown"}, status=409)
        with patch("tasks_core.timestamp", return_value=ZERO):
            code, output, errors = fixture.shared_cli(
                manager, "maintenance-update", "COURSE", "--owner", owner_key,
                "--state", "paused", "--member", manager_key,
            )
        self.assertEqual((code, errors), (0, ""))
        self.assertIn('"state": "paused"', output)
        code, output, errors = fixture.shared_cli(manager, "maintenance-show", "COURSE")
        self.assertEqual((code, errors), (0, ""))
        updated = json.loads(output)["schedule"]
        self.assertEqual((updated["id"], updated["owner"], updated["state"], updated["members"]),
                         (payload["id"], owner_key, "paused", [manager_key]))
        with patch("tasks_core.timestamp", return_value=ZERO):
            fixture.action(owner, "recurring-state", {
                "id": payload["id"], "change": "resume", "next_at": EIGHT,
            }, status=409)
        unchanged = fixture.action(manager, "maintenance-show", query_string={"project": "COURSE"})["schedule"]
        self.assertEqual(unchanged, updated)

    def test_shared_definition_uses_verified_owner_and_same_ledger(self):
        fixture = self.signed_board()
        app = fixture.app(portal_reader=True)
        avery, owner = fixture.login(app, "Avery")
        blake, _ = fixture.login(app, "Blake")
        sam, _ = fixture.login(app, "Sam")
        portal = app.test_client()
        body = {"key": "draft", "title": "Check sample", "step": "Follow the checklist.",
                "cadence_hours": 4, "next_at": ZERO}
        fixture.action(portal, "recurring-add", body, status=401)
        fixture.action(sam, "recurring-add", body, status=403)
        with patch("tasks_core.timestamp", return_value=ZERO):
            code, output, errors = fixture.shared_cli(avery, "recurring-add", "draft", "Check sample",
                                                       "--cadence-hours", "4", "--next-at", ZERO,
                                                       "--step", "Follow the checklist.")
        self.assertEqual((code, errors), (0, ""))
        self.assertTrue(output.startswith("Committed · T-1 · Recurrence created · Check sample · R-1\n"), output)
        fixture.action(blake, "recurring-state", {"id": "R-1", "change": "cancel"}, status=409)
        fixture.action(blake, "recurring-show", query_string={"id": "R-1"}, status=404)
        fixture.action(portal, "recurring-show", query_string={"id": "R-1"}, status=401)
        self.assertEqual(json.loads(self.operator(fixture, "recurring-tick", "--as-of", ZERO))["issued"], 1)
        with patch("tasks_core.timestamp", return_value=ZERO):
            code, payload, errors = fixture.shared_cli(avery, "recurring-show", "R-1")
        self.assertEqual((code, errors), (0, ""))
        result = json.loads(payload)
        self.assertEqual((result["owner"], result["expected"]), (owner, 1))
        task = fixture.action(avery, "task", query_string={"id": "T-1"})["task"]
        self.assertEqual((task["dri"], task["state"], task["priority"]), (owner, "ready", "normal"))
        self.assertEqual(task["context"]["recurring"], "R-1")

    def test_task_detail_shows_recorded_run_timestamps_and_keeps_old_current_run(self):
        self.setup_schedule_board()
        fixture, app = self.fixture, self.app
        owner, other = self.avery, self.blake
        with patch("tasks_recurring.enable_reviews"):
            self.signed(
                "recurring-add", "recent-runs", "Review samples",
                "--cadence-hours", "4", "--next-at", ZERO, "--step", "Review the samples.",
            )
        issued = "2026-11-20T01:00:00Z"
        started = "2026-11-20T02:00:00Z"
        finished = "2026-11-20T03:00:00Z"
        closed = "2026-11-20T05:00:00Z"
        self.tick(issued)
        self.signed("start", "T-1", "Started.", now=started)
        self.signed("done", "T-1", "Finished.", now=finished)
        self.tick(FOUR)
        self.signed("close", "T-2", "Skipped this run.", now=closed)
        self.tick(EIGHT)
        self.signed("start", "T-3", "Started.", now=EIGHT)
        self.tick(TWELVE)
        self.tick(TWENTY)

        def detail(client):
            return fixture.call(client, "/api/v1/tasks/T-1").get_json()

        view = detail(owner)["recurring_runs"]
        self.assertEqual(view["current_task_id"], 1)
        self.assertEqual(view["next_at"], "2026-11-21T00:00:00Z")
        self.assertEqual([(item["due_at"], item["state"]) for item in view["items"]], [
            (TWENTY, "issued"), (SIXTEEN, "missed"), (TWELVE, "issued"),
            (EIGHT, "started"), (FOUR, "closed"), (ZERO, "completed"),
        ])
        self.assertEqual(view["items"][-1], {
            "due_at": ZERO, "issued_at": issued, "started_at": started, "terminal_at": finished,
            "state": "completed", "task_id": 1, "task_key": "T-1",
        })
        self.assertEqual(view["items"][-2]["terminal_at"], closed)
        self.assertIsNone(view["items"][-2]["started_at"])
        self.assertIsNone(view["items"][1]["issued_at"])
        self.assertIsNone(view["items"][1]["task_key"])
        self.assertIsNone(view["items"][2]["started_at"])
        self.assertIsNone(view["items"][3]["terminal_at"])
        self.assertEqual(fixture.action(owner, "task", query_string={"id": "T-1"})["recurring_runs"], view)
        self.assertNotIn("recurring_runs", detail(other))
        self.assertNotIn("recurring_runs", detail(app.test_client()))

        self.tick("2026-11-25T04:00:00Z")
        items = detail(owner)["recurring_runs"]["items"]
        self.assertEqual(len(items), 26)
        self.assertEqual(items[0]["due_at"], "2026-11-25T04:00:00Z")
        self.assertEqual(items[-1], view["items"][-1])

    def test_browser_schedules_scope_reads_and_share_cli_transitions(self):
        self.setup_schedule_board()
        fixture, app = self.fixture, self.app
        owner, owner_key = self.avery, self.avery_key
        manager, manager_key = fixture.login(app, "Sam")
        other = self.blake
        portal = app.test_client()
        self.signed(
            "recurring-add", "private-key", "Review samples",
            "--cadence-hours", "4", "--next-at", ZERO, "--step", "Review the samples.",
        )
        self.operator(
            fixture, "register-project", "COURSE", "Course project", "--dri", manager_key,
            "--maintenance-owner", owner_key, "--maintenance-next-at", ZERO,
            "--maintenance-member", owner_key,
        )
        self.assertEqual(self.tick(ZERO)["issued"], 2)
        route = "/api/v1/schedules"
        hidden = {"editable": False, "schedule": None, "owner_choices": []}

        def schedules(client, project="T"):
            with patch("tasks_core.timestamp", return_value=ZERO):
                return fixture.call(client, route, query_string={"project": project}).get_json()

        def change(client, path, data, *, status=200, **options):
            with patch("tasks_core.timestamp", return_value=ZERO):
                return fixture.call(client, route + path, method="POST", json=data, status=status, **options)

        self.assertEqual(schedules(portal), {"recurring": [], "maintenance": hidden})
        self.assertEqual(schedules(other), {"recurring": [], "maintenance": hidden})
        self.assertEqual(schedules(owner, "COURSE"), {"recurring": [], "maintenance": hidden})
        view = schedules(owner)
        self.assertEqual(view["maintenance"], hidden)
        ordinary, = view["recurring"]
        cli = self.report(ZERO)
        self.assertEqual(cli.pop("key"), "private-key")
        self.assertTrue(cli.pop("next_step"))
        self.assertEqual({key: value for key, value in ordinary.items() if key != "owner_profile"},
                         {**cli, "owner_name": "Avery"})
        self.assertEqual(ordinary["recent_occurrences"][0]["task_id"], 1)
        with patch("tasks_core.timestamp", return_value=ZERO):
            direct = fixture.call(owner, route + "/R-1").json
        self.assertEqual((direct["project"], direct["kind"], direct["schedule"]), ("T", "recurring", ordinary))

        view = schedules(manager, "COURSE")
        self.assertEqual(view["recurring"], [])
        maintenance = view["maintenance"]
        self.assertTrue(maintenance["editable"])
        self.assertIn({"id": owner_key, "name": "Avery"}, maintenance["owner_choices"])
        schedule = maintenance["schedule"]
        self.assertNotIn("key", schedule)
        self.assertEqual(schedule["owner_name"], "Avery")
        self.assertEqual(schedule["recent_occurrences"][0]["task_key"], "COURSE-1")
        self.assertEqual(schedule["members"], [owner_key])

        def maintenance_task(client):
            return fixture.call(client, "/api/v1/tasks/COURSE-1").get_json()

        run, = maintenance_task(manager)["recurring_runs"]["items"]
        self.assertEqual((run["task_key"], run["issued_at"]), ("COURSE-1", ZERO))
        for client in (owner, other, portal):
            self.assertNotIn("recurring_runs", maintenance_task(client))

        change(portal, "/R-1/state", {"change": "pause"}, status=401)
        change(other, "/R-1/state", {"change": "pause"}, status=409)
        change(owner, f"/{schedule['id']}/state", {"change": "pause"}, status=409)
        change(owner, "/R-1/state", {"change": "pause"}, status=403, headers={"Origin": "https://outside.test"})
        change(owner, "/R-1/state", {"change": "pause"})
        self.assertEqual(schedules(owner)["recurring"][0]["state"], "paused")
        change(owner, "/R-1/state", {"change": "resume", "next_at": EIGHT})
        self.assertEqual(self.report(ZERO)["next_at"], EIGHT)
        change(owner, "/R-1/state", {"change": "cancel"})
        self.assertEqual(schedules(owner)["recurring"][0]["state"], "canceled")

        edit = {"project": "COURSE", "state": "paused", "members": [manager_key]}
        change(owner, "/maintenance", edit, status=403)
        change(manager, "/maintenance", {**edit, "members": "[\"invalid\"]"}, status=400)
        change(manager, "/maintenance", edit)
        managed = json.loads(self.operator(fixture, "maintenance-show", "COURSE", "--by", manager_key))["schedule"]
        current = schedules(manager, "COURSE")["maintenance"]["schedule"]
        self.assertEqual({key: current[key] for key in managed}, managed)
        self.assertEqual(current["state"], "paused")
        self.assertEqual(current["members"], [manager_key])
        self.assertEqual(current["recent_occurrences"], schedule["recent_occurrences"])


if __name__ == "__main__":
    unittest.main()
