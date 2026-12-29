"""Replay the bounded runtime-stage sample with signed, disposable board."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from taskboard_server import runtime_stage_sample as stages
import tasks_service
import test_tasks_service as fixtures


REVISION = "a" * 40
PORT = 4397
ACTION = "report-runtime-observation"
RUN = "123e4567-e89b-12d3-a456-426614174000"
NOW = datetime(2026, 12, 1, 17, 45, tzinfo=timezone.utc)


class SampleTimer:
    """Run the real callback on a deterministic clock."""

    def __init__(self, delay, action, args):
        self.delay = delay
        self.action, self.args = action, args
        self.cancelled = False
        self.started = False

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True

    def fire(self):
        if self.started and not self.cancelled:
            self.action(*self.args)


class RuntimeStageSampleTest(fixtures.BackendTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.wall = NOW
        self.seconds = 100.0
        self.ns = 0
        for target, replacement in {
            "utc_now": lambda: self.wall,
            "monotonic": lambda: self.seconds,
            "perf_counter_ns": lambda: self.ns,
            "Timer": SampleTimer,
        }.items():
            self.enterContext(patch.object(stages, target, replacement))
        self.enterContext(patch.object(tasks_service, "perf_counter_ns", lambda: self.ns))
        self.logger = Mock()

    def config(self, **fields):
        expected = {"release": REVISION, "slot": "A", "port": PORT,
                    "expires_at": (NOW + timedelta(minutes=15)).isoformat(), "claim_directory": str(self.directory)}
        return {stages.CONFIG: json.dumps({**expected, **fields})}

    def probe(self, **fields):
        return stages.configuration(self.config(**fields), PORT, lambda: REVISION)

    def emitted(self):
        return [json.loads(call.args[2]) for call in self.logger.warning.call_args_list
                if call.args[0] == "%s %s" and call.args[1] == stages.MARKER]

    def test_missing_config_and_wrong_slot_pin_never_claim(self):
        self.assertIsNone(stages.configuration({}, PORT, lambda: None))
        with self.assertRaises(ValueError):
            stages.configuration(self.config(), 4398, lambda: REVISION)
        duplicated = self.config()[stages.CONFIG].replace('"slot": "A"', '"slot": "B", "slot": "A"')
        with self.assertRaises(ValueError):
            stages.configuration({stages.CONFIG: duplicated}, PORT, lambda: REVISION)
        self.probe(release="b" * 40).arm(self.logger)
        self.probe(expires_at=(NOW + timedelta(minutes=15, seconds=1)).isoformat()).arm(self.logger)
        self.probe(expires_at=NOW.isoformat()).arm(self.logger)
        self.assertFalse((self.directory / stages.CLAIM).exists())
        self.assertEqual(self.emitted(), [])

    def test_cap_is_shared_by_threads_and_cannot_rearm_after_restart(self):
        probe = self.probe()
        probe.arm(self.logger)
        self.assertEqual(probe.timer.delay, 900)
        starts = [probe.start(0) for _ in range(150)]
        with ThreadPoolExecutor(max_workers=16) as executor:
            list(executor.map(lambda timing: probe.accept(timing, 600_000_000), starts))
        probe.stop()
        summary, = self.emitted()
        self.assertEqual(summary["accepted"], 120)
        self.assertEqual(summary["slow"], 120)
        self.assertEqual(summary["slow_largest_stage"]["unattributed"], 120)
        self.assertEqual(summary["stop_reason"], "observation_limit")
        self.assertTrue(summary["minimum_met"])
        self.assertEqual(summary["app"], [0, 120, 0, 0, 0])
        for counts in summary["stages"].values():
            self.assertEqual(sum(counts), 120)
        self.assertIsNone(probe.start(0))
        restarted = self.probe()
        restarted.arm(self.logger)
        self.assertIsNone(restarted.start(0))
        self.assertEqual(self.emitted(), [summary])
        self.assertEqual((self.directory / stages.CLAIM).stat().st_mode & 0o777, 0o600)

    def test_deadline_includes_silence_and_excludes_inflight_across_either_clock(self):
        for kind in ("utc", "elapsed", "silent"):
            with self.subTest(kind=kind), TemporaryDirectory() as private:
                self.directory = Path(private)
                self.wall, self.seconds = NOW, 100.0
                self.logger.reset_mock()
                probe = self.probe()
                probe.arm(self.logger)
                timer = probe.timer
                timing = probe.start(0)
                if kind == "silent":
                    self.seconds += 900
                    timer.fire()
                else:
                    if kind == "utc":
                        self.wall += timedelta(minutes=15)
                    else:
                        self.seconds += 900
                        self.wall -= timedelta(seconds=60)
                    probe.accept(timing, 700_000_000)
                self.assertIsNone(probe.start(0))
                timer.fire()
                summary, = self.emitted()
                self.assertEqual(summary["stop_reason"], "time_limit")
                self.assertEqual(summary["accepted"], 0)
                self.assertFalse(summary["minimum_met"])

    def test_minimum_requires_both_enough_reports_and_a_slow_witness(self):
        cases = ((29, 1, "time_limit", False), (30, 0, "time_limit", False),
                 (30, 1, "time_limit", True), (30, 1, "worker_exit", False))
        for count, slow, reason, qualifies in cases:
            with self.subTest(count=count, slow=slow, reason=reason), TemporaryDirectory() as private:
                self.directory = Path(private)
                self.logger.reset_mock()
                probe = self.probe()
                probe.arm(self.logger)
                for index in range(count):
                    probe.accept(probe.start(0), (500 if index < slow else 1) * 1_000_000)
                probe.stop(reason)
                summary, = self.emitted()
                self.assertEqual(summary["minimum_met"], qualifies)

    def test_signed_route_preserves_response_and_projects_only_fixed_timing_counts(self):
        def run(probe):
            fixture = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
            fixture.setUp()
            self.addCleanup(fixture.doCleanups)
            subject = fixture.provider.people["Avery"]["sub"]
            app = fixture.app(runtime_pilot=("T", subject), project_roster={subject: "Avery"},
                              api_usage=True, runtime_stage_probe=probe)
            client, _ = fixture.login(app, "Avery")
            if probe:
                with patch.object(app.logger, "warning", self.logger.warning):
                    probe.arm(app.logger)
                self.addCleanup(probe.stop)
            payload = {"project": "T", "observed_at": NOW.isoformat(), "state": "working", "run_id": RUN}

            def delay(operation, milliseconds):
                def delayed(*args, **kwargs):
                    self.ns += milliseconds * 1_000_000
                    return operation(*args, **kwargs)
                return delayed

            write = tasks_service.tasks_storage.write

            @contextmanager
            def measured_write(db):
                self.ns += 1_100_000_000
                with write(db) as connection:
                    yield connection
                self.ns += 2_100_000_000

            original_provider = fixtures.FixtureRaft.__call__

            def identity(provider, request):
                if request.full_url.endswith("/api/oauth/userinfo"):
                    self.ns += 510_000_000
                return original_provider(provider, request)

            bodies = []
            with (patch.object(fixtures.FixtureRaft, "__call__", identity),
                  patch.object(tasks_service.ledger, "timestamp", return_value=NOW.isoformat()),
                  patch.object(tasks_service.tasks_storage, "write", measured_write),
                  patch.object(tasks_service.runtime_observations, "record",
                               delay(tasks_service.runtime_observations.record, 2500)),
                  patch.object(tasks_service.tasks_api_usage, "record", delay(tasks_service.tasks_api_usage.record, 550)),
                  patch.object(app.logger, "warning", self.logger.warning)):
                for _ in range(2):
                    response = fixture.call(client, f"/api/v1/raft/{ACTION}", method="POST", json=payload)
                    bodies.append((response.get_json(), response.headers["Cache-Control"]))
                fixture.action(client, ACTION, {**payload, "state": "idle"}, status=409)
                fixture.action(client, ACTION, {**payload, "state": "bad"}, status=400)
                fixture.action(app.test_client(), ACTION, payload, status=401)
                fixture.action(client, "context")
                if probe:
                    probe.stop()
            with closing(fixture.connect()) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM runtime_observations").fetchone()[0], 1)
                self.assertEqual(db.execute(f"""SELECT SUM(calls) FROM {tasks_service.tasks_api_usage.TABLE}
                    WHERE category = 'POST report-runtime-observation' AND ticket = 0""").fetchone()[0], 4)
            return bodies

        baseline = run(None)
        self.assertEqual(self.emitted(), [])
        self.assertFalse((self.directory / stages.CLAIM).exists())
        self.assertEqual(run(self.probe()), baseline)
        summary, = self.emitted()
        self.assertEqual(summary["accepted"], 2)
        self.assertEqual(summary["usage_measured"], 2)
        self.assertEqual(summary["app"], [0, 0, 0, 0, 2])
        self.assertEqual(summary["stages"], {
            "identity_profile": [0, 2, 0, 0, 0], "sqlite_begin": [0, 0, 2, 0, 0],
            "transaction_body": [0, 0, 0, 2, 0], "commit": [0, 0, 0, 2, 0],
            "response_usage": [0, 2, 0, 0, 0], "unattributed": [2, 0, 0, 0, 0],
        })
        self.assertEqual(summary["slow_largest_stage"]["transaction_body"], 2)
        self.assertFalse(summary["minimum_met"])
        encoded = json.dumps(summary)
        for sensitive in ("Avery", fixtures.SERVER, RUN, "report-runtime-observation", "working"):
            self.assertNotIn(sensitive, encoded)

        slow_markers = [json.loads(call.args[2]) for call in self.logger.warning.call_args_list
                        if call.args[0] == "%s %s" and call.args[1] == "TASKBOARD_SLOW_REQUEST"]
        self.assertTrue(slow_markers)
        self.assertEqual(set(slow_markers[0]), {"route", "method", "status_class", "app_elapsed_ms", "completed_at"})
