"""Exercise the optional operator job against disposable service ledgers."""

from contextlib import closing
from hashlib import sha256
import json
import os
import unittest
from unittest.mock import Mock, patch

from tasks_extensions import configuration
from tasks_github_budget import ScheduledReadBudget
import tasks_service
from tasks_storage import ScheduleBoard, worker_runtime, write
import test_tasks_service as service
from taskboard_server import extension_tick, main_ci as watcher, main_ci_extension as job, managed_ready_service


BOARD = "https://fixture.invalid/tasks"
ACTOR = "watcher:T:github-events"


HEALTHY = {"merge_discovery_warning": None, "merge_coverage": {"stale": 0, "unknown_age": 0}}


class IntakeTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        if self.postgres_dsn:
            tasks_service.prepare_postgres(self.board.postgres_dsn, BOARD, service.SERVER, initial_project=("T", "Tasks"))
        else:
            tasks_service.prepare(self.board.database, BOARD, service.SERVER, initial_project=("T", "Tasks"))
        with closing(self.board.connect()) as db, write(db):
            db.execute("INSERT INTO board_principals (server_id, kind, subject, ledger_key) VALUES (?, ?, ?, ?)",
                       (service.SERVER, "agent", "fixture", "Beacon"))
        self.config = configuration(json.dumps({"T": {"github-events": {"repository": watcher.REPO, "ci_jobs": {}}}}))
        self.cursor = self.board.scratch / "main-ci.json"
        self.grant = self.board.scratch / "grant.json"
        self.original = {"owner": "Beacon", "board": BOARD, "since": "2026-11-26", "attempts": {"41": 1}, "pending": []}
        self.cursor.write_text(json.dumps(self.original))
        self.grant.write_text(json.dumps({"actor": ACTOR, "owner": "Beacon", "board": BOARD, "project": "T",
                                          "repository": watcher.REPO, "workflow": watcher.WORKFLOW}))
        self.attempt = 1
        self.calls = []

    def transport(self, request):
        path = request.selector
        self.calls.append(path)
        headers = {"X-RateLimit-Remaining": "40", "X-RateLimit-Reset": "2000", "X-RateLimit-Resource": "core"}
        sha = "a" * 40
        run = {"id": 42, "workflow_id": watcher.WORKFLOW, "event": "push", "head_branch": "main",
               "head_repository": {"full_name": watcher.REPO}, "head_sha": sha, "status": "completed",
               "run_attempt": self.attempt, "conclusion": "failure" if self.attempt == 1 else "success"}
        if path == "/rate_limit":
            return 200, headers, {}
        if path.endswith("/branches/main"):
            return 200, headers, {"name": "main", "protected": True, "commit": {"sha": sha}}
        if "/workflows/" in path:
            return 200, headers, {"total_count": 1, "workflow_runs": [run]}
        if path.endswith("/attempts/1"):
            return 200, headers, dict(run, run_attempt=1, conclusion="failure")
        self.assertTrue(path.endswith("/attempts/1/jobs?per_page=100"))
        return 200, headers, {"total_count": 1, "jobs": [{"id": 61, "name": "Checks", "head_sha": sha,
                                                          "status": "completed", "conclusion": "failure"}]}

    def poll(self, transport=None):
        with closing(self.board.connect()) as db:
            budget = ScheduledReadBudget(db, transport=transport or self.transport, clock=lambda: 1000)
            return job.intake(db, self.config, budget, BOARD, directory=self.board.scratch)

    def test_restart_recovery_and_rewind(self):
        with patch.object(watcher, "write_json", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                self.poll()
        self.assertEqual(self.poll()[0]["action"], "already-recorded")
        self.assertEqual(json.loads(self.cursor.read_text())["pending"], [42])
        self.attempt = 2
        self.assertEqual(self.poll()[0]["action"], "record-activity")
        self.assertEqual(self.poll(), [])
        self.cursor.write_text(json.dumps(self.original))
        self.assertEqual([r["action"] for r in self.poll()], ["already-recorded"] * 2)
        saved = json.loads(self.cursor.read_text())
        self.assertEqual(saved["attempts"], {"41": 1, "42": 2})
        self.assertEqual(saved["pending"], [])
        with closing(self.board.connect()) as db:
            rows = db.execute("SELECT * FROM events ORDER BY id").fetchall()
            self.assertEqual([(r["actor"], r["action"]) for r in rows], [(ACTOR, "add"), (ACTOR, "log")])
            self.assertEqual(rows[0]["task_id"], rows[1]["task_id"])
            task = db.execute("SELECT * FROM tasks").fetchone()
            self.assertEqual(task["dri"], "Beacon")
            self.assertIn("/42/job/61", task["brief"])
            for i, row in enumerate(rows, 1):
                self.assertEqual(json.loads(row["links"])[0][1], f"{watcher.ACTIONS}/42/attempts/{i}")

    def test_existing_owner_creation_and_private_denial(self):
        from tasks_ring1 import mark_private

        self.poll()
        with closing(self.board.connect()) as db, write(db):
            db.execute("UPDATE events SET actor = 'Beacon' WHERE action = 'add'")
        self.cursor.write_text(json.dumps(self.original))
        self.attempt = 2
        self.assertEqual([r["action"] for r in self.poll()], ["already-recorded", "record-activity"])
        with closing(self.board.connect()) as db, write(db):
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)
            mark_private(db, "T", ["Beacon"])
        self.calls.clear()
        with self.assertRaises(PermissionError):
            self.poll()
        self.assertEqual(self.calls, [])

    def test_no_grant_revocation_and_removed_actor(self):
        original = self.grant.read_bytes()
        self.grant.write_text("{}")
        with self.assertRaises(PermissionError):
            self.poll()
        self.assertEqual(self.calls, [])
        self.grant.write_bytes(original)
        original_save = job.ledger.save_task

        def revoke(*args):
            self.grant.write_text("{}")
            return original_save(*args)

        with patch.object(job.ledger, "save_task", revoke), self.assertRaises(PermissionError):
            self.poll()
        self.grant.write_bytes(original)
        with closing(self.board.connect()) as db, write(db):
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 0)
            db.execute("INSERT INTO project_dri_removals VALUES (?, ?, '{}', '{}')", ("T", ACTOR))
        with self.assertRaises(PermissionError):
            self.poll()
        self.assertEqual(json.loads(self.cursor.read_text()), self.original)

    def test_shared_budget_backoff_survives_restart(self):
        result = self.poll(lambda request: (429, {"Retry-After": "60"}, {}))
        self.assertEqual(result, {"deferred": "github_rate_limited", "retry_at": 1060})
        self.assertEqual(self.poll(), result)
        self.assertEqual(self.calls, [])
        self.assertEqual(json.loads(self.cursor.read_text()), self.original)

    def hourly(self, *, real_refresh=False):
        ledger = (ScheduleBoard(self.board.scratch / "plan", self.board.postgres_dsn)
                  if self.postgres_dsn else self.board.database)
        runtime = self.enterContext(closing(worker_runtime(ledger)))
        env = {"TASKS_PROJECT_EXTENSIONS": json.dumps({"T": {"github-events": {
            "repository": watcher.REPO, "ci_jobs": {}}}}), "TASKS_MAIN_CI_STATE": str(self.board.scratch)}
        self.enterContext(patch.dict(os.environ, env))
        self.now = 10000
        self.budgets = []

        def budget(db, *, connection):
            self.assertEqual(connection, runtime.connection)
            result = ScheduledReadBudget(db, transport=self.transport, clock=lambda: 1000)
            self.budgets.append(result)
            return result

        self.enterContext(patch.object(extension_tick, "ScheduledReadBudget", budget))
        if not real_refresh:
            self.refresh = self.enterContext(patch.object(extension_tick, "refresh", return_value={
                "errors": [], "merge_coverage": {"stale": 0, "unknown_age": 0},
            }))
        self.hourly_runtime = runtime
        return lambda: extension_tick.HourlyExtensions(runtime, lambda: self.now).tick()

    def test_worker_policy_only_changes_t_and_reports_failure_stage(self):
        tick = self.hourly()
        serving = json.dumps({"T": {"github-events": {"repository": watcher.REPO, "merge": False}},
                              "OTHER": {"github-events": {"repository": "example/other"}}})
        os.environ["TASKS_PROJECT_EXTENSIONS"] = serving
        os.environ.pop("TASKS_HOURLY_T_CI_JOBS", None)

        def failure(stage, **discovery):
            worker = extension_tick.HourlyExtensions(self.hourly_runtime, lambda: self.now)
            worker.run(Mock(is_set=Mock(side_effect=[False, True])))
            self.assertEqual(worker.status, {"status": "failed", "at": self.now, "stage": stage, **discovery})
            self.assertEqual(json.loads(self.cursor.read_text()), self.original)

        failure("intake", **HEALTHY)
        os.environ["TASKS_HOURLY_T_CI_JOBS"] = '{"notify_dri":true}'
        with patch.object(extension_tick, "refresh", side_effect=ValueError("private payload")):
            failure("refresh")
        self.assertEqual(tick()["status"], "completed")
        hourly = self.refresh.call_args.args[2]
        interactive = configuration(os.environ["TASKS_PROJECT_EXTENSIONS"])
        self.assertIsNone(interactive["T"]["github-events"].ci_jobs)
        self.assertEqual(hourly["OTHER"], interactive["OTHER"])
        self.assertIsNone(hourly["T"]["github-events"].merge)
        self.assertTrue(hourly["T"]["github-events"].ci_jobs.notify_dri)
        self.assertEqual(json.loads(self.cursor.read_text())["pending"], [42])

    def test_hourly_policy_requires_matching_repository_and_valid_settings(self):
        self.hourly()
        os.environ["TASKS_HOURLY_T_CI_JOBS"] = '{"complete":true}'
        with self.assertRaises(ValueError):
            extension_tick.hourly_configuration()
        os.environ["TASKS_HOURLY_T_CI_JOBS"] = '{}'
        os.environ["TASKS_PROJECT_EXTENSIONS"] = '{"T":{"github-events":{"repository":"example/other"}}}'
        with self.assertRaises(ValueError):
            extension_tick.hourly_configuration()

    def test_operator_snapshot_limits_merge_discovery_to_current_counts(self):
        self.hourly()
        del os.environ["TASKS_MAIN_CI_STATE"]
        worker = extension_tick.HourlyExtensions(self.hourly_runtime, lambda: self.now)
        path = self.board.scratch / "operator.json"
        for counts, warning in [((2, 1), "stale"), ((0, 1), "unknown_age"), ((0, 0), None), (None, None)]:
            with self.subTest(counts=counts):
                report = {"errors": [], "merge_audit": {"private": "payload"}}
                expected = {"status": "completed", "at": self.now}
                if counts is not None:
                    coverage = {"stale": counts[0], "unknown_age": counts[1]}
                    report["merge_coverage"] = {**coverage, "private": "payload"}
                    expected.update(merge_coverage=coverage, merge_discovery_warning=warning)
                self.refresh.return_value = report
                worker.run(Mock(is_set=Mock(side_effect=[False, True])))
                snapshots = []

                def capture(delay):
                    snapshots.append(json.loads(path.read_text())["extensions"])
                    return True

                with patch.object(worker, "run"):
                    managed_ready_service.serve(path, self.board.scratch, None, None, None, [],
                                                Mock(wait=capture), None, extensions=worker, planned=True)
                self.assertEqual(snapshots, [expected])
                self.now += 3600
        self.assertEqual(self.refresh.call_count, 4)
        self.assertEqual(self.calls, [])

    def test_hourly_refresh_then_catch_up_once_after_restart(self):
        tick = self.hourly()
        self.assertEqual(tick(), {"status": "completed", "at": 10000, **HEALTHY})
        self.assertEqual(self.refresh.call_args.kwargs["require_reads"], self.budgets[0].require)
        self.assertEqual(self.calls.count("/rate_limit"), 1)
        self.assertEqual(json.loads(self.cursor.read_text())["pending"], [42])
        self.now += 100
        self.assertEqual(tick(), {"status": "completed", "at": 10000})
        self.assertEqual(len(self.budgets), 1)
        self.attempt = 2
        self.now += 5 * 3600
        self.assertEqual(tick()["at"], self.now)
        self.assertEqual(tick()["at"], self.now)
        self.assertEqual(self.refresh.call_count, 2)
        self.assertEqual(self.calls.count("/rate_limit"), 2)
        self.assertEqual(json.loads(self.cursor.read_text())["attempts"], {"41": 1, "42": 2})
        with closing(self.board.connect()) as db:
            rows = db.execute("SELECT task_id, action FROM events ORDER BY id").fetchall()
            self.assertEqual([r["action"] for r in rows], ["add", "log"])
            self.assertEqual(rows[0]["task_id"], rows[1]["task_id"])

    def test_refresh_errors_and_rate_limit_preserve_the_cursor(self):
        tick = self.hourly()
        self.now = 1000  # Match the fixture's scheduled budget clock.
        report = self.refresh.return_value
        report["errors"] = ["upstream"]
        self.assertEqual(tick(), {"status": "failed", "at": self.now, "stage": "refresh", **HEALTHY})
        report["errors"] = []
        report["deferred"] = {"reason": "github_rate_limited"}
        report["merge_coverage"]["stale"] = 1
        self.assertEqual(tick(), {"status": "deferred", "at": self.now, "stage": "refresh",
                                  "reason": "github_rate_limited", "merge_discovery_warning": "stale",
                                  "merge_coverage": {"stale": 1, "unknown_age": 0}})
        del report["deferred"]
        self.assertEqual(self.calls, [])
        expected = {"status": "deferred", "at": self.now, "stage": "intake",
                    "reason": "github_rate_limited", "retry_at": 1060, "merge_discovery_warning": "stale",
                    "merge_coverage": {"stale": 1, "unknown_age": 0}}
        with patch.object(self, "transport", return_value=(429, {"Retry-After": "60"}, {})):
            self.assertEqual(tick(), expected)
        self.assertEqual(tick(), expected)
        self.assertEqual(self.calls, [])
        self.assertEqual(json.loads(self.cursor.read_text()), self.original)

    def test_private_deferral_status_and_checkpoint_recovery(self):
        self.hourly()
        worker = extension_tick.HourlyExtensions(self.hourly_runtime, lambda: self.now)
        report = self.refresh.return_value
        with patch.object(job, "intake", return_value={}) as intake:
            self.assertEqual(worker.tick()["status"], "completed")
            previous = self.now
            self.now += 3600
            for detail in ({"payload": "private"}, "private", {"reason": ["private"], "retry_at": True},
                           {"reason": "https://private.invalid", "retry_at": "private"},
                           {"retry_at": self.now}, {"retry_at": 10**12}):
                report["deferred"] = detail
                self.assertEqual(worker.tick(), {"status": "deferred", "stage": "refresh", "at": self.now,
                                                 **HEALTHY})
            report["deferred"] = {"reason": "github_headroom_reserved", "retry_at": self.now + 60}
            self.assertEqual(worker.tick(), {"status": "deferred", "stage": "refresh", "at": self.now,
                                             "reason": "github_headroom_reserved", "retry_at": self.now + 60,
                                             **HEALTHY})
            intake.assert_called_once()
            del report["deferred"]
            intake.return_value = {"deferred": {"private": 1}, "retry_at": -1}
            self.assertEqual(worker.tick(), {"status": "deferred", "stage": "intake", "at": self.now, **HEALTHY})
            with self.hourly_runtime.connection() as db:
                saved = db.execute("SELECT value FROM board_settings WHERE key = ?", (worker.key,)).fetchone()
                self.assertEqual(int(saved[0]), previous)
            intake.return_value = {}
            self.assertEqual(worker.tick(), {"status": "completed", "at": self.now, **HEALTHY})
            self.assertEqual(worker.tick(), {"status": "completed", "at": self.now})

    def test_refresh_only_without_main_ci_state(self):
        tick = self.hourly()
        del os.environ["TASKS_MAIN_CI_STATE"]
        self.assertEqual(tick()["status"], "completed")
        self.refresh.assert_called_once()
        self.assertEqual(self.calls, [])
        self.assertEqual(json.loads(self.cursor.read_text()), self.original)

    def test_pi_rule_requires_the_running_release_before_intake(self):
        tick = self.hourly(real_refresh=True)
        configured = json.loads(os.environ["TASKS_PROJECT_EXTENSIONS"])
        configured["T"]["github-events"]["deployment"] = {"provider": "pi", "environment": "Production"}
        os.environ["TASKS_PROJECT_EXTENSIONS"] = json.dumps(configured)
        release = self.board.scratch / "running"
        release.mkdir()
        with patch.object(extension_tick, "CHECKOUT", release):
            self.assertEqual(tick(), {"status": "failed", "at": self.now, "stage": "refresh", **HEALTHY})
            self.assertEqual(self.calls, [])
            self.assertEqual(json.loads(self.cursor.read_text()), self.original)
            (release / "SHA256SUMS").write_bytes(b"fixture")
            (release.parent / "active-release.json").write_text(json.dumps({
                "manifest": sha256(b"fixture").hexdigest(), "commit": "b" * 40,
                "built_at": "2026-12-29T03:00:00Z", "deployed_at": "2026-12-29T03:10:00Z",
            }))
            self.assertEqual(tick()["status"], "completed")
            self.assertEqual(json.loads(self.cursor.read_text())["pending"], [42])
