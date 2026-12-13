"""Exercise the optional operator job against disposable service ledgers."""

from contextlib import closing
import json
import os
import sys
import unittest
from unittest.mock import patch

from tasks_extensions import configuration
from tasks_github_budget import ScheduledReadBudget
import tasks_service
from tasks_storage import write
import test_tasks_service as service
from tools.checkout import ROOT

with patch.object(sys, "path", [str(ROOT / "tools/release"), *sys.path]):
    import main_ci_extension as job
    import watch_main_ci as watcher


BOARD = "https://fixture.invalid/tasks"
ACTOR = "watcher:T:github-events"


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
        with patch.dict(os.environ, {}, clear=True), patch.object(job.extension_tick, "main") as tick:
            job.main()
            tick.assert_called_once_with(after_refresh=None)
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
