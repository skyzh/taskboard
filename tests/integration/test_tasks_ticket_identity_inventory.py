"""Replay the operator's read-only Goal and recurring ticket reconciliation."""

from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import json
from unittest import TestCase
from unittest.mock import patch

import tasks_goal_outcomes as outcomes
import tasks_projects as projects
import tasks_recurring as recurring
import tasks_ring1 as ring1
import tasks_storage
import test_tasks_service as fixtures


def replay_ticket_identity_preview(test, board, app, connect, cli_options):
    owner, owner_id = board.login(app, "Avery")
    now, due = "2030-04-01T17:00:00Z", "2030-04-01T20:00:00Z"

    def invoke(project="T"):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = fixtures.tasks_main([*cli_options, "preview-ticket-identities", "--project", project])
        test.assertEqual(code, 0, errors.getvalue())
        return json.loads(output.getvalue())

    def create(title):
        return board.action(owner, "create-task", {"title": title, "step": "Check its receipt."})["receipt"].split()[0]

    def snapshot():
        with closing(connect()) as db, tasks_storage.read(db):
            return {
                table: sorted(tuple(row) for row in db.execute(f"SELECT * FROM {table}"))
                for table in (
                    "tasks", "events", "task_goals", "goal_review_times", "goal_outcomes", "goal_outcome_schedules",
                    "goal_outcome_runs", "recurring_definitions", "recurring_occurrences", "recurring_review_tickets",
                    "recurring_review_runs", "project_maintenance", "board_settings",
                )
            }

    with patch("tasks_core.timestamp", return_value=now):
        with closing(connect()) as db, tasks_storage.write(db):
            projects.register(db, "LAB", "Restricted fixture", owner_id)
            ring1.mark_private(db, "LAB", [owner_id])
        with patch.object(outcomes, "materialize_created_goal"):
            board.action(owner, "save-goal", {"kind": "standing", "summary": "Original source Goal"})
        board.action(owner, "set-goal-review-time", {"id": "T-1", "time": "09:00"})
        receipts = [board.action(owner, "complete-goal-occurrence", {
            "id": "T-1", "occurrence_key": f"{action}:T-1:2030-04-01", "note": f"Original {action} evidence.",
        }) for action in ("review", "explore")]
        board.action(owner, "save-goal", {"kind": "dated", "summary": "Existing typed Goal", "deadline": "2030-04-05"})
        board.action(owner, "save-goal", {"project": "LAB", "kind": "standing", "summary": "Restricted Goal"})
        typed_id = board.action(owner, "goal-outcome", query_string={"ticket": "T-2"})["goal_id"]
        board.action(owner, "save-goal-schedule", {
            "goal_id": typed_id, "action": "review", "state": "active", "cadence": "interval",
            "time_zone": "UTC", "cadence_hours": 3, "anchor_at": due,
        })
        reusable = create("Reusable recurring work")
        board.action(owner, "ticket-recurrence", {
            "id": reusable, "change": "enable", "cadence_hours": 4, "next_at": due,
        })
        occurrence = create("Historical occurrence task")
        board.action(owner, "advance-task", {"id": occurrence, "transition": "start", "note": "Check the window."})
        board.action(owner, "advance-task", {"id": occurrence, "transition": "done", "note": "Verify the exact outcome."})
        with closing(connect()) as db, tasks_storage.write(db):
            db.execute("""
                INSERT INTO goal_outcomes (goal_id, project, owner, author, creation_event_id, title, state)
                SELECT 'historical-unbound', project, owner, author, creation_event_id, 'Needs review', state
                FROM goal_outcomes WHERE goal_id = ?
            """, (typed_id,))
            ordinary_id, _ = recurring.create_definition(db, owner_id, "ordinary", "Ordinary series", "Check.", 2, due, now)
            maintenance_id, _ = recurring.create_definition(db, owner_id, "maintenance", "Maintenance", "Check.", 4, due, now)
            pending_id, _ = recurring.create_definition(db, owner_id, "pending", "Not yet issued", "Check.", 8, due, now)
            recurring.enable_reviews(db, pending_id)
            db.execute("INSERT INTO project_maintenance (project, definition_id) VALUES ('T', ?)", (maintenance_id,))
            occurrence_id = projects.resolve(db, occurrence)
            completed_id = db.execute(
                "SELECT id FROM events WHERE task_id = ? AND action = 'done'", (occurrence_id,),
            ).fetchone()["id"]
            db.execute("""
                INSERT INTO recurring_occurrences (definition_id, due_at, deadline_at, task_id, issued_at)
                VALUES (?, ?, ?, ?, ?)
            """, (ordinary_id, "2030-04-01T15:00:00Z", now, occurrence_id, "2030-04-01T15:00:03Z"))

    with patch("tasks_core.timestamp", return_value=due):
        with closing(connect()) as db, tasks_storage.write(db):
            run, = outcomes.record_due(db, due, recorded_at=due, project="T")
        params = {"goal_id": typed_id, "key": run["key"]}
        board.action(owner, "start-goal-run", params)
        typed = board.action(owner, "complete-goal-run", {**params, "note": "Original typed receipt."})

    before = snapshot()
    plan = invoke()
    test.assertEqual(invoke(), plan)
    test.assertEqual(snapshot(), before)
    test.assertEqual((plan["mode"], plan["changed"]), ("dry-run", False))
    test.assertRegex(plan["digest"], "^[0-9a-f]{64}$")
    test.assertEqual(plan["counts"]["goals"], {"bound": 1, "source_only": 1, "unresolved": 1})
    source = next(row for row in plan["goals"] if row["binding"] == "source_only")
    test.assertEqual((source["goal_id"], source["ticket"]), (None, "T-1"))
    test.assertEqual(source["legacy"]["review_schedule"]["review_time"], "09:00")
    test.assertEqual([row["event_id"] for row in source["legacy"]["history"]["occurrences"]],
                     [result["event_id"] for result in receipts])
    native = next(row for row in plan["goals"] if row["goal_id"] == typed_id)
    saved_run, = native["runs"]
    test.assertEqual((native["ticket"], saved_run["key"], saved_run["due_at"], saved_run["completed_event_id"]),
                     ("T-2", run["key"], due, typed["event_id"]))
    unresolved = next(row for row in plan["goals"] if row["binding"] == "unresolved")
    test.assertEqual((unresolved["ticket"], unresolved["issue"]), (None, "ambiguous_creation_event_ticket"))
    test.assertEqual({row["ticket"] for row in invoke("LAB")["goals"]}, {"LAB-1"})

    schedules = {row["definition_id"]: row for row in plan["recurring"]}
    test.assertEqual(plan["counts"]["recurring"], {"bound": 1, "needs_ticket": 3})
    test.assertTrue(any(row["ticket"] == reusable and row["issuance"] == "reusable_review" for row in schedules.values()))
    ordinary = schedules[ordinary_id]
    test.assertEqual((ordinary["ticket"], ordinary["project_tick_scope"], ordinary["issuance"]),
                     (None, None, "occurrence_ticket"))
    test.assertEqual(ordinary["occurrences"][0]["task_done_event_id"], completed_id)
    test.assertEqual((schedules[maintenance_id]["maintenance"], schedules[maintenance_id]["issuance"],
                      schedules[pending_id]["issuance"]), (True, "occurrence_ticket", "reusable_review"))
    with closing(connect()) as db, tasks_storage.write(db):
        db.execute("UPDATE recurring_definitions SET next_at = ? WHERE id = ?", ("2030-04-01T22:00:00Z", ordinary_id))
    changed = invoke()
    test.assertNotEqual(plan["digest"], changed["digest"])
    test.assertEqual(changed["goals"], plan["goals"])
    test.assertEqual(invoke(), changed)
    with closing(connect()) as db, tasks_storage.write(db):
        db.execute("UPDATE recurring_definitions SET state = 'paused' WHERE id = ?", (ordinary_id,))
    paused = invoke()
    test.assertNotEqual(changed["digest"], paused["digest"])
    test.assertEqual(next(row["state"] for row in paused["recurring"] if row["definition_id"] == ordinary_id), "paused")


class TicketIdentityPreviewTest(TestCase):
    def test_read_only_scoped_preview_and_due_change(self):
        board = fixtures.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        replay_ticket_identity_preview(
            self, board, board.app(portal_reader=True), lambda: tasks_storage.open_sqlite(board.database),
            ["--offline", "--db", str(board.database)],
        )
