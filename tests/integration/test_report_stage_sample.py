"""Public Reports timing on the disposable fixed-server SQLite board."""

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


class ReportStageSampleTest(unittest.TestCase):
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
            timing.elapsed.update(owner=25_000_000, rank=20_000_000, last=17_000_000, recent=18_000_000)
            return timing

        same = row("T")
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda item: self.probe.accept(item, 100_000_000), [same] * 10))
            self.assertEqual(self.probe.scopes["T"]["count"], 1)
            items = [row(key) for key in ("T", "all") for _ in range(50)]
            list(pool.map(lambda item: self.probe.accept(item, 100_000_001), items))
        self.probe.stop()
        data = self.output()
        self.assertEqual(data["stop_reason"], "observation_limit")
        self.assertEqual(data["complete"], {"T": True, "all": True})
        for key, count in (("T", 29), ("all", 30)):
            scope = data["scopes"][key]
            self.assertEqual(scope["leaders"]["activity"], 30)
            self.assertEqual(scope["over_100_ms_leaders"]["activity"], count)
            self.assertEqual(scope["hist"]["app"][7:9], [30 - count, count])

    def test_one_get_counts_every_render_and_discards_failures(self):
        board = fixtures.TasksServiceTest()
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
