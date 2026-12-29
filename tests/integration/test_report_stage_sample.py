"""Public Reports timing on the disposable fixed-server board."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from taskboard_server import report_stage_sample as reports, runtime_stage_sample as stages
import tasks_service
import test_tasks_service as fixtures


class ReportStageSampleTest(fixtures.BackendTestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.release = "a" * 40
        self.config = {stages.REPORT_CONFIG: json.dumps({
            "release": self.release, "slot": "A", "port": 4397, "claim_directory": directory,
            "expires_at": (stages.utc_now() + timedelta(minutes=14)).isoformat(),
        })}
        self.logger = Mock()
        self.probe = self.create()
        self.assertTrue((Path(directory) / stages.CLAIM).exists())

    def create(self, release=None):
        sample = stages.configuration(self.config, 4397, lambda: release or self.release)
        sample.arm(self.logger)
        self.addCleanup(sample.stop)
        return sample

    def output(self):
        records = [call.args[2] for call in self.logger.warning.call_args_list
                   if call.args[:2] == ("%s %s", reports.ReportAggregate.marker)]
        self.assertEqual(len(records), 1)
        self.assertLess(len(records[0]), 4096)
        self.assertNotIn("PRIVATE", records[0])
        data = json.loads(records[0])
        self.assertEqual(set(data), {"release", "slot", "stop_reason", "bucket_upper_ms", "complete", "scopes"})
        return data

    def test_one_window_and_expiry_during_get(self):
        self.assertIsNone(stages.configuration({}, 4397, lambda: self.release))
        with self.assertRaises(ValueError):
            stages.configuration({**self.config, stages.CONFIG: ""}, 4397, lambda: self.release)
        with self.assertRaises(ValueError):
            stages.configuration(self.config, 4398, lambda: self.release)
        self.assertIsNone(self.create("b" * 40).timer)
        self.assertIsNone(self.create().timer)
        request = self.probe.start(0, "T")
        with patch.object(stages, "monotonic", return_value=self.probe.deadline):
            self.probe.accept(request, 100)
        self.probe.stop()
        data = self.output()
        self.assertEqual(data["stop_reason"], "time_limit")
        self.assertEqual(data["complete"], {"T": False, "all": False})
        self.assertEqual(data["scopes"]["T"]["count"], 0)

    def test_negative_residual_stops_collection(self):
        timing = self.probe.start(0, "T")
        with patch.object(reports, "perf_counter_ns", return_value=10):
            timing.add("owner", timing.begin() - 5)
        self.probe.accept(timing, 4)
        self.assertEqual(self.output()["stop_reason"], "invalid")

    def test_concurrent_cap_and_inclusive_histogram(self):
        def row(scope):
            timing = self.probe.start(0, scope)
            timing.calls["owner"] = 1
            timing.sql = dict(open=2, execute=3, fetch=5)
            timing.elapsed.update(owner=25_000_000, rank=20_000_000, last=17_000_000, recent=18_000_000)
            return timing

        same = row("T")
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda item: self.probe.accept(item, 100_000_000), [same] * 10))
            self.assertEqual(self.probe.scopes["T"]["count"], 1)
            items = [row(key) for key in ("T", "all") for _ in range(50)]
            ordinals = list(pool.map(lambda item: self.probe.accept(item, 100_000_001), items))
        self.assertEqual(sorted(n for n in ordinals if n is not None), list(range(2, 61)))
        self.assertEqual(self.probe.attempts, 61)
        self.probe.stop()
        data = self.output()
        self.assertEqual(data["stop_reason"], "extra_attempts")
        self.assertEqual(data["complete"], {"T": False, "all": False})
        for key, count in (("T", 29), ("all", 30)):
            scope = data["scopes"][key]
            self.assertNotIn("p95_ns", scope)
            self.assertEqual(scope["leaders"]["activity"], 30)
            self.assertEqual(scope["over_100_ms_leaders"]["activity"], count)
            self.assertEqual(scope["hist"]["app"][7:9], [30 - count, count])

    def test_one_get_counts_every_render_and_discards_failures(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        app = board.app(portal_reader=True, runtime_stage_probe=self.probe)
        client = app.test_client()
        member, _ = board.login(app, "Avery")
        board.seed_ticket("PRIVATE", dri="Avery", step="Check.")
        path = "/api/v1/reports"
        baseline = {"view": "active", "summary": "true"}
        for key, selection in (("T", {"project": "T"}), ("all", {"scope": "all"})):
            args = {**baseline, **selection}
            scope = self.probe.scopes[key]
            with patch.object(reports, "perf_counter_ns", side_effect=range(10000)):
                board.call(client, path, query_string=args)
                calls = scope["calls"].copy()
                self.assertGreater(calls["owner"], 0)
                with patch.object(tasks_service.decision_edits, "authorize_disclosure", side_effect=[False, False, True]):
                    board.call(client, path, query_string=args)
                with patch.object(tasks_service.decision_edits, "authorize_disclosure", return_value=False):
                    board.call(client, path, query_string=args, status=503)
            self.assertEqual(scope["count"], 2)
            self.assertEqual(len(self.probe.durations[key]["database"]), 2)
            for name, count in calls.items():
                self.assertEqual(scope["calls"][name], 4 * count)
                self.assertEqual(scope["sums_ns"][name], 4 * count)
            sums = scope["sums_ns"]
            self.assertEqual(sums["app"], sum(sums[k] for k in (*reports.INTERVALS, "residual")))
        with patch.object(reports, "perf_counter_ns", side_effect=AssertionError):
            board.call(member, path, query_string=baseline)
            board.call(board.app(portal_reader=True).test_client(), path, query_string=baseline)
            for extra in ({"summary": "false"}, {"view": "idle"}, {"limit": 2}, {"hide_requests": "true"},
                          {"extra": "PRIVATE"}, {"view": ["active", "active"]}, {"before": "Avery"}):
                board.call(client, path, query_string={**baseline, **extra})
            board.call(client, path, query_string=baseline, method="HEAD")
        self.probe.stop()
        self.assertEqual(self.output()["stop_reason"], "worker_exit")

    def test_sql_wall_coverage_and_public_parity(self):
        from taskboard_server import summary_sql
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        app = board.app(portal_reader=True, runtime_stage_probe=self.probe)
        client = app.test_client()
        stock = board.app(portal_reader=True).test_client()
        member, owner = board.login(app, "Avery")
        ticket = board.seed_ticket("PRIVATE", dri=owner, step="Check.")
        board.action(member, "advance-task", {"id": ticket, "transition": "start", "note": "Check."})
        path = "/api/v1/reports"
        base = dict(summary="true", view="active", limit="10")
        with patch.object(summary_sql, "factory", side_effect=AssertionError):
            for reader in (member, stock):
                response = board.call(reader, path, query_string=dict(base, project="T"))
                self.assertNotIn("Taskboard-Sample-Ordinal", response.headers)
            board.call(client, path, query_string=dict(base, project=["T", "T"]))
            board.call(client, path, query_string=dict(base, scope="all", limit="20"))
            board.call(client, path, query_string=dict(base, project="T", limit="010"))
            self.assertEqual(self.probe.scopes["T"]["count"], 0)
        for key, args in (("T", dict(base, project="T")), ("all", dict(base, scope="all"))):
            expected = board.call(stock, path, query_string=args)
            self.assertTrue(expected.get_json()["items"])
            for i in range(30):
                response = board.call(client, path, query_string=args)
                ordinal = i + (1 if key == "T" else 31)
                self.assertEqual(response.headers.getlist("Taskboard-Sample-Ordinal"), [str(ordinal)])
                self.assertTrue(response.cache_control.no_store)
                self.assertEqual(expected.get_json(), response.get_json())
                self.assertRegex(response.headers["Server-Timing"], r"^app;dur=\d+$")
        after = board.call(client, path, query_string=args)
        self.assertNotIn("Taskboard-Sample-Ordinal", after.headers)
        result = self.output()
        self.assertEqual(result["stop_reason"], "observation_limit")
        for key in ("T", "all"):
            scope = result["scopes"][key]
            self.assertEqual(scope["sql_count"], 30)
            self.assertLessEqual(scope["p95_ns"]["database"], scope["p95_ns"]["app"])
            self.assertEqual(set(scope["p95_ns"]), {"open", "execute", "fetch", "cursor", "database", "app"})

    def admit(self, key):
        timing = self.probe.start(0, key)
        if timing is not None:
            timing.calls["owner"] = 1
            timing.sql = dict(open=1, execute=2, fetch=3)
            return self.probe.accept(timing, 10)

    def test_failed_qualifying_get_invalidates_a_full_sample(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        app = board.app(portal_reader=True, runtime_stage_probe=self.probe)
        client = app.test_client()
        board.seed_ticket("PRIVATE", dri="Avery", step="Check.")
        args = dict(summary="true", view="active", project="T")
        with patch.object(tasks_service.decision_edits, "authorize_disclosure", return_value=False):
            failed = board.call(client, "/api/v1/reports", query_string=args, status=503)
        self.assertNotIn("Taskboard-Sample-Ordinal", failed.headers)
        for key in ("T", "all"):
            for _ in range(30):
                self.admit(key)
        result = self.output()
        self.assertEqual(result["stop_reason"], "extra_attempts")
        self.assertFalse(any(result["complete"].values()))
        for scope in result["scopes"].values():
            self.assertNotIn("p95_ns", scope)

    def test_full_scope_arrival_counts_until_both_scopes_close(self):
        for key in ("T", "all"):
            for _ in range(30):
                self.admit(key)
            if key == "T":
                self.assertIsNone(self.probe.start(0, key))
        self.assertEqual(self.output()["stop_reason"], "extra_attempts")

    def test_displacement_can_leave_a_clean_terminal_but_break_client_sequence(self):
        self.assertEqual(self.admit("all"), 1)
        observed = [self.admit(key) for key in ("T", "all") * 30]
        self.assertEqual(observed, [*range(2, 61), None])
        self.assertTrue(all(self.output()["complete"].values()))

    def test_percentiles_use_per_request_sums(self):
        for key in ("T", "all"):
            for i in reversed(range(30)):
                timing = self.probe.start(0, key)
                timing.calls["owner"] = 1
                timing.sql = dict(open=2, execute=i + 1, fetch=30 - i)
                self.probe.accept(timing, 100 + i)
        result = self.output()
        for scope in result["scopes"].values():
            self.assertEqual(scope["p95_ns"], dict(open=2, execute=29, fetch=29, cursor=31, database=33, app=128))

    def test_sql_invalid(self):
        timing = self.probe.start(0, "T")
        timing.calls["owner"] = 1
        timing.sql = dict(open=2, execute=3, fetch=5)
        self.probe.accept(timing, 9)
        result = self.output()
        self.assertEqual(result["stop_reason"], "invalid")
        self.assertNotIn("p95_ns", result["scopes"]["T"])

    def test_cursor_iteration_and_fetch(self):
        from taskboard_server import summary_sql
        clock = dict.fromkeys(("open", "execute", "fetch"), 0)
        with patch.object(summary_sql, "perf_counter_ns", side_effect=range(100)):
            if self.postgres_dsn:
                from tasks_storage import Postgres

                db = summary_sql.traced_postgres(lambda: Postgres(self.postgres_dsn), clock)
            else:
                db = summary_sql.factory(clock)(":memory:")
            self.addCleanup(db.close)
            cur = db.execute("select 1 union all select 2 union all select 3")
            self.assertEqual(tuple(cur.fetchone()), (1,))
            self.assertEqual(list(map(tuple, cur.fetchmany(1))), [(2,)])
            self.assertEqual(list(map(tuple, cur)), [(3,)])
            result = (db if self.postgres_dsn else db.cursor()).execute("select 4")
            self.assertEqual(list(map(tuple, result.fetchall())), [(4,)])
            self.assertEqual(clock, dict(open=1, execute=2, fetch=5))

    def test_mixed_coverage_suppresses_both_percentiles(self):
        for key in ("T", "all"):
            for index in range(30):
                timing = self.probe.start(0, key)
                timing.calls["owner"] = 1
                timing.sql = None
                if key == "T" or index != 29:
                    timing.sql = dict(open=2, execute=3, fetch=5)
                self.probe.accept(timing, 15)
        result = self.output()
        for key, count in (("T", 30), ("all", 29)):
            self.assertEqual(result["scopes"][key]["sql_count"], count)
            self.assertNotIn("p95_ns", result["scopes"][key])
        self.assertFalse(result["complete"]["all"])
