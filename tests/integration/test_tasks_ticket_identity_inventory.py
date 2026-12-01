"""Replay the operator's read-only Goal and recurring ticket reconciliation."""

from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import json
from unittest import TestCase
from unittest.mock import patch

import tasks_core as ledger
import tasks_goal_outcomes as outcomes
import tasks_projects as projects
import tasks_recurring as recurring
import tasks_ring1 as ring1
import tasks_storage
from tasks_ticket_identity_inventory import preview, rehearse_recurrence_bindings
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


def replay_reusable_review_boundary(test, board, app, connect):
    owner, owner_id = board.login(app, "Avery")
    first = "2030-04-01T16:00:00Z"
    just_before = "2030-04-01T19:59:59Z"
    due = "2030-04-01T20:00:00Z"
    with closing(connect()) as db, tasks_storage.write(db):
        projects.register(db, "T", "Tasks Board", owner_id)
    with patch("tasks_core.timestamp", return_value="2030-04-01T15:00:00Z"):
        ticket = board.action(owner, "create-task", {
            "title": "Check the boundary sample", "step": "Verify the receipt.",
        })["receipt"].split()[0]
        board.action(owner, "ticket-recurrence", {"id": ticket, "change": "enable", "cadence_hours": 4, "next_at": first})
    with patch("tasks_core.timestamp", return_value=first):
        test.assertEqual(board.action(owner, "recurring-tick", {"project": "T"})["issued"], 1)
        board.action(owner, "advance-task", {"id": ticket, "transition": "start", "note": "Verify the sample."})
    with patch("tasks_core.timestamp", return_value=just_before):
        board.action(owner, "ticket-recurrence", {"id": ticket, "change": "complete", "note": "Receipt verified."})

    with closing(connect()) as db, tasks_storage.write(db):
        ticket_id = projects.resolve(db, ticket)
        definition = ledger.ticket_recurrence_definition(db, ticket_id)
        completion = db.execute(
            "SELECT completed_event_id FROM recurring_review_runs WHERE definition_id = ? AND due_at = ?",
            (definition["id"], first),
        ).fetchone()["completed_event_id"]
        note = ledger.record(db, ticket_id, "log", owner_id, "in_progress", "Historical note.", None, [], at=due)
        test.assertGreater(note, completion)

    def read():
        with closing(connect()) as db:
            return preview(db, "T")

    def tick(db):
        return recurring.tick(
            db, due, lambda definition, slot: ledger.issue_recurring_task(db, definition, slot, due),
            make_review=lambda definition, slot: ledger.issue_recurring_review(db, definition, slot, due),
            recorded_at=due, project="T", actor=owner_id,
        )

    earlier_plan = read()
    test.assertEqual(read(), earlier_plan)
    with closing(connect()) as db, tasks_storage.write(db):
        db.execute("SAVEPOINT before_boundary")
        earlier_tick = tick(db)
        test.assertEqual(tick(db)["expected"], 0)
        db.execute("ROLLBACK TO SAVEPOINT before_boundary")
        db.execute("RELEASE SAVEPOINT before_boundary")
    test.assertEqual((earlier_tick["expected"], earlier_tick["issued"], earlier_tick["unissued"]), (1, 1, 0))
    test.assertEqual(read(), earlier_plan)

    # Change only the timestamp of the exact same completed Review event.
    with closing(connect()) as db, tasks_storage.write(db):
        db.execute("UPDATE events SET at = ? WHERE id = ?", (due, completion))
    exact_plan = read()
    test.assertNotEqual(exact_plan["digest"], earlier_plan["digest"])
    test.assertEqual(read(), exact_plan)
    earlier, = earlier_plan["recurring"]
    exact, = exact_plan["recurring"]
    test.assertEqual((earlier["next_at"], earlier["occurrences"]), (due, exact["occurrences"]))
    test.assertEqual(exact["occurrences"][0]["completed_event_id"], completion)
    test.assertEqual(earlier["reusable_review"], {
        "ticket_state": "parked", "ticket_event_id": completion, "last_reviewed_at": just_before,
    })
    test.assertEqual(exact["reusable_review"], {**earlier["reusable_review"], "last_reviewed_at": due})
    test.assertNotEqual(exact["record_fingerprint"], earlier["record_fingerprint"])

    with patch("tasks_core.timestamp", return_value=due):
        skipped = board.action(owner, "recurring-tick", {"project": "T"})
        test.assertEqual(board.action(owner, "recurring-tick", {"project": "T"})["expected"], 0)
    test.assertEqual((skipped["expected"], skipped["issued"], skipped["unissued"]), (1, 0, 1))


