"""Verify the additive outcome model and legacy inventory with signed fixtures."""

from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import json
import sqlite3
from unittest import TestCase
from unittest.mock import patch

from taskboard_server.inbox_wake import inbox_wake_items
import tasks_activity_deletions as deletions
import tasks_core as ledger
import tasks_goal_outcomes as outcomes
import tasks_goal_wake_receipts as wake_receipts
import tasks_goals as goals
import tasks_projects as projects
from tasks_queries import BoardQueries
import tasks_ring1 as ring1
import tasks_storage
import test_tasks_service as service_fixtures


def replay_signed_goal_creation_and_repair(test, board, app, connect, cli_options):
    owner, owner_id = board.login(app, "Avery")
    peer, peer_id = board.login(app, "Blake")
    listing = "/api/v1/goals"
    dated = {"kind": "dated", "summary": "Review the new milestone", "deadline": "2030-04-02", "tickets": json.dumps(["T-1"])}
    standing = {"project": "LAB", "kind": "standing", "summary": "Check the private report",
                "keep_exploring": True, "stopping_criterion": "Stop when the review passes."}

    def detail(goal_id):
        return board.action(owner, "goal-outcome", query_string={"goal_id": goal_id})

    def migrate(*args, ok=True):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = service_fixtures.tasks_main([*cli_options, "migrate-goals", "--project", "T", *args])
        test.assertEqual(code, 0 if ok else 1, errors.getvalue())
        return json.loads(output.getvalue()) if ok else errors.getvalue()

    with closing(connect()) as db, tasks_storage.write(db):
        projects.register(db, "LAB", "Private goal fixture", owner_id)
        ring1.mark_private(db, "LAB", [owner_id])

    due = "2030-04-01T17:00:00Z"
    review_key = "review:T-2:2030-04-01"
    with patch("tasks_core.timestamp", return_value=due):
        board.action(owner, "create-task", {"title": "Contributing work", "step": "Check the sample."})
        receipt = board.action(owner, "save-goal", dated)
        test.assertEqual((receipt["ticket"], receipt["receipt"]), ("T-2", "T-2 · Dated goal saved"))
        board.action(owner, "set-goal-review-time", {"id": "T-2", "time": "09:00"})
        test.assertEqual(board.action(owner, "save-goal", dated), receipt)
        board.action(owner, "save-goal", {**dated, "deadline": "2030-04-03"}, status=400)
        standing_receipt = board.action(owner, "save-goal", standing)
        test.assertEqual((standing_receipt["ticket"], standing_receipt["receipt"]),
                         ("LAB-1", "LAB-1 · Standing goal saved"))
        test.assertEqual(board.action(owner, "save-goal", standing), standing_receipt)
        board.action(peer, "save-goal", standing, status=404)
        legacy = board.action(owner, "my-goals")
        test.assertEqual([row["ticket"] for row in legacy["milestones"]], ["T-2"])
        test.assertEqual(legacy["review_times"], {"T-2": "09:00"})
        reports = board.call(peer, "/api/v1/reports", query_string={"project": "T", "view": "all", "summary": "true"}).json
        test.assertEqual([row["ticket"] for member in reports["items"] for row in member["goals"]], ["T-2"])
        test.assertEqual([(row["goal_id"], row["legacy_ticket"]) for row in board.call(peer, listing).json["items"]],
                         [("G-2", "T-2")])
        milestone = detail("G-2")
        test.assertEqual((milestone["ticket"], milestone["legacy_ticket"], milestone["deadline"]),
                         ("T-2", "T-2", dated["deadline"]))
        test.assertEqual([row["ticket"] for row in milestone["linked_work"]], ["T-1"])
        daily, = milestone["schedules"]
        test.assertEqual((daily["legacy_ticket"], daily["cadence"], daily["local_time"], daily["time_zone"], daily["state"]),
                         ("T-2", "daily", "09:00", "America/Los_Angeles", "active"))
        browser_detail = board.call(owner, listing + "/G-2").json
        test.assertEqual(browser_detail, {key: milestone[key] for key in browser_detail})
        test.assertEqual(detail("G-3")["legacy_ticket"], "LAB-1")
        test.assertEqual(detail("G-3")["idle_advance"], {"enabled": True, "criterion": standing["stopping_criterion"]})
        test.assertEqual([g["goal_id"] for g in board.call(owner, listing, query_string={"project": "LAB"}).json["items"]],
                         ["G-3"])
        board.action(peer, "goal-outcome", query_string={"goal_id": "G-3"}, status=404)
        board.call(peer, listing + "/G-3", status=404)

        occurrences = board.action(owner, "my-goal-occurrences", query_string={"project": "T"})["items"]
        test.assertEqual([row["key"] for row in occurrences if row["kind"] == "review"], [review_key])
        with closing(connect()) as db, tasks_storage.write(db):
            test.assertEqual(outcomes.record_due(db, due, recorded_at=due, project="T"), [])
            query = BoardQueries(db, service_fixtures.ORIGIN + service_fixtures.BASE, principal=owner_id)
            offered = inbox_wake_items(query, owner_id, project="T", wake_at=due)
            test.assertEqual([row.key for row in offered if row.kind == "goal_review"], [review_key])
            bindings = [tuple(row) for row in db.execute(
                "SELECT goal_id, legacy_task_id, creation_event_id FROM goal_outcomes ORDER BY goal_id",
            )]
            events = [tuple(row) for row in db.execute("SELECT id, action FROM events WHERE task_id IN (2, 3) ORDER BY id")]
            test.assertEqual(bindings, [("G-2", 2, events[0][0]), ("G-3", 3, events[1][0])])
            test.assertEqual([action for _, action in events], ["add", "add"])
            test.assertIsNone(outcomes.read_for_ticket(db, 1, owner_id))
            test.assertEqual(outcomes.read_for_ticket(db, 2, peer_id)["goal_id"], "G-2")
            test.assertEqual(outcomes.read_for_ticket(db, 3, owner_id)["goal_id"], "G-3")
            test.assertIsNone(outcomes.read_for_ticket(db, 3, peer_id))
            test.assertIsNone(outcomes.read_for_ticket(db, 3, None))

        review = board.action(owner, "complete-goal-occurrence", {
            "id": "T-2", "occurrence_key": review_key, "note": "Pass the scheduled Review.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        })
        run, = detail("G-2")["runs"]
        test.assertEqual((run["key"], run["completed_event_id"]), (review_key, review["event_id"]))
        cleared = board.action(owner, "save-goal", {"kind": "standing", "project": "LAB", "summary": ""})
        test.assertEqual(cleared["receipt"], "LAB · Standing goal cleared")
        test.assertNotIn("ticket", cleared)
        stopped = detail("G-3")
        test.assertEqual((stopped["state"], stopped["outcome"]["note"]), ("stopped", "Removed this goal."))

        # Simulate a save signed on the older server. Its legacy activity is never rewritten by the repair.
        with patch.object(outcomes, "materialize_created_goal"):
            for subject in ("Repair just this ticket", "Leave this omitted ticket alone"):
                board.action(owner, "save-goal", {"kind": "dated", "summary": subject, "deadline": "2030-04-05",
                                                  "tickets": json.dumps(["T-1"])})
        board.action(owner, "set-goal-review-time", {"id": "T-4", "time": "09:00"})
        board.action(owner, "edit-task-details", {
            "id": "T-4", "brief": "Check the duplicate-free Goal recovery.", "reason": "Describe the old Goal.",
        })
        repaired_review = board.action(owner, "complete-goal-occurrence", {
            "id": "T-4", "occurrence_key": "review:T-4:2030-04-01", "note": "Retain the exact signed Review.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        })
        explore = board.action(owner, "complete-goal-occurrence", {
            "id": "T-4", "occurrence_key": "explore:T-4:2030-04-01", "note": "Retain the original Explore.",
        })
        with closing(connect()) as db, tasks_storage.read(db):
            before = db.total_changes
            legacy_goal = outcomes.read_for_ticket(db, 4, peer_id)
            readings = BoardQueries(db, service_fixtures.ORIGIN + service_fixtures.BASE, principal=peer_id)
            read = outcomes.presented(db, legacy_goal, peer_id, outcomes.outcome_timestamp(), detail=True)
            test.assertEqual((read["ticket"], read["goal_id"], read["state"]), ("T-4", "T-4", "open"))
            test.assertEqual(read["description"], "Check the duplicate-free Goal recovery.")
            test.assertEqual([work["ticket"] for work in read["linked_work"]], ["T-1"])
            test.assertFalse(read["can_edit"])
            test.assertEqual(read["schedules"][0]["local_time"], "09:00")
            test.assertEqual(read["schedules"][0]["time_zone"], "America/Los_Angeles")
            test.assertEqual({row["key"]: row["completed_event_id"] for row in read["runs"]}, {
                repaired_review["occurrence_key"]: repaired_review["event_id"],
                explore["occurrence_key"]: explore["event_id"],
            })
            reviews = outcomes.presented_reviews(db, legacy_goal, peer_id, before=None, limit=20,
                                                 event_evidence=readings.goal_event_evidence)
            result, = [review["result"] for review in reviews["items"]]
            test.assertEqual((result["event_id"], result["note"]),
                             (repaired_review["event_id"], "Retain the exact signed Review."))
            test.assertEqual(db.total_changes, before)
        board.action(owner, "goal-outcome", query_string={"goal_id": "G-4"}, status=404)
        audit_before = board.action(owner, "task-activity", query_string={"id": "T-4"})
        preview = migrate("--ticket", "T-4")
        test.assertEqual((preview["ticket"], preview["changed"], preview["mappings"]),
                         ("T-4", False, [{"legacy_ticket": "T-4", "goal_id": "G-4"}]))
        test.assertEqual(preview, migrate("--ticket", "T-4"))
        test.assertIn("inventory changed", migrate("--ticket", "T-5", "--apply", preview["digest"], ok=False))
        test.assertIn("selected project", migrate("--ticket", "LAB-1", ok=False))
        test.assertIn("legacy goal ticket", migrate("--ticket", "T-1", ok=False))
        board.action(owner, "set-goal-review-time", {"id": "T-4", "time": "09:30"})
        test.assertIn("inventory changed", migrate("--ticket", "T-4", "--apply", preview["digest"], ok=False))
        board.action(owner, "goal-outcome", query_string={"goal_id": "G-4"}, status=404)
        current = migrate("--ticket", "T-4")
        applied = migrate("--ticket", "T-4", "--apply", current["digest"])
        test.assertEqual(applied, {**current, "changed": True, "mode": "apply"})
        test.assertEqual(migrate("--ticket", "T-4", "--apply", current["digest"]), {**applied, "changed": False})
        repaired = detail("G-4")
        test.assertEqual(repaired["legacy_ticket"], "T-4")
        test.assertEqual(repaired["schedules"][0]["local_time"], "09:30")
        test.assertIn(repaired_review["event_id"], [row["completed_event_id"] for row in repaired["runs"]])
        test.assertEqual(board.action(owner, "task-activity", query_string={"id": "T-4"}), audit_before)
        board.action(owner, "goal-outcome", query_string={"goal_id": "G-5"}, status=404)
        with closing(connect()) as db, tasks_storage.write(db):
            test.assertEqual([tuple(row) for row in db.execute(
                "SELECT goal_id, legacy_task_id FROM goal_outcomes ORDER BY goal_id",
            )], [("G-2", 2), ("G-3", 3), ("G-4", 4)])
            test.assertEqual([tuple(row) for row in db.execute(
                "SELECT goal_id, legacy FROM goal_outcome_schedules ORDER BY goal_id",
            )], [("G-4", 1)])
            next_review = "2030-04-02T17:30:00Z"
            test.assertEqual(outcomes.record_due(db, next_review, recorded_at=next_review, project="T"), [])
            query = BoardQueries(db, service_fixtures.ORIGIN + service_fixtures.BASE, principal=owner_id)
            offered = inbox_wake_items(query, owner_id, project="T", wake_at=next_review)
            test.assertCountEqual([row.key for row in offered if row.kind == "goal_review"],
                                  ["review:T-2:2030-04-02", "review:T-4:2030-04-02"])

        original = {"kind": "legacy", "summary": "Keep the original dated goal", "deadline": "2030-04-05"}
        original_receipt = board.action(owner, "save-goal", original)
        test.assertEqual(board.action(owner, "save-goal", original), original_receipt)
        test.assertEqual(detail("G-6")["legacy_ticket"], "T-6")
        board.action(owner, "save-goal", {"kind": "legacy", "summary": ""})
        original = detail("G-6")
        test.assertEqual((original["state"], original["outcome"]["note"]), ("stopped", "Removed this goal."))

        board.action(peer, "create-task", {"title": "Native-only work", "step": "Check the sample."})
        board.action(owner, "create-task", {"title": "Updated source work", "step": "Check the sample."})
        board.action(owner, "change-goal-work", {"goal_id": "G-2", "ticket": "T-7", "change": "link"})
        before = detail("G-2")
        changed = {**dated, "milestone": dated["summary"], "summary": "Review the amended milestone",
                   "deadline": "2030-04-03", "tickets": json.dumps(["T-8"])}
        board.action(owner, "save-goal", changed)
        saved_goal = detail("G-2")
        test.assertEqual((saved_goal["title"], saved_goal["deadline"]), (changed["summary"], changed["deadline"]))
        test.assertEqual([item["ticket"] for item in saved_goal["linked_work"]], ["T-7", "T-8"])
        for field in ("legacy_ticket", "schedules", "runs", "state"):
            test.assertEqual(saved_goal[field], before[field])
        milestones = board.action(owner, "my-goals")["milestones"]
        legacy_goal = next(item for item in milestones if item["ticket"] == "T-2")
        test.assertEqual((legacy_goal["summary"], legacy_goal["deadline"]), (saved_goal["title"], saved_goal["deadline"]))
        test.assertEqual([item["key"] for item in legacy_goal["tickets"]], ["T-8"])
        reports = board.call(peer, "/api/v1/reports", query_string={"project": "T", "view": "all", "summary": "true"}).json
        reported = next(item for member in reports["items"] for item in member["goals"] if item["ticket"] == "T-2")
        test.assertEqual((reported["summary"], reported["deadline"]), (saved_goal["title"], saved_goal["deadline"]))
        board.action(owner, "edit-task-details", {
            "id": "T-2", "title": "Review the final milestone", "reason": "Use the final scope.",
        })
        test.assertEqual(detail("G-2")["title"], "Review the final milestone")
        indexed = board.call(peer, listing, query_string={"project": "T"}).json["items"]
        test.assertEqual([item["title"] for item in indexed if item["goal_id"] == "G-2"], ["Review the final milestone"])


def replay_goal_migration_cli(test, board, app, connect, cli_options):
    owner, _ = board.login(app, "Avery")
    now, cutoff = "2030-04-01T17:00:00Z", "2030-04-02T17:00:00Z"

    def invoke(*args, ok=True):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = service_fixtures.tasks_main([*cli_options, "migrate-goals", "--project", "T", *args])
        test.assertEqual(code, 0 if ok else 1, errors.getvalue())
        return json.loads(output.getvalue()) if ok else errors.getvalue()

    def create(title):
        return board.action(owner, "create-task", {"title": title, "step": "Check the sample."})["receipt"].split()[0]

    def schedules(milestone, recurring):
        with closing(connect()) as db, tasks_storage.read(db):
            return [tuple(row) for row in db.execute("""
                SELECT id, task_id, state, context FROM events WHERE task_id IN (?, ?) ORDER BY id
            """, (projects.resolve(db, milestone), projects.resolve(db, recurring)))], [
                tuple(row) for row in db.execute("SELECT * FROM recurring_definitions ORDER BY id")
            ]

    with patch("tasks_core.timestamp", return_value=now):
        with patch.object(outcomes, "materialize_created_goal"):
            board.action(owner, "save-goal", {"kind": "standing", "summary": "Check old goal history"})
        board.action(owner, "set-goal-review-time", {"id": "T-1", "time": "09:00"})
        reviewed = board.action(owner, "complete-goal-occurrence", {
            "id": "T-1", "occurrence_key": "review:T-1:2030-04-01", "note": "Record the review.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        })
        milestone = create("Cutoff review")
        board.action(owner, "advance-task", {
            "id": milestone, "transition": "park", "note": "Review at the cutoff.", "defer_until": cutoff,
        })
        recurring = create("Review feedback every four hours")
        board.call(owner, f"/api/v1/tasks/{recurring}/recurrence", method="POST",
                   json={"change": "enable", "cadence_hours": 4, "next_at": "2030-04-01T20:00:00Z"})
        before = schedules(milestone, recurring)
        preview = invoke()
        test.assertEqual(preview, invoke())
        test.assertEqual((preview["mode"], preview["changed"], preview["counts"]["goals"]), ("dry-run", False, 1))
        test.assertEqual(preview["mappings"], [{"legacy_ticket": "T-1", "goal_id": "G-1"}])
        test.assertEqual([item["code"] for item in preview["exceptions"]], ["completion_check_unspecified"])
        with closing(connect()) as db:
            test.assertIsNone(db.execute("SELECT 1 FROM goal_outcomes").fetchone())

        board.action(owner, "set-goal-review-time", {"id": "T-1", "time": "09:30"})
        test.assertIn("goal inventory changed", invoke("--apply", preview["digest"], ok=False))
        with closing(connect()) as db:
            test.assertIsNone(db.execute("SELECT 1 FROM goal_outcomes").fetchone())
        current = invoke()
        test.assertNotEqual(preview["digest"], current["digest"])
        applied = invoke("--apply", current["digest"])
        test.assertEqual(applied, {**current, "mode": "apply", "changed": True})
        test.assertEqual(invoke("--apply", current["digest"]), {**applied, "changed": False})
        test.assertEqual(schedules(milestone, recurring), before)
        saved = board.action(owner, "goal-outcome", query_string={"goal_id": "G-1"})
        run, = saved["runs"]
        test.assertEqual((run["key"], run["completed_event_id"]), ("review:T-1:2030-04-01", reviewed["event_id"]))
        schedule, = saved["schedules"]
        test.assertEqual((schedule["local_time"], schedule["legacy_ticket"]), ("09:30", "T-1"))

        board.call(owner, f"/api/v1/tasks/{schedule['legacy_ticket']}/recurrence", method="POST",
                   json={"change": "enable", "review_time": "10:00"})
        test.assertIn("goal inventory changed", invoke("--apply", current["digest"], ok=False))
        fresh = invoke()
        test.assertNotEqual(current["digest"], fresh["digest"])
        test.assertIn("saved Review schedule differs", invoke("--apply", fresh["digest"], ok=False))
        with closing(connect()) as db:
            test.assertEqual(db.execute(
                "SELECT local_time FROM goal_outcome_schedules WHERE schedule_id = ?", ("G-1-review",),
            ).fetchone()["local_time"], "09:30")
        retained = board.action(owner, "goal-outcome", query_string={"goal_id": "G-1"})
        test.assertEqual(retained["schedules"][0]["local_time"], "10:00")
        test.assertEqual(retained["runs"], saved["runs"])
        test.assertEqual(schedules(milestone, recurring), before)


def replay_recurring_review_import(test, board, app, connect, cli_options):
    goal_owner, goal_owner_id = board.login(app, "Avery")
    reviewer, reviewer_id = board.login(app, "Blake")
    setup_at = "2030-04-01T17:00:00Z"
    native_due = "2030-04-01T18:00:00Z"
    imported_due = "2030-04-01T20:00:00Z"
    missing_due = "2030-04-02T00:00:00Z"
    ambiguous_due = "2030-04-02T04:00:00Z"
    completed_at = "2030-04-02T00:15:00Z"
    evidence_url = "https://example.test/legacy-review"

    with patch("tasks_core.timestamp", return_value=setup_at):
        goal = board.action(goal_owner, "save-goal", {"kind": "standing", "summary": "Review the project"})["ticket"]
        goal_id = board.call(goal_owner, f"/api/v1/tasks/{goal}/goal").json["goal_id"]
        other = board.action(reviewer, "save-goal", {"kind": "standing", "summary": "A different goal"})["ticket"]
        other_id = board.call(reviewer, f"/api/v1/tasks/{other}/goal").json["goal_id"]
        source = board.action(reviewer, "create-task", {
            "title": "A reusable review", "step": "Check the earlier result.",
        })["receipt"].split()[0]
        board.action(reviewer, "ticket-recurrence", {
            "id": source, "change": "enable", "cadence_hours": 4, "next_at": imported_due,
        })
        definition = board.call(reviewer, f"/api/v1/tasks/{source}").json["recurrence"]["id"]
        board.action(goal_owner, "save-goal-schedule", {
            "goal_id": goal_id, "action": "review", "state": "active", "cadence": "interval",
            "time_zone": "UTC", "cadence_hours": 24, "anchor_at": native_due,
        })
    with closing(connect()) as db, tasks_storage.write(db):
        projects.set_owner(db, "T", goal_owner_id, True)
        projects.register(db, "LAB", "Private fixture", goal_owner_id)
        ring1.mark_private(db, "LAB", [goal_owner_id])
        native, = outcomes.record_due(db, native_due, recorded_at=native_due, project="T")
    with patch("tasks_core.timestamp", return_value=native_due):
        private_goal = board.action(goal_owner, "save-goal", {
            "project": "LAB", "kind": "standing", "summary": "A goal in another project",
        })["ticket"]
        private_goal_id = board.call(goal_owner, f"/api/v1/tasks/{private_goal}/goal").json["goal_id"]
        board.action(goal_owner, "start-goal-run", {"goal_id": goal_id, "key": native["key"]})
        board.action(goal_owner, "complete-goal-run", {
            "goal_id": goal_id, "key": native["key"], "note": "Native Review.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        })

    def tick(at):
        with patch("tasks_core.timestamp", return_value=at):
            board.action(goal_owner, "recurring-tick", {"project": "T"})

    def start_review(at):
        with patch("tasks_core.timestamp", return_value=at):
            board.action(reviewer, "advance-task", {"id": source, "transition": "start", "note": "Check the review."})

    def complete_review(at, note):
        with patch("tasks_core.timestamp", return_value=at):
            board.action(reviewer, "complete-recurring-review", {
                "id": definition, "note": note, "details": "Two verified samples.",
                "label": "Original evidence", "url": evidence_url,
            })
        return board.call(reviewer, f"/api/v1/tasks/{source}").json["task"]["event_id"]

    def invoke(*args, target=goal_id, ok=True):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = service_fixtures.tasks_main([
                *cli_options, "migrate-goals", "--project", "T", "--recurring-review", definition,
                "--goal", target, *args,
            ])
        test.assertEqual(code, 0 if ok else 1, errors.getvalue())
        return json.loads(output.getvalue()) if ok else errors.getvalue()

    tick(imported_due)
    start_review("2030-04-01T20:10:00Z")
    # A valid completion may follow the deadline when the signed Start was in its window.
    original_event = complete_review(completed_at, "Completed the original recurring Review.")
    tick(ambiguous_due)  # Also records the preceding missed slot at midnight.
    start_review("2030-04-02T04:05:00Z")
    ambiguous_event = complete_review("2030-04-02T04:10:00Z", "Completion with ambiguous evidence.")
    stale = invoke()
    test.assertEqual(len(stale["items"]), 2)
    with closing(connect()) as db, tasks_storage.write(db):
        source_id = projects.resolve(db, source)
        event = db.execute("SELECT context FROM events WHERE id = ?", (ambiguous_event,)).fetchone()
        ledger.record(db, source_id, "park", reviewer_id, "parked", "Competing completion receipt.",
                      None, [], json.loads(event["context"]), at="2030-04-02T04:11:00Z")

    def unchanged_rows():
        with closing(connect()) as db, tasks_storage.read(db):
            return (
                [tuple(row) for row in db.execute("SELECT * FROM events ORDER BY id")],
                [tuple(row) for row in db.execute("SELECT * FROM recurring_definitions ORDER BY id")],
                [tuple(row) for row in db.execute("SELECT * FROM recurring_review_runs ORDER BY definition_id, due_at")],
                [tuple(row) for row in db.execute("SELECT * FROM goal_outcome_schedules ORDER BY schedule_id")],
                [db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in ("wake_log", "goal_wake_receipts")],
            )

    paths = [f"/api/v1/goals/{goal_id}/reviews", f"/api/v1/tasks/{goal}/goal/reviews"]
    persisted = unchanged_rows()
    before, = board.call(goal_owner, paths[0]).json["items"]
    test.assertEqual(before["key"], native["key"])
    preview = invoke()
    test.assertEqual(preview, invoke())
    test.assertEqual((preview["mode"], preview["changed"], preview["project"], preview["definition"], preview["goal_id"]),
                     ("dry-run", False, "T", definition, goal_id))
    test.assertEqual([(item["due_at"], item["code"]) for item in preview["exceptions"]], [
        (missing_due, "missing_completion"), (ambiguous_due, "ambiguous_completion"),
    ])
    candidate, = preview["items"]
    imported_key = f"recurring-review:{definition}:{imported_due}"
    test.assertEqual((candidate["key"], candidate["source_ticket"], candidate["due_at"], candidate["completed_at"],
                      candidate["completed_event_id"], candidate["actor"], candidate["links"]),
                     (imported_key, source, imported_due, completed_at, original_event, reviewer_id,
                      [["Original evidence", evidence_url]]))
    test.assertIn("existing Goal", invoke(target=private_goal_id, ok=False))
    test.assertIn("inventory changed", invoke("--apply", stale["digest"], ok=False))
    test.assertEqual(unchanged_rows(), persisted)

    with closing(connect()) as db, tasks_storage.write(db):
        db.execute("INSERT INTO goal_outcome_runs (goal_id, key, action, due_at) VALUES (?, ?, 'review', ?)",
                   (goal_id, imported_key, imported_due))
    test.assertIn("conflicts", invoke("--apply", preview["digest"], ok=False))
    with closing(connect()) as db, tasks_storage.write(db):
        test.assertIsNone(db.execute("SELECT goal_id FROM goal_recurring_review_imports").fetchone())
        db.execute("DELETE FROM goal_outcome_runs WHERE goal_id = ? AND key = ?", (goal_id, imported_key))

    applied = invoke("--apply", preview["digest"])
    test.assertEqual(applied, {**preview, "mode": "apply", "changed": True})
    test.assertEqual(invoke("--apply", preview["digest"]), {**applied, "changed": False})
    test.assertIn("already mapped", invoke(target=other_id, ok=False))
    test.assertEqual(unchanged_rows(), persisted)

    for path in paths:
        first_page = board.call(goal_owner, path, query_string={"limit": 1}).json
        imported, = first_page["items"]
        result = imported["result"]
        test.assertEqual((imported["key"], imported["due_at"], imported["completed_at"], imported["state"],
                          imported["schedule_id"], imported["completed_event_id"]),
                         (imported_key, imported_due, completed_at, "completed", None, original_event))
        test.assertEqual((result["event_id"], result["actor"], result["at"], result["note"], result["details"]),
                         (original_event, reviewer_id, completed_at, candidate["note"], "Two verified samples."))
        test.assertTrue(result["url"].endswith(f"/#event-{original_event}-log"))
        test.assertEqual(result["links"][0]["url"], evidence_url)
        test.assertEqual(board.call(goal_owner, path, query_string={"before": first_page["next_cursor"]}).json["items"],
                         [before])
        test.assertEqual(board.call(goal_owner, path, query_string={"event_id": original_event}).json,
                         {"items": [imported], "next_cursor": None})

    with closing(connect()) as db, tasks_storage.write(db):
        db.execute("UPDATE tasks SET project_prefix = 'LAB', project_number = 2 WHERE id = ?", (source_id,))
    test.assertEqual(board.call(goal_owner, paths[0]).json["items"], [before])
    test.assertEqual(board.call(reviewer, paths[0]).json["items"], [before])
    test.assertEqual(board.call(goal_owner, paths[0], query_string={"event_id": original_event}).json,
                     {"items": [], "next_cursor": None})
    return paths, source_id, original_event, before, imported, goal_owner, reviewer, goal_owner_id


def replay_review_added_after_migration(test, board, app, connect):
    owner, _ = board.login(app, "Avery")
    peer, _ = board.login(app, "Blake")
    goal_path = "/api/v1/goals/G-1"
    with patch("tasks_core.timestamp", return_value="2030-04-01T17:00:00Z"):
        board.action(owner, "save-goal", {"kind": "standing", "summary": "Verify a later schedule"})
        with closing(connect()) as db, tasks_storage.write(db):
            outcomes.migrate(db, "T", outcomes.migration_plan(db, "T")["digest"])
        test.assertEqual(board.call(owner, goal_path).json["schedules"], [])
        board.action(owner, "set-goal-review-time", {"id": "T-1", "time": "09:30"})
        schedule, = board.call(owner, goal_path).json["schedules"]
        test.assertEqual((schedule["state"], schedule["local_time"], schedule["time_zone"], schedule["next_at"]),
                         ("active", "09:30", "America/Los_Angeles", "2030-04-01T16:30:00Z"))
        pending = board.action(owner, "my-goal-occurrences")["items"]
        review, = [item for item in pending if item["kind"] == "review"]
        test.assertEqual(schedule["next_at"], review["due_at"])
        test.assertEqual(schedule["legacy_ticket"], "T-1")
        ticket_path = f"/api/v1/tasks/{schedule['legacy_ticket']}"
        test.assertTrue(board.call(owner, ticket_path).json["goal"]["schedule_editable"])
        test.assertFalse(board.call(peer, ticket_path).json["goal"]["schedule_editable"])
        updated_time = {"change": "enable", "review_time": "10:15"}
        board.call(peer, ticket_path + "/recurrence", method="POST", json=updated_time, status=403)
        board.call(owner, ticket_path + "/recurrence", method="POST", json=updated_time)
        updated, = board.call(owner, goal_path).json["schedules"]
        test.assertEqual(updated, {**schedule, "local_time": "10:15", "next_at": "2030-04-01T17:15:00Z"})
        board.action(owner, "set-goal-review-time", {"id": "T-1", "time": ""})
        test.assertEqual(board.call(owner, goal_path).json["schedules"], [])
        with closing(connect()) as db:
            test.assertIsNone(db.execute("SELECT 1 FROM goal_outcome_schedules").fetchone())


def replay_migrated_goal_settings(test, board, app, connect):
    standing_owner, standing_id = board.login(app, "Avery")
    hourly_owner, hourly_id = board.login(app, "Blake")
    first = "2030-04-01T16:00:00Z"
    after_review = "2030-04-01T17:05:00Z"
    standing = {"kind": "standing", "summary": "Check the daily process"}
    criterion = "Stop when the current review passes."

    def recurrence(client, change, *, status=200, **fields):
        return board.action(client, "ticket-recurrence", {
            "id": "T-2", "change": change, **fields,
        }, status=status)

    def read(client, goal):
        return board.action(client, "goal-outcome", query_string={"goal_id": goal})

    def offer_keys():
        with closing(connect()) as db, tasks_storage.read(db):
            return {
                item.key for owner in (standing_id, hourly_id)
                for item in inbox_wake_items(
                    BoardQueries(db, service_fixtures.ORIGIN + service_fixtures.BASE, principal=owner),
                    owner, project="T", wake_at=after_review,
                )
            }

    with patch("tasks_core.timestamp", return_value=first):
        board.action(standing_owner, "save-goal", {
            **standing, "keep_exploring": True, "stopping_criterion": criterion,
        })
        board.action(standing_owner, "set-goal-review-time", {"id": "T-1", "time": "09:00"})
        board.action(hourly_owner, "save-goal", {
            "kind": "dated", "summary": "Review the temporary trial", "deadline": "2030-04-02",
        })
        recurrence(hourly_owner, "enable", cadence_hours=1, next_at=first)
        with closing(connect()) as db, tasks_storage.write(db):
            outcomes.migrate(db, "T", outcomes.migration_plan(db, "T")["digest"])
        reviewed = board.action(hourly_owner, "complete-goal-occurrence", {
            "id": "T-2", "occurrence_key": f"review:T-2:{first}", "note": "Record the first hourly Review.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        })
        first_pass = board.action(standing_owner, "complete-goal-occurrence", {
            "id": "T-1", "occurrence_key": "explore:T-1:2030-04-01", "note": "Record the first Explore.",
        })
        board.action(standing_owner, "advance-task", {
            "id": "T-1", "transition": "start", "note": "Continue exploring until the trial stops.",
        })
        test.assertEqual(board.action(standing_owner, "my-next")["work"]["kind"], "in_progress")
        activity = board.action(standing_owner, "task-activity", query_string={"id": "T-1"})["items"]
        started = next(event["id"] for event in activity if event["action"] == "start")

    with patch("tasks_core.timestamp", return_value=after_review):
        daily_before = read(standing_owner, "G-1")
        hourly_before = read(hourly_owner, "G-2")
        test.assertEqual(daily_before["idle_advance"], {"enabled": True, "criterion": criterion})
        saved, = hourly_before["schedules"]
        test.assertEqual(saved["legacy_ticket"], "T-2")
        history, = hourly_before["runs"]
        test.assertEqual((history["key"], history["completed_event_id"], history["schedule_id"]),
                         (reviewed["occurrence_key"], reviewed["event_id"], saved["schedule_id"]))
        standing_review = "review:T-1:2030-04-01"
        other_explore = "explore:T-2:2030-04-01"
        test.assertEqual(offer_keys(), {
            f"explore:T-1:2030-04-01:{first_pass['event_id']}",
            f"in_progress:{started}", "review:T-2:2030-04-01T17:00:00Z", standing_review, other_explore,
        })

        recurrence(standing_owner, "cancel", status=403)
        board.action(standing_owner, "save-goal", {**standing, "keep_exploring": False})
        parked = board.action(standing_owner, "task", query_string={"id": "T-1"})["task"]
        test.assertEqual(parked["state"], "parked")
        board.action(standing_owner, "save-goal", {**standing, "keep_exploring": False})
        history = board.action(standing_owner, "task-activity", query_string={"id": "T-1"})["items"]
        test.assertEqual(sum(event["action"] == "park" for event in history), 1)
        test.assertIn("Continue exploring until the trial stops.", [event["note"] for event in history])
        recurrence(hourly_owner, "cancel")
        daily_after = read(standing_owner, "G-1")
        hourly_after = read(hourly_owner, "G-2")
        with test.subTest(control="exploration"):
            test.assertEqual(daily_after["idle_advance"], {"enabled": False, "criterion": None})
        with test.subTest(control="hourly review"):
            test.assertEqual(hourly_after["schedules"], [{**saved, "state": "canceled", "next_at": None}])
        test.assertEqual(daily_after["schedules"], daily_before["schedules"])
        test.assertEqual(daily_after["runs"], daily_before["runs"])
        test.assertEqual(hourly_after["runs"], hourly_before["runs"])
        test.assertEqual(offer_keys(), {standing_review, other_explore})
        test.assertNotEqual((board.action(standing_owner, "my-next")["work"] or {}).get("kind"), "in_progress")
        listed = {item["goal_id"]: item for item in board.call(standing_owner, "/api/v1/goals").json["items"]}
        test.assertEqual(listed["G-1"]["idle_advance"], daily_after["idle_advance"])
        test.assertEqual(listed["G-2"]["schedules"], hourly_after["schedules"])
        test.assertFalse(listed["G-2"]["can_edit"])

        revision = board.call(hourly_owner, "/api/v1/revision").json
        recurrence(hourly_owner, "cancel")
        test.assertEqual(read(hourly_owner, "G-2"), hourly_after)
        test.assertEqual(board.call(hourly_owner, "/api/v1/revision").json, revision)
        next_at = "2030-04-01T19:00:00Z"
        recurrence(hourly_owner, "enable", cadence_hours=2, next_at=next_at)
        resumed = read(hourly_owner, "G-2")
        test.assertEqual(resumed["schedules"], [{**saved, "cadence_hours": 2, "anchor_at": next_at, "next_at": next_at}])
        test.assertEqual(resumed["runs"], hourly_before["runs"])
        with closing(connect()) as db, tasks_storage.write(db):
            test.assertEqual(outcomes.record_due(db, next_at, recorded_at=next_at, project="T"), [])
            test.assertEqual(outcomes.actionable_runs(
                db, hourly_id, project="T", principal=hourly_id, at=next_at, delivery=True,
            ), [])

    next_day = "2030-04-02T17:05:00Z"
    with patch("tasks_core.timestamp", return_value=next_day):
        occurrences = board.action(standing_owner, "my-goal-occurrences")["items"]
        test.assertEqual({row["key"] for row in occurrences}, {
            "review:T-1:2030-04-02", "explore:T-1:2030-04-02",
        })
        with closing(connect()) as db, tasks_storage.read(db):
            query = BoardQueries(db, service_fixtures.ORIGIN + service_fixtures.BASE, principal=standing_id)
            offered = {item.key for item in inbox_wake_items(query, standing_id, project="T", wake_at=next_day)}
        test.assertEqual(offered, {row["key"] for row in occurrences})


def replay_typed_run_before_wait_review(test, board, app, connect):
    owner, owner_id = board.login(app, "Avery")
    peer, _ = board.login(app, "Blake")

    def create(client, title):
        return board.action(client, "create-task", {"title": title, "step": "Check the fixture."})["receipt"].split()[0]

    def advance(client, ticket, transition, **fields):
        return board.action(client, "advance-task", {
            "id": ticket, "transition": transition, "note": "Check the fixture.", **fields,
        })

    board.action(owner, "save-goal", {"kind": "standing", "summary": "Advance the signed fixture goal"})
    with closing(connect()) as db, tasks_storage.write(db):
        plan = outcomes.migration_plan(db, "T")
        outcomes.migrate(db, "T", plan["digest"])
    due = "2030-04-01T18:00:00Z"
    path = "/api/v1/goals/G-1/schedules"
    setup = {"action": "advance", "state": "active", "cadence": "interval", "time_zone": "UTC",
             "cadence_hours": 1, "anchor_at": due}
    created = board.call(owner, path, method="POST", json=setup).json
    schedule, = created["goal"]["schedules"]

    def app_keys():
        with closing(connect()) as db, tasks_storage.read(db):
            query = BoardQueries(db, service_fixtures.ORIGIN + service_fixtures.BASE, principal=owner_id)
            return [item.key for item in inbox_wake_items(query, owner_id, project="T", wake_at=due)]

    def assert_typed_selection(run):
        inbox = board.action(owner, "my-next")
        test.assertEqual(inbox["work"], inbox["ranked_items"][0])
        test.assertEqual(inbox["work"]["goal_run"]["key"], run["key"])
        instruction = inbox["next_step"]
        test.assertIn(f"start-goal-run action with ticket T-1 and run {run['key']}.", instruction)
        test.assertIn("search for an existing ticket for each actionable follow-up or fix", instruction)
        test.assertIn("Link each ticket from the Goal and cite it in the outcome.", instruction)
        test.assertIn("record the outcome without creating a ticket.", instruction)
        test.assertNotIn("wait_review", inbox)
        test.assertIsNone(inbox.get("workflow_prompt"))
        wake = board.action(owner, "my-inbox-wake")
        test.assertEqual(wake["goal_run"]["key"], run["key"])
        test.assertNotIn("work", wake)
        exact_wake = board.action(owner, "my-inbox-wake", query_string={"include_occurrences": "true"})
        test.assertEqual(exact_wake["goal_candidates"], [{"ticket": "T-1", "key": run["key"]}])
        test.assertEqual(app_keys(), [run["key"]])

    with patch("tasks_core.timestamp", return_value=due):
        board.action(owner, "complete-goal-occurrence", {
            "id": "T-1", "occurrence_key": "explore:T-1:2030-04-01", "note": "Complete the legacy Explore pass.",
        })
        blocker = create(peer, "Parked prerequisite")
        advance(peer, blocker, "park", defer_until="2030-04-02T18:00:00Z")
        waiting = create(owner, "Work with a parked prerequisite")
        advance(owner, waiting, "start")
        advance(owner, waiting, "wait", blocked_by=blocker)
        test.assertEqual(app_keys(), [])
        advance(peer, blocker, "park", defer_until="2030-04-02T17:30:00Z")
        fallback, = app_keys()
        test.assertTrue(fallback.startswith("wait-review:"))
        with closing(connect()) as db, tasks_storage.write(db):
            run, = outcomes.record_due(db, due, recorded_at=due, project="T")
        assert_typed_selection(run)
        finished = create(owner, "Finish before advancing the goal")
        advance(owner, finished, "start")
        code, output, errors = board.shared_cli(owner, "done", finished, "Finished the check.")
        test.assertEqual((code, errors), (0, ""))
        test.assertIn(board.action(owner, "my-next")["next_step"], output)
        test.assertNotIn("Start Ready work", output)
        code, output, errors = board.shared_cli(owner, "next")
        test.assertEqual((code, errors), (0, ""))
        test.assertIn("T-1 · Advance goal", output)
        test.assertIn("#task-T-1?view=goal", output)
        test.assertIn(run["key"], output)
        test.assertNotIn(fallback, output)

        board.call(owner, f"{path}/{schedule['schedule_id']}", method="PATCH", json={**setup, "state": "paused"})
        inbox = board.action(owner, "my-next")
        test.assertEqual((inbox["work"]["kind"], inbox["work"]["key"]), ("wait-review", waiting))
        test.assertIn(fallback, inbox["next_step"])
        test.assertEqual(board.action(owner, "my-inbox-wake")["work"]["wake_key"], fallback)
        test.assertEqual(app_keys(), [fallback])
        board.action(owner, "record-checkpoint", {
            "id": waiting, "wait_review_key": fallback, "note": "Keep the prerequisite parked.",
        })
        test.assertEqual(app_keys(), [])
        board.call(owner, f"{path}/{schedule['schedule_id']}", method="PATCH", json=setup)
        assert_typed_selection(run)


def replay_post_cutover_legacy_goal_history(test, board, app, connect, *, interval=False):
    owner, owner_id = board.login(app, "Avery")
    peer, peer_id = board.login(app, "Blake")
    anchor, goal = "T-1", "G-1"
    path = f"/api/v1/goals/{goal}"
    prior, typed_at, current = ("2030-04-01T17:00:00Z", "2030-04-01T18:00:00Z", "2030-04-02T17:00:00Z")

    def read(client=owner):
        return board.action(client, "goal-outcome", query_string={"goal_id": goal})

    def completion(key, note):
        return {"id": anchor, "occurrence_key": key, "note": note,
                **({"force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path."} if key.startswith("review:") else {})}

    with patch("tasks_core.timestamp", return_value=prior):
        board.action(owner, "save-goal", {"kind": "standing", "summary": "Verify the migrated goal history"})
        if interval:
            board.call(owner, f"/api/v1/tasks/{anchor}/recurrence", method="POST", json={
                "change": "enable", "cadence_hours": 1, "next_at": prior,
            })
        else:
            board.action(owner, "set-goal-review-time", {"id": anchor, "time": "09:00"})
        migrated = board.action(owner, "complete-goal-occurrence", completion(
            f"review:{anchor}:{prior if interval else '2030-04-01'}", "Record the pre-cutover review.",
        ))
        with closing(connect()) as db, tasks_storage.write(db):
            outcomes.migrate(db, "T", outcomes.migration_plan(db, "T")["digest"])
        linked = board.action(peer, "create-task", {
            "title": "Contributing work", "step": "Check the fixture.",
        })["receipt"].split()[0]
        board.action(owner, "change-goal-work", {"goal_id": goal, "ticket": linked, "change": "link"})
        board.call(owner, path + "/schedules", method="POST", json={
            "action": "advance", "state": "active", "cadence": "interval", "time_zone": "UTC",
            "cadence_hours": 1, "anchor_at": typed_at,
        })

    with patch("tasks_core.timestamp", return_value=typed_at):
        with closing(connect()) as db, tasks_storage.write(db):
            run, = outcomes.record_due(db, typed_at, recorded_at=typed_at, project="T")
        typed_key = {"goal_id": goal, "key": run["key"]}
        board.action(owner, "start-goal-run", typed_key)
        typed = board.action(owner, "complete-goal-run", {**typed_key, "note": "Verify the typed run."})

    with patch("tasks_core.timestamp", return_value=current):
        before = read()
        saved_runs = {row["key"]: row for row in before["runs"]}
        test.assertEqual({key: row["completed_event_id"] for key, row in saved_runs.items()}, {
            migrated["occurrence_key"]: migrated["event_id"], run["key"]: typed["event_id"],
        })
        test.assertEqual([row["ticket"] for row in before["linked_work"]], [linked])

        ready = board.action(owner, "create-task", {
            "title": "Ready beside the goal", "step": "Check the fixture.",
        })["receipt"].split()[0]
        ready_event = board.task_event(owner, ready)["event"]
        explore_key = f"explore:{anchor}:2030-04-02"
        review_key = f"review:{anchor}:{current if interval else '2030-04-02'}"
        with closing(connect()) as db, tasks_storage.read(db):
            query = BoardQueries(db, service_fixtures.ORIGIN + service_fixtures.BASE, principal=owner_id)
            manifest = inbox_wake_items(query, owner_id, project="T", wake_at=current)
        test.assertEqual([(item.kind, item.ticket, item.key) for item in manifest], [
            ("ready", ready, f"ready:{ready_event}"), ("goal_review", anchor, review_key),
            ("goal_explore", anchor, explore_key),
        ])

        link = {"url": "https://example.test/goal-evidence", "label": "Checked sample"}
        explore_data = {**completion(explore_key, "Record independent Explore evidence."), **link}
        review_data = completion(review_key, "Record the separate scheduled Review.")
        board.action(peer, "complete-goal-occurrence", explore_data, status=404)
        board.action(peer, "complete-goal-occurrence", review_data, status=404)
        explore = board.action(owner, "complete-goal-occurrence", explore_data)
        pending = board.action(owner, "my-goal-occurrences", query_string={"project": "T"})["items"]
        test.assertEqual([item["key"] for item in pending], [review_key])
        review = board.action(owner, "complete-goal-occurrence", review_data)
        test.assertNotEqual(explore["event_id"], review["event_id"])
        for receipt in (explore, review):
            retry = completion(receipt["occurrence_key"], "Do not replace the original evidence.")
            test.assertEqual(board.action(owner, "complete-goal-occurrence", retry), receipt)
        event = board.call(owner, f"/api/v1/activity/{explore['event_id']}").json
        test.assertEqual([(item["label"], item["url"]) for item in event["links"]], [(link["label"], link["url"])])
        goal_task = board.action(owner, "task", query_string={"id": anchor})["task"]
        test.assertEqual(goal_task["state"], "parked")

        with closing(connect()) as db, tasks_storage.write(db):
            anchor_id = projects.resolve(db, anchor)
            linked_id = projects.resolve(db, linked)
            for recipient, key, task_id, status in (
                (owner_id, explore_key, anchor_id, "accepted"),
                (owner_id, review_key, anchor_id, "accepted"),
                (owner_id, migrated["occurrence_key"], anchor_id, "unknown"),
                (peer_id, migrated["occurrence_key"], anchor_id, "accepted"),
                (owner_id, run["key"], linked_id, "accepted"),
            ):
                wake_receipts.record_in_transaction(
                    db, recipient, key, task_id, acceptance=status, attempts=1,
                    first_attempt=1, retry_at=1, renewed=False, observed_at=current,
                )
            for event_action, actor, marker in (
                ("log", owner_id, explore_key),
                ("log", owner_id, "explore:T-999:2030-04-02"),
                ("log", peer_id, f"explore:{anchor}:2030-04-03"),
                ("source-event", owner_id, f"review:{anchor}:2030-04-03"),
            ):
                ledger.record(db, anchor_id, event_action, actor, "parked", "Retained legacy marker.", None, [],
                              {"goal_occurrence": marker})
        after = read()
        expected_schedules = before["schedules"]
        if not interval:
            daily, = [row for row in expected_schedules if row["action"] == "review"]
            test.assertEqual(daily["next_at"], "2030-04-02T16:00:00Z")
            expected_schedules = [
                {**row, "next_at": "2030-04-03T16:00:00Z"} if row is daily else row
                for row in expected_schedules
            ]
        test.assertEqual(after["schedules"], expected_schedules)
        test.assertEqual(after["linked_work"], before["linked_work"])
        test.assertTrue(after["can_edit"])
        public = read(peer)
        test.assertFalse(public["can_edit"])
        test.assertEqual(public["runs"], after["runs"])
        test.assertEqual(len(after["runs"]), len(saved_runs) + 2)
        runs = {row["key"]: row for row in after["runs"]}
        for key, saved in saved_runs.items():
            test.assertEqual(runs[key], saved)
        for receipt, action, schedule_id in (
            (explore, "advance", None), (review, "review", saved_runs[migrated["occurrence_key"]]["schedule_id"]),
        ):
            row = runs[receipt["occurrence_key"]]
            test.assertEqual((row["completed_event_id"], row["completed_at"], row["action"], row["schedule_id"]),
                             (receipt["event_id"], receipt["completed_at"], action, schedule_id))
            test.assertEqual(row["app_accepted_at"], current)
            test.assertIsNone(row["delivered_at"])
            test.assertIsNone(row["delivered_event_id"])
        reviews = board.call(owner, path + "/reviews").json["items"]
        test.assertEqual({item["key"]: item.get("app_accepted_at") for item in reviews}, {
            review_key: current, migrated["occurrence_key"]: None,
        })
        anonymous = board.call(app.test_client(), path).json
        test.assertTrue(anonymous["runs"])
        test.assertTrue(all("app_accepted_at" not in row for row in anonymous["runs"]))
        with closing(connect()) as db, tasks_storage.read(db):
            stored = [row["key"] for row in db.execute(
                "SELECT key FROM goal_outcome_runs WHERE goal_id = ? ORDER BY key", (goal,),
            )]
        test.assertEqual(stored, sorted(saved_runs))


def replay_goal_detail_evidence(test, board, app, connect):
    owner, owner_id = board.login(app, "Avery")
    viewer, _ = board.login(app, "Blake")
    human, human_id = board.login(app, "Sam")
    anonymous = app.test_client()
    active_path = "/api/v1/goals/G-1"
    reviews_path = active_path + "/reviews"
    now, first, cutoff = "2030-04-01T17:00:00Z", "2030-04-01T18:00:00Z", "2030-04-02T19:00:00Z"
    with closing(connect()) as db, tasks_storage.write(db):
        projects.register(db, "LAB", "Private fixture", owner_id)
        ring1.mark_private(db, "LAB", [owner_id])

    def create(title, brief, **fields):
        return board.action(owner, "create-task", {
            "title": title, "brief": brief, "step": "Check the sample.", **fields,
        })["receipt"].split()[0]

    def advance(ticket, transition, note, **fields):
        return board.action(owner, "advance-task", {"id": ticket, "transition": transition, "note": note, **fields})

    with patch("tasks_core.timestamp", return_value=now):
        board.action(owner, "save-goal", {"kind": "standing", "summary": "Current goal"})
        board.action(owner, "set-goal-review-time", {"id": "T-1", "time": "09:00"})
        legacy = board.action(owner, "complete-goal-occurrence", {
            "id": "T-1", "occurrence_key": "review:T-1:2030-04-01",
            "note": "Legacy Review note.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.", "details": "The legacy evidence is exact.",
            "url": "https://evidence.test/legacy", "label": "Legacy source",
        })
        board.action(owner, "save-goal", {
            "kind": "dated", "summary": "Completed goal", "deadline": "2030-04-05",
        })
        advance("T-2", "start", "Check the completion criterion.")
        advance("T-2", "done", "The signed criterion passed.")
        with patch.object(outcomes, "materialize_created_goal"):
            board.action(owner, "save-goal", {
                "kind": "dated", "summary": "Stopped without a retained reason", "deadline": "2030-04-06",
            })
        board.action(owner, "save-goal", {
            "kind": "dated", "summary": "Stopped with a retained reason", "deadline": "2030-04-07",
        })
        board.action(owner, "close-task", {"id": "T-4", "reason": "The signed stopping criterion was met."})
        board.action(owner, "save-goal", {
            "kind": "dated", "summary": "No saved terminal disposition", "deadline": "2030-04-08",
        })
        done = create("Finished ticket", "The visible ticket body.")
        ready = create("Ready ticket", "Its outcome is still unknown.")
        hidden = create("Restricted linked title", "Restricted linked body.", project="LAB")
        for ticket, note in ((done, "Exact public outcome."), (hidden, "Restricted linked outcome.")):
            advance(ticket, "start", "Check the sample.")
            advance(ticket, "done", note)
        with closing(connect()) as db, tasks_storage.write(db):
            # An older ledger can contain a checkpoint after the exact completion.
            ledger.record(db, projects.resolve(db, done), "log", owner_id, "done",
                          "A later maintenance note.", None, [], {"checkpoint": True})
            # A retired open legacy record can have a disposition without an authored outcome.
            db.execute("UPDATE task_goals SET retired = 1 WHERE task_id = 3")
            outcomes.migrate(db, "T", outcomes.migration_plan(db, "T")["digest"])
            outcomes.change_link(db, "G-1", projects.resolve(db, hidden), "link")
            # Older local ledgers could save file evidence. Keep Activity's redaction on shared reads.
            activity = db.execute("SELECT links FROM events WHERE id = ?", (legacy["event_id"],)).fetchone()
            links = json.loads(activity["links"]) + [["Imported local evidence", "file:///fixture/private-file"]]
            db.execute("UPDATE events SET links = ? WHERE id = ?", (json.dumps(links), legacy["event_id"]))
        board.action(owner, "close-task", {"id": "T-3", "reason": "Later housekeeping closed the legacy ticket."})
        board.action(owner, "close-task", {"id": "T-5", "reason": "Only the legacy ticket was closed."})
        for ticket in (done, ready):
            board.action(owner, "change-goal-work", {"goal_id": "G-1", "ticket": ticket, "change": "link"})

        for extra in ({}, {"stop_after": cutoff}):
            board.call(owner, active_path + "/schedules", method="POST", json={
                "action": "review", "state": "active", "cadence": "interval", "time_zone": "UTC",
                "cadence_hours": 1, "anchor_at": first, **extra,
            })

    with closing(connect()) as db, tasks_storage.write(db):
        first_runs = outcomes.record_due(db, first, recorded_at=first, project="T")
        test.assertEqual(len(first_runs), 2)
    params = {"goal_id": "G-1", "key": first_runs[0]["key"]}
    with patch("tasks_core.timestamp", return_value=first):
        board.action(owner, "start-goal-run", params)
        typed = board.action(owner, "complete-goal-run", {
            **params, "note": "Typed Review note.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.", "details": "The selective check passed.",
            "url": "https://evidence.test/typed", "label": "Typed source",
        })
    with closing(connect()) as db, tasks_storage.write(db):
        final_runs = outcomes.record_due(db, cutoff, recorded_at=cutoff, project="T")
        final_key = next(run["key"] for run in final_runs if run["key"].startswith("final-review:"))
        db.execute("""
            INSERT INTO goal_outcome_runs (goal_id, key, action, completed_at)
            VALUES ('G-1', 'old-review-without-result', 'review', ?)
        """, (now,))
        # A historical broken pointer cannot borrow the text from a different Activity entry.
        db.execute("""
            INSERT INTO goal_outcome_runs (goal_id, key, action, completed_at, completed_event_id)
            VALUES ('G-1', 'old-review-with-wrong-evidence', 'review', ?, ?)
        """, (now, legacy["event_id"]))

    completed = board.call(viewer, "/api/v1/goals/G-2").json
    test.assertEqual((completed["state"], completed["outcome"]["note"]), ("completed", "The signed criterion passed."))
    unknown = board.call(viewer, "/api/v1/goals/G-3").json
    test.assertEqual((unknown["state"], unknown["outcome"]), ("stopped", None))
    closed = board.call(viewer, "/api/v1/goals/G-4").json
    test.assertEqual((closed["state"], closed["outcome"]["note"]),
                     ("stopped", "The signed stopping criterion was met."))
    closed_after_cutover = board.call(viewer, "/api/v1/goals/G-5").json
    test.assertEqual((closed_after_cutover["state"], closed_after_cutover["outcome"]["note"]),
                     ("stopped", "Only the legacy ticket was closed."))
    with closing(connect()) as db, tasks_storage.write(db):
        db.execute("UPDATE goal_outcomes SET state = 'open', legacy_disposition_event_id = NULL WHERE goal_id = 'G-5'")
        test.assertEqual(outcomes.reconcile_legacy_milestones(db), 1)
        test.assertEqual(outcomes.reconcile_legacy_milestones(db), 0)
    test.assertEqual(board.call(viewer, "/api/v1/goals/G-5").json, closed_after_cutover)

    with closing(connect()) as db, tasks_storage.write(db):
        projects.set_owner(db, "T", owner_id, True)
        db.execute("UPDATE task_goals SET retired = 1 WHERE task_id = 2")
        # Historical cross-project moves can leave a valid outcome on a now-hidden anchor.
        db.execute("UPDATE tasks SET project_prefix = 'LAB', project_number = ? WHERE id = 4",
                   (projects.next_number(db, "LAB"),))
    board.action(owner, "change-ownership", {
        "id": "T-2", "action": "reopen", "reason": "Use the old ticket for a separate check.",
    })
    test.assertEqual(board.call(viewer, "/api/v1/goals/G-2").json["outcome"], completed["outcome"])
    advance("T-2", "start", "Start the unrelated check.")
    advance("T-2", "done", "Finished the unrelated check.")
    test.assertEqual(board.call(viewer, "/api/v1/goals/G-2").json["outcome"], completed["outcome"])
    moved = board.call(viewer, "/api/v1/goals/G-4").json
    test.assertEqual((moved["state"], moved["legacy_ticket"], moved["outcome"]), ("stopped", None, None))
    test.assertEqual(board.call(owner, "/api/v1/goals/G-4").json["outcome"], closed["outcome"])
    for client in (owner, viewer, anonymous):
        original = board.call(client, "/api/v1/tasks/T-1").json
        original_goal = board.call(client, "/api/v1/tasks/T-1/goal").json
        test.assertEqual(original["goal_ticket"], original_goal["ticket"])
        test.assertEqual(original_goal["goal_id"], "G-1")
        for contributor in (done, ready):
            test.assertNotIn("goal_ticket", board.call(client, f"/api/v1/tasks/{contributor}").json)
    test.assertNotIn("goal_ticket", board.call(owner, "/api/v1/tasks/LAB-2").json)
    board.call(viewer, "/api/v1/tasks/LAB-2", status=404)
    board.call(viewer, "/api/v1/tasks/LAB-2/goal", status=404)

    public = board.call(anonymous, active_path).json
    test.assertIsNone(public["outcome"])
    test.assertFalse(public["can_edit"])
    test.assertNotIn("can_transfer_owner", public)
    test.assertTrue(all("brief" not in work for work in public["linked_work"]))
    test.assertEqual(board.call(anonymous, reviews_path).json, public["reviews"])
    board.call(anonymous, "/api/v1/tasks/LAB-2/goal/reviews", status=404)
    listing = board.call(owner, "/api/v1/goals").json
    test.assertTrue(all("outcome" not in goal and "reviews" not in goal for goal in listing["items"]))

    visible = board.call(viewer, active_path).json
    test.assertEqual((visible["state"], visible["outcome"]), ("open", None))
    work = {item["ticket"]: item for item in visible["linked_work"]}
    test.assertEqual(set(work), {done, ready})
    test.assertEqual(work[done]["brief"], "The visible ticket body.")
    test.assertEqual(work[done]["outcome"]["note"], "Exact public outcome.")
    test.assertIsNone(work[ready]["outcome"])
    test.assertNotIn("Restricted linked", json.dumps(visible))
    allowed = {item["ticket"]: item for item in board.call(owner, active_path).json["linked_work"]}
    test.assertEqual(allowed[hidden]["brief"], "Restricted linked body.")
    test.assertEqual(allowed[hidden]["outcome"]["note"], "Restricted linked outcome.")

    page = visible["reviews"]
    test.assertEqual(public["reviews"], page)
    test.assertEqual(len(page["items"]), outcomes.REVIEW_PAGE_SIZE)
    test.assertIsNotNone(page["next_cursor"])
    all_runs = page["items"].copy()
    test.assertNotIn(legacy["event_id"], {run["completed_event_id"] for run in all_runs})
    board.call(viewer, reviews_path, query_string={"before": "malformed"}, status=400)
    board.call(viewer, reviews_path, query_string={"event_id": 0}, status=400)
    board.call(viewer, reviews_path, query_string={"event_id": legacy["event_id"], "before": page["next_cursor"]}, status=400)
    board.call(viewer, "/api/v1/goals/G-2/reviews", query_string={"before": page["next_cursor"]}, status=400)
    while page["next_cursor"]:
        options = {"before": page["next_cursor"], "limit": "7"}
        page = board.call(viewer, reviews_path, query_string=options).json
        signed = board.action(viewer, "goal-reviews", query_string={"goal_id": "G-1", **options})
        test.assertEqual(page, {field: signed[field] for field in ("items", "next_cursor")})
        test.assertEqual(board.call(anonymous, reviews_path, query_string=options).json, page)
        all_runs.extend(page["items"])
    reviews = {run["key"]: run for run in all_runs}
    test.assertEqual(len(reviews), len(all_runs))
    test.assertEqual(set(reviews), {run["key"] for run in visible["runs"] if run["action"] == "review"})
    test.assertEqual([run["key"] for run in all_runs],
                     sorted(reviews, key=lambda key: (
                         reviews[key]["due_at"] or reviews[key]["completed_at"] or "", key,
                     ), reverse=True))
    tied_key = "old-review-without-result"
    boundary = next(index for index, run in enumerate(all_runs, 1) if run["key"] == tied_key)
    tied_page = board.call(viewer, reviews_path, query_string={"limit": boundary}).json
    test.assertEqual(tied_page["items"][-1]["key"], tied_key)
    continued = board.call(viewer, reviews_path, query_string={"before": tied_page["next_cursor"], "limit": 1}).json
    test.assertEqual([run["key"] for run in continued["items"]], ["old-review-with-wrong-evidence"])
    test.assertEqual(reviews[final_key]["state"], "pending")
    missed = next(run for run in reviews.values() if run["state"] == "missed")
    test.assertIsNone(missed["result"])
    for name in ("old-review-without-result", "old-review-with-wrong-evidence"):
        test.assertEqual((reviews[name]["state"], reviews[name]["result"], reviews[name]["completed_event_id"]),
                         ("completed", None, None))
    for receipt, key, note, url in (
        (typed, params["key"], "Typed Review note.", "https://evidence.test/typed"),
        (legacy, "review:T-1:2030-04-01", "Legacy Review note.", "https://evidence.test/legacy"),
    ):
        result = reviews[key]["result"]
        test.assertEqual((result["event_id"], result["at"], result["actor"], result["note"]),
                         (receipt["event_id"], receipt["completed_at"], owner_id, note))
        test.assertEqual(result["actor_profile"]["name"], "Avery")
        test.assertTrue(result["url"].endswith(f"/#event-{receipt['event_id']}-log"))
        test.assertEqual(result["links"][0]["url"], url)
        test.assertTrue(result["details"])
        activity = board.call(viewer, f"/api/v1/activity/{receipt['event_id']}").json
        test.assertEqual((result["note"], result["details"], result["links"]),
                         (activity["note"], activity["details"], activity["links"]))
        exact = {"event_id": receipt["event_id"]}
        expected = {"items": [reviews[key]], "next_cursor": None}
        for path in (reviews_path, "/api/v1/tasks/T-1/goal/reviews"):
            test.assertEqual(board.call(viewer, path, query_string=exact).json, expected)
        signed = board.action(viewer, "goal-reviews", query_string={"goal_id": "G-1", **exact})
        test.assertEqual({field: signed[field] for field in expected}, expected)
        test.assertEqual(board.call(viewer, "/api/v1/goals/G-2/reviews", query_string=exact).json,
                         {"items": [], "next_cursor": None})
    test.assertEqual(reviews["review:T-1:2030-04-01"]["result"]["links"][1],
                     {"label": "Imported local evidence", "url": None, "unavailable": True})

    params = {"goal_id": "G-1", "key": final_key}
    with patch("tasks_core.timestamp", return_value=cutoff):
        board.action(owner, "start-goal-run", params)
        report = board.action(owner, "complete-goal-run", {**params, "note": "Exact final Review report.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path."})
        request = board.action(owner, "request-goal-final-decision", {
            **params, "completed_event_id": report["event_id"], "recipient": human_id,
        })["final_report_decision"]
        test.assertIsNone(board.call(viewer, active_path).json["outcome"])
        answer = board.call(human, active_path + "/runs/final-decision", method="POST", json={
            "key": final_key, "request_id": request["requested_event_id"], "choice": "Stop",
        }).json["final_report_decision"]
    stopped = board.call(viewer, active_path).json
    test.assertEqual(stopped["state"], "stopped")
    test.assertEqual(stopped["outcome"]["event_id"], answer["answered_event_id"])
    test.assertEqual(stopped["outcome"]["note"], "Final goal decision: Stop.")
    test.assertEqual(stopped["outcome"]["report"]["note"], "Exact final Review report.")
    final = next(item for item in stopped["reviews"]["items"] if item["key"] == final_key)
    test.assertEqual(final["final_report_decision"]["answered_event_id"], answer["answered_event_id"])
    test.assertEqual(final["result"], stopped["outcome"]["report"])

    goals_list = board.call(viewer, "/api/v1/goals", query_string={"project": "T"}).json["items"]
    active_goal = next(goal for goal in goals_list if goal["goal_id"] == "G-1")
    test.assertEqual(active_goal["latest_review"]["event_id"], typed["event_id"])
    rail = board.call(viewer, "/api/v1/reports/goal-activity", query_string={
        "project": "T", "include_recent": "true", "limit": 100,
    }).json["recent_activity"]
    test.assertIn((final["result"]["event_id"], "review"), {(item["event_id"], item["kind"]) for item in rail})
    test.assertIn((answer["answered_event_id"], "stopped"), {(item["event_id"], item["state"]) for item in rail})
    test.assertNotIn("Finished the unrelated check.", json.dumps(rail))
    portal = app.test_client()
    portal_rail = board.call(portal, "/api/v1/reports/goal-activity", query_string={
        "project": "T", "include_recent": "true", "limit": 100,
    }).json["recent_activity"]
    portal_stop = next(item for item in portal_rail if item["goal_id"] == "G-1" and item["state"] == "stopped")
    test.assertEqual((portal_stop["event_id"], portal_stop["actor"], portal_stop["url"], portal_stop["note"]),
                     (None, None, None, ""))
    test.assertIsNone(board.call(portal, active_path).json["outcome"])
    portal_report = board.call(portal, reviews_path, query_string={"event_id": report["event_id"]}).json["items"][0]
    test.assertEqual(portal_report["result"]["note"], "Exact final Review report.")
    test.assertIsNone(portal_report.get("final_report_decision"))
    board.action(owner, "delete-activity", {"id": "T-1", "event": legacy["event_id"]})
    test.assertEqual(board.call(viewer, reviews_path, query_string={"event_id": legacy["event_id"]}).json,
                     {"items": [], "next_cursor": None})


def replay_goal_activity_metadata(test, board, app, connect):
    owner, owner_id = board.login(app, "Avery")
    viewer, _ = board.login(app, "Blake")
    path, original = "/api/v1/goals", "G-1"
    created = "2030-04-01T17:00:00Z"
    legacy_review = "2030-04-02T17:00:00Z"
    recorded_miss = "2030-04-03T17:00:00Z"
    with patch("tasks_core.timestamp", return_value=created):
        board.action(owner, "save-goal", {"kind": "standing", "summary": "Original goal"})
        board.action(owner, "set-goal-review-time", {"id": "T-1", "time": "09:00"})
        linked = board.action(owner, "create-task", {"title": "Related work", "step": "Check it."})["receipt"].split()[0]
    with closing(connect()) as db, tasks_storage.write(db):
        projects.register(db, "LAB", "Private original fixture", owner_id)
        ring1.mark_private(db, "LAB", [owner_id])
        outcomes.migrate(db, "T", outcomes.migration_plan(db, "T")["digest"])
        db.execute("UPDATE goal_outcomes SET completion_check = ? WHERE goal_id = ?",
                   ("The access check passes.", original))
    board.action(owner, "change-goal-work", {"goal_id": original, "ticket": linked, "change": "link"})
    with patch("tasks_core.timestamp", return_value=legacy_review):
        board.action(owner, "edit-task-details", {
            "id": "T-1", "brief": "Verify the public report.", "reason": "Describe the current goal.",
        })
        review = board.action(owner, "complete-goal-occurrence", {
            "id": "T-1", "occurrence_key": "review:T-1:2030-04-02", "note": "Reviewed the report.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        })
    with patch("tasks_core.timestamp", return_value="2030-04-04T17:00:00Z"):
        board.action(owner, "record-checkpoint", {"id": linked, "note": "Updated only the linked ticket."})
    with closing(connect()) as db, tasks_storage.write(db):
        db.execute("UPDATE events SET at = ? WHERE id = ?", ("2030-04-02T17:00:00.5+00:00", review["event_id"]))
        creation = db.execute("SELECT creation_event_id FROM goal_outcomes WHERE goal_id = ?", (original,)).fetchone()
        for goal_id, event in (("G-2", None), ("G-3", None), ("G-4", creation["creation_event_id"])):
            db.execute("""
                INSERT INTO goal_outcomes (goal_id, project, owner, author, creation_event_id, title, state)
                VALUES (?, 'T', ?, ?, ?, 'Additional goal', 'completed')
            """, (goal_id, owner_id, owner_id, event))
        db.execute("""
            INSERT INTO goal_outcome_runs (goal_id, key, action, due_at, missed_at)
            VALUES ('G-2', 'native-recorded', 'advance', ?, ?), ('G-3', 'due-only', 'review', ?, NULL)
        """, ("2030-04-02T18:00:00Z", recorded_miss, "2030-04-10T17:00:00Z"))

    def list_activity(reader):
        body = board.call(reader, path, query_string={"project": "T"}).json
        return [(goal["goal_id"], goal["last_activity_at"]) for goal in body["items"]]

    test.assertEqual(list_activity(viewer), [
        (original, "2030-04-02T17:00:00.5Z"), ("G-2", recorded_miss), ("G-3", None), ("G-4", created),
    ])
    goal = board.action(viewer, "goal-outcome", query_string={"goal_id": original})
    test.assertEqual((goal["description"], goal["completion_check"]),
                     ("Verify the public report.", "The access check passes."))
    test.assertIsNone(board.call(viewer, f"{path}/G-2").json["description"])
    rail = "/api/v1/reports/goal-activity"
    activity_query = {"project": "T", "include_recent": "true"}
    timeline = board.call(viewer, rail, query_string=activity_query).json["recent_activity"]
    native = next(item for item in timeline if item["goal_id"] == "G-4")
    test.assertEqual((native["event_id"], native["kind"], native["state"], native["legacy_ticket"]),
                     (creation["creation_event_id"], "state", "open", None))
    test.assertNotIn("G-2", {item["goal_id"] for item in timeline})
    test.assertNotIn("G-3", {item["goal_id"] for item in timeline})

    with closing(connect()) as db, tasks_storage.write(db):
        # Simulate an original record whose current project is restricted.
        db.execute("UPDATE tasks SET project_prefix = 'LAB' WHERE id = ?", (projects.resolve(db, "T-1"),))
    test.assertEqual(list_activity(viewer), [(original, None), ("G-2", recorded_miss), ("G-3", None), ("G-4", None)])
    test.assertIsNone(board.call(viewer, f"{path}/{original}").json["description"])
    test.assertEqual(board.call(owner, f"{path}/{original}").json["description"], "Verify the public report.")
    test.assertEqual(board.call(viewer, rail, query_string=activity_query).json["recent_activity"], [])
    test.assertIsNone(next(goal for goal in board.call(viewer, path).json["items"]
                           if goal["goal_id"] == original)["latest_review"])


def replay_native_goal_list_receipts(test, board, app, connect):
    owner, owner_id = board.login(app, "Avery")
    viewer, _ = board.login(app, "Blake")
    created, reviewed, typed_at = "2030-04-01T16:00:00Z", "2030-04-01T17:00:00Z", "2030-04-01T18:00:00Z"
    next_review_at = "2030-04-01T19:00:00Z"
    assessment = {"status": "at_risk", "reason": "The native Goal is still at risk.", "next_action": "Run the missing check."}
    with patch("tasks_core.timestamp", return_value=created):
        board.action(owner, "save-goal", {"kind": "dated", "summary": "Review an original goal", "deadline": "2030-04-05"})
        board.action(owner, "save-goal", {"kind": "standing", "summary": "Separate goal"})
        board.action(owner, "set-goal-review-time", {"id": "T-1", "time": "09:00"})
        with closing(connect()) as db, tasks_storage.write(db):
            projects.register(db, "LAB", "Restricted anchor fixture", owner_id)
            ring1.mark_private(db, "LAB", [owner_id])
            outcomes.migrate(db, "T", outcomes.migration_plan(db, "T")["digest"])
        for action in ("review", "advance"):
            board.call(owner, "/api/v1/goals/G-1/schedules", method="POST", json={
                "action": action, "state": "active", "cadence": "interval", "time_zone": "UTC",
                "cadence_hours": 1, "anchor_at": typed_at,
            })
    legacy_key = "review:T-1:2030-04-01"
    with patch("tasks_core.timestamp", return_value=reviewed):
        legacy = board.action(owner, "complete-goal-occurrence", {
            "id": "T-1", "occurrence_key": legacy_key, "note": "Original ticket Review.",
            "assessment": {"status": "on_track", "reason": "The original check passed.", "next_action": "Continue."},
        })
    with closing(connect()) as db, tasks_storage.write(db):
        issued = outcomes.record_due(db, typed_at, recorded_at=typed_at, project="T")
    test.assertEqual(len(issued), 2)
    receipts = {}
    with patch("tasks_core.timestamp", return_value=typed_at):
        for run in issued:
            action = run["key"].split(":", 1)[0]
            request = {"goal_id": "G-1", "key": run["key"]}
            board.action(owner, "start-goal-run", request)
            receipts[action] = board.action(owner, "complete-goal-run", {
                **request, "note": f"Exact typed {action} receipt.",
                **({"assessment": assessment} if action == "review" else {}),
            })
    with closing(connect()) as db, tasks_storage.write(db):
        next_runs = outcomes.record_due(db, next_review_at, recorded_at=next_review_at, project="T")
        next_review = next(run for run in next_runs if run["key"].startswith("review:"))
    with patch("tasks_core.timestamp", return_value=next_review_at):
        request = {"goal_id": "G-1", "key": next_review["key"]}
        board.action(owner, "start-goal-run", request)
        legacy_request = {**request, "note": "An exact unassessed typed Review."}
        with patch("tasks_goals.review_completion_context", return_value={}):
            latest = board.action(owner, "complete-goal-run", legacy_request)
        test.assertEqual(board.action(owner, "complete-goal-run", legacy_request), latest)
        test.assertNotIn("force_without_assessment", latest)

    with closing(connect()) as db, tasks_storage.write(db):
        # Retain signed outcomes in the historical native-only shape. The current writer requires an original ticket.
        creation = db.execute("SELECT creation_event_id FROM goal_outcomes WHERE goal_id = 'G-1'").fetchone()[0]
        db.execute("UPDATE goal_outcomes SET legacy_task_id = NULL, creation_event_id = ? WHERE goal_id IN ('G-1', 'G-2')",
                   (creation,))
        # A sibling with the same anchor cannot claim either receipt through an invalid pointer.
        db.execute("""INSERT INTO goal_outcome_runs (goal_id, key, action, completed_at, completed_event_id)
                      VALUES ('G-2', ?, 'review', ?, ?), ('G-2', ?, 'review', ?, ?)""",
                   (receipts["review"]["key"], typed_at, receipts["review"]["event_id"],
                    legacy_key, reviewed, legacy["event_id"]))
    board.action(owner, "close-task", {"id": "T-2", "reason": "Stop the original milestone."})

    def goal_rows(reader):
        return {row["goal_id"]: row for row in board.call(reader, "/api/v1/goals", query_string={"project": "T"}).json["items"]}

    def activity(reader):
        return board.call(reader, "/api/v1/reports/goal-activity", query_string={
            "project": "T", "include_recent": "true",
        }).json

    recent = activity(viewer)
    listed = goal_rows(viewer)
    result = listed["G-1"]["latest_review"]
    review_event = latest["event_id"]
    assessed_event = receipts["review"]["event_id"]
    expected_assessment = {**assessment, "at": typed_at, "event_id": assessed_event}
    test.assertEqual((result["event_id"], result["at"], result["note"]),
                     (review_event, next_review_at, "An exact unassessed typed Review."))
    test.assertTrue(result["url"].endswith(f"#event-{review_event}-log"))
    native_detail = board.call(viewer, "/api/v1/goals/G-1").json
    test.assertEqual(native_detail["latest_review"], {"event_id": review_event, "at": next_review_at})
    test.assertEqual((native_detail["health_status"], native_detail["assessment"]), ("at_risk", expected_assessment))
    test.assertEqual((listed["G-1"]["health_status"], listed["G-1"]["assessment"]), ("at_risk", expected_assessment))
    sibling_detail = board.call(viewer, "/api/v1/goals/G-2").json
    for sibling in (listed["G-2"], sibling_detail):
        test.assertEqual((sibling["health_status"], sibling["assessment"], sibling["latest_review"]),
                         ("unassessed", None, None))
    test.assertIsNone(listed["G-1"]["legacy_ticket"])
    native_reviews = "/api/v1/goals/G-1/reviews"
    exact, = board.call(viewer, native_reviews, query_string={"event_id": review_event}).json["items"]
    test.assertEqual((exact["completed_event_id"], exact["result"]["note"]),
                     (review_event, "An exact unassessed typed Review."))
    empty = {"items": [], "next_cursor": None}
    for event_id in (assessed_event, legacy["event_id"]):
        sibling = board.call(viewer, "/api/v1/goals/G-2/reviews", query_string={"event_id": event_id}).json
        test.assertEqual(sibling, empty)
    test.assertEqual({row["key"]: row["state"] for row in recent["items"]}, {"T-1": "open", "T-2": "stopped"})
    typed_events = {(row["kind"], row["event_id"]) for row in recent["recent_activity"]
                    if row["goal_id"] == "G-1" and row["kind"] != "state"}
    test.assertEqual(typed_events, {
        ("review", review_event), ("review", assessed_event), ("explore", receipts["advance"]["event_id"]),
    })
    test.assertFalse(any(row["goal_id"] == "G-2" and row["kind"] != "state" for row in recent["recent_activity"]))
    legacy_rows = [row for row in recent["recent_activity"] if row["event_id"] == legacy["event_id"]]
    test.assertEqual([(row["goal_id"], row["legacy_ticket"]) for row in legacy_rows], [(None, "T-1")])
    anonymous = app.test_client()
    test.assertEqual(activity(anonymous)["recent_activity"], recent["recent_activity"])
    test.assertEqual(board.call(anonymous, native_reviews, query_string={"event_id": review_event}).json["items"], [exact])
    public_reviews = board.call(anonymous, native_reviews).json
    test.assertEqual(public_reviews, board.call(viewer, native_reviews).json)
    test.assertTrue(any(row["result"] == exact["result"] for row in public_reviews["items"]))
    with patch("tasks_core.timestamp", return_value="2030-04-05T07:00:00Z"):
        public = goal_rows(anonymous)["G-1"]
        test.assertEqual((public["deadline_missed"], public["health_status"], public["assessment"], public["latest_review"]),
                         (False, "at_risk", expected_assessment, result))
    with patch("tasks_core.timestamp", return_value="2030-04-06T07:00:00Z"):
        public = goal_rows(anonymous)["G-1"]
        test.assertEqual((public["deadline_missed"], public["health_status"], public["assessment"], public["latest_review"]),
                         (True, "overdue", expected_assessment, result))
        signed = goal_rows(viewer)["G-1"]
        test.assertEqual((signed["health_status"], signed["assessment"]), ("overdue", expected_assessment))
        original = board.call(viewer, "/api/v1/tasks/T-1/goal").json["assessment"]
        saved = board.action(owner, "save-goal-assessment", {
            "goal_id": "G-1", "assessment": assessment, "url": "https://evidence.test/native-check",
        })
        listed = goal_rows(viewer)
        native = board.call(viewer, "/api/v1/goals/G-1").json
        for row in (listed["G-1"], native):
            test.assertEqual(row["assessment"]["event_id"], saved["event_id"])
            test.assertEqual(row["latest_review"]["event_id"], review_event)
        test.assertIsNone(listed["G-2"]["assessment"])
        test.assertEqual(board.call(viewer, "/api/v1/tasks/T-1/goal").json["assessment"], original)

    with closing(connect()) as db, tasks_storage.write(db):
        db.execute("UPDATE tasks SET project_prefix = 'LAB' WHERE id = ?", (projects.resolve(db, "T-1"),))
    test.assertEqual(board.call(viewer, native_reviews, query_string={"event_id": review_event}).json, empty)
    test.assertEqual(board.call(anonymous, native_reviews, query_string={"event_id": review_event}).json, empty)
    for restricted in (goal_rows(viewer)["G-1"], board.call(viewer, "/api/v1/goals/G-1").json):
        test.assertEqual((restricted["health_status"], restricted["assessment"], restricted["latest_review"]),
                         ("unassessed", None, None))
    test.assertNotIn(review_event, {row["event_id"] for row in activity(viewer)["recent_activity"]})


def replay_goal_review_assessments(test, board, app, connect):
    owner, owner_id = board.login(app, "Avery")
    viewer, viewer_id = board.login(app, "Blake")
    watcher, _ = board.login(app, "Sam")
    anonymous = app.test_client()
    created, legacy_at, typed_at = "2030-04-01T16:00:00Z", "2030-04-01T17:00:00Z", "2030-04-01T18:00:00Z"
    first = {"status": "at_risk", "reason": "One check is still open.", "next_action": "Run the check."}
    latest = {"status": "on_track", "reason": "The check passed.", "next_action": "Verify the next report."}
    with closing(connect()) as db, tasks_storage.write(db):
        projects.register(db, "LAB", "Private assessment fixture", owner_id)
        projects.register(db, "OPS", "Other project fixture", owner_id)
        ring1.mark_private(db, "LAB", [owner_id])
    with patch("tasks_core.timestamp", return_value=created):
        board.action(owner, "save-goal", {"kind": "dated", "summary": "Public milestone", "deadline": "2030-04-02"})
        board.action(owner, "save-goal", {"kind": "standing", "summary": "Standing process"})
        board.action(owner, "set-priority", {"id": "T-1", "priority": "high"})
        board.action(owner, "set-priority", {"id": "T-2", "priority": "low"})
        board.action(owner, "save-goal", {"project": "LAB", "kind": "standing", "summary": "Private assessment"})
        for project in ("T", "LAB"):
            board.action(owner, "create-task", {"project": project, "title": "An owned ticket", "step": "Check the report."})
        for ticket in ("T-1", "LAB-1"):
            board.action(owner, "set-goal-review-time", {"id": ticket, "time": "09:00"})
        for ticket, brief in (("T-1", "Check the public trial."), ("LAB-1", "Restricted goal description.")):
            board.action(owner, "edit-task-details", {"id": ticket, "brief": brief, "reason": "Describe the goal."})
        with closing(connect()) as db, tasks_storage.write(db):
            for project in ("T", "LAB"):
                outcomes.migrate(db, project, outcomes.migration_plan(db, project)["digest"])
        for action in ("review", "advance"):
            board.call(owner, "/api/v1/goals/G-1/schedules", method="POST", json={
                "action": action, "state": "active", "cadence": "interval", "time_zone": "UTC",
                "cadence_hours": 1, "anchor_at": typed_at,
            })

    def reported(reader, *, scope=None):
        query = {"view": "all", "summary": "true", **({"scope": scope} if scope else {"project": "T"})}
        body = board.call(reader, "/api/v1/reports", query_string=query).json
        return {goal["ticket"]: goal for row in body["items"] for goal in row["goals"]}

    with patch("tasks_core.timestamp", return_value=legacy_at):
        data = {"id": "T-1", "occurrence_key": "review:T-1:2030-04-01", "note": "First Review", "assessment": first}
        missing = {key: value for key, value in data.items() if key != "assessment"}
        denied = board.action(owner, "complete-goal-occurrence", missing, status=409)
        test.assertEqual(denied["code"], "GOAL_REVIEW_ASSESSMENT_REQUIRED")
        test.assertEqual(denied["missing_fields"], ["status", "reason", "next_action"])
        partial = board.action(owner, "complete-goal-occurrence", {
            **missing, "assessment": {"reason": first["reason"]},
        }, status=409)
        test.assertEqual(partial["missing_fields"], ["status", "next_action"])
        test.assertIn("--force-without-assessment", partial["error"])
        offered = board.action(owner, "my-goal-occurrences")["items"]
        test.assertIn(data["occurrence_key"], {item["key"] for item in offered})
        board.action(viewer, "complete-goal-occurrence", data, status=404)
        board.action(owner, "complete-goal-occurrence", {**data, "assessment": {**first, "status": "overdue"}}, status=400)
        board.action(owner, "complete-goal-occurrence", {**data, "occurrence_key": "explore:T-1:2030-04-01"}, status=400)
        legacy = board.action(owner, "complete-goal-occurrence", {**data, "assessment": json.dumps(first)})
        test.assertEqual(board.action(owner, "complete-goal-occurrence", data), legacy)
        code, output, errors = board.shared_cli(
            owner, "goal-complete", "T-1", data["occurrence_key"], "First Review",
            "--assessment", first["status"], first["reason"], first["next_action"],
        )
        test.assertEqual((code, errors), (0, ""))
        test.assertIn(f"#event-{legacy['event_id']}-log", output)
        board.action(owner, "complete-goal-occurrence", {**data, "assessment": latest}, status=409)
        board.action(owner, "complete-goal-occurrence", {
            **data, "id": "LAB-1", "occurrence_key": "review:LAB-1:2030-04-01",
            "assessment": {**first, "reason": "Private reason."},
        })
        reports = reported(viewer)
        test.assertEqual(reports["T-1"]["assessment"], {**first, "at": legacy_at, "event_id": legacy["event_id"]})
        test.assertEqual(reports["T-1"]["health_status"], "at_risk")
        test.assertEqual(reports["T-2"]["health_status"], "unassessed")
        test.assertIsNone(reports["T-2"]["assessment"])

    with closing(connect()) as db, tasks_storage.write(db):
        issued = outcomes.record_due(db, typed_at, recorded_at=typed_at, project="T")
    review = next(row["key"] for row in issued if row["key"].startswith("review:"))
    advance = next(row["key"] for row in issued if row["key"].startswith("advance:"))
    with patch("tasks_core.timestamp", return_value=typed_at):
        for key in (review, advance):
            board.action(owner, "start-goal-run", {"goal_id": "G-1", "key": key})
        params = {"goal_id": "G-1", "key": review, "note": "Typed Review", "assessment": latest}
        missing = {key: value for key, value in params.items() if key != "assessment"}
        denied = board.action(owner, "complete-goal-run", missing, status=409)
        test.assertEqual(denied["code"], "GOAL_REVIEW_ASSESSMENT_REQUIRED")
        test.assertEqual(denied["missing_fields"], ["status", "reason", "next_action"])
        partial = board.call(owner, "/api/v1/goals/G-1/runs/complete", method="POST", status=409, json={
            "key": review, "note": "A partial draft", "assessment": {"status": latest["status"], "next_action": "  "},
        }).json
        test.assertEqual(partial["missing_fields"], ["reason", "next_action"])
        board.action(owner, "complete-goal-run", {**missing, "key": advance, "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path."}, status=409)
        board.action(viewer, "complete-goal-run", params, status=403)
        board.action(owner, "complete-goal-run", {**params, "key": advance}, status=409)
        typed = board.call(owner, "/api/v1/goals/G-1/runs/complete", method="POST", json={
            key: value for key, value in params.items() if key != "goal_id"
        }).json
        retry = board.action(owner, "complete-goal-run", params)
        test.assertEqual({field: retry[field] for field in typed}, typed)
        board.action(owner, "complete-goal-run", {**params, "assessment": first}, status=409)
        current = reported(viewer, scope="all")
        test.assertNotIn("LAB-1", current)
        test.assertEqual(reported(owner, scope="all")["LAB-1"]["assessment"]["reason"], "Private reason.")
        expected = {**latest, "at": typed_at, "event_id": typed["event_id"]}
        test.assertEqual(current["T-1"]["assessment"], expected)
        test.assertEqual(current["T-1"]["health_status"], "on_track")
        reviews = board.action(viewer, "goal-reviews", query_string={"goal_id": "G-1"})["items"]
        by_event = {item["result"]["event_id"]: item["result"]["assessment"] for item in reviews if item["result"]}
        test.assertEqual(by_event, {legacy["event_id"]: first, typed["event_id"]: latest})

        def schedules(reader, **scope):
            items = board.call(reader, "/api/v1/schedules", query_string={"view": "team", **scope}).json["goal_reviews"]
            return {item["ticket"]: item for item in items}

        goal = schedules(viewer, project="T")["T-1"]
        test.assertEqual(goal["description"], "Check the public trial.")
        test.assertEqual(goal["owner_profile"]["id"], owner_id)
        test.assertEqual(goal["recent_reviews"], [
            {**{key: item["result"][key] for key in ("event_id", "at", "note", "url", "actor", "actor_profile")},
             "due_at": typed_at if item["result"]["event_id"] == typed["event_id"] else created}
            for item in reviews if item["result"]
        ])
        test.assertEqual(schedules(viewer, scope="all")["T-1"], goal)
        test.assertNotIn("LAB-1", schedules(viewer, scope="all"))
        test.assertEqual(len(schedules(owner, scope="all")["LAB-1"]["recent_reviews"]), 1)
        public = schedules(app.test_client(), scope="all")
        test.assertEqual(public["T-1"]["description"], goal["description"])
        test.assertEqual(public["T-1"]["owner_profile"], goal["owner_profile"])
        test.assertNotIn("recent_reviews", public["T-1"])
        test.assertNotIn("LAB-1", public)

    list_path = "/api/v1/goals"
    activity_path = "/api/v1/reports/goal-activity"
    opts = {"project": "T", "include_recent": "true"}

    def indexed(reader):
        return {goal["legacy_ticket"]: goal for goal in board.call(reader, list_path).json["items"]}

    def recent(reader, **filters):
        return board.call(reader, activity_path, query_string={**opts, **filters}).json["recent_activity"]

    unassessed_at = "2030-04-01T19:00:00Z"
    with closing(connect()) as db, tasks_storage.write(db):
        next_runs = outcomes.record_due(db, unassessed_at, recorded_at=unassessed_at, project="T")
        next_review = next(row["key"] for row in next_runs if row["key"].startswith("review:"))
    with patch("tasks_core.timestamp", return_value=unassessed_at):
        unassessed_params = {"goal_id": "G-1", "key": next_review}
        board.action(owner, "start-goal-run", unassessed_params)
        draft = {**unassessed_params, "note": "An exact newer Review without assessment.",
                 "assessment": {"status": "at_risk", "reason": "A partial draft is never saved as health."}}
        warning = board.action(owner, "complete-goal-run", draft, status=409)
        test.assertEqual(warning["missing_fields"], ["next_action"])
        confirmed = {**draft, "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path."}
        unassessed = board.action(owner, "complete-goal-run", confirmed)
        test.assertIs(unassessed["force_without_assessment"], True)
        test.assertEqual(board.action(owner, "complete-goal-run", confirmed), unassessed)
        test.assertEqual(board.action(owner, "complete-goal-run", {
            **unassessed_params, "note": "An exact newer Review without assessment.",
        }), unassessed)
        advance_outcome = board.action(owner, "complete-goal-occurrence", {
            "id": "T-2", "occurrence_key": "explore:T-2:2030-04-01", "note": "An exact Explore outcome.",
        })
        board.action(owner, "record-checkpoint", {"id": "T-1", "note": "Unrelated goal ticket Activity."})
    later = "2030-04-02T17:00:00Z"
    with patch("tasks_core.timestamp", return_value=later):
        confirmed = {
            "id": "LAB-1", "occurrence_key": "review:LAB-1:2030-04-02", "note": "A newer private Review.",
            "assessment": {"next_action": "Unsaved private draft."}, "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        }
        private_review = board.action(owner, "complete-goal-occurrence", confirmed)
        test.assertIs(private_review["force_without_assessment"], True)
        test.assertEqual(board.action(owner, "complete-goal-occurrence", confirmed), private_review)
        with closing(connect()) as db, tasks_storage.write(db):
            goals.create_goal_ticket(db, "OPS", owner_id, "standing", "Original goal in another project", None, "[]")
            goals.create_goal_ticket(db, "OPS", viewer_id, "standing", "Goal closed by its project manager", None, "[]")
            goals.create_goal_ticket(db, "T", viewer_id, "standing", "Original goal for another owner", None, "[]")
            outcomes.record_due(db, later, recorded_at=later, project="T")
        board.action(owner, "set-goal-review-time", {"id": "OPS-1", "time": "09:00"})
        other_project = board.action(owner, "complete-goal-occurrence", {
            "id": "OPS-1", "occurrence_key": "review:OPS-1:2030-04-02", "note": "Visible original Review.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        })
        board.action(owner, "close-task", {"id": "OPS-2", "reason": "The project manager closed this Goal."})

    with patch("tasks_core.timestamp", return_value="2030-04-03T06:59:59Z"):
        test.assertEqual(reported(viewer)["T-1"]["health_status"], "on_track")
        signed_reports = reported(viewer, scope="all")
        test.assertIsNone(signed_reports["T-2"]["latest_review"])
        test.assertEqual(signed_reports["T-2"]["priority"], "low")
        test.assertNotIn("LAB-1", signed_reports)
        test.assertNotIn("OPS-2", signed_reports)
        originally_unassessed = signed_reports["OPS-1"]
        test.assertIsNone(originally_unassessed["assessment"])
        test.assertEqual(originally_unassessed["latest_review"]["event_id"], other_project["event_id"])
        test.assertEqual(originally_unassessed["latest_review"]["at"], later)
        test.assertEqual(reported(anonymous, scope="all")["OPS-1"], originally_unassessed)
        private_summary = reported(owner, scope="all")["LAB-1"]
        test.assertEqual(private_summary["assessment"]["at"], legacy_at)
        test.assertEqual(private_summary["latest_review"]["event_id"], private_review["event_id"])
        test.assertEqual(private_summary["latest_review"]["at"], later)
        goal = indexed(viewer)["T-1"]
        test.assertEqual(signed_reports["T-1"]["priority"], "high")
        test.assertEqual(goal["priority"], "high")
        test.assertEqual(signed_reports["T-1"]["latest_review"], goal["latest_review"])
        test.assertEqual(reported(viewer)["T-1"]["latest_review"], goal["latest_review"])
        test.assertEqual((goal["health_status"], goal["assessment"]), ("on_track", expected))
        test.assertEqual(goal["latest_review"]["event_id"], unassessed["event_id"])
        test.assertEqual(goal["latest_review"]["at"], unassessed_at)
        test.assertEqual(goal["latest_review"]["note"], "An exact newer Review without assessment.")
        test.assertNotIn("assessment", goal["latest_review"])
        test.assertEqual(goal["latest_review"]["url"].rsplit("/", 1)[-1], f"#event-{unassessed['event_id']}-log")
        health = {"health_status": "on_track", "assessment": expected,
                  "latest_review": {"event_id": unassessed["event_id"], "at": unassessed_at}}
        task_detail = board.call(viewer, "/api/v1/tasks/T-1").json
        test.assertEqual(task_detail["task"]["state"], "parked")
        test.assertEqual(task_detail["goal_health"], health)
        for path in ("/api/v1/goals/G-1", "/api/v1/tasks/T-1/goal"):
            detail = board.call(viewer, path).json
            test.assertEqual({key: detail[key] for key in health}, health)
        original = board.call(viewer, "/api/v1/tasks/OPS-1").json["goal_health"]
        test.assertEqual(original, {
            "health_status": "unassessed", "assessment": None,
            "latest_review": {"event_id": other_project["event_id"], "at": later},
        })
        test.assertNotIn("goal_health", board.call(anonymous, "/api/v1/tasks/T-1").json)
        board.call(viewer, "/api/v1/tasks/LAB-1", status=404)
        test.assertIsNone(indexed(viewer)["T-2"]["latest_review"])
        test.assertEqual(indexed(anonymous)["T-1"]["latest_review"], goal["latest_review"])
        test.assertEqual(indexed(anonymous)["T-1"]["health_status"], reported(anonymous)["T-1"]["health_status"])
        test.assertNotIn("LAB-1", indexed(viewer))
        test.assertNotIn("A newer private Review.", json.dumps(indexed(viewer)))
        test.assertEqual(recent(anonymous), recent(viewer))
        test.assertNotIn("A newer private Review.", json.dumps(recent(anonymous)))
        test.assertNotIn("recent_activity", board.call(viewer, activity_path, query_string={"project": "T"}).json)
        test.assertEqual(recent(viewer, owner=owner_id, limit=1)[0]["event_id"], advance_outcome["event_id"])
        rail = recent(viewer, owner=owner_id)
        test.assertEqual([(item["kind"], item["event_id"]) for item in rail[:2]], [
            ("explore", advance_outcome["event_id"]), ("review", unassessed["event_id"]),
        ])
        test.assertEqual((rail[0]["owner"], rail[0]["actor"]), (owner_id, owner_id))
        test.assertEqual(rail[0]["owner_profile"], rail[0]["actor_profile"])
        test.assertEqual(rail[0]["owner_profile"]["id"], owner_id)
        test.assertNotIn("Unrelated goal ticket Activity.", json.dumps(rail))
        test.assertNotIn("Started goal", json.dumps(rail))
        test.assertTrue(any(item["kind"] == "state" and item["state"] == "open" for item in rail))
        events = board.call(viewer, activity_path, query_string={"scope": "all", "include_recent": "true"}).json[
            "recent_activity"]
        original = next(item for item in events if item["event_id"] == other_project["event_id"])
        test.assertEqual((original["goal_id"], original["legacy_ticket"], original["kind"]), (None, "OPS-1", "review"))
        closed = next(item for item in events if item["legacy_ticket"] == "OPS-2" and item["state"] == "stopped")
        test.assertEqual((closed["owner"], closed["actor"]), (viewer_id, owner_id))
        test.assertEqual((closed["owner_profile"]["id"], closed["actor_profile"]["id"]), (viewer_id, owner_id))
        test.assertNotIn("A newer private Review.", json.dumps(events))
        test.assertEqual(recent(watcher, owner=owner_id, watching="true"), [])
        board.call(watcher, "/api/v1/assignee/watch", method="POST",
                   query_string={"owner": owner_id, "project": "T"}, json={"watch": True})
        test.assertIn(unassessed["event_id"], {item["event_id"] for item in recent(
            watcher, owner=owner_id, watching="true",
        )})
        board.call(watcher, "/api/v1/tasks/T-1/watch", method="POST", json={"watch": True})
        test.assertNotIn(unassessed["event_id"], {item["event_id"] for item in recent(
            watcher, owner=owner_id, watching="true",
        )})
    with patch("tasks_core.timestamp", return_value="2030-04-03T07:00:00Z"):
        overdue = reported(viewer)["T-1"]
        test.assertEqual((overdue["health_status"], overdue["assessment"]), ("overdue", expected))
        test.assertEqual(indexed(viewer)["T-1"]["health_status"], "overdue")
        with closing(connect()) as db, tasks_storage.write(db):
            db.execute("UPDATE goal_outcomes SET state = 'stopped' WHERE goal_id = 'G-1'")
        test.assertNotIn("T-1", reported(viewer))
        test.assertEqual(indexed(viewer)["T-1"]["state"], "stopped")
        test.assertIsNone(indexed(viewer)["T-1"]["health_status"])


def replay_on_demand_goal_assessment(test, board, app, connect):
    owner, owner_id = board.login(app, "Avery")
    viewer, _ = board.login(app, "Blake")
    anonymous = app.test_client()
    created, before_due = "2030-04-01T15:00:00Z", "2030-04-01T15:15:00Z"
    first_due, after_review, later_due = "2030-04-01T16:00:00Z", "2030-04-01T17:00:00Z", "2030-04-02T16:00:00Z"
    first = {"status": "at_risk", "reason": "One check is still running.", "next_action": "Read the checker output."}
    later = {"status": "on_track", "reason": "The checks passed.", "next_action": "Verify the next result."}
    source = "https://evidence.test/assessment"
    params = {"ticket": "T-1", "assessment": first, "url": source, "label": "Checker output"}

    def write(reader, data, **kwargs):
        return board.action(reader, "save-goal-assessment", data, **kwargs)

    def outcome():
        return board.action(owner, "goal-outcome", query_string={"ticket": "T-1"})

    def reviews():
        return board.action(owner, "goal-reviews", query_string={"ticket": "T-1"})["items"]

    def schedule_and_history():
        with closing(connect()) as db, tasks_storage.read(db):
            return [
                [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY 1, 2")]
                for table in ("task_goals", "goal_outcomes", "goal_outcome_schedules", "goal_outcome_runs")
            ]

    def reports(reader, **scope):
        rows = board.call(reader, "/api/v1/reports", query_string={
            **scope, "view": "all", "summary": "true",
        }).json["items"]
        return {goal["ticket"]: goal for row in rows for goal in row["goals"]}

    def projections():
        activity = board.call(viewer, "/api/v1/reports/goal-activity", query_string={"scope": "all"}).json["items"]
        return (
            board.call(viewer, "/api/v1/tasks/T-1/goal").json,
            next(row for row in activity if row["key"] == "T-1"),
            reports(viewer, scope="all")["T-1"],
        )

    with patch("tasks_core.timestamp", return_value=created):
        with closing(connect()) as db, tasks_storage.write(db):
            projects.register(db, "LAB", "Restricted assessment fixture", owner_id)
            ring1.mark_private(db, "LAB", [owner_id])
            goals.create_goal_ticket(db, "T", owner_id, "original", "Check the trial", "2030-04-02", "[]")
            goals.create_goal_ticket(db, "LAB", owner_id, "standing", "Restricted Goal", None, "[]")
        board.action(owner, "set-goal-review-time", {"id": "T-1", "time": "09:00"})
        board.action(owner, "create-task", {"title": "Ordinary work", "step": "Verify the report."})

    with patch("tasks_core.timestamp", return_value=before_due):
        before = outcome()
        test.assertIsNone(before["latest_review"])
        test.assertFalse(any(run["action"] == "review" for run in before["runs"]))
        snapshots = schedule_and_history()
        write(viewer, params, status=403)
        write(viewer, {**params, "ticket": "LAB-1"}, status=404)
        write(anonymous, params, status=401)
        write(owner, {**params, "ticket": "T-2"}, status=404)
        write(owner, {**params, "assessment": {**first, "status": "overdue"}}, status=400)
        write(owner, {**params, "assessment": {**first, "next_action": " "}}, status=400)
        write(owner, {**params, "url": "file:///tmp/checker-output"}, status=400)
        from_api = write(owner, params)
        code, output, errors = board.shared_cli(
            owner, "save-goal-assessment", "--ticket", "T-1", "--assessment",
            first["status"], first["reason"], first["next_action"], "--link", params["label"], source,
        )
        test.assertEqual((code, errors), (0, ""))
        saved = json.loads(output)
        test.assertEqual(from_api, saved)
        test.assertEqual(schedule_and_history(), snapshots)
        event_id = saved["event_id"]
        expected = {**first, "at": before_due, "event_id": event_id, "source": "on_demand"}
        test.assertEqual({field: saved[field] for field in expected}, expected)
        test.assertEqual(saved["goal_id"], "T-1")
        test.assertTrue(saved["url"].endswith(f"/#event-{event_id}-log"))
        for projected in projections():
            test.assertEqual((projected["health_status"], projected["assessment"]), ("at_risk", expected))
            test.assertIsNone(projected.get("latest_review"))
        detail = outcome()
        test.assertEqual((detail["schedules"], detail["runs"], detail["latest_review"]),
                         (before["schedules"], before["runs"], None))
        test.assertEqual(reviews(), [])
        event = board.call(viewer, f"/api/v1/activity/{event_id}").json
        test.assertEqual((event["actor"], event["action"], event["links"][0]["url"]), (owner_id, "log", source))
        test.assertNotIn(event_id, [row["event_id"] for row in board.call(
            viewer, "/api/v1/reports/goal-activity", query_string={"scope": "all", "include_recent": "true"},
        ).json["recent_activity"]])
        private = write(owner, {**params, "ticket": "LAB-1"})
        board.call(viewer, f"/api/v1/activity/{private['event_id']}", status=404)
        public_rows = board.call(anonymous, "/api/v1/reports/goal-activity", query_string={"scope": "all"}).json["items"]
        test.assertEqual({row["key"]: row["assessment"] for row in public_rows}, {"T-1": expected})

    with patch("tasks_core.timestamp", return_value=first_due):
        first_review = board.action(owner, "complete-goal-occurrence", {
            "id": "T-1", "occurrence_key": "review:T-1:2030-04-01", "note": "First scheduled Review.",
            "assessment": later,
        })
        test.assertEqual(outcome()["assessment"]["event_id"], first_review["event_id"])
        with closing(connect()) as db, tasks_storage.write(db):
            outcomes.migrate(db, "T", outcomes.migration_plan(db, "T")["digest"])

    with patch("tasks_core.timestamp", return_value=after_review):
        materialized = outcome()["goal_id"]
        alias = {key: value for key, value in params.items() if key != "ticket"}
        alias["goal_id"] = materialized
        test.assertEqual(write(owner, alias)["event_id"], event_id)
        prior_reviews = reviews()
        before = outcome()
        snapshots = schedule_and_history()
        recorded = write(owner, {**alias, "request_key": "next-check"})
        test.assertEqual(write(owner, {**params, "request_key": "next-check"}), recorded)
        write(owner, {**params, "request_key": "next-check", "assessment": later}, status=409)
        test.assertEqual(schedule_and_history(), snapshots)
        test.assertEqual(reviews(), prior_reviews)
        current = outcome()
        for field in ("schedules", "runs", "latest_review"):
            test.assertEqual(current[field], before[field])
        listed = board.call(viewer, "/api/v1/goals", query_string={"project": "T"}).json["items"]
        only_goal = next(row for row in listed if row["goal_id"] == materialized)
        for projected in (*projections(), only_goal, reports(viewer, project="T")["T-1"]):
            test.assertEqual(projected["assessment"]["event_id"], recorded["event_id"])
            last_review = projected["latest_review"]
            test.assertEqual((last_review["event_id"], last_review["at"]), (first_review["event_id"], first_due))
        test.assertEqual(reports(anonymous, scope="all")["T-1"], reports(viewer, project="T")["T-1"])
        test.assertNotIn("LAB-1", reports(viewer, scope="all"))

    with patch("tasks_core.timestamp", return_value=later_due):
        later_review = board.action(owner, "complete-goal-occurrence", {
            "id": "T-1", "occurrence_key": "review:T-1:2030-04-02", "note": "Later scheduled Review.",
            "assessment": later,
        })
        test.assertEqual(write(owner, {**params, "request_key": "next-check"}), recorded)
        for projected in projections():
            test.assertEqual(projected["assessment"], {
                **later, "at": later_due, "event_id": later_review["event_id"],
            })
        test.assertEqual([row["result"]["event_id"] for row in reviews() if row["result"]],
                         [later_review["event_id"], first_review["event_id"]])
    with patch("tasks_core.timestamp", return_value="2030-04-03T07:00:00Z"):
        fresh = write(owner, {**params, "assessment": later})
        for projected in projections():
            test.assertEqual(projected["health_status"], "overdue")
            test.assertEqual(projected["assessment"]["event_id"], fresh["event_id"])
            test.assertEqual(projected["latest_review"]["event_id"], later_review["event_id"])
        with closing(connect()) as db, tasks_storage.write(db):
            deletions.delete(db, fresh["event_id"], owner_id, ledger.timestamp())
        for scope in ({"project": "T"}, {"scope": "all"}):
            listed = board.call(viewer, "/api/v1/goals", query_string=scope).json["items"]
            row = next(row for row in listed if row["ticket"] == "T-1")
            summary = reports(viewer, **scope)["T-1"]
            for item in (row, summary, *projections()):
                test.assertEqual(item["assessment"], {
                    "status": "on_track", "reason": "", "next_action": "", "source": "on_demand",
                    "at": ledger.timestamp(), "event_id": fresh["event_id"],
                })
                test.assertEqual(item["latest_review"]["event_id"], later_review["event_id"])
        board.action(owner, "close-task", {"id": "T-1", "reason": "Stop the Goal."})
        write(owner, params, status=409)


def replay_original_goal_list(test, board, app, connect):
    owner, owner_id = board.login(app, "Avery")
    reader, reader_id = board.login(app, "Blake")
    created = "2030-04-01T16:00:00Z"
    reviewed, latest_at = "2030-04-01T17:00:00Z", "2030-04-02T17:00:00Z"
    review_note = "Rechecked the original Goal without changing the assessment."
    assessment = {"status": "at_risk", "reason": "One requirement remains.", "next_action": "Check the final receipt."}
    with patch("tasks_core.timestamp", return_value=created):
        with closing(connect()) as db, tasks_storage.write(db):
            projects.register(db, "LAB", "Restricted historical Goals", owner_id)
            ring1.mark_private(db, "LAB", [owner_id])
            for project, title in (("T", "Historical open Goal"), ("LAB", "Restricted historical Goal")):
                goals.create_goal_ticket(db, project, owner_id, "original", title, "2030-04-05", "[]")
        for ticket in ("T-1", "LAB-1"):
            board.action(owner, "set-goal-review-time", {"id": ticket, "time": "09:00"})
            board.action(owner, "set-goal-exploration", {
                "id": ticket, "keep_exploring": True, "stopping_criterion": "Stop when the last receipt is verified.",
            })
    with patch("tasks_core.timestamp", return_value=reviewed):
        first = board.action(owner, "complete-goal-occurrence", {
            "id": "T-1", "occurrence_key": "review:T-1:2030-04-01",
            "note": "The original Goal is at risk.", "assessment": assessment,
        })
    with patch("tasks_core.timestamp", return_value=latest_at):
        latest = board.action(owner, "complete-goal-occurrence", {
            "id": "T-1", "occurrence_key": "review:T-1:2030-04-02", "note": review_note, "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        })
        board.action(owner, "complete-goal-occurrence", {
            "id": "LAB-1", "occurrence_key": "review:LAB-1:2030-04-02", "note": "A restricted Review.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        })

    def activity(viewer, **scope):
        path = "/api/v1/reports/goal-activity"
        return {goal["key"]: goal for goal in board.call(viewer, path, query_string=scope).json["items"]}

    with patch("tasks_core.timestamp", return_value=latest_at):
        listed, = board.call(reader, "/api/v1/goals").json["items"]
        test.assertEqual((listed["goal_id"], listed["ticket"]), ("T-1", "T-1"))
        row = activity(reader, project="T")["T-1"]
        test.assertEqual(row, activity(reader, scope="all")["T-1"])
        test.assertEqual(row, activity(reader, project="T", owner=owner_id)["T-1"])
        test.assertEqual(activity(reader, project="T", owner=reader_id), {})
        test.assertEqual((row["state"], row["health_status"], row["idle_advance"]),
                         ("open", "at_risk", {"enabled": True}))
        test.assertEqual(row["assessment"], {**assessment, "at": reviewed, "event_id": first["event_id"]})
        test.assertEqual(row["latest_review"], {
            "event_id": latest["event_id"], "at": latest_at, "note": review_note,
            "url": f"{service_fixtures.ORIGIN}{service_fixtures.BASE}/#event-{latest['event_id']}-log",
        })
        detail = board.call(reader, "/api/v1/tasks/T-1").json["goal_health"]
        test.assertEqual(detail["assessment"], row["assessment"])
        test.assertEqual(detail["latest_review"]["event_id"], latest["event_id"])
        test.assertEqual(listed["assessment"], detail["assessment"])
        test.assertEqual(listed["latest_review"]["event_id"], latest["event_id"])
        anonymous = app.test_client()
        public_listed, = board.call(anonymous, "/api/v1/goals").json["items"]
        test.assertEqual(public_listed["latest_review"], listed["latest_review"])
        public = activity(anonymous, scope="all")["T-1"]
        test.assertEqual(public["health_status"], row["health_status"])
        test.assertEqual(public["assessment"], row["assessment"])
        test.assertEqual(public["latest_review"], row["latest_review"])
        test.assertIn("LAB-1", activity(owner, scope="all"))
        test.assertNotIn("LAB-1", activity(reader, scope="all"))
        test.assertNotIn("LAB-1", activity(anonymous, scope="all"))
        summaries = board.call(anonymous, "/api/v1/reports", query_string={
            "project": "T", "view": "all", "summary": "true",
        }).json["items"]
        summary, = [goal for entry in summaries for goal in entry["goals"] if goal["ticket"] == "T-1"]
        test.assertEqual(summary["health_status"], public["health_status"])
    return reader, latest_at, row["latest_review"]


def set_up_board(test):
    board = service_fixtures.TasksServiceTest(postgres_dsn=test.postgres_dsn)
    test.addCleanup(board.doCleanups)
    board.setUp()
    return board


class GoalDetailEvidenceTest(TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.board = set_up_board(self)

    def test_historical_goal_list_shares_health_and_preserves_exact_review_scope(self):
        board = self.board
        replay_original_goal_list(self, board, board.app(portal_reader=True), board.connect)

    def test_signed_on_demand_goal_assessment(self):
        board = self.board
        replay_on_demand_goal_assessment(self, board, board.app(portal_reader=True), board.connect)

    def test_signed_goal_review_assessment(self):
        board = self.board
        replay_goal_review_assessments(self, board, board.app(portal_reader=True), board.connect)

    def test_signed_pending_done_requires_an_overdue_goal_without_a_completed_review(self):
        board = self.board
        app = board.app(portal_reader=True)
        owner, owner_id = board.login(app, "Avery")
        viewer, viewer_id = board.login(app, "Blake")
        anonymous = app.test_client()
        created = "2030-04-01T16:00:00Z"
        first_overdue = "2030-04-03T07:00:00Z"
        assessment = {"status": "on_track", "reason": "The report is ready.", "next_action": "Check the report."}
        with patch("tasks_core.timestamp", return_value=created):
            board.call(owner, "/api/v1/profile/goal", method="PATCH", json={"goal": {
                "summary": "Check the report", "deadline": "2030-04-02",
                "keep_exploring": True, "stopping_criterion": "Review the report.",
            }})
            board.action(owner, "save-goal", {"kind": "standing", "summary": "Undated Goal"})
            board.action(owner, "complete-goal-occurrence", {
                "id": "T-1", "occurrence_key": "explore:T-1:2030-04-01", "note": "Explored the report.",
            })
            board.action(owner, "save-goal-assessment", {
                "ticket": "T-1", "assessment": assessment, "url": "https://example.test/report",
            })
            board.call(owner, "/api/v1/goals/G-1/schedules", method="POST", json={
                "action": "review", "state": "active", "cadence": "interval", "time_zone": "UTC",
                "cadence_hours": 1, "anchor_at": first_overdue,
            })
            with closing(board.connect()) as db, tasks_storage.write(db):
                goals.create_goal_ticket(db, "T", viewer_id, "original", "Legacy Goal", "2030-04-02", "[]")
                projects.register(db, "LAB", "Restricted anchor", owner_id)
                ring1.mark_private(db, "LAB", [owner_id])
                creation = db.execute("SELECT creation_event_id FROM goal_outcomes WHERE goal_id = 'G-1'").fetchone()[0]
                for goal_id, anchor in (("G-3", creation), ("G-4", None)):
                    db.execute("""
                        INSERT INTO goal_outcomes (goal_id, project, owner, author, creation_event_id, title, state, deadline)
                        VALUES (?, 'T', ?, ?, ?, 'Historical Goal', 'open', '2030-04-02')
                    """, (goal_id, owner_id, owner_id, anchor))
            board.action(viewer, "set-goal-review-time", {"id": "T-3", "time": "09:00"})

        def reports(reader):
            rows = board.call(reader, "/api/v1/reports", query_string={
                "project": "T", "view": "all", "summary": "true",
            }).json["items"]
            return {goal["ticket"] or goal["goal_id"]: goal["health_status"] for row in rows for goal in row["goals"]}

        def listed(reader):
            return {row["goal_id"]: row["health_status"] for row in board.call(reader, "/api/v1/goals").json["items"]}

        def signed_projections():
            return (
                board.call(viewer, "/api/v1/goals/G-1").json["health_status"],
                board.call(viewer, "/api/v1/tasks/T-1/goal").json["health_status"],
                board.call(viewer, "/api/v1/tasks/T-1").json["goal_health"]["health_status"],
                listed(viewer)["G-1"],
                reports(viewer)["T-1"],
            )

        for at in ("2030-04-02T06:59:59Z", "2030-04-03T06:59:59Z"):
            with patch("tasks_core.timestamp", return_value=at):
                self.assertEqual(signed_projections(), ("on_track",) * 5)
        with patch("tasks_core.timestamp", return_value=first_overdue):
            self.assertEqual(signed_projections(), ("pending_done",) * 5)
            self.assertEqual(reports(viewer), {"T-1": "pending_done", "T-2": "unassessed", "T-3": "pending_done",
                                               "G-3": "pending_done", "G-4": "overdue"})
            self.assertEqual(reports(anonymous), reports(viewer))
            self.assertEqual(listed(viewer), {"G-1": "pending_done", "G-2": "unassessed",
                                              "G-3": "pending_done", "G-4": "overdue", "T-3": "pending_done"})
            self.assertEqual(listed(anonymous)["G-3"], "overdue")
            self.assertEqual(listed(anonymous)["T-3"], "overdue")
            self.assertEqual(board.call(viewer, "/api/v1/goals/G-3").json["health_status"], "pending_done")
            self.assertEqual(board.call(viewer, "/api/v1/goals/G-4").json["health_status"], "overdue")
            self.assertEqual(board.call(viewer, "/api/v1/tasks/T-3/goal").json["health_status"], "pending_done")
            activity = board.call(viewer, "/api/v1/reports/goal-activity", query_string={"project": "T"}).json["items"]
            self.assertEqual({row["key"]: row["health_status"] for row in activity},
                             {key: health for key, health in reports(viewer).items() if key.startswith("T-")})
            assignee_args = {"project": "T", "owner": owner_id}
            self.assertEqual(board.call(viewer, "/api/v1/assignee", query_string=assignee_args).json["goal"]["health_status"],
                             "pending_done")
            self.assertNotIn("health_status", board.call(anonymous, "/api/v1/assignee", query_string=assignee_args).json["goal"])
            work = board.call(owner, "/api/v1/notifications/work", query_string={"project": "T"}).json
            self.assertEqual({row["ticket"]: row["health_status"] for row in work["dated_goals"]}, {"T-1": "pending_done"})
            with closing(board.connect()) as db, tasks_storage.write(db):
                db.execute("""
                    INSERT INTO goal_outcome_runs (goal_id, key, action, due_at, missed_at)
                    VALUES ('G-1', 'earlier-missed-review', 'review', ?, ?)
                """, (created, first_overdue))
                [due] = outcomes.record_due(db, first_overdue, recorded_at=first_overdue, project="T")
            request = {"goal_id": "G-1", "key": due["key"]}
            board.action(owner, "start-goal-run", request)
            self.assertEqual(signed_projections(), ("pending_done",) * 5)
            board.action(owner, "complete-goal-run", {
                **request, "note": "Completed the first Review.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
            })
            # Historical manually entered typed completions can lack schedule
            # metadata and are intentionally absent from compact latest_review.
            with closing(board.connect()) as db, tasks_storage.write(db):
                db.execute("UPDATE goal_outcome_runs SET due_at = NULL, schedule_id = NULL WHERE key = ?", (due["key"],))
            self.assertEqual(signed_projections(), ("overdue",) * 5)
            self.assertIsNone(board.call(viewer, "/api/v1/goals/G-1").json["latest_review"])

        with patch("tasks_core.timestamp", return_value="2030-04-03T17:00:00Z"):
            board.action(viewer, "advance-task", {"id": "T-3", "transition": "start", "note": "Start the legacy Review."})
            board.action(viewer, "advance-task", {"id": "T-3", "transition": "park", "note": "Record its outcome."})
            self.assertEqual(reports(viewer)["T-3"], "overdue")
            self.assertEqual(board.call(viewer, "/api/v1/tasks/T-3/goal").json["health_status"], "overdue")
            board.action(viewer, "complete-goal-occurrence", {
                "id": "T-3", "occurrence_key": "review:T-3:2030-04-03", "note": "Completed the legacy Review.",
                "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
            })
            with closing(board.connect()) as db, tasks_storage.write(db):
                # Historical ownership changes preserve the signed receipt's actor.
                db.execute("UPDATE tasks SET dri = ? WHERE id = ?", (owner_id, projects.resolve(db, "T-3")))
            self.assertEqual(reports(viewer)["T-3"], "overdue")
            self.assertEqual(board.call(viewer, "/api/v1/tasks/T-3").json["goal_health"]["health_status"], "overdue")
            board.action(owner, "close-task", {"id": "T-1", "reason": "Finished reviewing."})
            self.assertIsNone(listed(viewer)["G-1"])
            with closing(board.connect()) as db, tasks_storage.write(db):
                db.execute("UPDATE tasks SET project_prefix = 'LAB' WHERE id = ?", (projects.resolve(db, "T-1"),))
            self.assertEqual(listed(viewer)["G-3"], "overdue")
            self.assertEqual(board.call(viewer, "/api/v1/goals/G-3").json["health_status"], "overdue")

    def test_public_goal_health_respects_the_report_roster(self):
        board = self.board
        app = board.app(portal_reader=True)
        owner, _ = board.login(app, "Avery")
        assessment = {"status": "at_risk", "reason": "Check the omitted roster owner.", "next_action": "Review again."}
        with patch("tasks_core.timestamp", return_value="2030-04-01T17:00:00Z"):
            board.action(owner, "save-goal", {"kind": "standing", "summary": "Roster check"})
            board.action(owner, "set-goal-review-time", {"id": "T-1", "time": "09:00"})
            receipt = board.action(owner, "complete-goal-occurrence", {
                "id": "T-1", "occurrence_key": "review:T-1:2030-04-01", "note": "Signed review.",
                "assessment": assessment,
            })
            with closing(board.connect()) as db, tasks_storage.write(db):
                outcomes.migrate(db, "T", outcomes.migration_plan(db, "T")["digest"])
        before, = board.call(app.test_client(), "/api/v1/goals").json["items"]
        self.assertEqual(before["health_status"], "at_risk")
        restricted = board.app(portal_reader=True, project_roster={})
        portal = restricted.test_client()
        after, = board.call(portal, "/api/v1/goals").json["items"]
        self.assertEqual(after["goal_id"], before["goal_id"])
        self.assertEqual((after["health_status"], after["assessment"]), (None, None))
        self.assertNotIn(assessment["reason"], json.dumps(after))
        detail = board.call(portal, "/api/v1/tasks/T-1/goal").json
        self.assertNotIn("reviews", detail)
        self.assertIsNone(detail.get("assessment"))
        for path in (f"/api/v1/goals/{before['goal_id']}/reviews", "/api/v1/tasks/T-1/goal/reviews"):
            board.call(portal, path, query_string={"event_id": receipt["event_id"]}, status=404)
        for scope in ({"project": "T"}, {"scope": "all"}):
            query = {**scope, "include_recent": "true"}
            recent = board.call(portal, "/api/v1/reports/goal-activity", query_string=query).json["recent_activity"]
            self.assertEqual(recent, [])
        for summary in ("false", "true"):
            report = board.call(portal, "/api/v1/reports", query_string={"view": "all", "summary": summary}).json
            self.assertEqual(report["items"], [])

    def test_signed_goal_activity_metadata(self):
        board = self.board
        replay_goal_activity_metadata(self, board, board.app(portal_reader=True), board.connect)

    def test_signed_native_goal_list_receipts(self):
        board = self.board
        replay_native_goal_list_receipts(self, board, board.app(portal_reader=True), board.connect)

    def test_signed_goal_detail_evidence(self):
        board = self.board
        replay_goal_detail_evidence(self, board, board.app(portal_reader=True), board.connect)

    def test_upgrading_prebinding_goals_keeps_missing_evidence_explicit(self):
        board = self.board
        app = board.app(portal_reader=True)
        owner, _ = board.login(app, "Avery")
        with patch("tasks_core.timestamp", return_value="2030-04-01T17:00:00Z"):
            board.action(owner, "save-goal", {
                "kind": "dated", "summary": "Previously migrated goal", "deadline": "2030-04-05",
            })
            board.action(owner, "close-task", {"id": "T-1", "reason": "There was an older ticket closure."})
        with closing(board.connect()) as db, tasks_storage.write(db):
            plan = outcomes.migration_plan(db, "T")
            outcomes.migrate(db, "T", plan["digest"])
            db.execute("ALTER TABLE goal_outcomes DROP COLUMN legacy_disposition_event_id")

        board.provider = service_fixtures.FixtureRaft()
        upgraded = board.app(portal_reader=True)
        reader, _ = board.login(upgraded, "Avery")
        before = board.call(reader, "/api/v1/goals/G-1").json
        self.assertEqual((before["state"], before["outcome"]), ("stopped", None))
        with closing(board.connect()) as db:
            result = outcomes.migration_receipt(db, "T", plan["digest"])
            self.assertFalse(result["changed"])
        self.assertEqual(board.call(reader, "/api/v1/goals/G-1").json, before)


def replay_native_review_start_window(test, board, app, connect):
    owner, _ = board.login(app, "Avery")
    setup_at = "2030-04-01T17:00:00Z"
    first_due = "2030-04-01T18:00:00Z"
    first_deadline = "2030-04-01T22:00:00Z"
    second_deadline = "2030-04-02T02:00:00Z"
    with patch("tasks_core.timestamp", return_value=setup_at):
        board.action(owner, "save-goal", {"kind": "standing", "summary": "Review the sample"})
        board.action(owner, "save-goal-schedule", {
            "goal_id": "G-1", "action": "review", "state": "active", "cadence": "interval",
            "time_zone": "UTC", "cadence_hours": 4, "anchor_at": first_due,
        })

    with closing(connect()) as db, tasks_storage.write(db):
        first, = outcomes.record_due(db, first_due, recorded_at=first_due, project="T")
        schedule_id, start_before = db.execute(
            "SELECT schedule_id, start_before FROM goal_outcome_runs WHERE key = ?", (first["key"],)
        ).fetchone()
        test.assertEqual(start_before, first_deadline)
        # A later schedule change must not extend an issued run’s saved window.
        db.execute("UPDATE goal_outcome_schedules SET cadence_hours = 8 WHERE schedule_id = ?", (schedule_id,))

    params = {"goal_id": "G-1", "key": first["key"]}
    with patch("tasks_core.timestamp", return_value=setup_at):
        board.action(owner, "start-goal-run", params, status=409)
    with patch("tasks_core.timestamp", return_value=first_deadline):
        board.action(owner, "start-goal-run", params, status=409)

    with closing(connect()) as db, tasks_storage.write(db):
        # Represent an already-issued run from before its start boundary was saved.
        db.execute("UPDATE goal_outcome_runs SET start_before = NULL WHERE key = ?", (first["key"],))
        db.execute("UPDATE goal_outcome_schedules SET cadence_hours = 4 WHERE schedule_id = ?", (schedule_id,))

    with patch("tasks_core.timestamp", return_value=first_deadline):
        code, output, error = board.shared_cli(owner, "start-goal-run", "G-1", first["key"])
        test.assertEqual((code, output), (1, ""))
        test.assertIn("outside its Start window", error)

    with closing(connect()) as db, tasks_storage.write(db):
        test.assertIsNone(db.execute(
            "SELECT started_event_id FROM goal_outcome_runs WHERE key = ?", (first["key"],)
        ).fetchone()[0])
        second, = outcomes.record_due(db, first_deadline, recorded_at=first_deadline, project="T")

    params = {"goal_id": "G-1", "key": second["key"]}
    with patch("tasks_core.timestamp", return_value="2030-04-02T01:59:59Z"):
        offered = board.action(owner, "my-next")
        run = offered["work"]["goal_run"]
        test.assertEqual((run["key"], run["action"]), (second["key"], "review"))
        test.assertFalse(run.get("includes_advance"))
        test.assertIn("search for an existing ticket for each actionable follow-up or fix", offered["next_step"])
        test.assertIn("--assessment STATUS REASON NEXT_ACTION", offered["next_step"])
        code, output, error = board.shared_cli(owner, "start-goal-run", "G-1", second["key"])
        test.assertEqual((code, error), (0, ""))
        started = json.loads(output)
    with patch("tasks_core.timestamp", return_value=second_deadline):
        test.assertEqual(board.action(owner, "start-goal-run", params), started)
        completed = board.action(owner, "complete-goal-run", {**params, "note": "Reviewed the sample.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path."})
        test.assertEqual(completed["completed_at"], second_deadline)
        test.assertEqual(board.action(owner, "start-goal-run", params), started)


def replay_operator_tick_before_review_boundary_migration(test, board, app, connect, run_tick):
    owner, _ = board.login(app, "Avery")
    due = "2030-04-01T18:00:00Z"
    deadline = "2030-04-01T22:00:00Z"
    with patch("tasks_core.timestamp", return_value="2030-04-01T17:00:00Z"):
        board.action(owner, "save-goal", {"kind": "standing", "summary": "Review the sample"})
        board.action(owner, "save-goal-schedule", {
            "goal_id": "G-1", "action": "review", "state": "active", "cadence": "interval",
            "time_zone": "UTC", "cadence_hours": 4, "anchor_at": due,
        })
    with closing(connect()) as db, tasks_storage.write(db):
        db.execute("ALTER TABLE goal_outcome_runs DROP COLUMN start_before")

    run, = run_tick(due)["goal_runs"]
    test.assertEqual(run["goal_id"], "G-1")
    test.assertNotIn("goal_runs", run_tick(due))
    with closing(connect()) as db:
        row, = db.execute("SELECT due_at, start_before FROM goal_outcome_runs WHERE key = ?",
                          (run["key"],)).fetchall()
    test.assertEqual(tuple(row), (due, deadline))


class TypedGoalInboxTest(TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.board = set_up_board(self)

    def test_signed_native_review_start_window(self):
        board = self.board
        replay_native_review_start_window(self, board, board.app(portal_reader=True), board.connect)

    def test_operator_tick_before_review_boundary_migration(self):
        board = self.board

        def run_tick(due):
            output, errors = StringIO(), StringIO()
            with board.operator_args() as args, redirect_stdout(output), redirect_stderr(errors):
                code = service_fixtures.tasks_main([*args, "recurring-tick", "--as-of", due])
            self.assertEqual(code, 0, errors.getvalue())
            return json.loads(output.getvalue())

        replay_operator_tick_before_review_boundary_migration(
            self, board, board.app(portal_reader=True), board.connect, run_tick,
        )

    def test_due_typed_run_leads_parked_prerequisite_review_on_all_signed_surfaces(self):
        board = self.board
        replay_typed_run_before_wait_review(self, board, board.app(portal_reader=True), board.connect)


class GoalMigrationCommandTest(TestCase):
    backend_matrix = True
    postgres_dsn = None

    def test_signed_goal_creation_and_exact_repair(self):
        board = set_up_board(self)
        with board.operator_args() as args:
            replay_signed_goal_creation_and_repair(self, board, board.app(portal_reader=True), board.connect, args)

    def test_migrated_goal_settings_reflect_their_legacy_controls(self):
        board = set_up_board(self)
        replay_migrated_goal_settings(self, board, board.app(portal_reader=True), board.connect)

    def test_review_set_after_migration_edits_via_its_original_ticket(self):
        board = set_up_board(self)
        replay_review_added_after_migration(self, board, board.app(portal_reader=True), board.connect)

    def test_read_only_preview_and_exact_apply_against_existing_ledger(self):
        board = set_up_board(self)
        with board.operator_args() as args:
            replay_goal_migration_cli(self, board, board.app(portal_reader=True), board.connect, args)

    def test_imports_verified_recurring_reviews_into_existing_goal_history(self):
        board = set_up_board(self)
        with board.operator_args() as args:
            replay_recurring_review_import(self, board, board.app(portal_reader=True), board.connect, args)

    def test_post_cutover_legacy_goal_occurrences_remain_in_goal_history(self):
        for interval in (False, True):
            with self.subTest(interval=interval):
                board = set_up_board(self)
                replay_post_cutover_legacy_goal_history(self, board, board.app(portal_reader=True),
                                                       board.connect, interval=interval)


class GoalOutcomeTest(TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.fixture = set_up_board(self)
        self.app = self.fixture.app(portal_reader=True)
        self.owner, self.owner_id = self.fixture.login(self.app, "Avery")
        self.peer, self.peer_id = self.fixture.login(self.app, "Blake")
        clock = patch("tasks_core.timestamp", return_value="2030-04-01T17:00:00Z")
        clock.start()
        self.addCleanup(clock.stop)

    def action(self, name, fields):
        return self.fixture.action(self.owner, name, fields)

    def test_reports_summary_shares_visible_goal_rows_and_review_evidence(self):
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            projects.register(db, "LAB", "Restricted Goal fixture", self.owner_id)
            ring1.mark_private(db, "LAB", [self.owner_id])
        with patch.object(outcomes, "materialize_created_goal"):
            standing = self.action("save-goal", {"kind": "standing", "summary": "Original standing Goal"})["ticket"]
        dated = self.action("save-goal", {
            "kind": "dated", "summary": "Saved dated Goal", "deadline": "2030-04-02",
        })["ticket"]
        historical = self.action("save-goal", {
            "kind": "dated", "summary": "Historical native Goal", "deadline": "2030-04-06",
        })["ticket"]
        private = self.action("save-goal", {
            "kind": "standing", "summary": "Restricted Goal title", "project": "LAB",
        })["ticket"]
        assessment = {"status": "on_track", "reason": "The public check passed.", "next_action": "Continue."}
        self.action("set-goal-review-time", {"id": standing, "time": "09:00"})
        review = self.action("complete-goal-occurrence", {
            "id": standing, "occurrence_key": f"review:{standing}:2030-04-01", "note": "The exact Review.",
            "assessment": assessment, "url": "https://evidence.test/review", "label": "Review evidence",
        })["event_id"]
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            db.execute("UPDATE tasks SET priority = 'high' WHERE id = ?", (projects.resolve(db, dated),))
            historical_task = projects.resolve(db, historical)
            db.execute("UPDATE goal_outcomes SET legacy_task_id = NULL WHERE legacy_task_id = ?", (historical_task,))
            db.execute("UPDATE task_goals SET retired = 1 WHERE task_id = ?", (historical_task,))
            db.execute("UPDATE events SET links = ? WHERE id = ?", (json.dumps([
                ["Review evidence", "https://evidence.test/review"], ["Local file", "file:///fixture/local-review"],
            ]), review))

        portal = self.app.test_client()
        path = "/api/v1/reports"
        params = {"summary": "true", "view": "all"}

        def rows(reader, **scope):
            result = self.fixture.call(reader, path, query_string={**params, **scope}).json
            return {goal["ticket"] or goal["goal_id"]: goal for person in result["items"] for goal in person["goals"]}

        with patch("tasks_core.timestamp", return_value="2030-04-03T17:00:00Z"):
            for scope in ({"project": "T"}, {"scope": "all"}):
                with self.subTest(scope=scope):
                    signed = rows(self.peer, **scope)
                    self.assertEqual(rows(portal, **scope), signed)
                    self.assertEqual(set(signed), {standing, dated, f"G-{historical_task}"})
                    self.assertEqual((signed[dated]["title"], signed[dated]["state"], signed[dated]["priority"],
                                      signed[dated]["deadline"], signed[dated]["health_status"]),
                                     ("Saved dated Goal", "open", "high", "2030-04-02", "pending_done"))
                    self.assertEqual((signed[standing]["title"], signed[standing]["deadline"],
                                      signed[standing]["health_status"]), ("Original standing Goal", None, "on_track"))
                    evidence = signed[standing]["latest_review"]
                    self.assertEqual((evidence["event_id"], evidence["note"]), (review, "The exact Review."))
                    self.assertTrue(evidence["url"].endswith(f"#event-{review}-log"))
                    self.assertEqual(evidence["links"], [
                        {"label": "Review evidence", "url": "https://evidence.test/review", "unavailable": False},
                        {"label": "Local file", "url": None, "unavailable": True},
                    ])
            self.assertIn(private, rows(self.owner, scope="all"))
            for reader in (portal, self.peer):
                self.fixture.call(reader, path, query_string={**params, "project": "LAB"}, status=404)
            self.fixture.call(portal, path, query_string={**params, "view": "watching"}, status=401)

            self.action("delete-activity", {"id": standing, "event": review})
            for reader in (portal, self.peer):
                row = rows(reader, project="T")[standing]
                self.assertIsNone(row.get("latest_review"))
                self.assertEqual((row["assessment"]["reason"], row["assessment"]["next_action"]), ("", ""))

    def trace_goal_reads(self, statements):
        if self.postgres_dsn:
            execute = tasks_storage.Postgres.execute

            def trace(db, statement, parameters=()):
                statements.append(statement)
                return execute(db, statement, parameters)

            return patch.object(tasks_storage.Postgres, "execute", trace)
        else:
            connect = sqlite3.connect

            def trace(*args, **kwargs):
                db = connect(*args, **kwargs)
                db.set_trace_callback(statements.append)
                return db

            return patch.object(sqlite3, "connect", trace)

    def test_reports_summary_batches_goal_schedule_reads(self):
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            projects.register(db, "LAB", "Another public project", self.owner_id)
        statements = []
        tracing = self.trace_goal_reads(statements)
        counts = {}
        portal = self.app.test_client()
        for prior, total in ((0, 2), (2, 12)):
            for number in range(prior + 1, total + 1):
                self.action("save-goal", {
                    "kind": "dated", "summary": f"Sample milestone {number}", "deadline": "2030-04-04",
                })
                self.action("set-goal-review-time", {"id": f"T-{number}", "time": "09:00"})
            for scope in ({"project": "T"}, {"scope": "all"}):
                for reader in (self.peer, portal):
                    statements.clear()
                    with tracing:
                        snapshot = self.fixture.call(reader, "/api/v1/reports", query_string={
                            **scope, "view": "all", "summary": "true",
                        }).json
                    rows = [goal for person in snapshot["items"] for goal in person["goals"]]
                    self.assertEqual(len(rows), total)
                    self.assertEqual({row["first_review_at"] for row in rows}, {"2030-04-01T16:00:00Z"})
                    key = reader, tuple(scope.items())
                    if total == 2:
                        counts[key] = len(statements)
                    else:
                        self.assertLessEqual(len(statements), counts[key] + 4)

    def test_summary_reads_daily_history_only_for_effective_schedules(self):
        def milestone(name):
            return self.action("save-goal", {
                "kind": "dated", "summary": name, "deadline": "2030-04-05",
            })["ticket"]

        missing = milestone("No schedule")
        migrated = milestone("Migrated daily Review")
        replaced = milestone("Replaced daily Review")
        for ticket in (migrated, replaced):
            self.action("set-goal-review-time", {"id": ticket, "time": "09:00"})
            self.action("complete-goal-occurrence", {
                "id": ticket, "occurrence_key": f"review:{ticket}:2030-04-01", "note": "Checked today.",
                "assessment": {"status": "on_track", "reason": "Passed.", "next_action": "Repeat."},
            })
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            for ticket in (migrated, replaced):
                goal = outcomes.read_for_ticket(db, projects.resolve(db, ticket), self.owner_id)
                outcomes.migrate_schedule(db, goal["goal_id"], {
                    "state": "active", "cadence": "daily", "time_zone": "America/Los_Angeles", "review_time": "09:00",
                })
        path = f"/api/v1/tasks/{migrated}/recurrence"
        self.fixture.call(self.owner, path, method="POST", json={"change": "pause"})
        self.action("save-goal-work-setup", {
            "ticket": replaced, "review": {"local_time": "20:00", "time_zone": "UTC"},
        })
        expected = {missing: None, migrated: None, replaced: "2030-04-01T20:00:00Z"}
        portal = self.app.test_client()

        def check(reads):
            for reader in (self.peer, portal):
                statements = []
                with self.trace_goal_reads(statements):
                    report = self.fixture.call(reader, "/api/v1/reports", query_string={
                        "project": "T", "view": "active", "summary": "true",
                    }).json
                history = "SELECT task_id AS id, action, state, at, note, links, context FROM events"
                self.assertEqual(sum(history in sql for sql in statements), reads)
                rows = {goal["ticket"]: goal for person in report["items"] for goal in person["goals"]}
                self.assertEqual({key: row["first_review_at"] for key, row in rows.items()}, expected)
                self.assertEqual(rows[migrated]["health_status"], "on_track")
                self.assertEqual(rows[replaced]["latest_review"]["note"], "Checked today.")

        check(0)
        # The unmigrated ticket still needs its separate first-Review lookup.
        with patch.object(outcomes, "materialize_created_goal"):
            original = milestone("Original ticket")
        self.action("set-goal-review-time", {"id": original, "time": "09:00"})
        expected[original] = "2030-04-01T16:00:00Z"
        check(1)
        self.fixture.call(self.owner, path, method="POST", json={"change": "resume"})
        expected[migrated] = "2030-04-02T16:00:00Z"
        check(2)

    def test_goal_list_batches_settings_and_work_without_changing_responses(self):
        portal = self.app.test_client()
        path = "/api/v1/goals"
        self.assertEqual(self.fixture.call(portal, path).json["items"], [])
        work = self.action("create-task", {"title": "Shared milestone work", "step": "Check progress."})
        ticket = work["receipt"].split()[0]
        self.action("advance-task", {"id": ticket, "transition": "start", "note": "Checking."})
        statements, counts = [], {}
        for number in range(1, 13):
            self.action("save-goal", {
                "kind": "dated", "summary": f"Milestone {number}", "deadline": "2030-04-04",
            })
            self.action("set-goal-review-time", {"id": f"T-{number + 1}", "time": "09:00"})
            if number % 2:
                self.action("change-goal-work", {"goal_id": f"G-{number + 1}", "ticket": ticket, "change": "link"})
            if number not in (2, 12):
                continue
            for scope in ({"project": "T"}, {"scope": "all"}):
                for reader in (self.peer, portal):
                    statements.clear()
                    with self.trace_goal_reads(statements):
                        actual = self.fixture.call(reader, path, query_string=scope).json
                    key = reader, tuple(scope.items())
                    if number == 2:
                        counts[key] = len(statements)
                    else:
                        self.assertLessEqual(len(statements), counts[key] + 2)
                    with patch.object(outcomes, "list_inputs", return_value={}):
                        expected = self.fixture.call(reader, path, query_string=scope).json
                    self.assertEqual(actual, expected)
                    self.assertEqual(len(actual["items"]), number)
                    self.assertEqual(sum(len(row["linked_work"]) for row in actual["items"]), number // 2)

    def test_goal_list_batches_historical_tickets_and_completed_outcomes(self):
        ticket = self.action("create-task", {"title": "Review work", "step": "Check results."})
        work = ticket["receipt"].split()[0]
        path = "/api/v1/goals"
        counts = {}
        portal = self.app.test_client()
        for number in range(1, 7):
            self.action("save-goal", {"kind": "dated", "summary": f"Done {number}", "deadline": "2030-04-05"})
            for transition in ("start", "done"):
                self.action("advance-task", {"id": f"T-{2 * number}", "transition": transition, "note": "Verified."})
            with closing(self.fixture.connect()) as db, tasks_storage.write(db):
                goals.create_goal_ticket(db, "T", self.owner_id, "original", f"Historical {number}",
                                         "2030-04-06", json.dumps([projects.resolve(db, work)]))
            if number not in (1, 6):
                continue
            for reader in (self.peer, portal):
                statements = []
                with self.trace_goal_reads(statements):
                    items = self.fixture.call(reader, path).json["items"]
                if number == 1:
                    counts[reader] = len(statements)
                else:
                    self.assertLessEqual(len(statements), counts[reader] + 2)
                self.assertEqual(len(items), 2 * number)
                for row in items[:number]:
                    self.assertEqual(row["state"], "completed")
                    self.assertEqual(row["lifecycle_evidence"]["at"], row["last_activity_at"])
                for row in items[number:]:
                    self.assertEqual(row["state"], "open")
                    self.assertEqual([item["ticket"] for item in row["linked_work"]], [work])
                    self.assertFalse(row["can_edit"])

    def migrate_goal(self):
        self.action("save-goal", {"kind": "standing", "summary": "Verify additive goal outcomes"})
        self.action("set-goal-review-time", {"id": "T-1", "time": "09:00"})
        exact = "review:T-1:2030-04-01"
        completed = self.action("complete-goal-occurrence", {
            "id": "T-1", "occurrence_key": exact, "note": "Check the signed fixture.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        })
        with closing(self.fixture.connect()) as db:
            changes = db.total_changes
            plan = outcomes.migration_plan(db, "T")
            self.assertEqual(plan, outcomes.migration_plan(db, "T"))
            self.assertEqual(db.total_changes, changes)
            self.assertEqual(plan["counts"]["goals"], 1)
            with tasks_storage.write(db):
                with self.assertRaisesRegex(ValueError, "inventory changed"):
                    outcomes.migrate(db, "T", "wrong digest")
                outcomes.migrate(db, "T", plan["digest"])
                changes = db.total_changes
                outcomes.migrate(db, "T", plan["digest"])
                self.assertEqual(db.total_changes, changes)
        return exact, completed["event_id"]

    def test_new_goal_view_keeps_legacy_alias_and_exact_signed_history(self):
        exact, event_id = self.migrate_goal()
        path = "/api/v1/goals/G-1"
        goal = self.fixture.call(self.owner, path).json
        self.assertEqual(goal["legacy_ticket"], "T-1")
        self.assertTrue(goal["can_edit"])
        self.assertFalse(self.fixture.call(self.peer, path).json["can_edit"])
        self.assertEqual(self.fixture.call(self.owner, "/api/v1/goals?project=T").json["items"][0]["goal_id"], "G-1")
        self.assertEqual(self.fixture.call(self.owner, "/api/v1/tasks/T-1").json["task"]["key"], "T-1")
        run, = goal["runs"]
        self.assertEqual((run["key"], run["completed_event_id"]), (exact, event_id))
        self.assertIsNone(run["delivered_at"])
        self.assertIsNone(run["started_at"])

    def test_delivered_interval_review_remains_in_history_after_the_next_slot(self):
        first = "2030-04-01T17:00:00Z"
        next_slot = "2030-04-01T18:00:00Z"
        first_key = f"review:T-1:{first}"
        next_key = f"review:T-1:{next_slot}"
        self.action("save-goal", {"kind": "standing", "summary": "Review the hourly sample"})
        path = "/api/v1/tasks/T-1"
        self.fixture.call(self.owner, path + "/recurrence", method="POST", json={
            "change": "enable", "cadence_hours": 1, "next_at": first,
        })
        completed = {"id": "T-1", "note": "Record the current Review.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path."}

        def reviews(client=self.owner, **query):
            return self.fixture.action(client, "goal-reviews", query_string={"ticket": "T-1", **query})

        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            for recipient, key, acceptance in (
                (self.owner_id, first_key, "accepted"),
                (self.owner_id, "review:T-1:2030-03-31T17:00:00Z", "unknown"),
                (self.owner_id, "review:T-1:2030-03-31", "accepted"),
                (self.peer_id, "review:T-1:2030-03-31T18:00:00Z", "accepted"),
            ):
                wake_receipts.record_in_transaction(
                    db, recipient, key, 1, acceptance=acceptance, attempts=1,
                    first_attempt=1, retry_at=1, renewed=False, observed_at=first,
                )

        with patch("tasks_core.timestamp", return_value="2030-04-01T17:59:59Z"):
            self.assertEqual(reviews()["items"], [])
            offered = self.fixture.action(self.owner, "my-goal-occurrences")["items"]
            self.assertEqual([row["key"] for row in offered if row["kind"] == "review"], [first_key])

        with patch("tasks_core.timestamp", return_value=next_slot):
            offered = self.fixture.action(self.owner, "my-goal-occurrences")["items"]
            self.assertEqual([row["key"] for row in offered if row["kind"] == "review"], [next_key])
            self.fixture.action(self.owner, "complete-goal-occurrence", {
                **completed, "occurrence_key": first_key,
            }, status=409)
            missed, = reviews()["items"]
            self.assertEqual(
                (missed["key"], missed["due_at"], missed["state"], missed["app_accepted_at"]),
                (first_key, first, "missed", first),
            )
            for field in ("completed_at", "completed_event_id", "missed_at", "result"):
                self.assertIsNone(missed[field])
            self.assertEqual(reviews(self.peer)["items"], [missed])

            request = {**completed, "occurrence_key": next_key}
            receipt = self.action("complete-goal-occurrence", request)
            self.assertEqual(self.action("complete-goal-occurrence", request), receipt)
            page = reviews(limit=1)
            self.assertEqual([(row["key"], row["state"]) for row in page["items"]], [(next_key, "completed")])
            self.assertEqual(reviews(before=page["next_cursor"])["items"], [missed])
            self.fixture.call(self.owner, path + "/recurrence", method="POST", json={"change": "pause"})
            self.assertEqual(reviews(before=page["next_cursor"])["items"], [missed])
            guest = self.fixture.call(self.app.test_client(), path + "/goal").json
            self.assertNotIn(first_key, [row["key"] for row in guest["runs"]])

    def test_delivered_interval_review_history_survives_schedule_edits_before_successor_delivery(self):
        first = "2030-04-01T17:00:00Z"
        accepted = "2030-04-01T17:01:00Z"
        before_boundary = "2030-04-01T17:59:59Z"
        boundary = "2030-04-01T18:00:00Z"
        replacement = "2030-04-01T20:00:00Z"
        reanchor = {"change": "enable", "cadence_hours": 1, "next_at": replacement}

        cases = {
            "AB": ({"change": "pause"}, boundary, True),
            "AC": (reanchor, boundary, True),
            "AD": ({"change": "pause"}, before_boundary, False),
            "AE": (reanchor, before_boundary, False),
        }
        for project, (edit, edit_at, expected_missed) in cases.items():
            with self.subTest(edit=edit["change"], edit_at=edit_at):
                with closing(self.fixture.connect()) as db, tasks_storage.write(db):
                    projects.register(db, project, "Review fixture", self.owner_id)
                ticket = self.action("save-goal", {
                    "project": project, "kind": "standing", "summary": "Review the editable hourly sample",
                })["ticket"]
                recurrence = f"/api/v1/tasks/{ticket}/recurrence"
                key = f"review:{ticket}:{first}"

                def change(config):
                    self.fixture.call(self.owner, recurrence, method="POST", json=config)

                def reviews():
                    return self.fixture.action(self.owner, "goal-reviews", query_string={"ticket": ticket})["items"]

                def accept(at):
                    with closing(self.fixture.connect()) as db, tasks_storage.write(db):
                        wake_receipts.record_in_transaction(
                            db, self.owner_id, f"review:{ticket}:{at}", projects.resolve(db, ticket),
                            acceptance="accepted", attempts=1, first_attempt=1, retry_at=1,
                            renewed=False, observed_at=accepted if at == first else at,
                        )

                with patch("tasks_core.timestamp", return_value=first):
                    change({**reanchor, "next_at": first})
                accept(first)
                with patch("tasks_core.timestamp", return_value=edit_at):
                    before = reviews()
                    self.assertEqual([(row["key"], row["state"]) for row in before],
                                     [(key, "missed")] if expected_missed else [])
                    change(edit)
                    self.assertEqual(reviews(), before)
                    if before:
                        row, = before
                        self.assertEqual((row["due_at"], row["app_accepted_at"]), (first, accepted))
                        for field in ("completed_at", "completed_event_id", "missed_at", "result"):
                            self.assertIsNone(row[field])

                with patch("tasks_core.timestamp", return_value=replacement):
                    change(reanchor)
                    accept(replacement)
                    self.assertEqual(reviews(), before)

    def test_reopened_interval_review_becomes_missed_only_when_the_current_slot_advances(self):
        due = "2030-04-01T17:00:00Z"
        key = f"review:T-1:{due}"
        self.action("save-goal", {"kind": "standing", "summary": "Check the reopened hourly Review"})

        def enable(anchor, hours=1):
            self.fixture.call(self.owner, "/api/v1/tasks/T-1/recurrence", method="POST", json={
                "change": "enable", "cadence_hours": hours, "next_at": anchor,
            })

        def assert_review(current, missed):
            items = self.fixture.action(self.owner, "my-goal-occurrences")["items"]
            self.assertEqual([row["key"] for row in items if row["kind"] == "review"], [f"review:T-1:{current}"])
            rows = self.fixture.action(self.owner, "goal-reviews", query_string={"ticket": "T-1"})["items"]
            self.assertEqual([(row["key"], row["state"]) for row in rows], [(key, "missed")] if missed else [])

        with patch("tasks_core.timestamp", return_value=due):
            enable(due)
            with closing(self.fixture.connect()) as db, tasks_storage.write(db):
                wake_receipts.record_in_transaction(
                    db, self.owner_id, key, 1, acceptance="accepted", attempts=1,
                    first_attempt=1, retry_at=1, renewed=False, observed_at=due,
                )
        with patch("tasks_core.timestamp", return_value="2030-04-01T17:30:00Z"):
            enable("2030-04-01T20:00:00Z")
            enable(due)
            assert_review(due, False)
        with patch("tasks_core.timestamp", return_value="2030-04-01T18:00:00Z"):
            assert_review("2030-04-01T18:00:00Z", True)
            enable(due, hours=2)
            assert_review(due, False)
        with patch("tasks_core.timestamp", return_value="2030-04-01T19:00:00Z"):
            assert_review("2030-04-01T19:00:00Z", True)

    def test_interval_review_history_survives_ending_the_legacy_clock(self):
        due = "2030-04-01T17:00:00Z"
        accepted = "2030-04-01T17:59:58Z"
        boundary = "2030-04-01T18:00:00Z"
        early = "2030-04-01T17:59:59Z"
        later = "2030-04-01T20:00:00Z"
        cases = {
            "AB": ("close", boundary), "AC": ("setup", boundary), "AD": ("convert", boundary),
            "AE": ("close", early), "AF": ("setup", early), "AG": ("convert", early),
        }
        for project, (change, when) in cases.items():
            with self.subTest(change=change, when=when):
                with closing(self.fixture.connect()) as db, tasks_storage.write(db):
                    projects.register(db, project, "Clock lifecycle fixture", self.owner_id)
                with patch("tasks_core.timestamp", return_value=due):
                    ticket = self.action("save-goal", {
                        "project": project, "kind": "standing", "summary": "Verify Review history",
                    })["ticket"]
                    self.fixture.call(self.owner, f"/api/v1/tasks/{ticket}/recurrence", method="POST", json={
                        "change": "enable", "cadence_hours": 1, "next_at": due,
                    })
                    goal_id = self.fixture.action(self.owner, "goal-outcome", query_string={"ticket": ticket})["goal_id"]
                key = f"review:{ticket}:{due}"
                with closing(self.fixture.connect()) as db, tasks_storage.write(db):
                    wake_receipts.record_in_transaction(
                        db, self.owner_id, key, projects.resolve(db, ticket), acceptance="accepted",
                        attempts=1, first_attempt=1, retry_at=1, renewed=False, observed_at=accepted,
                    )

                def read_reviews():
                    return self.fixture.action(self.owner, "goal-reviews", query_string={"goal_id": goal_id})["items"]

                with patch("tasks_core.timestamp", return_value=when):
                    before = read_reviews()
                    self.assertEqual([(row["key"], row["state"]) for row in before],
                                     [(key, "missed")] if when == boundary else [])
                    if change == "close":
                        self.action("close-task", {"id": ticket, "reason": "Stop the hourly Goal."})
                    elif change == "setup":
                        self.action("save-goal-work-setup", {
                            "ticket": ticket, "advance_owner": "others", "advance_mode": None,
                            "review": {"local_time": "20:00", "time_zone": "UTC"},
                        })
                    else:
                        self.action("change-ticket-goal", {"ticket": ticket, "change": "disable"})
                    goal = self.fixture.action(self.owner, "goal-outcome", query_string={"goal_id": goal_id})
                    self.assertEqual(goal["state"], "open" if change == "setup" else "stopped")
                    self.assertEqual(read_reviews(), before)

                with patch("tasks_core.timestamp", return_value=later):
                    self.assertEqual(read_reviews(), before)
                    if before:
                        row, = before
                        self.assertEqual((row["due_at"], row["app_accepted_at"]), (due, accepted))
                        self.assertIsNone(row["completed_at"])
                        self.assertIsNone(row["missed_at"])

    def test_imported_milestone_completion_binds_exact_outcome_and_repairs_an_old_open_row(self):
        self.action("save-goal", {"kind": "dated", "summary": "First milestone", "deadline": "2030-04-05"})
        self.action("save-goal", {"kind": "dated", "summary": "Second milestone", "deadline": "2030-04-05"})
        self.action("set-goal-review-time", {"id": "T-1", "time": "09:00"})
        self.action("complete-goal-occurrence", {
            "id": "T-1", "occurrence_key": "review:T-1:2030-04-01", "note": "The saved Review.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        })
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            outcomes.migrate(db, "T", outcomes.migration_plan(db, "T")["digest"])

        path = "/api/v1/goals/G-1"
        before = self.fixture.call(self.peer, path).json
        self.action("advance-task", {"id": "T-1", "transition": "start", "note": "Run the final check."})
        self.action("advance-task", {"id": "T-1", "transition": "done", "note": "The final check passed."})
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            # A historical checkpoint must not be mistaken for the milestone's outcome.
            ledger.record(db, projects.resolve(db, "T-1"), "log", self.owner_id, "done",
                          "A later note stays unrelated.", None, [], {"checkpoint": True})
        activity = self.fixture.action(
            self.owner, "task-activity", query_string={"id": "T-1"},
        )
        done = next(event for event in activity["items"] if event["action"] == "done")
        completed = self.fixture.call(self.peer, path).json
        self.assertEqual((completed["state"], completed["outcome"]["event_id"]), ("completed", done["id"]))
        self.assertEqual((completed["runs"], completed["schedules"][0]["state"]),
                         (before["runs"], before["schedules"][0]["state"]))
        self.assertIsNone(completed["schedules"][0]["next_at"])

        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            db.execute("UPDATE goal_outcomes SET state = 'open', legacy_disposition_event_id = NULL WHERE goal_id = 'G-1'")
            self.assertEqual(outcomes.reconcile_legacy_milestones(db), 1)
            self.assertEqual(outcomes.reconcile_legacy_milestones(db), 0)
        self.assertEqual(self.fixture.call(self.peer, path).json, completed)
        self.assertEqual(self.fixture.call(self.peer, "/api/v1/goals/G-2").json["state"], "open")

    def test_goal_index_defaults_to_all_visible_projects_and_omits_private_profiles(self):
        self.migrate_goal()
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            projects.register(db, "OPS", "Visible fixture", self.owner_id)
            projects.register(db, "LAB", "Restricted fixture", self.owner_id)
            ring1.mark_private(db, "LAB", [self.owner_id])
        for project in ("OPS", "LAB"):
            self.action("save-goal", {"project": project, "kind": "standing", "summary": f"{project} goal fixture"})
            with closing(self.fixture.connect()) as db, tasks_storage.write(db):
                outcomes.migrate(db, project, outcomes.migration_plan(db, project)["digest"])
        self.action("set-profile", {"description": "A profile detail outside this display contract."})
        path = "/api/v1/goals"
        visible = self.fixture.call(self.peer, path).json
        self.assertIsNone(visible["project"])
        self.assertEqual([goal["project"] for goal in visible["items"]], ["OPS", "T"])
        self.assertEqual(self.fixture.call(self.peer, path, query_string={"scope": "all"}).json, visible)
        self.assertEqual(
            [goal["project"] for goal in self.fixture.call(self.owner, path).json["items"]],
            ["LAB", "OPS", "T"],
        )
        selected = self.fixture.call(self.peer, path, query_string={"project": "OPS"}).json
        self.assertEqual((selected["project"], len(selected["items"])), ("OPS", 1))
        profile = selected["items"][0]["owner_profile"]
        self.assertEqual(set(profile), {"name", "username", "kind", "avatar_url"})
        self.assertEqual((profile["name"], profile["kind"]), ("Avery", "agent"))
        self.assertNotIn(self.owner_id, profile.values())
        self.fixture.call(self.peer, path, query_string={"project": "LAB"}, status=404)
        self.fixture.call(self.peer, path, query_string={"project": "T", "scope": "all"}, status=400)
        hidden = next(goal for goal in self.fixture.call(self.owner, path).json["items"] if goal["project"] == "LAB")
        self.fixture.action(self.peer, "goal-outcome", query_string={"goal_id": hidden["goal_id"]}, status=404)
        anonymous = self.app.test_client()
        public = self.fixture.call(anonymous, path).json
        self.assertEqual([goal["project"] for goal in public["items"]], ["OPS", "T"])
        self.assertTrue(all(not goal["can_edit"] for goal in public["items"]))
        self.fixture.call(anonymous, path, query_string={"project": "LAB"}, status=404)
        self.fixture.call(anonymous, f"{path}/{hidden['goal_id']}", status=404)
        detail = self.fixture.call(anonymous, f"{path}/G-1").json
        self.assertEqual(detail["title"], "Verify additive goal outcomes")
        self.assertTrue(detail["runs"])
        self.assertFalse(detail["can_edit"])
        self.fixture.call(anonymous, f"{path}/G-1/schedules", method="POST", json={}, status=401)

    def test_signed_schedule_setup_keeps_permissions_and_pause_separate(self):
        self.migrate_goal()
        path = "/api/v1/goals/G-1/schedules"
        schedule = {"action": "review", "state": "active", "cadence": "daily",
                    "time_zone": "America/Los_Angeles", "local_time": "11:30"}
        self.fixture.call(self.peer, path, method="POST", json=schedule, status=403)
        created = self.fixture.call(self.owner, path, method="POST", json=schedule).json["goal"]
        legacy, native = created["schedules"]
        self.assertEqual(legacy["legacy_ticket"], "T-1")
        self.assertNotIn("legacy_ticket", native)
        self.assertEqual(native["next_at"], "2030-04-01T18:30:00Z")
        paused = self.fixture.call(self.owner, f"{path}/{native['schedule_id']}", method="PATCH",
                                   json={**schedule, "state": "paused"}).json["goal"]
        self.assertEqual(paused["schedules"], [legacy, {**native, "state": "paused", "next_at": None}])
        self.assertEqual(paused["state"], "open")

    def test_typed_schedule_save_matches_browser_storage_and_signed_cli(self):
        self.migrate_goal()
        operation = "save-goal-schedule"
        daily = {
            "goal_id": "G-1", "action": "review", "state": "active", "cadence": "daily",
            "time_zone": "America/Los_Angeles", "local_time": "11:30",
            "stop_after": "2030-04-03T11:30:00-07:00", "prompt": "Check the recorded sample.",
        }
        path = "/api/v1/goals/G-1/schedules"
        self.fixture.action(self.app.test_client(), operation, daily, status=401)
        self.fixture.action(self.peer, operation, daily, status=403)
        self.fixture.action(self.owner, operation, {**daily, "time_zone": "Invalid/Zone"}, status=400)
        self.fixture.action(self.owner, operation, {**daily, "cadence_hours": 1}, status=400)
        self.fixture.action(self.owner, operation, {**daily, "schedule_id": " "}, status=400)
        self.fixture.action(self.owner, operation, {**daily, "schedule_id": "S-unknown"}, status=404)
        self.fixture.action(self.owner, operation, {**daily, "schedule_id": "G-1-review"}, status=409)

        first = self.action(operation, daily)
        second = self.action(operation, {**daily, "request_key": "independent-review"})
        schedule_id = first["schedule_id"]
        self.assertNotEqual(schedule_id, second["schedule_id"])
        self.assertEqual((first["goal_id"], first["changed"]), ("G-1", True))
        self.assertEqual(first["schedule"]["stop_after"], "2030-04-03T18:30:00Z")
        self.assertEqual(first["schedule"]["next_at"], "2030-04-01T18:30:00Z")

        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            projects.set_owner(db, "T", self.peer_id, True)
        pause = (
            operation, "G-1", "--schedule-id", schedule_id, "--action", "review", "--state", "paused",
            "--cadence", "daily", "--time-zone", daily["time_zone"], "--local-time", daily["local_time"],
            "--stop-after", daily["stop_after"], "--prompt", daily["prompt"],
        )
        code, output, error = self.fixture.shared_cli(self.peer, *pause)
        self.assertEqual((code, error), (0, ""))
        paused = json.loads(output)
        self.assertEqual((paused["schedule_id"], paused["changed"]), (schedule_id, True))
        self.assertEqual(paused["schedule"], {**first["schedule"], "state": "paused", "next_at": None})
        code, output, error = self.fixture.shared_cli(self.peer, *pause)
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(json.loads(output), {**paused, "changed": False})
        self.assertEqual(self.fixture.call(self.owner, path + "/" + schedule_id, method="PATCH",
                                           json={**{key: value for key, value in daily.items() if key != "goal_id"},
                                                 "state": "paused"}).json["goal"]["schedules"],
                         self.fixture.action(self.peer, "goal-outcome", query_string={"goal_id": "G-1"})["schedules"])
        with closing(self.fixture.connect()) as db:
            self.assertEqual([row["actor"] for row in db.execute("""
                SELECT actor FROM audit_events WHERE operation = 'save-goal-schedule' ORDER BY id
            """)], [self.owner_id, self.owner_id, self.peer_id])

    def test_recurring_tick_records_due_missed_and_final_review_once(self):
        self.migrate_goal()
        self.fixture.call(self.owner, "/api/v1/goals/G-1/schedules", method="POST", json={
            "action": "advance", "state": "active", "cadence": "daily", "time_zone": "America/Los_Angeles",
            "local_time": "10:30", "stop_after": "2030-04-03T18:30:00Z",
        })
        first, cutoff = "2030-04-02T18:00:00Z", "2030-04-03T18:30:00Z"
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            self.assertEqual(len(outcomes.record_due(db, first, recorded_at=first, project="T")), 2)
            self.assertEqual(outcomes.record_due(db, first, recorded_at=first, project="T"), [])
            self.assertEqual(len(outcomes.record_due(db, cutoff, recorded_at=cutoff, project="T")), 2)
            self.assertEqual(outcomes.record_due(db, cutoff, recorded_at=cutoff, project="T"), [])
        goal = self.fixture.call(self.owner, "/api/v1/goals/G-1").json
        self.assertEqual(goal["state"], "open")
        final = goal["runs"][0]
        self.assertTrue(final["key"].startswith("final-review:"))
        self.assertEqual((final["action"], final["due_at"], final["missed_at"]), ("review", cutoff, None))
        self.assertEqual([run["missed_at"] for run in goal["runs"][1:4]], [cutoff, cutoff, first])

    def test_signed_goal_work_links_other_owners_without_editing_their_tickets(self):
        self.migrate_goal()
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            projects.register(db, "OPS", "Visible fixture", self.owner_id)
            projects.register(db, "LAB", "Restricted fixture", self.peer_id)
            ring1.mark_private(db, "LAB", [self.peer_id])

        def create(actor, title, project="T"):
            return self.fixture.action(actor, "create-task", {
                "title": title, "project": project, "step": "Verify the result.",
            })["receipt"].split()[0]

        def change(actor, ticket, operation="link", status=200):
            return self.fixture.action(actor, "change-goal-work", {
                "goal_id": "G-1", "ticket": ticket, "change": operation,
            }, status=status)

        own = create(self.owner, "Goal owner's ticket")
        peer = create(self.peer, "Other owner's ticket")
        cross_project = create(self.owner, "Other project's ticket", "OPS")
        hidden = create(self.peer, "Hidden fixture", "LAB")
        change(self.peer, own, status=403)
        change(self.owner, cross_project, status=409)
        change(self.owner, hidden, status=404)
        change(self.owner, "T-1", status=409)
        self.assertTrue(change(self.owner, peer)["changed"])
        self.assertFalse(change(self.owner, peer)["changed"])
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            projects.set_owner(db, "T", self.peer_id, True)
        self.assertTrue(change(self.peer, own)["changed"])
        self.fixture.action(self.peer, "advance-task", {
            "id": peer, "transition": "start", "note": "Verify linked progress.",
        })
        goal = self.fixture.action(self.owner, "goal-outcome", query_string={"goal_id": "G-1"})
        self.assertEqual({link["ticket"]: link["owner"] for link in goal["linked_work"]},
                         {own: self.owner_id, peer: self.peer_id})
        self.assertEqual({link["ticket"]: link["owner_profile"]["name"] for link in goal["linked_work"]},
                         {own: "Avery", peer: "Blake"})
        linked = next(link for link in goal["linked_work"] if link["ticket"] == peer)
        task = self.fixture.call(self.owner, f"/api/v1/tasks/{peer}").json["task"]
        self.assertEqual(linked["reported_progress"], {"id": task["event_id"], "at": task["at"]})
        path = "/api/v1/goals/G-1/work"
        unlinked = self.fixture.call(self.owner, path, method="POST", json={"ticket": peer, "change": "unlink"}).json
        self.assertTrue(unlinked["changed"])
        self.assertFalse(change(self.owner, peer, "unlink")["changed"])
        self.assertEqual(self.fixture.call(self.owner, f"/api/v1/tasks/{peer}").json["task"]["dri"], self.peer_id)
        with closing(self.fixture.connect()) as db:
            self.assertEqual([tuple(row) for row in db.execute("""
                SELECT actor, operation FROM audit_events WHERE record_type = 'goal_work' ORDER BY id
            """)], [(self.owner_id, "link-goal-work"), (self.peer_id, "link-goal-work"),
                    (self.owner_id, "unlink-goal-work")])

    def test_goal_cli_uses_signed_detail_reviews_and_work_links(self):
        _, completed = self.migrate_goal()
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            db.execute("""
                INSERT INTO goal_outcome_runs (goal_id, key, action, completed_at)
                VALUES ('G-1', 'legacy-review-without-evidence', 'review', '2030-04-02T17:00:00Z')
            """)
        ticket = self.fixture.action(self.peer, "create-task", {
            "title": "Check a signed Goal link", "step": "Read the result.",
        })["receipt"].split()[0]

        def cli(actor, *args):
            code, output, error = self.fixture.shared_cli(actor, *args)
            self.assertEqual((code, error), (0, ""))
            return json.loads(output)

        def native(name, **query):
            return self.fixture.action(self.peer, name, query_string={"goal_id": "G-1", **query})
        self.assertEqual(cli(self.peer, "goal-outcome", "G-1"), native("goal-outcome"))
        page = cli(self.peer, "goal-reviews", "G-1", "--limit", "1")
        self.assertEqual(page, native("goal-reviews", limit=1))
        cursor = page["next_cursor"]
        self.assertIsInstance(cursor, str)
        next_page = cli(self.peer, "goal-reviews", "G-1", "--limit", "1", "--before", cursor)
        self.assertEqual(next_page, native("goal-reviews", limit=1, before=cursor))
        self.assertEqual(next_page["items"][0]["completed_event_id"], completed)
        code, output, error = self.fixture.shared_cli(self.peer, "goal-reviews", "G-1", "--before", "invalid")
        self.assertEqual((code, output), (1, ""))
        self.assertIn("Provide a cursor returned by this goal's Review history.", error)
        code, output, error = self.fixture.shared_cli(self.peer, "change-goal-work", "G-1", "link", ticket)
        self.assertEqual((code, output), (1, ""))
        self.assertIn("Only the goal owner or project manager", error)
        self.assertEqual(native("goal-outcome")["linked_work"], [])
        for operation, linked in (("link", True), ("unlink", False)):
            changed = cli(self.owner, "change-goal-work", "G-1", operation, ticket)
            retry = self.action("change-goal-work", {"goal_id": "G-1", "ticket": ticket, "change": operation})
            self.assertEqual(changed, {**retry, "changed": True})
            self.assertEqual(cli(self.owner, "change-goal-work", "G-1", operation, ticket), retry)
            self.assertIs(changed["linked"], linked)
        self.assertEqual(self.fixture.call(self.peer, f"/api/v1/tasks/{ticket}").json["task"]["dri"], self.peer_id)

        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            projects.set_owner(db, "T", self.owner_id, True)
            projects.register(db, "OPS", "Move a fixture", self.owner_id)
        old_key = self.action("create-task", {
            "project": "OPS", "title": "Moved work", "step": "Check the alias.",
        })["receipt"].split()[0]
        moved = self.action("move-task", {"id": old_key, "project": "T"})["key"]
        result = cli(self.owner, "change-goal-work", "G-1", "link", old_key)
        self.assertEqual((result["ticket"], result["changed"], result["linked"]), (moved, True, True))
        result = cli(self.owner, "change-goal-work", "G-1", "unlink", old_key)
        self.assertEqual((result["ticket"], result["changed"], result["linked"]), (moved, True, False))

        offline = self.fixture.scratch / "unused-offline.sqlite3"
        for arguments in (
            ("goal-outcome", "G-1"), ("goal-reviews", "G-1"), ("change-goal-work", "G-1", "link", ticket),
        ):
            error = StringIO()
            with redirect_stderr(error), self.assertRaises(SystemExit) as failure:
                service_fixtures.tasks_main(["--db", str(offline), *arguments])
            self.assertEqual(failure.exception.code, 2)
            self.assertIn("require a running Taskboard server", error.getvalue())
        self.assertFalse(offline.exists())

    def test_goal_detail_reuses_current_wait_projection_and_reverse_links_respect_visibility(self):
        self.migrate_goal()

        def ticket(title):
            return self.fixture.action(self.peer, "create-task", {
                "title": title, "step": "Verify the result.",
            })["receipt"].split()[0]

        def advance(id_, transition, **fields):
            return self.fixture.action(self.peer, "advance-task", {
                "id": id_, "transition": transition, "note": "Verify the result.", **fields,
            })

        contributor, ready, blocker, unrelated = (
            ticket(title) for title in ("Waiting contributor", "Runnable contributor", "Prerequisite", "Unrelated wait")
        )
        for work in (contributor, unrelated):
            advance(work, "start")
            advance(work, "wait", blocked_by=blocker)
        for work in (contributor, ready):
            self.action("change-goal-work", {"goal_id": "G-1", "ticket": work, "change": "link"})

        path = "/api/v1/goals/G-1"
        goal = self.fixture.call(self.peer, path).json
        self.assertEqual({row["ticket"]: row["state"] for row in goal["linked_work"]},
                         {contributor: "waiting", ready: "ready"})
        edge, = goal["linked_work_dependencies"]
        existing = self.fixture.call(self.peer, "/api/v1/projects/T/dependency-edges").json["items"]
        self.assertEqual(edge, next(item for item in existing if item["source"]["key"] == contributor))
        self.assertEqual((edge["kind"], edge["target"]["key"]), ("ticket", blocker))

        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            projects.register(db, "LAB", "Private fixture", self.owner_id)
            ring1.mark_private(db, "LAB", [self.owner_id])
        self.action("save-goal", {"project": "LAB", "kind": "standing", "summary": "Restricted goal"})
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            outcomes.migrate(db, "LAB", outcomes.migration_plan(db, "LAB")["digest"])
            private_goal, = outcomes.listing(db, "LAB", self.owner_id)
            # Retained links can outlive changes to a project's visibility.
            outcomes.change_link(db, private_goal["goal_id"], projects.resolve(db, contributor), "link")

        reverse_path = f"/api/v1/tasks/{contributor}"
        links = self.fixture.call(self.peer, reverse_path).json["linked_goals"]
        self.assertEqual(links, [{"goal_id": "G-1", "ticket": "T-1", "project": "T", "title": goal["title"]}])
        self.assertEqual(self.fixture.call(self.app.test_client(), reverse_path).json["linked_goals"], links)
        self.fixture.call(self.peer, "/api/v1/goals/" + private_goal["goal_id"], status=404)

        advance(blocker, "start")
        advance(blocker, "done")
        resolved = self.fixture.call(self.peer, path).json
        self.assertEqual(resolved["linked_work_dependencies"], [])
        self.action("change-goal-work", {"goal_id": "G-1", "ticket": contributor, "change": "unlink"})
        self.assertNotIn("linked_goals", self.fixture.call(self.peer, reverse_path).json)

    def test_exact_typed_run_start_and_completion_are_signed_and_idempotent(self):
        legacy, legacy_event = self.migrate_goal()
        schedule_path = "/api/v1/goals/G-1/schedules"
        start_path = "/api/v1/goals/G-1/runs/start"
        first, second, third = ("2030-04-01T18:00:00Z", "2030-04-01T19:00:00Z", "2030-04-01T20:00:00Z")
        self.fixture.call(self.owner, schedule_path, method="POST", json={
            "action": "advance", "state": "active", "cadence": "interval", "time_zone": "UTC",
            "cadence_hours": 1, "anchor_at": first,
        })
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            run, = outcomes.record_due(db, first, recorded_at=first, project="T")
            projects.set_owner(db, "T", self.peer_id, True)
        params = {"goal_id": "G-1", "key": run["key"]}
        start_args = ("start-goal-run", "G-1", run["key"])
        complete_args = ("complete-goal-run", *start_args[1:], "Verified the first run.")
        done = {**params, "note": complete_args[-1], "details": "The checked samples agreed."}

        def signed_cli(actor, args, *, denial=None):
            code, output, error = self.fixture.shared_cli(actor, *args)
            if denial:
                self.assertEqual((code, output), (1, ""))
                self.assertIn(denial, error)
                return
            self.assertEqual((code, error), (0, ""))
            return json.loads(output)

        self.fixture.call(self.owner, start_path, method="POST", json={"key": run["key"]}, status=409)
        with patch("tasks_core.timestamp", return_value=first):
            self.fixture.action(self.peer, "start-goal-run", params, status=403)
            self.fixture.action(self.owner, "start-goal-run", {**params, "key": " " + run["key"]}, status=404)
            self.fixture.action(self.owner, "complete-goal-run", done, status=409)
            self.fixture.action(self.owner, "complete-goal-run", {**done, "key": legacy}, status=404)
            signed_cli(self.peer, start_args, denial="Only the goal owner can start or complete its runs.")
            signed_cli(self.owner, (*start_args[:2], " " + run["key"]), denial="HTTP 404")
            signed_cli(self.owner, complete_args, denial="Start this exact goal run before recording its outcome.")
            started = signed_cli(self.owner, start_args)
            browser = self.fixture.call(self.owner, start_path, method="POST", json={"key": run["key"]}).json
            self.assertEqual({field: started[field] for field in browser}, browser)
            self.assertEqual(self.action("start-goal-run", params), started)
            self.fixture.action(self.peer, "complete-goal-run", done, status=403)
            signed_cli(self.peer, complete_args, denial="Only the goal owner can start or complete its runs.")
        finished_at = "2030-04-01T18:05:00Z"
        with patch("tasks_core.timestamp", return_value=finished_at):
            completed = signed_cli(self.owner, (*complete_args, "--details", done["details"]))
            self.assertEqual(self.action("complete-goal-run", done), completed)
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            stale, = outcomes.record_due(db, second, recorded_at=second, project="T")
            latest, = outcomes.record_due(db, third, recorded_at=third, project="T")
        with patch("tasks_core.timestamp", return_value=third):
            self.fixture.action(self.owner, "start-goal-run", {**params, "key": stale["key"]}, status=409)
            signed_cli(self.owner, (*start_args[:2], stale["key"]), denial="This goal run is no longer actionable.")
            self.assertEqual(self.action("complete-goal-run", {**done, "note": "Retry only."}), completed)
        goal = self.fixture.action(self.owner, "goal-outcome", query_string={"goal_id": "G-1"})
        runs = {run["key"]: run for run in goal["runs"]}
        finished = runs[run["key"]]
        self.assertEqual((finished["started_at"], finished["completed_at"]), (first, finished_at))
        self.assertIsNone(finished["delivered_at"])
        self.assertIsNone(runs[latest["key"]]["started_at"])
        self.assertEqual(runs[legacy]["completed_event_id"], legacy_event)
        self.assertEqual((goal["state"], self.fixture.call(self.owner, "/api/v1/tasks/T-1").json["task"]["state"]),
                         ("open", "parked"))
        with closing(self.fixture.connect()) as db:
            events = db.execute("SELECT * FROM events WHERE id IN (?, ?) ORDER BY id",
                                (started["event_id"], completed["event_id"])).fetchall()
            self.assertEqual([(event["action"], event["actor"], event["task_id"]) for event in events],
                             [("log", self.owner_id, 1)] * 2)
            contexts = [json.loads(event["context"]) for event in events]
            self.assertEqual([context["goal_run"]["stage"] for context in contexts], ["start", "complete"])
            self.assertEqual(contexts[1]["activity_details"], done["details"])
            self.assertFalse(any("goal_occurrence" in context for context in contexts))

    def test_an_app_offer_cannot_start_after_its_schedule_stops(self):
        self.migrate_goal()
        due = "2030-04-01T18:00:00Z"
        second = "2030-04-01T19:00:00Z"
        path = "/api/v1/goals/G-1/schedules"
        setup = {"action": "advance", "state": "active", "cadence": "interval", "time_zone": "UTC",
                 "cadence_hours": 1, "anchor_at": due}
        created = self.fixture.call(self.owner, path, method="POST", json=setup).json
        schedule = next(item for item in created["goal"]["schedules"] if item["action"] == "advance")

        def configure(state):
            return self.fixture.call(self.owner, f"{path}/{schedule['schedule_id']}", method="PATCH",
                                     json={**setup, "state": state})

        def issue(at):
            with closing(self.fixture.connect()) as db, tasks_storage.write(db):
                run, = outcomes.record_due(db, at, recorded_at=at, project="T")
                board = BoardQueries(db, service_fixtures.ORIGIN + service_fixtures.BASE, principal=self.owner_id)
                self.assertIn(run["key"], {item.key for item in inbox_wake_items(board, self.owner_id, project="T", wake_at=at)})
            return {"goal_id": "G-1", "key": run["key"]}

        with patch("tasks_core.timestamp", return_value=due):
            first = issue(due)
            configure("paused")
            self.fixture.action(self.owner, "start-goal-run", first, status=409)
            configure("active")
            started = self.action("start-goal-run", first)
            configure("paused")
            self.assertEqual(self.action("start-goal-run", first), started)
            self.action("complete-goal-run", {**first, "note": "Finish the run already started."})
            configure("active")
        with patch("tasks_core.timestamp", return_value=second):
            second_run = issue(second)
            configure("canceled")
            self.fixture.action(self.owner, "start-goal-run", second_run, status=409)
        goal = self.fixture.action(self.owner, "goal-outcome", query_string={"goal_id": "G-1"})
        canceled = next(run for run in goal["runs"] if run["key"] == second_run["key"])
        self.assertIsNone(canceled["started_event_id"])

    def test_private_typed_runs_follow_membership_and_existing_goal_wake_pause(self):
        project = "LAB"
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            projects.register(db, project, "Restricted fixture", self.owner_id)
            ring1.mark_private(db, project, [self.owner_id])
        self.action("save-goal", {"project": project, "kind": "standing", "summary": "Restricted goal work"})
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            plan = outcomes.migration_plan(db, project)
            item, = plan["items"]
            outcomes.migrate(db, project, plan["digest"])
        due = "2030-04-01T18:00:00Z"
        self.fixture.call(self.owner, f"/api/v1/goals/{item['goal_id']}/schedules", method="POST", json={
            "action": "advance", "state": "active", "cadence": "interval", "time_zone": "UTC",
            "cadence_hours": 1, "anchor_at": due,
        })
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            run, = outcomes.record_due(db, due, recorded_at=due, project=project)
        key = run["key"]

        def app_keys():
            with closing(self.fixture.connect()) as db, tasks_storage.read(db):
                board = BoardQueries(db, service_fixtures.ORIGIN + service_fixtures.BASE, principal=self.owner_id)
                return [work.key for work in inbox_wake_items(board, self.owner_id, project=None, wake_at=due)]

        def inbox():
            return self.fixture.action(self.owner, "my-next", query_string={"scope": "all"})

        with patch("tasks_core.timestamp", return_value=due):
            self.assertIn(key, app_keys())
            self.assertEqual([item["key"] for item in inbox()["goal_runs"]], [key])
            self.assertNotIn("goal_runs", self.fixture.action(self.peer, "my-next", query_string={"scope": "all"}))
            self.action("set-cue-pause", {
                "id": item["legacy_ticket"], "kind": "goal", "reason": "Check the existing work.",
                "until": "2030-04-01T19:00:00Z",
            })
            self.assertNotIn(key, app_keys())
            self.assertEqual([item["key"] for item in inbox()["goal_runs"]], [key])
            with closing(self.fixture.connect()) as db, tasks_storage.write(db):
                ring1.set_member(db, project, self.owner_id, False)
            self.assertNotIn("goal_runs", inbox())
            self.assertNotIn(key, app_keys())

    def final_review(self, goal_id, project):
        cutoff = "2030-04-01T18:00:00Z"
        self.fixture.call(self.owner, f"/api/v1/goals/{goal_id}/schedules", method="POST", json={
            "action": "advance", "state": "active", "cadence": "interval", "time_zone": "UTC",
            "cadence_hours": 1, "anchor_at": "2030-04-01T19:00:00Z", "stop_after": cutoff,
        })
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            run, = outcomes.record_due(db, cutoff, recorded_at=cutoff, project=project)
        self.assertTrue(run["key"].startswith("final-review:"))
        return cutoff, {"goal_id": goal_id, "key": run["key"]}

    def test_final_report_stop_binds_one_human_and_leaves_linked_work_untouched(self):
        legacy, legacy_event = self.migrate_goal()
        interval_due = "2030-04-01T17:00:00Z"
        interval_key = f"review:T-1:{interval_due}"
        self.fixture.call(self.owner, "/api/v1/tasks/T-1/recurrence", method="POST", json={
            "change": "enable", "cadence_hours": 1, "next_at": interval_due,
        })
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            wake_receipts.record_in_transaction(
                db, self.owner_id, interval_key, 1, acceptance="accepted", attempts=1,
                first_attempt=1, retry_at=1, renewed=False, observed_at=interval_due,
            )
        selected, selected_id = self.fixture.login(self.app, "Sam")
        other, other_id = self.fixture.login(self.app, "Quinn")
        work = self.fixture.action(self.peer, "create-task", {"title": "Linked work", "step": "Verify work."})
        ticket = work["receipt"].split()[0]
        self.action("change-goal-work", {"goal_id": "G-1", "ticket": ticket, "change": "link"})
        cutoff, params = self.final_review("G-1", "T")
        before = {ref: self.fixture.call(self.owner, f"/api/v1/tasks/{ref}").json["task"]
                  for ref in ("T-1", ticket)}
        request_action = "request-goal-final-decision"
        answer_path = "/api/v1/goals/G-1/runs/final-decision"
        with patch("tasks_core.timestamp", return_value=cutoff):
            self.fixture.action(self.owner, request_action, {
                **params, "completed_event_id": legacy_event, "recipient": selected_id,
            }, status=409)
            self.action("start-goal-run", params)
            report = self.action("complete-goal-run", {**params, "note": "Record the final measured outcome.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path."})
            proposal = {**params, "completed_event_id": report["event_id"], "recipient": selected_id}
            self.fixture.action(self.owner, request_action, {**proposal, "key": legacy}, status=404)
            self.fixture.action(self.owner, request_action, {**proposal, "completed_event_id": legacy_event}, status=409)
            self.fixture.action(self.peer, request_action, proposal, status=403)
            self.fixture.action(self.owner, request_action, {**proposal, "recipient": self.peer_id}, status=404)
            started = self.action(request_action, proposal)["final_report_decision"]
            self.assertEqual(self.action(request_action, proposal)["final_report_decision"], started)
            self.fixture.action(self.owner, request_action, {**proposal, "recipient": other_id}, status=409)
            self.assertEqual(started["choices"], ["Continue", "Stop"])
            self.assertEqual(started["report_event_id"], report["event_id"])
            self.assertFalse(started["can_answer"])
            selected_view = self.fixture.call(selected, "/api/v1/goals/G-1").json
            selected_run = next(row for row in selected_view["runs"] if row["key"] == params["key"])
            self.assertTrue(selected_run["final_report_decision"]["can_answer"])
            answered = {"key": params["key"], "request_id": started["requested_event_id"], "choice": "Stop"}
            self.fixture.call(other, answer_path, method="POST", json=answered, status=403)
            self.fixture.call(self.peer, answer_path, method="POST", json=answered, status=403)
            self.fixture.call(selected, answer_path, method="POST", json={**answered, "request_id": legacy_event},
                              status=409)
            result = self.fixture.call(selected, answer_path, method="POST", json=answered).json
            self.assertEqual(self.fixture.call(selected, answer_path, method="POST", json=answered).json, result)
            self.fixture.call(selected, answer_path, method="POST", json={**answered, "choice": "Continue"}, status=409)
            self.assertEqual(self.action(request_action, proposal)["final_report_decision"], result["final_report_decision"])
        goal = self.fixture.call(self.owner, "/api/v1/goals/G-1").json
        runs = {run["key"]: run for run in goal["runs"]}
        self.assertEqual(goal["state"], "stopped")
        self.assertEqual(runs[legacy]["completed_event_id"], legacy_event)
        self.assertEqual(runs[params["key"]]["completed_event_id"], report["event_id"])
        self.assertEqual(runs[params["key"]]["final_report_decision"]["choice"], "Stop")
        history = self.fixture.action(self.owner, "goal-reviews", query_string={"goal_id": "G-1"})["items"]
        elapsed = next(row for row in history if row["key"] == interval_key)
        self.assertEqual((elapsed["state"], elapsed["due_at"], elapsed["app_accepted_at"]),
                         ("missed", interval_due, interval_due))
        self.assertIsNone(elapsed["missed_at"])
        for ref, original in before.items():
            current = self.fixture.call(self.owner, f"/api/v1/tasks/{ref}").json["task"]
            self.assertEqual((current["state"], current["event_id"]), (original["state"], original["event_id"]))
        with closing(self.fixture.connect()) as db:
            receipts = db.execute(
                "SELECT actor, action FROM events WHERE id IN (?, ?) ORDER BY id",
                (started["requested_event_id"], result["final_report_decision"]["answered_event_id"]),
            ).fetchall()
            self.assertEqual([tuple(row) for row in receipts], [(self.owner_id, "log"), (selected_id, "log")])

    def test_private_final_report_rechecks_access_and_continue_keeps_cutoff_canceled(self):
        selected, selected_id = self.fixture.login(self.app, "Sam")
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            projects.register(db, "LAB", "Restricted fixture", self.owner_id)
            ring1.mark_private(db, "LAB", [self.owner_id])
        self.action("save-goal", {"project": "LAB", "kind": "standing", "summary": "Restricted final report"})
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            plan = outcomes.migration_plan(db, "LAB")
            item, = plan["items"]
            outcomes.migrate(db, "LAB", plan["digest"])
        goal_id = item["goal_id"]
        cutoff, params = self.final_review(goal_id, "LAB")
        path = f"/api/v1/goals/{goal_id}"
        with patch("tasks_core.timestamp", return_value=cutoff):
            self.action("start-goal-run", params)
            report = self.action("complete-goal-run", {**params, "note": "Record the private final report.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path."})
            proposal = {"key": params["key"], "completed_event_id": report["event_id"], "recipient": selected_id}
            self.fixture.call(self.owner, f"{path}/runs/final-report", method="POST", json=proposal, status=404)
            with closing(self.fixture.connect()) as db, tasks_storage.write(db):
                ring1.set_member(db, "LAB", selected_id, True)
            decision = self.fixture.call(self.owner, f"{path}/runs/final-report", method="POST", json=proposal).json[
                "final_report_decision"
            ]
            answer = {"key": params["key"], "request_id": decision["requested_event_id"], "choice": "Continue"}
            with closing(self.fixture.connect()) as db, tasks_storage.write(db):
                ring1.set_member(db, "LAB", selected_id, False)
            self.fixture.call(selected, f"{path}/runs/final-decision", method="POST", json=answer, status=404)
            with closing(self.fixture.connect()) as db, tasks_storage.write(db):
                ring1.set_member(db, "LAB", selected_id, True)
            result = self.fixture.call(selected, f"{path}/runs/final-decision", method="POST", json=answer).json
        goal = self.fixture.call(self.owner, path).json
        schedule, = goal["schedules"]
        self.assertEqual((goal["state"], schedule["state"], schedule["next_at"]), ("open", "canceled", None))
        self.assertEqual(result["final_report_decision"]["choice"], "Continue")
