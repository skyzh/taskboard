"""Replay one combined Advance and Review through the signed run lifecycle."""

from contextlib import closing
import json
from unittest import TestCase
from unittest.mock import patch

import tasks_goal_outcomes as outcomes
import tasks_storage
import test_tasks_service as fixtures


def replay_combined_review(test, board, app, connect):
    owner, owner_id = board.login(app, "Avery")
    peer, _ = board.login(app, "Blake")
    setup_at = "2030-04-01T17:00:00Z"
    first_due = "2030-04-01T18:00:00Z"
    cutoff = "2030-04-02T09:00:00Z"
    schedule = {
        "goal_id": "G-1", "action": "review", "state": "active", "cadence": "interval",
        "time_zone": "UTC", "cadence_hours": 4,
    }
    with patch("tasks_core.timestamp", return_value=setup_at):
        board.action(owner, "save-goal", {"kind": "standing", "summary": "Check combined timed work."})
        standalone = board.action(owner, "save-goal-schedule", {
            **schedule, "anchor_at": "2030-04-01T17:30:00Z",
        })["schedule_id"]
        combined = board.action(owner, "save-goal-schedule", {
            **schedule, "anchor_at": first_due, "stop_after": cutoff,
        })["schedule_id"]

    def tick(at):
        with closing(connect()) as db, tasks_storage.write(db):
            return outcomes.record_due(db, at, recorded_at=at, project="T")

    def history():
        return board.action(owner, "goal-outcome", query_string=schedule_ref)["runs"]

    def actionable(at):
        with closing(connect()) as db:
            return outcomes.actionable_runs(db, owner_id, principal=owner_id, project="T", at=at)

    schedule_ref = {"goal_id": "G-1"}
    earlier, = tick("2030-04-01T17:30:00Z")
    with closing(connect()) as db, tasks_storage.write(db):
        # Start the operator on a previously existing run table.
        db.execute("ALTER TABLE goal_outcome_runs DROP COLUMN includes_advance")
        db.execute("INSERT INTO board_settings (key, value) VALUES (?, ?)", (
            "goal:G-1:work_setup",
            json.dumps({"advance_owner": "agent", "advance_mode": "with_review",
                        "review_schedule_id": combined, "advance_schedule_id": None}),
        ))
    first, = tick(first_due)
    key = first["key"]
    params = {**schedule_ref, "key": key}
    test.assertEqual(key, f"review:G-1:{combined}:{first_due}")
    test.assertEqual([(row["key"], row["includes_advance"]) for row in history()], [
        (key, True), (earlier["key"], False),
    ])
    test.assertEqual(tick(first_due), [])

    # The owner may be busy when the next scheduled slot arrives.
    later_due = "2030-04-01T22:00:00Z"
    ordinary, = tick(later_due)
    test.assertEqual({row["key"]: row["includes_advance"] for row in actionable(later_due)}, {
        key: True, ordinary["key"]: False,
    })
    with patch("tasks_core.timestamp", return_value=later_due):
        board.action(peer, "start-goal-run", params, status=403)
        started = board.action(owner, "start-goal-run", params)
        test.assertEqual(started["started_at"], later_due)

    third_due = "2030-04-02T02:00:00Z"
    ordinary, = tick(third_due)
    test.assertEqual({row["key"]: row["includes_advance"] for row in actionable(third_due)}, {
        key: True, ordinary["key"]: False,
    })
    completed_at = "2030-04-02T02:10:00Z"
    assessment = {"status": "on_track", "reason": "Advance and Review verified the sample.",
                  "next_action": "Review again at the next interval."}
    write = {**params, "note": "Advanced the goal and checked its health.", "assessment": assessment}
    with patch("tasks_core.timestamp", return_value=completed_at):
        board.action(owner, "complete-goal-run", {**params, "note": "Missing assessment."}, status=409)
        receipt = board.action(owner, "complete-goal-run", write)
        test.assertEqual(board.action(owner, "complete-goal-run", write), receipt)
        test.assertEqual(board.action(owner, "start-goal-run", params), started)
        detail = board.action(owner, "goal-outcome", query_string=schedule_ref)
        test.assertEqual(detail["assessment"]["event_id"], receipt["event_id"])
        test.assertEqual(detail["assessment"]["at"], completed_at)
        run, = (row for row in detail["runs"] if row["includes_advance"])
        test.assertEqual((run["key"], run["completed_event_id"]), (key, receipt["event_id"]))
        reviews = board.action(owner, "goal-reviews", query_string=schedule_ref)["items"]
        review, = (row for row in reviews if row["includes_advance"])
        test.assertEqual(review["result"]["event_id"], receipt["event_id"])
        test.assertEqual(review["result"]["assessment"], assessment)
    test.assertEqual(tick(completed_at), [])

    next_due = "2030-04-02T06:00:00Z"
    next_review, = (row for row in tick(next_due) if f":{combined}:" in row["key"])
    test.assertEqual(next_review["key"], f"review:G-1:{combined}:{next_due}")
    with patch("tasks_core.timestamp", return_value=cutoff):
        board.action(owner, "start-goal-run", {**schedule_ref, "key": next_review["key"]}, status=409)
        final, = tick(cutoff)
        test.assertEqual(final["key"], f"final-review:G-1:{combined}:{cutoff}")
        runs = {row["key"]: row for row in history()}
        test.assertIs(runs[final["key"]]["includes_advance"], False)
        test.assertEqual(runs[next_review["key"]]["missed_at"], cutoff)


class CombinedGoalReviewTest(TestCase):
    def test_combined_review_stays_actionable_and_records_one_outcome(self):
        board = fixtures.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        replay_combined_review(self, board, board.app(portal_reader=True),
                               lambda: tasks_storage.open_sqlite(board.database))
