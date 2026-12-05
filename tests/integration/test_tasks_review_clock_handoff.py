"""Verify signed handoff receipts and the legacy and native clocks together."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlsplit

import tasks_core as ledger
import tasks_goal_outcomes as outcomes
import tasks_projects as projects
import tasks_recurring as recurring
import tasks_storage as storage
import test_tasks_service as service

SETUP = "2030-04-01T03:00:00Z"
PERFORMED = "2030-04-01T04:00:00Z"
MISSED = "2030-04-01T08:00:00Z"
DUE = "2030-04-01T12:00:00Z"
HANDOFF = "2030-04-01T14:00:00Z"
NEXT = "2030-04-01T16:00:00Z"
ACTION = "handoff-review-clock"


def seed(board, app, connect, *, reusable):
    owner, principal = board.login(app, "Avery")
    peer, peer_principal = board.login(app, "Blake")
    with patch("tasks_core.timestamp", return_value=SETUP):
        goal = board.action(owner, "save-goal", {"kind": "standing", "summary": "Verify the review"})
        goal_id = board.action(owner, "goal-outcome", query_string={"ticket": goal["ticket"]})["goal_id"]
        schedule = board.action(owner, "save-goal-schedule", {
            "goal_id": goal_id, "action": "review", "state": "paused", "cadence": "interval",
            "time_zone": "UTC", "anchor_at": MISSED, "cadence_hours": 4,
        })
        with closing(connect()) as db, storage.write(db):
            definition_id, _ = recurring.create_definition(
                db, principal, "handoff-test", "Review the sample", "Check it", 4, PERFORMED, SETUP, project="T",
            )
            if reusable:
                recurring.enable_reviews(db, definition_id)
                ledger.attach_recurring_ticket(db, recurring.owned(db, definition_id, principal), SETUP)
    def issue(at):
        with closing(connect()) as db, storage.write(db):
            definition = recurring.owned(db, definition_id, principal)
            options = ({"make_review": lambda item, due: ledger.issue_recurring_review(db, item, due, at)}
                       if reusable else {"make_task": lambda item, due: ledger.issue_recurring_task(db, item, due, at)})
            recurring.record_due(db, definition, recurring.utc(at), **options)
            row = db.execute(f"SELECT * FROM ({recurring.history_sql(db)}) AS history WHERE due_at = ?", (at,)).fetchone()
            return ledger.get_task(db, row["task_id"])

    earlier = projects.row_reference(issue(PERFORMED))
    with patch("tasks_core.timestamp", return_value="2030-04-01T05:00:00Z"):
        board.action(owner, "advance-task", {"id": earlier, "transition": "start", "note": "Review the sample."})
        if reusable:
            board.action(owner, "complete-recurring-review", {"id": f"R-{definition_id}", "note": "Verified."})
        else:
            board.action(owner, "advance-task", {"id": earlier, "transition": "done", "note": "Verified."})
    source = issue(DUE)
    original = source["event_id"]
    source_ticket = projects.row_reference(source)
    params = {
        "goal_id": goal_id, "schedule_id": schedule["schedule_id"], "definition_id": f"R-{definition_id}",
        "source_ticket": source_ticket, "due_at": DUE,
    }
    return owner, peer, principal, peer_principal, definition_id, source, original, params


def replay_handoff(test, board, app, connect, *, reusable):
    owner, peer, principal, peer_principal, number, source, event, params = seed(board, app, connect, reusable=reusable)
    with closing(connect()) as db, storage.write(db):
        # A new ticket owner does not change the saved origin of the issued review.
        db.execute("UPDATE tasks SET dri = ? WHERE id = ?", (peer_principal, source["id"]))
        prior = recurring.report(db, number, principal, HANDOFF)
        test.assertEqual((prior["completed"], prior["missed"], prior["pending"]), (1, 1, 1))
    with patch("tasks_core.timestamp", return_value=HANDOFF):
        board.action(peer, ACTION, params, status=403)
        offered = board.action(owner, ACTION, params)
        canonical = {key: value for key, value in params.items() if key != "definition_id"}
        if reusable:
            test.assertEqual(board.action(owner, ACTION, canonical), offered)
        else:
            board.action(owner, ACTION, canonical, status=409)
        test.assertEqual(offered["original_event_id"], event)
        test.assertEqual(offered["deadline_at"], NEXT)
        test.assertEqual(offered["next_at"], NEXT)
        test.assertEqual(offered["correction_actor"], principal)
        test.assertNotEqual(offered["original_actor"], peer_principal)
        request = {**params, "digest": offered["digest"]}
        board.action(owner, ACTION, {**request, "digest": "0" * 64}, status=409)
        applied = board.action(owner, ACTION, request)
        if reusable:
            test.assertEqual(board.action(owner, ACTION, {**canonical, "digest": offered["digest"]}), applied)
        test.assertEqual(applied["disposition"], "superseded")
        test.assertEqual(applied["source_owner"], peer_principal)
    with patch("tasks_core.timestamp", return_value=NEXT):
        test.assertEqual(board.action(owner, ACTION, request), applied)
        board.action(owner, ACTION, {**request, "due_at": MISSED}, status=409)
        board.action(owner, "recurring-state", {"id": f"R-{number}", "change": "resume", "next_at": NEXT}, status=409)

    with closing(connect()) as db, storage.write(db):
        after = recurring.report(db, number, principal, HANDOFF)
        for field in ("expected", "completed", "missed", "pending", "recent_occurrences"):
            test.assertEqual(after[field], prior[field])
        test.assertEqual(recurring.owned(db, number, principal)["state"], "paused")
        test.assertEqual(ledger.get_task(db, source["id"])["state"], "parked")
        test.assertEqual(db.execute("SELECT COUNT(*) FROM review_clock_handoffs").fetchone()[0], 1)
        test.assertEqual(db.execute("SELECT COUNT(*) FROM goal_outcome_runs").fetchone()[0], 0)
        test.assertEqual(outcomes.record_due(db, HANDOFF, recorded_at=HANDOFF, project="T"), [])
        run, = outcomes.record_due(db, NEXT, recorded_at=NEXT, project="T")
        test.assertEqual(outcomes.record_due(db, NEXT, recorded_at=NEXT, project="T"), [])
        test.assertTrue(run["key"].endswith(NEXT))
    native = {"goal_id": params["goal_id"], "key": run["key"]}
    with patch("tasks_core.timestamp", return_value=NEXT):
        started = board.action(owner, "start-goal-run", native)
        test.assertEqual(started["started_at"], NEXT)
        completed = board.action(owner, "complete-goal-run", {
            **native, "note": "Verified.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        })
        test.assertNotEqual(completed["event_id"], applied["event_id"])


def replay_handoff_concurrency(test, board, app, connect):
    owner, _, _, _, _, source, _, params = seed(board, app, connect, reusable=True)
    other = app.test_client()
    domain = urlsplit(service.ORIGIN).hostname
    cookie = owner.get_cookie("raft_board_session", domain=domain, path=service.BASE + "/")
    other.set_cookie(cookie.key, cookie.value, domain=domain, path=cookie.path)
    with patch("tasks_core.timestamp", return_value=HANDOFF):
        request = {**params, "digest": board.action(owner, ACTION, params)["digest"]}
        barrier = Barrier(2)

        def apply(client):
            barrier.wait(timeout=10)
            return board.action(client, ACTION, request)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = list(pool.map(apply, (owner, other)))
    test.assertEqual(first, second)
    with closing(connect()) as db:
        test.assertEqual(db.execute("SELECT COUNT(*) FROM review_clock_handoffs").fetchone()[0], 1)
        test.assertEqual(db.execute("""
            SELECT COUNT(*) FROM events WHERE task_id = ?
              AND json_type(context, '$.review_clock_handoff') = 'object'
        """, (source["id"],)).fetchone()[0], 1)


def replay_handoff_unresolved_start(test, board, app, connect):
    owner, _, principal, _, number, source, _, params = seed(board, app, connect, reusable=True)
    with patch("tasks_core.timestamp", return_value=HANDOFF):
        offer = board.action(owner, ACTION, params)
    with closing(connect()) as db, storage.write(db):
        # Older code could record a Start at the deadline, outside the legitimate window.
        ledger.record(db, source["id"], "start", principal, "in_progress", "Historical start.", None, [], at=NEXT)
        ledger.record(db, source["id"], "park", principal, "parked", "Set aside.", None, [], at=NEXT)
        test.assertIsNone(recurring.active_review(db, number)["started_at"])
    with patch("tasks_core.timestamp", return_value=HANDOFF):
        board.action(owner, ACTION, {**params, "digest": offer["digest"]}, status=409)
    with closing(connect()) as db:
        test.assertEqual(recurring.owned(db, number, principal)["state"], "active")
        test.assertEqual(db.execute("SELECT COUNT(*) FROM review_clock_handoffs").fetchone()[0], 0)


def replay_handoff_stale_plan(test, board, app, connect):
    owner, _, principal, _, number, source, _, params = seed(board, app, connect, reusable=False)
    with patch("tasks_core.timestamp", return_value=HANDOFF):
        preview = board.action(owner, ACTION, params)
    with closing(connect()) as db, storage.write(db):
        db.execute("UPDATE goal_outcome_schedules SET prompt = 'A changed plan' WHERE schedule_id = ?",
                   (params["schedule_id"],))
    with patch("tasks_core.timestamp", return_value=HANDOFF):
        board.action(owner, ACTION, {**params, "digest": preview["digest"]}, status=409)
        updated = board.action(owner, ACTION, params)
        test.assertNotEqual(preview["digest"], updated["digest"])
    with patch("tasks_core.timestamp", return_value=NEXT):
        board.action(owner, ACTION, {**params, "digest": updated["digest"]}, status=409)
    with closing(connect()) as db:
        test.assertEqual(recurring.owned(db, number, principal)["state"], "active")
        test.assertEqual(ledger.get_task(db, source["id"])["state"], "ready")
        test.assertEqual(db.execute("SELECT COUNT(*) FROM review_clock_handoffs").fetchone()[0], 0)


def replay_handoff_ambiguous_origin(test, board, app, connect):
    owner, _, principal, _, number, source, original, params = seed(board, app, connect, reusable=False)
    with closing(connect()) as db, storage.write(db):
        actor, context = db.execute("SELECT actor, context FROM events WHERE id = ?", (original,)).fetchone()
        ledger.record(db, source["id"], "add", actor, "ready", "Another historical add.", None, [],
                      ledger.event_context({"context": context}), at=DUE)
    with patch("tasks_core.timestamp", return_value=HANDOFF):
        board.action(owner, ACTION, params, status=409)
    with closing(connect()) as db:
        test.assertEqual(recurring.owned(db, number, principal)["state"], "active")
        test.assertEqual(db.execute("SELECT COUNT(*) FROM review_clock_handoffs").fetchone()[0], 0)


class ReviewClockHandoffTest(TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.board.doCleanups)
        self.board.setUp()
        self.app = self.board.app(portal_reader=True)

    def test_reusable_review(self):
        replay_handoff(self, self.board, self.app, self.board.connect, reusable=True)

    def test_one_ticket_review(self):
        replay_handoff(self, self.board, self.app, self.board.connect, reusable=False)

    def test_concurrent_exact_retries(self):
        replay_handoff_concurrency(self, self.board, self.app, self.board.connect)

    def test_unresolved_historical_start(self):
        replay_handoff_unresolved_start(self, self.board, self.app, self.board.connect)

    def test_conflicting_and_stale_plan(self):
        replay_handoff_stale_plan(self, self.board, self.app, self.board.connect)

    def test_ambiguous_one_ticket_origin(self):
        replay_handoff_ambiguous_origin(self, self.board, self.app, self.board.connect)
