"""Exercise UTC windows and source coverage on disposable ledgers."""

from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import tasks_core
import tasks_peer_asks
import tasks_profiles
import tasks_projects
import tasks_ring1
import tasks_stats
import tasks_storage
from tasks_service import ATTENTION_WAIT_SCHEMA, create_app
from taskboard_server.migrations.attention import ATTENTION_SCHEMA


NOW = datetime.fromisoformat("2026-11-20T12:00:00Z")
DAY = "2026-11-20T"


class StatsTest(unittest.TestCase):
    postgres_dsn = None

    def schema(self):
        if self.postgres_dsn:
            from postgres_fixture import disposable_schema
            return disposable_schema(self.postgres_dsn, self.addCleanup)

    def setUp(self):
        if self.postgres_dsn:
            self.db = tasks_storage.Postgres(self.schema())
        else:
            self.db = sqlite3.connect(":memory:")
            self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        for statement in tasks_core.SCHEMA:
            self.db.execute(statement)
        self.db.execute(tasks_core.TASKNOTE_SCHEMA)
        for statement in tasks_peer_asks.SCHEMA:
            self.db.execute(statement)
        tasks_profiles.ensure_principals(self.db)
        self.db.execute(tasks_profiles.IMPORT_SCHEMA)
        self.batch(
            "INSERT INTO tasks (id, title, dri, brief) VALUES (?, ?, ?, '')",
            ((1, "Transferred work", "Blake"), (2, "Parallel task", "Avery"), (3, "Legacy state", "Quinn"),
             (4, "New work", "Quinn"), (5, "Unstarted work", "Blake")),
        )
        self.batch(
            """
            INSERT INTO board_principals (server_id, kind, subject, ledger_key, name)
            VALUES ('fixture', ?, ?, ?, ?)
            """, (("agent", "fixture-a", "Avery", "Avery Agent"),
                   ("human", "fixture-b", "Blake", "Blake Human")),
        )

    def batch(self, sql, rows):
        for row in rows:
            self.db.execute(sql, row)

    @contextmanager
    def trace(self):
        statements = []
        if self.postgres_dsn:
            execute = self.db.execute

            def traced(statement, *args, **kwargs):
                statements.append(statement)
                return execute(statement, *args, **kwargs)

            with patch.object(self.db, "execute", traced):
                yield statements
        else:
            self.db.set_trace_callback(statements.append)
            try:
                yield statements
            finally:
                self.db.set_trace_callback(None)

    def event(self, task, action, actor, clock, state, context=None):
        return tasks_storage.insert_id(self.db,
            """
            INSERT INTO events (task_id, action, actor, at, state, note, links, context)
            VALUES (?, ?, ?, ?, ?, 'Private body', '[]', ?)
            """, (task, action, actor, DAY + clock + ":00Z", state, json.dumps(context or {})),
        )

    def worker(self, who, status, assigned, started=None, reported=None, finalized=None, *, task=1):
        def at(clock):
            return DAY + clock + ":00Z" if clock is not None else None

        return tasks_storage.insert_id(self.db,
            """
            INSERT INTO worker_runs (task_id, worker, role, brief, effort, status, assigned_at,
                                     started_at, reported_at, finalized_at)
            VALUES (?, ?, 'build', 'Private worker brief', 'High', ?, ?, ?, ?, ?)
            """, (task, who, status, at(assigned), at(started), at(reported), at(finalized)),
        )

    def attention_snapshot(self, period="hour", project="T", principal="Blake"):
        return tasks_stats.snapshot(self.db, period, NOW, project=project, principal=principal,
                                    include_human_attention=True)["human_attention"]

    def test_overlap_requires_classifiable_readings_inside_child_union(self):
        first = int(NOW.timestamp())

        def minute(index, state="unknown", **extra):
            start = NOW + timedelta(minutes=index)
            return {"start_at": start.isoformat(), "end_at": (start + timedelta(minutes=1)).isoformat(),
                    "state": state, "readings": [start.isoformat()], **extra}

        spans = [(first + 15, first + 75), (first + 90, first + 150)]
        for sample in (minute(0, raft_activity="online"), minute(0, raft_activity="error"),
                       minute(0, directory_activity="busy"), minute(0, directory_activity="idle"),
                       minute(0), minute(0, "working", readings=[])):
            with self.subTest(sample=sample):
                self.assertEqual(tasks_stats.measured_overlap(spans, [sample]), (None, 0))
        for idle in (minute(0, "idle"), minute(0, raft_activity="offline"),
                     minute(0, raft_activity="online", raft_status="active; online: Idle")):
            self.assertEqual(tasks_stats.measured_overlap(spans, [idle]), (0, 45))
        intervals = [minute(0, raft_activity="online"), minute(1, "working"), minute(2, "idle")]
        self.assertEqual(tasks_stats.measured_overlap(spans, intervals), (45, 75))

    def test_human_attention_reports_legacy_coverage_and_half_open_periods(self):
        self.db.execute(ATTENTION_SCHEMA)
        self.db.execute(ATTENTION_WAIT_SCHEMA)
        self.db.execute("ALTER TABLE events ADD COLUMN backfill BOOLEAN NOT NULL DEFAULT FALSE")
        request = self.event(1, "assign-human", "Avery", "10:55", "human_review")
        self.db.execute("UPDATE events SET waiting_on = 'Blake' WHERE id = ?", (request,))
        redirect = self.event(1, "redirect-decision", "Avery", "11:00", "human_review", {"request_event_id": request})
        self.event(1, "decide", "Blake", "11:00", "ready", {"request_event_id": redirect})
        self.event(1, "decide", "Avery", "11:01", "ready", {"request_event_id": redirect})
        self.event(2, "decide", "Blake", "11:02", "ready", {"request_event_id": redirect})
        historical = self.event(1, "decide", "Blake", "11:03", "ready", {"request_event_id": redirect})
        self.db.execute("UPDATE events SET backfill = TRUE WHERE id = ?", (historical,))
        wait = self.event(1, "assign-human", "Avery", "11:04", "human_review", {"human_wait": True})
        escalation = self.event(1, "assign-human", "Avery", "11:05", "human_review", {
            "attention_escalation": {"request_id": 1},
        })
        self.db.execute("UPDATE events SET waiting_on = 'Blake' WHERE id IN (?, ?)", (wait, escalation))
        self.event(1, "decide", "Blake", "12:00", "ready", {"request_event_id": redirect})
        self.batch(
            """INSERT INTO attention_requests (task_id, sender, recipient, reason, links, raised_at, intent,
                                               request_key, question) VALUES (1, ?, ?, 'Private body', '[]', ?, ?, ?, ?)""",
            (
                ("Avery", "Blake", DAY + "11:00:00+00:00", "ask", "start", None),
                ("Avery", "Blake", DAY + "11:10:00Z", None, "structured", '{"choices":["Use this"]}'),
                ("Avery", "Blake", DAY + "11:30:00Z", "fyi", "typed", None),
                ("Avery", "Missing person", DAY + "11:30:00Z", "fyi", "unattributed", None),
                ("Taskboard", "Blake", DAY + "11:35:00Z", None, "rollout-1", None),
                ("Avery", "Blake", DAY + "12:00:00Z", "ask", "end", None),
            ),
        )
        self.assertEqual(self.attention_snapshot(), {
            "decisions_made": {"count": 1, "status": "partial"},
            "questions_asked": {"count": 2, "status": "recorded"},
            "fyis_posted": {"count": 1, "status": "partial"},
        })
        self.assertEqual(self.attention_snapshot("day")["questions_asked"], {"count": 3, "status": "recorded"})
        self.db.execute("UPDATE attention_requests SET question = NULL WHERE request_key = 'structured'")
        self.assertEqual(self.attention_snapshot()["questions_asked"], {"count": 1, "status": "partial"})

    def test_human_attention_distinguishes_missing_sources_and_zero(self):
        self.assertEqual(self.attention_snapshot(), {
            "decisions_made": {"count": 0, "status": "recorded"},
            "questions_asked": {"count": 0, "status": "partial"},
            "fyis_posted": {"count": None, "status": "unavailable"},
        })
        self.db.execute(ATTENTION_SCHEMA)
        self.db.execute(ATTENTION_WAIT_SCHEMA)
        self.assertEqual(self.attention_snapshot(), {
            metric: {"count": 0, "status": "recorded"}
            for metric in ("decisions_made", "questions_asked", "fyis_posted")
        })

    def test_activity_series_counts_each_visible_event_in_one_bucket_per_group(self):
        self.event(1, "start", "Avery", "11:00", "in_progress")
        self.event(1, "log", "Avery", "11:05", "in_progress", {"checkpoint": True})
        legacy = self.event(1, "done", "Blake", "11:05", "done")
        self.db.execute("UPDATE events SET at = ? WHERE id = ?", (DAY + "11:05:00+00:00", legacy))
        self.event(1, "source-event", "TaskNote", "11:05", "done")
        self.event(1, "log", "Avery", "12:00", "done")
        self.event(1, "log", "Avery", "10:59", "done")
        self.db.execute("UPDATE tasks SET record_kind = 'knowledge' WHERE id = 2")
        self.event(2, "log", "Avery", "11:05", "done")

        activity = tasks_stats.snapshot(self.db, "hour", NOW)["activity"]
        self.assertEqual((activity["events"], activity["completions"], activity["tasknote_events"]), (4, 1, 1))
        actors = {row["label"]: row["counts"] for row in activity["series"]["agent"]}
        self.assertEqual(actors, {
            "Avery Agent": [1, 1] + [0] * 10,
            "People": [0, 1] + [0] * 10,
            "System or unattributed": [0, 1] + [0] * 10,
        })
        types = {row["label"]: row["counts"][:2] for row in activity["series"]["type"]}
        self.assertEqual(types, {"Started": [1, 0], "Checkpoint": [0, 1], "Completed": [0, 1], "Source update": [0, 1]})
        for groups in activity["series"].values():
            self.assertEqual(sum(sum(row["counts"]) for row in groups), activity["events"])

    def test_lifetime_uses_original_creation_for_every_done_and_current_visible_owner(self):
        tasks_projects.ensure_schema(self.db)
        tasks_ring1.ensure_schema(self.db)
        self.db.execute("INSERT INTO projects (prefix, title) VALUES ('LAB', 'Lab')")
        tasks_ring1.mark_private(self.db, "LAB", ["Blake"])
        self.db.execute("UPDATE tasks SET project_prefix = 'LAB', project_number = 1 WHERE id = 4")
        self.db.execute("UPDATE tasks SET record_kind = 'knowledge' WHERE id = 5")
        self.event(1, "add", "Avery", "10:00", "ready")
        self.event(1, "add", "Avery", "11:00", "ready")
        self.event(1, "done", "Avery", "11:05", "done")
        self.event(1, "transfer", "Blake", "11:06", "ready", {"ownership_action": "reopen"})
        self.event(1, "done", "Blake", "11:15", "done")
        self.event(2, "add", "Blake", "11:19", "ready")
        self.event(2, "done", "Avery", "11:20", "done")
        self.event(3, "done", "Quinn", "11:30", "done")
        self.event(3, "update", "Quinn", "11:35", "done", {"closure": {}})
        for task in (4, 5):
            self.event(task, "add", "Quinn", "11:00", "ready")
            self.event(task, "park", "Quinn", "11:10", "parked")
            self.event(task, "done", "Quinn", "11:20", "done")

        def read(**kwargs):
            return tasks_stats.snapshot(self.db, "hour", NOW, **kwargs)["ticket_flow"]["lifecycle"]

        public = read()
        self.assertEqual(public, read(project="T"))
        self.assertEqual(public["creation_to_done"], {
            "eligible": 4, "measured": 3, "unknown": 1, "mean_seconds": 2820, "median_seconds": 3900,
        })
        groups = {row["name"]: row for row in public["by_dri"]}
        self.assertEqual(groups["People"]["creation_to_done"]["mean_seconds"], 4200)
        self.assertEqual(groups["Avery Agent"]["creation_to_done"]["mean_seconds"], 60)
        self.assertIsNone(groups["Other or unassigned"]["creation_to_done"]["mean_seconds"])
        self.assertNotIn("Blake", str(public))
        self.assertEqual(public["parked"]["seconds"], 0)
        self.assertEqual(read(principal="Blake")["parked"]["seconds"], 600)
        self.assertEqual(read(project="LAB")["by_dri"], [])

    def test_lifecycle_clips_carryover_and_ongoing_delay_without_double_counting_updates(self):
        def wait(task, clock, who, context=None):
            event = self.event(task, "wait", "Avery", clock, "waiting", context)
            self.db.execute("UPDATE events SET waiting_on = ? WHERE id = ?", (who, event))

        wait(1, "10:20", "Blake")
        self.event(1, "log", "Avery", "10:40", "waiting")
        wait(1, "11:10", "Avery")
        self.event(1, "log", "Blake", "11:15", "waiting")
        wait(1, "11:20", "Avery", {"wait_kind": "automation"})
        self.event(1, "resume", "Avery", "11:25", "in_progress")
        self.event(1, "park", "Avery", "11:30", "parked")
        self.event(1, "unpark", "Avery", "12:00", "ready")
        self.event(2, "park", "Blake", "10:00", "parked")
        self.event(2, "update", "Blake", "10:50", "parked")
        self.event(2, "unpark", "Avery", "11:05", "ready")
        self.event(2, "park", "System", "11:58", "parked")
        wait(3, "10:55", "Blake")
        self.event(3, "resume", "Avery", "11:00", "ready")
        self.event(3, "assign-human", "Avery", "11:10", "human_review")
        event = self.event(4, "assign-human", "Avery", "11:59", "human_review", {"human_wait": True})
        self.db.execute("UPDATE events SET waiting_on = 'Blake' WHERE id = ?", (event,))
        self.event(5, "park", "Blake", "11:40", "parked")
        self.event(5, "unpark", "Blake", "11:40", "ready")

        metrics = tasks_stats.snapshot(self.db, "hour", NOW)["ticket_flow"]["lifecycle"]
        self.assertEqual(metrics["waiting"], {"seconds": 1560, "human": 660, "agent": 600, "other": 300})
        self.assertEqual(metrics["parked"], {"seconds": 2220, "human": 300, "agent": 1800, "other": 120})
        self.assertEqual(metrics["unknown_intervals"], 1)
        for state in ("waiting", "parked"):
            self.assertEqual(sum(row[state]["seconds"] for row in metrics["by_dri"]), metrics[state]["seconds"])
        self.assertNotIn("Private body", str(metrics))

    def test_carry_in_wait_survives_backdated_parks_across_window_start(self):
        for offset in (-10, -1, 0, 130):
            with self.subTest(offset=offset):
                self.db.execute("DELETE FROM events")

                def transition(seconds, action, state):
                    at = NOW - timedelta(seconds=3600 - seconds)
                    event = self.event(2, action, "Avery", "11:00", state)
                    self.db.execute("UPDATE events SET at = ?, waiting_on = 'Blake' WHERE id = ?",
                                    (tasks_stats.utc_text(at.timestamp()), event))

                def check(parked, unknown):
                    totals = tasks_stats.snapshot(self.db, "hour", NOW)["ticket_flow"]["lifecycle"]
                    owner, = totals["by_dri"]
                    self.assertEqual(owner["id"], "Avery")
                    for row in (totals, owner):
                        self.assertEqual(row["waiting"]["human"], 120)
                        self.assertEqual(row["parked"]["seconds"], parked)
                        self.assertEqual(row["unknown_intervals"], unknown)

                transition(-100, "wait", "waiting")
                transition(120, "resume", "in_progress")
                transition(offset, "park", "parked")
                check(3470 if offset == 130 else 0, int(offset < 120))
                transition(200, "unpark", "ready")
                check(70 if offset == 130 else 0, int(offset < 120))
                transition(-90, "park", "parked")
                transition(-80, "unpark", "ready")
                transition(300, "park", "parked")
                check(3370 if offset == 130 else 3300, 1 + int(offset < 120))

    def test_carry_in_park_respects_prior_high_water_mark(self):
        for replay in (False, True):
            with self.subTest(replay=replay):
                self.db.execute("DELETE FROM events")

                def transition(seconds, action, state):
                    at = NOW - timedelta(seconds=3600 - seconds)
                    event = self.event(2, action, "Avery", "11:00", state)
                    self.db.execute("UPDATE events SET at = ? WHERE id = ?", (tasks_stats.utc_text(at.timestamp()), event))

                transition(-100, "wait", "waiting")
                transition(-1, "resume", "ready")
                transition(-30, "park", "parked")
                transition(200, "unpark", "ready")
                if replay:
                    transition(-20, "park", "parked")
                    transition(250, "unpark", "ready")
                transition(350, "park", "parked")
                transition(400, "unpark", "ready")
                totals = tasks_stats.snapshot(self.db, "hour", NOW)["ticket_flow"]["lifecycle"]
                owner, = totals["by_dri"]
                for row in (totals, owner):
                    self.assertEqual(row["waiting"]["seconds"], 0)
                    self.assertEqual(row["parked"]["seconds"], 50)
                    self.assertEqual(row["unknown_intervals"], 1 + int(replay))

    def test_interval_reader_streams_after_two_seeds_and_one_recent_row(self):
        consumed = []

        def transitions(*args):
            for number in range(200):
                consumed.append(number)
                yield {"task_id": 1, "id": number}

        with patch.object(tasks_stats, "interval_transitions", transitions):
            groups = tasks_stats.interval_histories(None, None, None, None)
            history = next(groups)
            self.assertEqual(len(consumed), 3)
            self.assertEqual([row["id"] for row in history], list(range(200)))
            self.assertEqual(list(groups), [])

    def test_second_seed_displaced_by_a_late_update(self):
        self.event(2, "wait", "Avery", "10:55", "waiting")
        self.event(2, "update", "Avery", "10:57", "waiting")
        self.event(2, "resume", "Avery", "11:02", "ready")
        self.event(2, "update", "Avery", "10:59", "parked")
        totals = tasks_stats.snapshot(self.db, "hour", NOW)["ticket_flow"]["lifecycle"]
        self.assertEqual(totals["waiting"]["seconds"], 120)
        self.assertEqual(totals["unknown_intervals"], 1)

    def test_backdated_parks_replay_in_batches(self):
        self.batch(
            "INSERT INTO tasks (id, title, dri, brief) VALUES (?, 'Example', 'Avery', '')",
            ((n,) for n in range(10, 139)),
        )
        for n in range(10, 139):
            self.event(n, "wait", "Avery", "10:59", "waiting")
            self.event(n, "resume", "Avery", "11:02", "ready")
            self.event(n, "park", "Avery", "10:58", "parked")

        with patch.object(tasks_stats, "interval_transitions", wraps=tasks_stats.interval_transitions) as reads:
            totals = tasks_stats.snapshot(self.db, "hour", NOW)["ticket_flow"]["lifecycle"]
        self.assertEqual(reads.call_count, 3)
        owner, = totals["by_dri"]
        for row in (totals, owner):
            self.assertEqual(row["waiting"]["seconds"], 129 * 120)
            self.assertEqual(row["parked"]["seconds"], 0)
            self.assertEqual(row["unknown_intervals"], 129)

    def test_backdated_park_cannot_overlap_measured_wait_for_ticket_or_dri(self):
        self.event(2, "wait", "Avery", "11:00", "waiting")
        self.event(2, "resume", "Avery", "11:50", "in_progress")
        self.event(2, "park", "Avery", "11:10", "parked")

        def check(parked, unknown):
            totals = tasks_stats.snapshot(self.db, "hour", NOW)["ticket_flow"]["lifecycle"]
            dri, = totals["by_dri"]
            self.assertEqual(dri["id"], "Avery")
            for row in (totals, dri):
                with self.subTest(scope=row.get("name", "overall"), unknown=unknown):
                    self.assertEqual(row["waiting"]["seconds"], 3000)
                    self.assertEqual(row["parked"]["seconds"], parked)
                    self.assertEqual(row["unknown_intervals"], unknown)

        check(0, 1)
        # Increasing times that still precede Resume remain untrustworthy.
        self.event(2, "unpark", "Avery", "11:20", "ready")
        self.event(2, "park", "Avery", "11:30", "parked")
        self.event(2, "unpark", "Avery", "11:51", "ready")
        self.event(2, "park", "Avery", "11:55", "parked")
        check(300, 2)

    def test_ticket_turnaround_pairs_episodes_and_reports_unknowns(self):
        start = self.event(1, "start", "Avery", "10:40", "in_progress")
        self.event(1, "transfer", "Avery", "10:45", "ready")
        self.event(1, "start", "Blake", "10:50", "in_progress")
        done = self.event(1, "done", "Blake", "11:05", "done")
        self.event(1, "transfer", "Blake", "11:06", "ready", {"ownership_action": "reopen"})
        self.event(1, "start", "Blake", "11:10", "in_progress")
        self.event(1, "done", "Blake", "11:20", "done")
        self.event(1, "done", "Blake", "11:22", "done")
        self.event(2, "start", "Avery", "11:25", "in_progress")
        self.event(2, "update", "Avery", "11:30", "done", {"closure": {}})
        self.event(2, "done", "Avery", "11:35", "done")
        self.event(3, "start", "Quinn", "11:40", "in_progress")
        self.event(3, "done", "Quinn", "11:40", "done")
        self.event(4, "add", "Quinn", "11:40", "ready")
        self.event(4, "resume", "Quinn", "11:50", "in_progress")
        self.event(4, "done", "Quinn", "11:55", "done")
        self.event(5, "start", "Blake", "11:55", "in_progress")
        self.event(5, "done", "Blake", "12:00", "done")

        stats = tasks_stats.snapshot(self.db, "hour", NOW)
        flow = stats["ticket_flow"]
        self.assertEqual((flow["new"], flow["done"], flow["closed"]), (1, 6, 1))
        turnaround = flow["start_to_done"]
        self.assertEqual((turnaround["eligible"], turnaround["measured"], turnaround["unknown"]), (6, 2, 4))
        self.assertEqual(turnaround["median_seconds"], 1050)
        self.assertEqual(turnaround["examples"][0], {"task": "T-1", "start_event": start, "end_event": done})
        self.assertEqual(sum(bucket["done"] for bucket in stats["buckets"]), 6)
        self.assertEqual((stats["buckets"][1]["done"], stats["buckets"][6]["closed"]), (1, 1))

    def test_peer_cohort_includes_backfilled_add_but_live_activity_does_not(self):
        tasks_projects.ensure_schema(self.db)
        self.db.execute("ALTER TABLE events ADD COLUMN backfill BOOLEAN NOT NULL DEFAULT FALSE")
        self.db.execute("UPDATE tasks SET project_prefix = 'DEMO', project_number = id WHERE id IN (2, 3)")
        self.batch(
            "INSERT INTO peer_asks (task_id, source_task_id, requester, recipient) VALUES (?, 1, 'Blake', 'Avery')",
            [(2,), (3,)],
        )
        added = self.event(2, "add", "Blake", "11:00", "ready")
        self.db.execute("UPDATE events SET backfill = TRUE WHERE id = ?", (added,))
        self.event(2, "start", "Avery", "11:00", "in_progress")
        self.event(3, "add", "Blake", "12:00", "ready")
        self.event(1, "log", "Avery", "11:59", "ready")

        for project, expected in (("DEMO", 1), (None, 2)):
            with self.subTest(project=project):
                snapshot = tasks_stats.snapshot(self.db, "hour", NOW, project=project)
                self.assertEqual(snapshot["peer_requests"]["opened"], 1)
                activity = snapshot["activity"]
                counts = tasks_stats.snapshot(self.db, "hour", NOW, project=project, counts_only=True)
                self.assertEqual(counts["activity"]["events"], expected)
                self.assertEqual(activity["events"], expected)
                self.assertEqual(sum(row["events"] for row in activity["tasks"]), expected)
                self.assertEqual(activity["agents"][0]["events"], expected)
                for groups in activity["series"].values():
                    self.assertEqual(sum(sum(group["counts"]) for group in groups), expected)

    def test_peer_request_timings_use_linked_results_and_requester_acknowledgments(self):
        self.db.execute("INSERT INTO tasks (id, title, dri, brief) VALUES (6, 'Outside window', 'Blake', '')")
        run = self.worker("Avery", "collected", "10:40", "10:45", "11:15", "11:16")
        self.batch(
            "INSERT INTO peer_asks (task_id, source_task_id, requester, recipient, review_run_id) VALUES (?, 1, 'Blake', 'Avery', ?)",
            ((2, run), (3, None), (4, None), (5, None), (6, None)),
        )
        adopted_add = self.event(2, "add", "Blake", "11:00", "ready")
        adopted_start = self.event(2, "start", "Avery", "10:45", "in_progress")
        self.event(2, "transfer", "Avery", "11:10", "ready")
        adopted_result = self.event(2, "transfer", "Avery", "11:15", "ready")
        self.event(2, "done", "Avery", "11:17", "done")
        adopted_ack = self.event(2, "done", "Blake", "11:20", "done")
        self.event(3, "add", "Blake", "11:15", "ready")
        self.event(3, "start", "Avery", "11:22", "in_progress")
        result = self.event(3, "transfer", "Avery", "11:30", "ready")
        self.event(3, "done", "Blake", "12:00", "done")
        self.event(4, "add", "Blake", "11:20", "ready")
        self.event(4, "update", "Blake", "11:30", "done", {"closure": {"peer_outcome": "canceled"}})
        self.event(5, "add", "Blake", "11:25", "ready")
        self.event(6, "add", "Blake", "10:59", "ready")
        self.event(6, "add", "Blake", "11:00", "ready")  # Use the original Add.
        self.batch("UPDATE peer_asks SET result_event_id = ? WHERE task_id = ?",
                            ((adopted_result, 2), (result, 3), (result, 5)))

        stats = tasks_stats.snapshot(self.db, "hour", NOW)
        self.assertEqual(stats["ticket_flow"]["new"], 4)
        peer = stats["peer_requests"]
        self.assertEqual({key: value for key, value in peer.items() if key != "timings"}, {
            "opened": 4, "pending": 1, "awaiting_ack": 1, "acknowledged": 1, "canceled": 1, "closed": 0,
            "already_started": 1,
        })
        timings = peer["timings"]
        self.assertEqual(timings["add_to_start"]["median_seconds"], 420)
        self.assertEqual((timings["add_to_start"]["eligible"], timings["add_to_start"]["unknown"]), (2, 1))
        self.assertEqual(timings["start_to_result"]["median_seconds"], 1140)
        self.assertEqual(timings["start_to_result"]["examples"][0],
                         {"task": "T-2", "start_event": adopted_start, "end_event": adopted_result})
        self.assertEqual(timings["add_to_result"]["examples"][0]["start_event"], adopted_add)
        self.assertEqual(timings["result_to_ack"], {
            "eligible": 1, "measured": 1, "unknown": 0, "median_seconds": 300,
            "examples": [{"task": "T-2", "start_event": adopted_result, "end_event": adopted_ack}],
        })

    def test_project_scopes_old_metrics_new_timings_and_watcher_evidence(self):
        tasks_projects.ensure_schema(self.db)
        self.db.execute("UPDATE tasks SET project_prefix = 'DEMO', project_number = id WHERE id IN (2, 3)")
        self.event(1, "start", "Avery", "11:00", "in_progress")
        self.event(1, "done", "Avery", "11:10", "done")
        self.event(2, "start", "Blake", "11:00", "in_progress")
        self.event(2, "done", "Blake", "11:15", "done")
        self.event(3, "add", "Blake", "11:20", "ready")
        self.db.execute("INSERT INTO peer_asks (task_id, source_task_id, requester, recipient) VALUES (3, 2, 'Blake', 'Avery')")
        self.event(1, "log", "Avery", "11:30", "done", {"watcher_measurements": {"cohorts": []}})
        self.worker("Avery", "collected", "11:00", "11:00", "11:10")
        self.worker("Blake", "collected", "11:00", "11:00", "11:15", task=2)

        demo = tasks_stats.snapshot(self.db, "hour", NOW, watcher_task=1, project="DEMO")
        self.assertEqual((demo["project"], demo["activity"]["completions"], demo["peer_requests"]["opened"]), ("DEMO", 1, 1))
        self.assertEqual({task["key"] for task in demo["activity"]["tasks"]}, {"DEMO-2", "DEMO-3"})
        self.assertEqual(demo["ticket_flow"]["start_to_done"]["median_seconds"], 900)
        self.assertEqual(demo["worker_hours"]["elapsed_seconds"], 900)
        self.assertEqual((demo["buckets"][0]["dris"], demo["buckets"][0]["workers"]), (1, 1))
        self.assertNotIn("watcher_measurements", demo)
        default = tasks_stats.snapshot(self.db, "hour", NOW, watcher_task=1, project="T")
        self.assertEqual(default["peer_requests"]["opened"], 0)
        self.assertEqual(default["watcher_measurements"], {"cohorts": []})

    def test_legacy_board_without_typed_events_or_peer_asks(self):
        self.event(1, "start", "Avery", "11:00", "in_progress")
        self.event(1, "done", "Avery", "11:05", "done")
        self.event(2, "add", "Avery", "11:00", "ready")
        self.event(3, "done", "Avery", "12:00", "done")
        self.db.execute("UPDATE events SET at = REPLACE(at, 'Z', '+00:00')")
        self.db.execute("DROP TABLE peer_asks")
        self.db.execute("ALTER TABLE events DROP COLUMN context")

        stats = tasks_stats.snapshot(self.db, "hour", NOW, watcher_task=1)
        self.assertEqual((stats["ticket_flow"]["new"], stats["ticket_flow"]["done"]), (1, 1))
        self.assertEqual(stats["activity"]["events"], 3)
        self.assertEqual(stats["ticket_flow"]["start_to_done"]["median_seconds"], 300)
        self.assertEqual(stats["peer_requests"]["opened"], 0)
        self.assertIsNone(stats["peer_requests"]["timings"]["add_to_result"]["median_seconds"])
        self.assertNotIn("watcher_measurements", stats)

    def test_counts_partition_activity_and_keep_half_open_utc_boundaries(self):
        self.event(1, "start", "Avery", "10:55", "in_progress")
        self.event(1, "update", "Avery", "11:00", "in_progress")
        self.event(1, "transfer", "Avery", "11:10", "ready")
        self.event(1, "start", "Blake", "11:20", "in_progress")
        self.event(1, "done", "Blake", "11:30", "done")
        self.event(1, "source-event", "TaskNote", "11:45", "done")
        self.event(1, "log", "Avery", "12:00", "done")
        self.event(2, "add", "Avery", "11:30", "ready")
        self.db.execute(
            "INSERT INTO sources (id, kind, source_key, target) VALUES (1, 'tasknote', 'private-key', '/secret/notebook.md')"
        )
        self.db.execute("INSERT INTO task_sources (task_id, source_id) VALUES (1, 1)")

        hour = tasks_stats.snapshot(self.db, "hour", NOW)
        activity = hour["activity"]
        self.assertEqual((hour["from"], hour["to"], hour["bucket_seconds"]),
                         ("2026-11-20T11:00:00Z", "2026-11-20T12:00:00Z", 300))
        self.assertEqual((activity["events"], activity["completions"], activity["tasknote_events"]), (6, 1, 1))
        self.assertEqual(tasks_stats.snapshot(self.db, "hour", NOW, counts_only=True), {
            "period": "hour", "project": None, "from": hour["from"], "to": hour["to"],
            "recorded_subagent_launches": 0,
            "activity": {key: activity[key] for key in (
                "events", "completions", "tasknote_events", "task_count", "agent_count", "other_events",
            )},
        })
        self.assertEqual((activity["task_count"], activity["agent_count"], activity["other_events"]), (2, 1, 3))
        self.assertEqual(activity["tasks"][0], {
            "id": 1, "key": "T-1", "title": "Transferred work", "state": "done", "events": 5, "completions": 1, "tasknote_events": 1,
            "has_tasknote": 1,
        })
        self.assertEqual(activity["agents"], [
            {"name": "Avery Agent", "events": 3, "completions": 0, "avatar_url": None},
        ])
        self.assertNotIn("Private body", str(hour))
        self.assertNotIn("/secret", str(hour))
        self.assertNotIn("Blake Human", str(hour))
        for period, start, count, width in (
            ("day", "2026-11-19T12:00:00Z", 24, 3600),
            ("week", "2026-11-13T12:00:00Z", 28, 21600),
        ):
            stats = tasks_stats.snapshot(self.db, period, NOW)
            self.assertEqual((stats["from"], stats["to"], stats["bucket_seconds"]),
                             (start, "2026-11-20T12:00:00Z", width))
            self.assertEqual(len(stats["buckets"]), count)
            self.assertEqual(stats["activity"]["events"], 7)

    def test_counts_cover_more_than_the_ranked_page_without_returning_its_rows(self):
        size = tasks_stats.ROW_LIMIT + 1
        for i in range(size):
            actor = f"Agent-{i}"
            self.db.execute(
                "INSERT INTO board_principals (server_id, kind, subject, ledger_key, name) "
                "VALUES ('fixture', 'agent', ?, ?, ?)", (actor, actor, actor),
            )
            self.db.execute("INSERT INTO tasks (id, title, dri, brief) VALUES (?, 'Fixture', ?, '')", (100 + i, actor))
            self.event(100 + i, "add", actor, "11:00", "ready")
        full = tasks_stats.snapshot(self.db, "week", NOW)["activity"]
        counts = tasks_stats.snapshot(self.db, "week", NOW, counts_only=True)["activity"]
        self.assertEqual((len(full["tasks"]), len(full["agents"])), (tasks_stats.ROW_LIMIT,) * 2)
        self.assertEqual((counts["task_count"], counts["agent_count"], counts["events"]), (size,) * 3)
        self.assertIs(type(full["other_events"]), int)
        self.assertEqual(counts, {k: v for k, v in full.items() if isinstance(v, int)})

    def test_activity_rankings_reuse_the_series_through_both_group_limits(self):
        # Equal names straddle the page cutoff. The actor key breaks ranking ties,
        # while the chart retains its original encounter order.
        # Keep the 40-name group first under both binary and linguistic
        # collations. Agent-24 must be the last row on the 25-item page.
        same_first = self.db.execute("SELECT 'Same' < 'Équipe'").fetchone()[0]
        first, second = ("Same", "Équipe") if same_first else ("Équipe", "Same")
        for i in range(65):
            actor = f"Agent-{i:02}"
            name = first if i < 40 else second
            self.db.execute(
                "INSERT INTO board_principals (server_id, kind, subject, ledger_key, name) "
                "VALUES ('fixture', 'agent', ?, ?, ?)", (actor, actor, name),
            )
        for i in range(257):
            self.db.execute("INSERT INTO tasks (id, title, dri, brief) VALUES (?, 'Fixture', 'Avery', '')",
                            (100 + i,))

        def check(tasks, agents, reuse):
            with self.trace() as statements:
                activity = tasks_stats.snapshot(self.db, "hour", NOW)["activity"]
            self.assertEqual((activity["task_count"], activity["agent_count"]), (tasks, agents))
            # PG always ranks in SQL so its collation is preserved.
            reuse = reuse and not self.postgres_dsn
            queries = " ".join(statements)
            self.assertEqual("GROUP BY events.actor" in queries, not reuse)
            self.assertEqual("COUNT(*) OVER () AS group_count" in queries, not reuse)
            with patch.object(tasks_stats, "TASK_GROUP_LIMIT", 0):
                reference = tasks_stats.snapshot(self.db, "hour", NOW)["activity"]
            self.assertEqual(json.dumps(activity), json.dumps(reference))
            return activity

        check(0, 0, True)
        for i in range(256):
            actor = f"Agent-{63 - i % 64:02}"
            self.event(100 + i, "done" if i % 64 == 39 else "add", actor,
                       "11:01" if i % 2 else "11:55", "done" if i % 64 == 39 else "ready")
        page = check(256, 64, True)
        self.assertEqual([row["id"] for row in page["tasks"]], list(range(100, 125)))
        self.assertEqual([row["name"] for row in page["agents"]], [first] * 25)
        self.assertEqual([row["completions"] for row in page["agents"]], [0] * 24 + [4])
        # Another event for known groups must not trigger fallback at the limit.
        self.event(100, "log", "Agent-63", "11:56", "ready")
        check(256, 64, True)
        extra = self.event(356, "log", "Agent-63", "11:57", "ready")
        check(257, 64, False)
        self.db.execute("DELETE FROM events WHERE id = ?", (extra,))
        self.event(100, "log", "Agent-64", "11:58", "ready")
        check(256, 65, False)

    def test_live_activity_includes_events_from_the_current_partial_second(self):
        self.event(1, "log", "Avery", "11:00", "ready")
        self.event(2, "log", "Avery", "12:00", "ready")
        self.event(3, "log", "Avery", "12:01", "ready")

        activity = tasks_stats.snapshot(self.db, "hour", NOW.replace(microsecond=500_000))["activity"]

        self.assertEqual(activity["events"], 1)
        self.assertEqual([task["id"] for task in activity["tasks"]], [2])
        self.assertEqual(activity["agents"][0]["events"], 1)

    def test_current_task_state_is_independent_of_window_completions(self):
        self.event(1, "done", "Avery", "10:55", "done")
        self.event(1, "log", "Avery", "11:10", "in_progress")
        self.event(1, "source-event", "TaskNote", "11:15", "waiting")
        self.event(2, "start", "Avery", "11:20", "in_progress")
        self.event(2, "wait", "Avery", "12:00", "waiting")
        self.event(3, "log", "Quinn", "11:30", "in_progress")
        self.event(4, "done", "Avery", "11:40", "done")

        activity = tasks_stats.snapshot(self.db, "hour", NOW)["activity"]
        self.assertEqual(
            {row["id"]: (row["state"], row["completions"]) for row in activity["tasks"]},
            {1: ("done", 0), 2: ("waiting", 0), 3: (None, 0), 4: ("done", 1)},
        )
        self.assertEqual(activity["completions"], 1)
        self.assertEqual(activity["agents"], [{"name": "Avery Agent", "events": 3, "completions": 1, "avatar_url": None}])

    def test_agent_avatars_follow_verified_keys_without_changing_groups(self):
        self.db.execute(
            "UPDATE board_principals SET avatar_digest = 'board-photo' WHERE ledger_key = 'Avery'",
        )
        self.db.execute(
            """
            INSERT INTO board_principals (server_id, kind, subject, ledger_key, name)
            VALUES ('fixture', 'agent', 'fixture-c', 'Other agent key', 'Avery Agent')
            """,
        )
        self.batch(
            """
            INSERT INTO board_assignee_imports (ledger_key, subject, username, name, description, avatar_digest)
            VALUES (?, ?, 'avery', 'Avery Agent', 'Profile description', 'imported-photo')
            """,
            (("Avery", "fixture-a"), ("Other agent key", "fixture-c"), ("Avery Agent", "import-only")),
        )
        self.event(1, "log", "Avery", "11:10", "ready")
        self.event(1, "log", "Avery", "11:20", "ready")
        self.event(1, "done", "Other agent key", "11:30", "done")
        self.event(1, "log", "Avery Agent", "11:40", "done")

        base = "https://tasks.example.test/tasks"
        activity = tasks_stats.snapshot(self.db, "hour", NOW, base=base)["activity"]
        self.assertEqual((activity["agent_count"], activity["other_events"]), (2, 1))
        self.assertEqual(activity["agents"], [
            {"name": "Avery Agent", "events": 2, "completions": 0,
             "avatar_url": base + "/api/v1/avatars/fixture-a/board-photo"},
            {"name": "Avery Agent", "events": 1, "completions": 1,
             "avatar_url": base + "/api/v1/assignee-avatar/fixture-c/imported-photo"},
        ])

    def test_ticket_flow_drives_sqlite_from_ids_only(self):
        self.event(1, "add", "Blake", "09:00", "ready")
        self.event(1, "start", "Blake", "10:00", "in_progress")
        self.event(1, "done", "Blake", "11:15", "done")
        self.event(1, "add", "Blake", "11:20", "ready")
        with self.trace() as statements:
            flow = tasks_stats.snapshot(self.db, "hour", NOW, project="T")["ticket_flow"]
        self.assertEqual((flow["new"], flow["done"]), (0, 1))
        self.assertEqual(flow["start_to_done"]["median_seconds"], 4500)
        sql, = (q for q in statements if "events.id <= completions.last_done" in q)
        self.assertEqual("recent AS MATERIALIZED" in sql, not self.postgres_dsn and sqlite3.sqlite_version_info >= (3, 35, 0))

    def test_ticket_flow_sqlite_version_boundary_and_postgres_fallback(self):
        scope = tasks_stats.task_scope(self.db, "T")
        bounds = (DAY + "11:00:00", DAY + "12:00:00")

        def capture(engine, version):
            db = Mock(spec=engine)
            db.execute.return_value = []
            with patch.object(sqlite3, "sqlite_version_info", version):
                tasks_stats.ticket_flow(db, scope, "events.context", bounds, int(NOW.timestamp()) - 3600,
                                        300, 12, tasks_stats.Lifecycle(), {})
            query, bindings = db.execute.call_args.args
            self.assertEqual(bindings, (*scope[1], *bounds))
            return query

        stock = capture(tasks_storage.Postgres, (3, 46, 1))
        self.assertNotIn("CROSS JOIN", stock)
        self.assertIn("recent AS (", stock)
        self.assertEqual(capture(sqlite3.Connection, (3, 34, 1)), stock)
        for version in ((3, 35, 0), (3, 46, 1)):
            with self.subTest(version=version):
                query = capture(sqlite3.Connection, version)
                self.assertIn("recent AS MATERIALIZED", query)
                self.assertIn("FROM completions CROSS JOIN events", query)
                self.assertIn("FROM relevant CROSS JOIN events", query)

    def test_ticket_flow_bounds_first_add_work_with_action_index_last(self):
        # Existing ledgers can have these indexes in either creation order.
        self.db.execute("CREATE INDEX IF NOT EXISTS events_task ON events(task_id, id)")
        self.db.execute("DROP INDEX IF EXISTS events_action")
        self.db.execute("CREATE INDEX events_action ON events(action, id)")
        for task in range(10, 1010):
            self.db.execute("INSERT INTO tasks (id, title, dri, brief) VALUES (?, 'Past', 'Avery', '')", (task,))
            self.event(task, "add", "Avery", "11:00", "ready")
        self.event(10, "add", "Avery", "11:20", "ready")
        self.event(1, "add", "Blake", "11:30", "ready")
        self.event(1, "done", "Blake", "11:45", "done")

        # Bound VM work independently of machine speed.
        steps = 0

        def over_budget():
            nonlocal steps
            steps += 1
            return steps > 1000

        if self.postgres_dsn:
            from postgres_plan import query_plan
            self.db.execute("ANALYZE events")
            flow, nodes = query_plan(self.db, lambda: tasks_stats.snapshot(self.db, "hour", NOW, project="T")["ticket_flow"],
                                     "events.id <= completions.last_done")
            scans = [node for node in nodes if node.get("Relation Name") == "events"]
            self.assertTrue(scans)
            work = sum(node["Actual Loops"] * (node["Actual Rows"] + node.get("Rows Removed by Filter", 0))
                       for node in scans)
            self.assertLess(work, 100_000, scans)
        else:
            self.db.set_progress_handler(over_budget, 1000)
            try:
                flow = tasks_stats.snapshot(self.db, "hour", NOW, project="T")["ticket_flow"]
            finally:
                self.db.set_progress_handler(None, 0)
        self.assertEqual((flow["new"], flow["done"]), (1001, 1))

    def test_backdated_done_still_closes_a_later_timestamp_in_ledger_order(self):
        self.event(1, "start", "Avery", "11:00", "in_progress")
        self.event(2, "start", "Blake", "11:10", "in_progress")
        self.event(2, "done", "Blake", "10:59", "done")
        stats = tasks_stats.snapshot(self.db, "hour", NOW)
        self.assertEqual([bucket["dris"] for bucket in stats["buckets"]], [1] * 12)
        self.assertEqual(stats["ticket_flow"]["done"], 0)

    def test_dri_buckets_follow_historical_owners_and_explicit_status_transitions(self):
        for event in (
            (1, "start", "Avery", "10:55", "in_progress"),
            (1, "update", "Avery", "11:01", "in_progress"),
            (1, "transfer", "Avery", "11:10", "ready"),
            (1, "start", "Blake", "11:20", "in_progress"),
            (1, "wait", "Blake", "11:27", "waiting"),
            (1, "resume", "Blake", "11:40", "in_progress"),
            (1, "done", "Blake", "11:50", "done"),
            (2, "start", "Avery", "11:04", "in_progress"),
            (2, "park", "Avery", "11:06", "parked"),
            (3, "update", "Quinn", "11:15", "in_progress"),  # Unknown start.
            (3, "assign-human", "Quinn", "11:25", "human_review"),
            (4, "start", "Quinn", "11:55", "in_progress"),
            (5, "add", "Blake", "11:00", "ready"),
            (5, "start", "Blake", "12:00", "in_progress"),
        ):
            self.event(*event)
        stats = tasks_stats.snapshot(self.db, "hour", NOW)
        self.assertEqual([bucket["dris"] for bucket in stats["buckets"]], [1, 1, 0, 0, 1, 1, 0, 0, 1, 1, 0, 1])

    def test_bucket_peak_distinguishes_adjacent_actors_from_simultaneous_ones(self):
        self.event(1, "start", "Avery", "11:00", "in_progress")
        self.event(1, "wait", "Avery", "11:02", "waiting")
        self.event(2, "start", "Blake", "11:02", "in_progress")
        self.event(2, "done", "Blake", "11:04", "done")
        self.worker("Worker A", "reported", "11:00", "11:00", "11:02")
        self.worker("Worker B", "reported", "11:00", "11:02", "11:04")
        stats = tasks_stats.snapshot(self.db, "hour", NOW)
        self.assertEqual((stats["buckets"][0]["dris"], stats["buckets"][0]["workers"]), (1, 1))

        self.event(3, "start", "Quinn", "11:01", "in_progress")
        self.event(3, "park", "Quinn", "11:03", "parked")
        self.event(4, "start", "Avery", "11:00", "in_progress")
        self.event(4, "wait", "Avery", "11:01", "waiting")
        self.worker("Worker C", "reported", "11:00", "11:01", "11:03")
        self.worker("Worker A", "reported", "11:00", "11:00", "11:01")
        stats = tasks_stats.snapshot(self.db, "hour", NOW)
        self.assertEqual((stats["buckets"][0]["dris"], stats["buckets"][0]["workers"]), (2, 2))
        self.assertEqual((stats["buckets"][1]["dris"], stats["buckets"][1]["workers"]), (0, 0))

    def test_worker_duration_clipping_deduplication_and_coverage(self):
        self.worker("Agent", "collected", "10:50", "10:55", "11:05", "11:45")
        self.worker("Agent", "reported", "11:00", "11:02", "11:08")
        self.worker("Another", "stopped", "11:00", "11:05", finalized="11:15")
        self.worker("Open", "running", "11:02", "11:03")
        self.worker("Planned", "planned", "11:02")
        self.worker("Old", "reported", "10:00", "10:10", "10:20")
        self.worker("Invalid", "reported", "11:22", "11:33", "11:29")
        stats = tasks_stats.snapshot(self.db, "hour", NOW)
        self.assertEqual(stats["worker_hours"], {"elapsed_seconds": 1260, "measured_runs": 3,
                                                 "unclosed_runs": 1, "invalid_runs": 1})
        self.assertEqual([bucket["workers"] for bucket in stats["buckets"]], [1, 2, 1] + [0] * 9)
        self.assertNotIn("Private worker brief", str(stats))

    def test_stats_route_uses_board_audience_and_validates_window(self):
        with TemporaryDirectory() as directory:
            db = Path(directory) / "fixture.sqlite3"
            origin = "https://tasks.example.test"
            dsn = self.schema()

            def connect():
                return tasks_storage.Postgres(dsn) if dsn else sqlite3.connect(db)

            board = create_app(None if dsn else db, postgres_dsn=dsn, public_url=origin + "/tasks", portal_reader=True,
                               portal_upstream_token="fixture-portal", initial_project=("T", "Taskboard"))
            portal = board.test_client()
            path = "/tasks/api/v1/stats"
            count_path = path + "/counts"
            self.assertEqual(portal.get(count_path, base_url=origin).status_code, 403)
            denied = portal.get(path, base_url=origin)
            self.assertEqual(denied.status_code, 403)
            headers = {"X-Portal-Upstream-Token": "fixture-portal"}
            empty = portal.get(count_path, base_url=origin, headers=headers)
            self.assertEqual(empty.status_code, 200)
            self.assertEqual(empty.headers["Cache-Control"], "no-store")
            self.assertEqual(empty.get_json()["period"], "day")
            self.assertEqual(set(empty.get_json()["activity"].values()), {0})
            for query, status in (("?period=quarter", 400), ("?project=%21", 400), ("?project=OTHER", 404)):
                self.assertEqual(portal.get(count_path + query, base_url=origin, headers=headers).status_code, status)
            allowed = portal.get(path, base_url=origin, headers=headers)
            self.assertEqual(allowed.status_code, 200)
            self.assertEqual(allowed.get_json()["period"], "day")
            self.assertEqual(allowed.get_json()["activity"]["events"], 0)
            self.assertEqual(allowed.headers["Cache-Control"], "no-store")
            with closing(connect()) as connection, tasks_storage.write(connection):
                connection.execute("INSERT INTO tasks (id, title, dri, brief) VALUES (1, 'Ready to review', 'Avery', '')")
                now = int(datetime.now(timezone.utc).timestamp())
                tasks_core.record(connection, 1, "add", "Avery", "ready", "Fixture", None, [], at=tasks_stats.utc_text(now - 60))
                started = tasks_core.record(connection, 1, "start", "Avery", "in_progress", "Fixture", None, [], at=tasks_stats.utc_text(now - 30))
            saved = portal.get(path + "?period=hour", base_url=origin, headers=headers)
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(saved.get_json()["activity"]["tasks"], [{
                "id": 1, "key": "T-1", "title": "Ready to review", "state": "in_progress", "events": 2, "completions": 0,
                "tasknote_events": 0, "has_tasknote": 0,
                "reported_progress": {"id": started, "at": tasks_stats.utc_text(now - 30)},
            }])
            invalid = portal.get(path + "?period=quarter", base_url=origin, headers=headers)
            self.assertEqual(invalid.status_code, 400)
            with closing(connect()) as connection, tasks_storage.write(connection):
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM events").fetchone()[0], 2)
                svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8"><rect width="8" height="8"/></svg>'
                digest = sha256(svg).hexdigest()
                connection.execute(
                    """
                    INSERT INTO board_principals (server_id, kind, subject, ledger_key, name, avatar, avatar_digest)
                    VALUES ('fixture', 'agent', 'fixture-agent', 'Agent key', 'Fixture agent', ?, ?)
                    """, (svg, digest),
                )
                connection.execute("INSERT INTO projects (prefix, title) VALUES ('DEMO', 'Demo project')")
                connection.execute(
                    """
                    INSERT INTO tasks (id, title, dri, brief, project_prefix, project_number)
                    VALUES (2, 'Sample', 'Agent key', '', 'DEMO', 1)
                    """
                )
                connection.execute(
                    """
                    INSERT INTO events (task_id, action, actor, at, state, note, links)
                    VALUES (2, 'add', 'Agent key', ?, 'ready', 'Read the sample', '[]')
                    """, (tasks_stats.utc_text(int((datetime.now(timezone.utc) - timedelta(minutes=1)).timestamp())),),
                )
            avatar_path = f"/tasks/api/v1/avatars/fixture-agent/{digest}"
            with closing(portal.get(path, base_url=origin, headers=headers)) as stats:
                self.assertEqual(stats.get_json()["activity"]["agents"], [
                    {"name": "Fixture agent", "events": 1, "completions": 0, "avatar_url": origin + avatar_path},
                ])
                self.assertEqual([(row["id"], row["key"]) for row in stats.get_json()["activity"]["tasks"]],
                                 [(1, "T-1"), (2, "DEMO-1")])
            with closing(portal.get(path + "?period=hour&project=DEMO", base_url=origin, headers=headers)) as stats:
                self.assertEqual(stats.status_code, 200)
                self.assertEqual(stats.get_json()["ticket_flow"]["new"], 1)
                self.assertEqual([row["key"] for row in stats.get_json()["activity"]["tasks"]], ["DEMO-1"])
            self.assertEqual(portal.get(path + "?project=OTHER", base_url=origin, headers=headers).status_code, 404)
            self.assertEqual(portal.get(path + "?project=%21", base_url=origin, headers=headers).status_code, 400)
            with closing(portal.get("/tasks/api/v1/tasks/DEMO-1", base_url=origin, headers=headers)) as detail:
                task = detail.get_json()["task"]
                self.assertEqual((task["id"], task["key"], task["title"]), (2, "DEMO-1", "Sample"))
            with closing(portal.get(avatar_path, base_url=origin)) as denied:
                self.assertEqual(denied.status_code, 403)
            with closing(portal.get(avatar_path, base_url=origin, headers=headers)) as photo:
                self.assertEqual((photo.status_code, photo.mimetype, photo.data), (200, "image/svg+xml", svg))
