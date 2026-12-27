"""Offline merge coverage under a saturated enrichment budget."""

from contextlib import closing
import json
from urllib.parse import urlsplit

import tasks_extensions as ext
from tasks_github import GitHubReader, RefreshDeferred
from tasks_github_extensions import refresh
from tasks_storage import write
import test_tasks_service as fixtures


class MergeCoverageTest(fixtures.BackendTestCase):
    def test_merge_coverage(self):
        self.check_rotation(False)

    def test_extra_ci_page_preserves_both_full_checks(self):
        self.check_rotation(True)

    def check_rotation(self, paginated):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        board.setUp()
        self.addCleanup(board.doCleanups)
        config = ext.configuration(json.dumps({"T": {"github-events": {
            "repository": "example/board", "merge": {}, "ci_jobs": {"tracked_checks": [{"name": "Portable checks", "app_id": 17}]},
            "activity": {"commented": {}, "review_comment": {}},
        }}}))
        app = board.app(portal_reader=True, project_extensions=config)
        author, owner_id = board.login(app, "Avery")
        watcher, _ = board.login(app, "Sam")
        if paginated:
            from tasks_projects import register
            with closing(board.connect()) as conn, write(conn):
                register(conn, "T", "Taskboard", owner_id)
            url = "/api/v1/projects/T/watcher-config"
            settings = board.call(author, url).json
            board.call(author, url, method="PUT", json={
                "expected_revision": settings["revision"], "settings": {**settings["settings"], "ci_mode": "summary"},
            })
        numbers = [1618, 1619, 1620, 1616, *range(1621, 1629)]
        for index, number in enumerate(numbers, 1):
            board.action(author, "create-task", {"title": "Review", "step": "Check."})
            board.action(author, "link-reference", {"id": f"T-{index}", "label": "PR",
                                                    "url": f"https://github.com/example/board/pull/{number}"})
        board.call(watcher, "/api/v1/tasks/T-3/watch", method="POST", json={"watch_mode": "summary_and_inbox"})
        reads = []

        def transport(request):
            path = urlsplit(request.full_url).path
            reads.append(path)
            if path.endswith("check-runs"):
                if not paginated:
                    return 200, {}, {"check_runs": []}
                second = "page=2" in request.full_url
                headers = {} if second else {"Link": '<https://api.github.com/next>; rel="next"'}
                jobs = [dict(id=i, name="Other", head_sha="b" * 40, app={"id": 17},
                             status="in_progress", conclusion=None) for i in ([101] if second else range(1, 101))]
                return 200, headers, {"check_runs": jobs, "total_count": 101}
            if not path.split("/")[-1].isdigit():
                return 200, {"Link": f'<https://api.github.com{path}?page=3>; rel="last"'}, []
            number = int(path.split("/")[-1])
            metadata = {"state": "open", "draft": True, "head": {"sha": "b" * 40}}
            if number in (1616, 1618, 1620):
                metadata.update(state="closed", merged=True, merge_commit_sha="a" * 40,
                                merged_at="2026-12-25T08:00:00Z")
            if number == 1621:
                metadata.update(state="closed", merged=True, merge_commit_sha="short", merged_at="2026-12-25T08:00:00Z")
            return 200, {}, metadata

        def inbox():
            return board.call(watcher, "/api/v1/notifications/inbox", query_string={
                "view": "unified", "scope": "all", "state": "active", "type": "watched",
            }).json["items"]

        with closing(board.connect()) as db:
            with write(db):
                source = db.execute("SELECT id FROM sources WHERE target LIKE '%/1616'").fetchone()[0]
                ext.save_status(db, source, "draft", "2025-01-01T00:00:00Z")

            def tick(require=None):
                return refresh(db, GitHubReader(transport=transport), config, board_url=fixtures.ORIGIN + fixtures.BASE,
                               require_reads=require, report_coverage=True)

            def constrained(n):
                if n + len(reads) > 11:
                    raise RefreshDeferred("github_headroom_reserved")

            def no_reads(n):
                raise RefreshDeferred("github_rate_limited", 99)

            denied = tick(no_reads)
            self.assertEqual(denied["deferred"]["retry_at"], 99)
            self.assertEqual(reads, [])
            self.assertGreaterEqual(denied["merge_coverage"]["stale"], 1)
            self.assertGreater(denied["merge_coverage"]["oldest_seconds"], 3600)
            self.assertEqual(denied["merge_coverage"]["unknown_age"], 0)
            result = tick()
            self.assertFalse(result["errors"])
            # Oldest unattempted plus oldest previous attempt, even with CI pagination.
            for number in (1618, 1616):
                self.assertIn(f"/repos/example/board/issues/{number}/timeline", reads)
            self.assertEqual(result["sources"], 8 if paginated else 10)
            self.assertEqual(len(reads), 30)
            self.assertTrue(all("/pulls/" in r and r.split("/")[-1].isdigit() for r in reads[-6 if paginated else -8:]))
            self.assertEqual(result["merge_coverage"]["never_checked"], 4 if paginated else 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM extension_deliveries").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM extension_notifications").fetchone()[0], 0)
            self.assertEqual(len(inbox()), 1)
            if paginated:
                self.assertEqual(sum(r.endswith("check-runs") for r in reads), 4)
                return
            reads.clear()
            partial = tick(constrained)
            self.assertEqual(partial["deferred"]["reason"], "github_headroom_reserved")
            self.assertEqual(len(reads), 11)
            self.assertTrue(any("/issues/1619/timeline" in r for r in reads))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM extension_deliveries").fetchone()[0], 3)
            self.assertEqual(len(inbox()), 1)