def replay_series_binding_rehearsal(test, board, app, connect):
    owner, owner_id = board.login(app, "Avery")
    member, member_id = board.login(app, "Blake")
    outsider, _ = board.login(app, "Sam")
    now, first, due = "2030-04-01T15:00:00Z", "2030-04-01T16:00:00Z", "2030-04-01T20:00:00Z"
    project = "LAB"
    with closing(connect()) as db, tasks_storage.write(db):
        projects.register(db, project, "Restricted fixture", owner_id)
        ring1.mark_private(db, project, [owner_id, member_id])
        number, _ = recurring.create_definition(db, owner_id, "sample", "Read sample", "Verify it.", 4, first, now,
                                                project=project, explicit_project=True)
        maintenance, _ = recurring.create_definition(db, owner_id, "maintenance", "Review project", "Verify it.",
                                                     4, first, now)
        db.execute("INSERT INTO project_maintenance (project, definition_id) VALUES (?, ?)", (project, maintenance))

    def create(client, title):
        return board.action(client, "create-task", {
            "project": project, "title": title, "step": "Verify the sample.",
        })["receipt"].split()[0]

    with patch("tasks_core.timestamp", return_value=now):
        ordinary_anchor = create(owner, "Ordinary series anchor")
        maintenance_anchor = create(owner, "Maintenance series anchor")
        reusable = create(owner, "Existing reusable review")
        foreign = create(member, "Different owner")
        moved = create(owner, "Moved out of scope")
        board.action(owner, "ticket-recurrence", {
            "id": reusable, "change": "enable", "cadence_hours": 4, "next_at": first,
        })
    with closing(connect()) as db, tasks_storage.write(db):
        projects.move(db, ledger.get_task(db, projects.resolve(db, moved)), "T")
        reusable_id = ledger.ticket_recurrence_definition(db, projects.resolve(db, reusable))["id"]

    def signed_tick(at):
        with patch("tasks_core.timestamp", return_value=at):
            return board.action(owner, "recurring-tick", {"project": project})

    test.assertEqual(signed_tick(first)["issued"], 3)
    with patch("tasks_core.timestamp", return_value="2030-04-01T18:00:00Z"):
        board.action(owner, "advance-task", {"id": reusable, "transition": "start", "note": "Check the sample."})
        board.action(owner, "ticket-recurrence", {"id": reusable, "change": "complete", "note": "Verified."})

    def inspect():
        with closing(connect()) as db:
            return preview(db, project)

    def write(digest, bindings):
        with closing(connect()) as db:
            return rehearse_recurrence_bindings(db, project, digest, bindings)

    def snapshot():
        with closing(connect()) as db, tasks_storage.read(db):
            return [db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in (
                "tasks", "events", "recurring_review_tickets", "recurring_review_runs", "recurring_occurrences",
                "wake_log", "notification_log",
            )]

    def due_rows(db):
        return [tuple(row) for row in db.execute("""
            SELECT occurrence.definition_id, occurrence.due_at, occurrence.deadline_at, occurrence.issued_at,
                   occurrence.task_id IS NOT NULL, run.ready_event_id IS NOT NULL, definition.next_at
            FROM recurring_occurrences AS occurrence
            JOIN recurring_definitions AS definition ON definition.id = occurrence.definition_id
            LEFT JOIN recurring_review_runs AS run ON run.definition_id = occurrence.definition_id
                 AND run.due_at = occurrence.due_at
            WHERE occurrence.due_at = ? ORDER BY occurrence.definition_id
        """, (due,))]

    prior = inspect()
    bindings = {number: ordinary_anchor, maintenance: maintenance_anchor, reusable_id: reusable}
    digest = prior["digest"]
    occurrence = next(row for row in prior["recurring"] if row["definition_id"] == number)["occurrences"][0]
    with closing(connect()) as db:
        occurrence_ticket = projects.for_task(db, occurrence["task_id"])
    for invalid, error in (
        ({number: foreign}, "owned by the schedule"),
        ({number: moved}, "current work ticket"),
        ({number: occurrence_ticket}, "already used"),
        ({number: reusable}, "already used"),
        ({number: ordinary_anchor, maintenance: ordinary_anchor}, "distinct"),
        ({reusable_id: ordinary_anchor}, "no eligible binding"),
    ):
        with test.assertRaisesRegex(ValueError, error):
            write(digest, invalid)
    with closing(connect()) as db, tasks_storage.write(db):
        db.execute("UPDATE recurring_definitions SET next_at = ? WHERE id = ?", ("2030-04-01T21:00:00Z", number))
    with test.assertRaisesRegex(ValueError, "digest changed"):
        write(digest, bindings)
    with closing(connect()) as db, tasks_storage.write(db):
        db.execute("UPDATE recurring_definitions SET next_at = ? WHERE id = ?", (due, number))
    test.assertEqual(inspect(), prior)
    with closing(connect()) as db, tasks_storage.write(db):
        test.assertFalse(tasks_storage.has_table(db, "recurring_series_tickets"))
        db.execute("SAVEPOINT baseline_due")
        baseline = recurring.tick(
            db, due, lambda definition, slot: ledger.issue_recurring_task(db, definition, slot, due),
            make_review=lambda definition, slot: ledger.issue_recurring_review(db, definition, slot, due),
            recorded_at=due, project=project, actor=owner_id,
        )
        before_due = due_rows(db)
        db.execute("ROLLBACK TO SAVEPOINT baseline_due")
        db.execute("RELEASE SAVEPOINT baseline_due")

    before = snapshot()
    receipt = write(digest, bindings)
    test.assertTrue(receipt["changed"])
    test.assertEqual(write(digest, bindings), {**receipt, "changed": False})
    with test.assertRaisesRegex(ValueError, "exact recorded"):
        write(digest, {number: ordinary_anchor})
    test.assertEqual(snapshot(), before)
    updated = inspect()
    test.assertNotEqual(updated["digest"], digest)
    for old, new in zip(prior["recurring"], updated["recurring"], strict=True):
        test.assertEqual((new["binding"], new["ticket"]), ("bound", bindings[old["definition_id"]]))
        for field in ("occurrences", "issuance", "next_at", "state"):
            test.assertEqual(new[field], old[field])

    def compare_schedule(viewer, definition, ticket):
        with patch("tasks_core.timestamp", return_value=due):
            old = board.call(viewer, f"/api/v1/schedules/R-{definition}").json
            test.assertEqual(board.call(viewer, f"/api/v1/tasks/{ticket}/recurrence").json, old)
        test.assertEqual(old["schedule"]["ticket"], ticket)
        return old

    for definition, ticket in bindings.items():
        with patch("tasks_core.timestamp", return_value=due):
            old = compare_schedule(owner, definition, ticket)
            old_signed = board.action(owner, "recurring-show", query_string={"id": f"R-{definition}"})
            test.assertEqual(board.action(owner, "recurring-show", query_string={"ticket": ticket}), old_signed)
            if definition != reusable_id:
                test.assertIsNone(old["schedule"]["reusable_ticket"])
        board.call(outsider, f"/api/v1/tasks/{ticket}/recurrence", status=404)
    board.call(member, f"/api/v1/tasks/{maintenance_anchor}/recurrence", status=404)
    compare_schedule(member, number, ordinary_anchor)
    with patch("tasks_core.timestamp", return_value=due):
        schedules = board.call(owner, "/api/v1/schedules", query_string={"project": project, "view": "team"}).json
        test.assertEqual({row["ticket"] for row in schedules["recurring"]}, {ordinary_anchor, reusable})
        test.assertEqual(schedules["maintenance"]["schedule"]["ticket"], maintenance_anchor)
    history = board.action(owner, "task", query_string={"id": occurrence_ticket})["recurring_runs"]
    test.assertEqual(history["schedule_id"], f"R-{number}")
    test.assertEqual([(run["due_at"], run["task_key"]) for run in history["items"]], [(first, occurrence_ticket)])
    actual = signed_tick(due)
    test.assertEqual({field: actual[field] for field in ("as_of", "expected", "issued", "unissued")}, baseline)
    with closing(connect()) as db:
        test.assertEqual(due_rows(db), before_due)
    test.assertEqual(baseline["issued"], 3)
    test.assertEqual(signed_tick(due)["expected"], 0)
    test.assertEqual(write(digest, bindings), {**receipt, "changed": False})
    issued = inspect()["recurring"]
    test.assertTrue(all(row["occurrences"][0] == old["occurrences"][0]
                        for row, old in zip(issued, prior["recurring"], strict=True)))
    return bindings, due


class TicketIdentityPreviewTest(TestCase):
    def test_read_only_scoped_preview_and_due_change(self):
        board = fixtures.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        replay_ticket_identity_preview(
            self, board, board.app(portal_reader=True), lambda: tasks_storage.open_sqlite(board.database),
            ["--offline", "--db", str(board.database)],
        )

    def test_reusable_review_due_boundary_changes_digest(self):
        board = fixtures.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        replay_reusable_review_boundary(
            self, board, board.app(portal_reader=True), lambda: tasks_storage.open_sqlite(board.database),
        )

    def test_series_binding_rehearsal_preserves_recurring_issuance(self):
        board = fixtures.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        replay_series_binding_rehearsal(
            self, board, board.app(portal_reader=True), lambda: tasks_storage.open_sqlite(board.database),
        )
