"""Exercise report-only checks on the scheduled GitHub path."""
from contextlib import closing
import json
from unittest.mock import patch

import tasks_extensions as ext
import tasks_github_extensions as reader
import tasks_ring1
from tasks_github import GitHubReader
from tasks_storage import write
from test_tasks_github_conflicts import link_ticket, METADATA
import test_tasks_service as fixtures


class MergeRotationTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.config = ext.configuration(json.dumps({"T": {"github-events": {
            "repository": "example/board", "merge": {},
        }}}))
        self.app = self.board.app(portal_reader=True, project_extensions=self.config)
        self.author, self.owner = self.board.login(self.app, "Avery")
        self.watcher, self.key = self.board.login(self.app, "Sam")
        ticket = link_ticket(self.board, self.author, "T")
        self.url = f"/api/v1/tasks/{ticket}/watch"
        self.watch("inbox_only")
        self.db = self.enterContext(closing(self.board.connect()))

    def watch(self, mode):
        self.board.call(self.watcher, self.url, method="POST", json={"watch_mode": mode})

    def tick(self):
        calls = []
        def transport(request):
            calls.append(request.full_url)
            return 200, {}, {"state": "closed", "merged": True, "merge_commit_sha": "a" * 40,
                             "merged_at": "2026-12-25T08:00:00Z"}
        result = reader.refresh(self.db, GitHubReader(transport=transport), self.config,
                                board_url=fixtures.ORIGIN + fixtures.BASE, report_coverage=True)
        self.assertEqual(calls, [METADATA])
        self.assertFalse(result["errors"])
        return result["merge_audit"]

    def test_missing_intake(self):
        with patch("tasks_github.record_pull_merge", return_value=False):
            self.assertEqual(self.tick(), dict(partial=False, links=1, intake_gaps=1, eligible=0, projection_gaps=0, attention=True))

    def test_missing_status(self):
        with patch("tasks_extensions.save_status"):
            self.assertEqual(self.tick(), dict(partial=False, links=1, intake_gaps=1, eligible=0, projection_gaps=0, attention=True))

    def test_projection_and_replay(self):
        expected = dict(partial=False, links=1, intake_gaps=0, eligible=1, projection_gaps=0, attention=False)
        self.assertEqual(self.tick(), expected)
        with patch("taskboard_server.unified_inbox.watch_visible", return_value=None):
            self.assertEqual(self.tick(), dict(expected, projection_gaps=1, attention=True))
        self.assertEqual(self.tick(), expected)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM extension_deliveries").fetchone()[0], 1)
        self.watch("summary_only")
        self.assertEqual(self.tick(), dict(expected, eligible=0))
        self.watch("summary_and_inbox")
        self.assertEqual(self.tick(), dict(expected, eligible=0))

    def test_revoked_visibility(self):
        self.assertEqual(self.tick()["eligible"], 1)
        with write(self.db):
            tasks_ring1.mark_private(self.db, "T", [self.owner, "watcher:T:github-events"])
        self.assertEqual(self.tick()["eligible"], 0)

    def test_full_attempts_rotate(self):
        def first_two():
            return [r["id"] for r in reader._metadata_sources(self.db, self.config, limit=2)]
        old = first_two()[0]
        with write(self.db):
            ext.save_status(self.db, old, "draft", "2026-01-01T00:00:00Z")
        for n in range(5, 9):
            link_ticket(self.board, self.author, "T", f"https://github.com/example/board/pull/{n}")
        second, new = first_two()
        self.assertNotEqual(new, old)
        self.assertEqual(second, old)
        with write(self.db):
            ext.save_status(self.db, new, "draft", "2026-01-02T00:00:00Z", metadata_only=True)
        self.assertEqual(first_two(), [old, new])
        self.assertEqual(reader._coverage(self.db, self.config)["never_attempted_full"], 4)

    def test_spare_budget_and_spill(self):
        rows = [{"id": i, "checked_at": None if i < 8 else "2026-01-01T00:00:00Z"} for i in range(12)]
        def selected(pool):
            with patch.object(reader, "_unresolved", return_value=pool):
                return [r["id"] for r in reader._spare_pulls(self.db, self.config, set(), 8)]
        self.assertEqual(selected(rows), [0, 1, 2, 3, 4, 5, 8, 9])
        self.assertEqual(selected(rows[:9]), [0, 1, 2, 3, 4, 5, 6, 8])
        self.assertEqual(selected(rows[4:]), list(range(4, 12)))

    def test_one_slot_churn(self):
        from tasks_core import timestamp
        from datetime import datetime, timedelta
        old = reader._metadata_sources(self.db, self.config, limit=1)[0]["id"]
        start = datetime.fromisoformat(timestamp())
        with write(self.db):
            ext.save_status(self.db, old, "draft", (start - timedelta(hours=1)).isoformat())
        seen = []
        for i in range(6):
            now = (start + timedelta(hours=i+1)).isoformat().replace("+00:00", "Z")
            with patch("tasks_core.timestamp", return_value=now):
                link_ticket(self.board, self.author, "T", f"https://github.com/example/board/pull/{10+i}")
                picked = reader._metadata_sources(self.db, self.config, limit=1)[0]["id"]
                with write(self.db):
                    ext.save_status(self.db, picked, "draft", now)
                seen.append(picked)
        self.assertEqual(seen[0], old)
        self.assertNotEqual(seen[1], old)
        self.assertIn(old, seen[2:])

    def test_large_fanout(self):
        with write(self.db):
            for i in range(1000):
                self.db.execute("INSERT INTO task_watches (task_id, watcher, after_event) VALUES (1, ?, 0)",
                                (f"subscriber-{i:04d}",))
        self.assertEqual(self.tick(), dict(partial=True, links=1, eligible=16, intake_gaps=0,
                                           projection_gaps=0, attention=True))

    def test_link_cap(self):
        for _ in range(11):
            link_ticket(self.board, self.author, "T")
        report = self.tick()
        self.assertTrue(report["partial"] and report["attention"])
        self.assertEqual(report["links"], 10)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM extension_deliveries").fetchone()[0], 12)
