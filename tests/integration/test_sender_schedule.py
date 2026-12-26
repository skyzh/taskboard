"""Exercise shared routing hints against both supported ledgers."""

from contextlib import closing
from datetime import datetime, timezone
import sqlite3
import unittest
from unittest.mock import Mock, patch

from taskboard_server import sender_schedule
from taskboard_server.sender_schedule import SenderSchedule, ScopeSchedule
from tasks_storage import write
import test_tasks_managed_ready


class SenderScheduleTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        fixture = test_tasks_managed_ready.ManagedSenderTest()
        fixture.postgres_dsn = self.postgres_dsn
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.fixture = fixture
        self.db = self.enterContext(closing(fixture.service.connect()))
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
        self.shared = SenderSchedule(10, clock=lambda: self.now, wall=lambda: self.now)
        self.first = ScopeSchedule(self.shared, fixture.owner)
        self.other = ScopeSchedule(self.shared, "other")

    def poll(self, seconds=10):
        self.now += seconds
        return self.first.poll(self.db), self.other.poll(self.db)

    def test_one_snapshot_per_round_with_independent_changes_and_restart(self):
        with patch.object(sender_schedule, "_signals", wraps=sender_schedule._signals) as signals:
            self.assertEqual(self.poll(0), (True, True))
            self.assertEqual(self.poll(), (False, False))
            self.assertEqual(signals.call_count, 2)
        self.fixture.create()
        self.assertEqual(self.poll(), (True, False))
        with write(self.db):
            self.db.execute("UPDATE tasks SET dri = ? WHERE dri = ?", ("other", self.fixture.owner))
        self.assertEqual(self.poll(), (True, True))
        self.assertEqual(self.poll(), (False, False))
        self.assertTrue(ScopeSchedule(self.shared, self.fixture.owner).poll(self.db))

    def test_retry_and_backlog_force_fresh_polls_without_changing_the_deadline(self):
        counts = sender_schedule.SchedulerCounts()
        shared = SenderSchedule(10, clock=lambda: self.now, wall=lambda: self.now, counts=counts)
        plan = ScopeSchedule(shared, self.fixture.owner)
        sender = Mock(clock=lambda: self.now, recovery_profile=None)
        sender.state.execute.return_value.fetchone.return_value = (1,)
        for outcome, progress in (("retry", {}), ("idle", {"pending": True}),
                                  ("idle", {"pending": False, "retry_at": self.now + 5}),
                                  ("idle", {"pending": False, "retry_at": 0})):
            self.assertTrue(plan.poll(self.db))
            due = plan.due
            plan.observe(sender, outcome, progress)
            self.assertEqual(plan.due, due)
        self.assertEqual(counts.snapshot()["events"], {
            "initial_or_reset": 4, "reset_retry": 2, "reset_pending": 1, "reset_backlog": 1,
        })

    def test_presence_wait_keeps_routing_changes_deadlines_and_unsettled_work_live(self):
        gate = Mock()
        gate.eligible.return_value = False
        sender = Mock(clock=lambda: self.now, recovery_profile=None, app_delivery="wake", online_ready=None)
        sender.state.execute.return_value.fetchone.return_value = None
        settled = {"pending": False, "retry_at": 0}
        self.poll(0)
        self.first.observe(sender, "awaiting_idle", settled)
        self.now += 10
        self.assertFalse(self.first.poll(self.db, gate))
        with write(self.db):
            self.db.execute("INSERT INTO project_owner_grants (project, principal) VALUES (?, ?)",
                            ("T", self.fixture.owner))
        self.now += 10
        self.assertTrue(self.first.poll(self.db, gate))
        self.first.observe(sender, "awaiting_idle", settled)
        self.now = self.first.due
        self.assertTrue(self.first.poll(self.db, gate))
        for delivery, trial, pending, retry, backlog in (
            ("inbox", None, False, 0, None), ("wake", object(), False, 0, None),
            ("wake", None, True, 0, None), ("wake", None, False, self.now + 5, None),
            ("wake", None, False, 0, (1,)),
        ):
            sender.app_delivery, sender.online_ready = delivery, trial
            sender.state.execute.return_value.fetchone.return_value = backlog
            self.first.observe(sender, "awaiting_idle", {"pending": pending, "retry_at": retry})
            self.assertTrue(self.first.poll(self.db, gate))

    def test_settings_and_grants_without_events(self):
        self.poll(0)
        for sql, args in (
            ("INSERT INTO board_settings (key, value) VALUES (?, ?)", ("project:T:fixture", "1")),
            ("INSERT INTO project_owner_grants (project, principal) VALUES (?, ?)", ("T", self.fixture.owner)),
            ("DELETE FROM project_owner_grants WHERE project = ?", ("T",)),
            ("INSERT INTO project_ring1 (project) VALUES (?)", ("T",)),
            ("INSERT INTO project_ring1_members (project, principal) VALUES (?, ?)", ("T", self.fixture.owner)),
            ("DELETE FROM project_ring1_members WHERE project = ?", ("T",)),
        ):
            with self.subTest(sql=sql), write(self.db):
                self.db.execute(sql, args)
            self.assertEqual(self.poll(6), (True, True))

    def test_deadline_without_write_and_bounded_reconciliation(self):
        due = datetime.fromtimestamp(self.now + 19, timezone.utc).isoformat()
        with write(self.db):
            self.db.execute("INSERT INTO ask_recheck_deferrals (requester, cue_key, deferred_until) VALUES (?, ?, ?)",
                            (self.fixture.owner, "fixture", due))
        self.assertEqual(self.poll(0), (True, True))
        self.assertEqual(self.poll(), (False, False))
        self.assertEqual(self.poll(), (True, False))
        for _ in range(3):
            self.assertEqual(self.poll(), (False, False))
        self.assertEqual(self.poll(), (True, True))

    def test_enrollment_off_and_reenabled_without_event(self):
        from tasks_agent_delivery import save

        self.poll(0)
        for revision, mechanism in enumerate(("off", "raft_app")):
            with write(self.db):
                self.assertTrue(save(self.db, self.fixture.owner, mechanism, revision))
            self.assertEqual(self.poll(), (True, False))
            self.assertEqual(self.poll(), (False, False))

    def test_recovery_deadline_uses_local_journal_even_without_a_board_change(self):
        self.poll(0)
        sender = Mock(clock=lambda: self.now, recovery_profile="balanced")
        sender.state.execute.side_effect = [Mock(fetchone=lambda: None), Mock(fetchone=lambda: (self.now - 165,))]
        self.first.observe(sender, "idle", {"pending": False, "retry_at": 0})
        self.assertEqual(self.poll(), (False, False))
        self.assertEqual(self.poll(), (True, False))

    def test_missed_change_reconciles_even_with_a_frozen_snapshot(self):
        self.poll(0)
        self.shared.refresh = self.now + 120
        self.fixture.create()
        self.assertEqual(self.poll(59), (False, False))
        self.assertEqual(self.poll(1), (True, True))

    def test_uncertain_snapshot_and_unsettled_lanes_cannot_skip(self):
        self.poll(0)
        with patch.object(sender_schedule, "_signals", side_effect=sqlite3.OperationalError):
            self.assertEqual(self.poll(), (True, True))
        self.assertEqual(self.poll(), (True, True))
        sender = Mock(clock=lambda: self.now, recovery_profile=None)
        for outcome, pending, retry, backlog in (
            ("waiting", False, 0, None), ("awaiting_idle", False, 0, None), ("idle", True, 0, None),
            ("idle", False, self.now + 10, None), ("idle", False, 0, (1,)), ("enrollment_changed", False, 0, None),
        ):
            sender.state.execute.return_value.fetchone.return_value = backlog
            self.first.observe(sender, outcome, {"pending": pending, "retry_at": retry})
            self.assertTrue(self.first.poll(self.db))
            self.assertFalse(self.first.poll(self.db))

    def test_board_filter_shares_enrollment_and_staggers_safety_checks(self):
        from tasks_agent_delivery import save

        identity = self.fixture.identity
        _, other = self.fixture.service.login(self.fixture.service.app(portal_reader=True), "Blake")
        self.assertNotEqual(other, self.fixture.owner)
        subject = self.db.execute("SELECT subject FROM board_principals WHERE ledger_key = ?", (other,)).fetchone()[0]
        counts = sender_schedule.SchedulerCounts()
        board = (identity.server_id, (identity.subject, subject))
        shared = SenderSchedule(10, board=board, clock=lambda: self.now, wall=lambda: self.now, counts=counts)
        plans = [ScopeSchedule(shared, key) for key in sorted((self.fixture.owner, other))]
        self.now += 55
        with patch.object(sender_schedule.delivery, "get", side_effect=AssertionError("per-agent read")):
            for plan in plans:
                self.assertEqual(shared.enrollment(self.db, plan.owner)["revision"], 0)
                self.assertTrue(plan.poll(self.db))
            self.assertIsNone(shared.plan(self.db, "outside"))
            for offset in range(1, 7):
                self.now += 10
                self.assertEqual([plan.poll(self.db) for plan in plans], [offset == 6, offset == 5])
            self.assertEqual(counts.snapshot()["events"]["board_polls"], 7)
        with write(self.db):
            self.assertTrue(save(self.db, other, "off", 0))
        self.now += 10
        self.assertEqual(shared.enrollment(self.db, other), {"mechanism": "off", "revision": 1})
        self.assertTrue(shared.plan(self.db, other))

    def test_board_refresh_detects_new_work_before_cache_expiry(self):
        identity = self.fixture.identity
        shared = SenderSchedule(10, board=(identity.server_id, (identity.subject,)),
                                clock=lambda: self.now, wall=lambda: self.now)
        plan = ScopeSchedule(shared, self.fixture.owner)
        self.assertTrue(plan.poll(self.db))
        self.now += 10
        self.assertFalse(plan.poll(self.db))
        self.fixture.create()
        self.now += 10
        self.assertTrue(plan.poll(self.db))
        self.now += 10
        self.assertFalse(plan.poll(self.db))

    def test_minute_is_quiet_but_pacific_review_slot_is_not(self):
        self.fixture.now = self.now - 86400
        self.fixture.create()
        with write(self.db):
            number = self.db.execute("SELECT MAX(id) FROM tasks WHERE dri = ?", (self.fixture.owner,)).fetchone()[0]
            self.db.execute("INSERT INTO task_goals (task_id, kind, ticket_ids) VALUES (?, 'standing', '[]')", (number,))
            self.db.execute("INSERT INTO goal_review_times (task_id, review_time) VALUES (?, '16:01')", (number,))
        self.assertEqual(self.poll(45), (True, True))
        self.assertEqual(self.poll(), (False, False))
        self.assertEqual(self.poll(), (True, False))
        self.assertEqual(self.poll(), (False, False))

    def test_wall_clock_crossing_and_rollback_recheck_the_affected_owner(self):
        with write(self.db):
            self.db.execute("INSERT INTO ask_recheck_deferrals (requester, cue_key, deferred_until) VALUES (?, ?, ?)",
                            (self.fixture.owner, "fixture", "2026-01-01T00:01:30Z"))
        start = self.now
        self.shared.wall = lambda: start
        self.assertEqual(self.poll(0), (True, True))
        start += 100
        self.assertEqual(self.poll(), (True, False))
        start -= 40
        self.assertEqual(self.poll(), (True, False))
        start += 30
        self.assertEqual(self.poll(), (True, False))
