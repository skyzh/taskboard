"""Replay one combined Advance and Review through the signed run lifecycle."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
import json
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

    def tick_both(at):
        rows = tick(at)
        test.assertEqual(len(rows), 2)
        return tuple(next(row for row in rows if row["key"].startswith(f"review:G-1:{schedule_id}:"))
                     for schedule_id in (standalone, combined))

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
    secondary, queued = tick_both(later_due)
    test.assertEqual(tick(later_due), [])
    later = {**schedule_ref, "key": queued["key"]}
    test.assertEqual({row["key"]: row["includes_advance"] for row in actionable(later_due)}, {
        key: True, secondary["key"]: True,
    })
    with patch("tasks_core.timestamp", return_value=later_due):
        board.action(owner, "start-goal-run", later, status=409)
        board.action(peer, "start-goal-run", params, status=403)
        started = board.action(owner, "start-goal-run", params)
        test.assertEqual(started["started_at"], later_due)

    third_due = "2030-04-02T02:00:00Z"
    _, third = tick_both(third_due)
    test.assertEqual(tick(third_due), [])
    test.assertEqual({row["key"]: row["includes_advance"] for row in actionable(third_due)}, {
        key: True, secondary["key"]: True,
    })
    completed_at = "2030-04-02T02:10:00Z"
    assessment = {"status": "on_track", "reason": "Advance and Review verified the sample.",
                  "next_action": "Review again at the next interval."}
    write = {**params, "note": "Advanced the goal and checked its health.", "assessment": assessment}
    with patch("tasks_core.timestamp", return_value=completed_at):
        board.action(owner, "complete-goal-run", {**params, "note": "Missing assessment."}, status=409)
        board.action(owner, "complete-goal-run", {**write, **later}, status=409)
        receipt = board.action(owner, "complete-goal-run", write)
        test.assertEqual(board.action(owner, "complete-goal-run", write), receipt)
        test.assertEqual(board.action(owner, "start-goal-run", params), started)
        detail = board.action(owner, "goal-outcome", query_string=schedule_ref)
        test.assertEqual(detail["assessment"]["event_id"], receipt["event_id"])
        test.assertEqual(detail["assessment"]["at"], completed_at)
        run, = (row for row in detail["runs"] if row["key"] == key and row["includes_advance"])
        test.assertEqual((run["key"], run["completed_event_id"]), (key, receipt["event_id"]))
        reviews = board.action(owner, "goal-reviews", query_string=schedule_ref)["items"]
        review, = (row for row in reviews if row["key"] == key and row["includes_advance"])
        test.assertEqual(review["result"]["event_id"], receipt["event_id"])
        test.assertEqual(review["result"]["assessment"], assessment)
    test.assertEqual(tick(completed_at), [])
    with closing(connect()) as db:
        delivery = outcomes.actionable_runs(db, owner_id, principal=owner_id, project="T",
                                            at=completed_at, delivery=True)
    test.assertEqual([row["key"] for row in delivery], [secondary["key"], queued["key"]])
    with patch("tasks_core.timestamp", return_value=completed_at):
        board.action(owner, "start-goal-run", later)
        second = board.action(owner, "complete-goal-run", {**write, **later})
        test.assertNotEqual(second["event_id"], receipt["event_id"])
        test.assertEqual(board.action(owner, "complete-goal-run", write), receipt)
    test.assertEqual([row["key"] for row in actionable(completed_at)], [secondary["key"], third["key"]])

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
        test.assertEqual(runs[third["key"]]["missed_at"], cutoff)


class CombinedGoalReviewTest(fixtures.BackendTestCase):
    def test_combined_review_stays_actionable_and_records_one_outcome(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        board.setUp()
        self.addCleanup(board.doCleanups)
        replay_combined_review(self, board, board.app(portal_reader=True),
                               board.connect)

    def test_simultaneous_review_schedules_have_distinct_idempotent_occurrences(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        board.setUp()
        self.addCleanup(board.doCleanups)
        app = board.app(portal_reader=True)
        owner, _ = board.login(app, "Avery")
        other = app.test_client()
        for cookie in owner._cookies.values():
            other.set_cookie(cookie.key, cookie.value, domain=cookie.domain, path=cookie.path)
        schedule = {
            "action": "review", "state": "active", "cadence": "daily",
            "time_zone": "America/Los_Angeles", "local_time": "09:00",
        }
        with patch("tasks_core.timestamp", return_value="2030-04-01T15:00:00Z"):
            ticket = board.action(owner, "save-goal", {
                "kind": "standing", "summary": "Advance and review the fictional outcome.",
                "initial_advance": "with_review",
            })["ticket"]
            create = {"ticket": ticket, **schedule}
            barrier = Barrier(2)

            def submit(client):
                barrier.wait(timeout=10)
                return board.action(client, "save-goal-schedule", create)

            with ThreadPoolExecutor(max_workers=2) as pool:
                first, retry = pool.map(submit, (owner, other))
            self.assertEqual(first["schedule_id"], retry["schedule_id"])
            self.assertEqual({first["changed"], retry["changed"]}, {True, False})
            recovered = board.action(owner, "save-goal-schedule", create)
            self.assertEqual(recovered["schedule_id"], first["schedule_id"])
            self.assertFalse(recovered["changed"])
            distinct = {**create, "request_key": "second-review"}
            second = board.action(owner, "save-goal-schedule", distinct)
            self.assertEqual(board.action(owner, "save-goal-schedule", distinct), {**second, "changed": False, "reused": True})
            board.action(owner, "save-goal-schedule", {**distinct, "local_time": "11:00"}, status=409)

        self.assertNotEqual(first["schedule_id"], second["schedule_id"])
        self.assertEqual(first["goal_id"], second["goal_id"])
        due = "2030-04-01T16:00:00Z"
        expected = {f"review:{item['goal_id']}:{item['schedule_id']}:{due}" for item in (first, second)}
        with closing(board.connect()) as db, tasks_storage.write(db):
            issued = outcomes.record_due(db, due, recorded_at=due, project="T")
            self.assertEqual(len(issued), 2)
            self.assertEqual({row["key"] for row in issued}, expected)
            self.assertEqual(outcomes.record_due(db, due, recorded_at=due, project="T"), [])

        with patch("tasks_core.timestamp", return_value=due):
            detail = board.action(owner, "goal-outcome", query_string={"ticket": ticket})
            self.assertEqual({run["key"]: run["includes_advance"] for run in detail["runs"]},
                             dict.fromkeys(expected, True))
