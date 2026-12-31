"""Operator warnings are independent of observations and do not consume reads."""

from contextlib import closing, redirect_stdout
from functools import partial
from io import StringIO
import json
import os
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from taskboard_server import extension_tick as tick, watcher_config
import tasks_extensions as ext
import tasks_ring1
from tasks_github_budget import ScheduledReadBudget
from tasks_storage import write
from test_tasks_github_conflicts import link_ticket
import test_tasks_service as fixtures


CONFIG = json.dumps({"T": {"github-events": {
    "repository": "example/board", "merge": {}, "activity": {"review_comment": {}},
    "ci_jobs": {"tracked_checks": [{"name": "Tracked", "app_id": 17}]},
}}})
NOW = "2030-01-01T10:00:00Z"


class MergeDiscoveryTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        app = self.board.app(portal_reader=True, project_extensions=ext.configuration(CONFIG))
        self.author, _ = self.board.login(app, "Avery")
        self.reads = []

    def scheduled(self, remaining=8, status=200, merged=False, config=CONFIG):
        def transport(request):
            url = urlsplit(request.full_url)
            self.reads.append(url.path)
            headers = {"x-ratelimit-resource": "core", "x-ratelimit-reset": "2000",
                       "x-ratelimit-remaining": str(remaining - len(self.reads) + 1)}
            if url.path == "/rate_limit":
                return 200, headers, {}
            if "/pulls/" in url.path and url.path.split("/")[-1].isdigit():
                if merged:
                    return 200, headers, dict(state="closed", merged=True, merge_commit_sha="b" * 40,
                                              merged_at=NOW, head={"sha": "a" * 40})
                return status, headers, {"state": "open", "head": {"sha": "a" * 40}}
            if url.path.endswith("/check-runs"):
                if merged:
                    return 200, headers, {"check_runs": [], "total_count": 0}
                page = int(parse_qs(url.query).get("page", ["1"])[0])
                if page < 5:
                    headers["Link"] = '<https://api.github.com/next>; rel="next"'
                runs = [dict(id=i + 1, name="Tracked" if page == 5 else "Other",
                             app={"id": 17, "slug": "github-actions"}, status="in_progress", head_sha="a" * 40)
                        for i in range(100 * (page - 1), min(100 * page, 401))]
                return 200, headers, {"total_count": 401, "check_runs": runs}
            if parse_qs(url.query).get("page", ["1"]) == ["1"]:
                headers["Link"] = f'<https://api.github.com{url.path}?page=3>; rel="last"'
            return 200, headers, []

        budget = partial(ScheduledReadBudget, transport=transport, clock=lambda: 1000)
        env = {"TASKS_PROJECT_EXTENSIONS": config}
        if self.board.postgres_dsn:
            args = ["--postgres"]
            env["TASKS_POSTGRES_DSN"] = self.board.postgres_dsn
        else:
            args = ["--db", str(self.board.database)]
        out = StringIO()
        with (patch.dict(os.environ, env, clear=True), patch("sys.argv", ["tick", *args]),
              patch.object(tick, "live_board_url", return_value=fixtures.ORIGIN + fixtures.BASE),
              patch.object(tick, "ScheduledReadBudget", budget),
              patch("tasks_core.timestamp", return_value=NOW), redirect_stdout(out)):
            code = tick.main()
        return code, json.loads(out.getvalue())

    def link(self, number):
        return link_ticket(self.board, self.author, "T", f"https://github.com/example/board/pull/{number}")

    def test_age_and_unknown_are_independent_of_audit(self):
        self.link(1)
        self.link(2)
        for age, missing, warning in [
            ("09:00:01", False, None), ("09:00:00", False, "stale"),
            ("09:00:01", True, "unknown_age"), ("09:00:00", True, "stale"),
        ]:
            linked = {1: "2030-01-01T" + age + "Z"}
            if not missing:
                linked[2] = NOW
            with self.subTest(age=age, missing=missing), patch("tasks_github_extensions._link_times", return_value=linked):
                code, report = self.scheduled()
                self.assertEqual(code, 0, report)
                self.assertEqual(report["deferred"]["reason"], "github_headroom_reserved")
                self.assertEqual(report["merge_discovery_warning"], warning)
                self.assertEqual(report["merge_coverage"]["unknown_age"], int(missing))
                self.assertFalse(report["merge_audit"]["attention"])
        self.assertEqual(self.reads, ["/rate_limit"] * 4)

    def test_priority_only_and_quiet(self):
        code, quiet = self.scheduled()
        self.assertEqual((code, quiet["merge_discovery_warning"], self.reads), (0, None, []))
        for i in (1, 2, 3):
            self.link(i)
        with closing(self.board.connect()) as db, write(db):
            watcher_config.save(db, "T", {"expected_revision": 0,
                                          "settings": dict(watcher_config.DEFAULTS, ci_mode="summary")})
            for i in (1, 2):
                wait = dict(source_id=i, project="T", head_sha="a" * 40,
                            pull=f"https://github.com/example/board/pull/{i}")
                db.execute("""UPDATE events SET state='waiting', context=? WHERE id=(
                    SELECT MAX(id) FROM events WHERE task_id=? AND action NOT IN ('source-event','log'))""",
                           (json.dumps({"external_wait": {"github_ci": wait}}), i))
            ext.save_status(db, 3, "open", "2030-01-01T09:00:00Z")
        code, report = self.scheduled(remaining=38)
        self.assertEqual((code, report["errors"]), (0, []))
        self.assertEqual(report["merge_discovery_warning"], "stale")
        self.assertEqual(report["merge_audit"], quiet["merge_audit"])
        self.assertNotIn("deferred", report)
        self.assertEqual(report["merge_coverage"]["stale"], 1)
        self.assertEqual(len(self.reads), 31)
        self.assertEqual(self.reads[0], "/rate_limit")
        self.assertEqual([p for p in self.reads if p.rsplit("/", 1)[-1].isdigit() and "/pulls/" in p],
                         ["/repos/example/board/pulls/1", "/repos/example/board/pulls/2"])
        self.assertEqual(sum(path.endswith("/check-runs") for path in self.reads), 10)
        self.assertNotIn("/repos/example/board/pulls/3", self.reads)
        self.assertNotIn("example/board", json.dumps(report))
        with closing(self.board.connect()) as db:
            for table in ("extension_deliveries", "extension_notifications"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)

    def test_ci_only_stale_confirmations_refresh_without_recording_or_extra_reads(self):
        config = json.dumps({"T": {"github-events": {
            "repository": "example/board", "merge": False, "ci_jobs": {},
        }}})
        app = self.board.app(portal_reader=True, project_extensions=ext.configuration(config))
        self.author, owner = self.board.login(app, "Blake")
        ticket = self.link(1)
        for number in range(2, 14):
            self.link(number)
        with closing(self.board.connect()) as db, write(db):
            for source in range(3, 13):
                ext.save_status(db, source, "closed", "2030-01-01T06:00:00Z")
            ext.save_status(db, 1, "open", "2030-01-01T08:00:00Z")
            ext.save_status(db, 2, "open", "2030-01-01T09:00:00Z")
        payload = {"id": ticket, "merge_url": "https://github.com/example/board/pull/1", "merge_commit": "b" * 40}
        self.board.action(self.author, "fetch-github", payload, status=424)
        code, report = self.scheduled(remaining=100, merged=True, config=config)
        self.assertEqual(code, 0, report)
        self.assertIsNone(report["merge_discovery_warning"])
        self.assertEqual(report["merge_coverage"]["stale"], 0)
        self.assertIn("/repos/example/board/pulls/2", self.reads)
        self.assertIn("/repos/example/board/pulls/13", self.reads)
        self.assertIn("/repos/example/board/pulls/3", self.reads)
        self.assertIn("/repos/example/board/pulls/1", self.reads)
        self.assertEqual(len(self.reads), 21)
        self.reads.clear()
        code, report = self.scheduled(remaining=100, merged=True, config=config)
        self.assertEqual(code, 0, report)
        self.assertEqual(report["merge_coverage"]["unresolved"], 0)
        self.assertIsNone(report["merge_discovery_warning"])
        with closing(self.board.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM extension_deliveries").fetchone()[0], 0)
        for _ in range(2):
            self.board.action(self.author, "fetch-github", payload)
        items = self.board.action(self.author, "task-activity", query_string={"id": ticket})["items"]
        self.assertEqual([r["actor"] for r in items if (r.get("context") or {}).get("github_event") == "pull-merged"],
                         [owner])

    def test_ci_only_links_aging_during_hourly_pass(self):
        config = json.dumps({"T": {"github-events": {
            "repository": "example/board", "merge": False, "ci_jobs": {},
        }}})
        app = self.board.app(portal_reader=True, project_extensions=ext.configuration(config))
        self.author, _ = self.board.login(app, "Blake")
        for number in range(1, 18):
            self.link(number)
        with closing(self.board.connect()) as db, write(db):
            for source in range(1, 11):
                ext.save_status(db, source, "closed", "2030-01-01T06:00:00Z")
            for source, offset in enumerate(("00:26", "00:28", "01:00", "01:01"), 11):
                ext.save_status(db, source, "open", f"2030-01-01T09:{offset}Z")
            # A failed retry must still get the first slot ahead of upcoming links.
            ext.save_status(db, 15, "open", "2030-01-01T08:00:00Z")
            ext.save_status(db, 15, None, "2030-01-01T09:30:00Z")
        code, report = self.scheduled(remaining=100, merged=True, config=config)
        self.assertEqual(code, 0, report)
        pulls = [int(path.split("/")[-1]) for path in self.reads if "/pulls/" in path]
        self.assertCountEqual(pulls, [16, 1, 17, 15, 11, 12, 13, 6, 7, 8])
        self.assertLess(pulls.index(15), pulls.index(11))
        self.assertEqual(len(self.reads), 21)
        self.assertEqual(report["merge_coverage"]["unresolved"], 1)
        self.assertEqual(report["merge_coverage"]["stale"], 0)

    def test_ci_only_rotation_under_load(self):
        config = json.dumps({"T": {"github-events": {
            "repository": "example/board", "merge": False, "ci_jobs": {},
        }}})
        app = self.board.app(portal_reader=True, project_extensions=ext.configuration(config))
        self.author, _ = self.board.login(app, "Blake")
        for number in range(1, 23):
            self.link(number)
        with closing(self.board.connect()) as db, write(db):
            for source in range(1, 11):
                ext.save_status(db, source, "closed", "2030-01-01T06:00:00Z")
            for source in range(11, 18):
                ext.save_status(db, source, "open", "2030-01-01T07:00:00Z")
            ext.save_status(db, 11, None, "2030-01-01T08:00:00Z")
        code, report = self.scheduled(remaining=100, merged=True, config=config)
        self.assertEqual(code, 0, report)
        pulls = [int(path.split("/")[-1]) for path in self.reads if "/pulls/" in path]
        self.assertCountEqual(pulls, [1, 12, 13, 14, 15, 18, 19, 20, 21, 22])
        self.assertEqual(report["merge_coverage"]["stale"], 3)
        self.assertEqual(len(self.reads), 21)
        self.reads.clear()
        code, report = self.scheduled(remaining=100, merged=True, config=config)
        self.assertEqual(code, 0, report)
        self.assertEqual(report["merge_coverage"]["stale"], 0)
        self.assertIn("/repos/example/board/pulls/2", self.reads)
        self.assertIn("/repos/example/board/pulls/11", self.reads)

    def test_ci_only_substitution_respects_paginated_read_budget(self):
        config = json.dumps({"T": {"github-events": {
            "repository": "example/board", "merge": False,
            "ci_jobs": {"tracked_checks": [{"name": "Tracked", "app_id": 17}]},
        }}})
        app = self.board.app(portal_reader=True, project_extensions=ext.configuration(config))
        self.author, _ = self.board.login(app, "Blake")
        for number in range(1, 18):
            self.link(number)
        with closing(self.board.connect()) as db, write(db):
            watcher_config.save(db, "T", {"expected_revision": 0,
                                          "settings": dict(watcher_config.DEFAULTS, ci_mode="summary")})
            for source in range(1, 11):
                ext.save_status(db, source, "closed", "2030-01-01T06:00:00Z")
            for source in range(11, 18):
                ext.save_status(db, source, "open", "2030-01-01T07:00:00Z")
        code, report = self.scheduled(remaining=100, config=config)
        self.assertEqual(code, 0, report)
        self.assertEqual(len(self.reads), 31)
        self.assertEqual(sum(path.endswith("/check-runs") for path in self.reads), 25)
        self.assertEqual(report["merge_coverage"]["stale"], 4)
        self.assertNotIn("/repos/example/board/pulls/14", self.reads)

    def test_observed_gap_does_not_warn_about_discovery(self):
        self.link(1)
        with patch("tasks_github.record_pull_merge", return_value=False):
            code, report = self.scheduled(remaining=38, merged=True)
        self.assertEqual(code, 0, report)
        self.assertTrue(report["merge_audit"]["attention"])
        self.assertEqual(report["merge_audit"]["intake_gaps"], 1)
        self.assertIsNone(report["merge_discovery_warning"])

    def test_failed_poll_keeps_error_exit(self):
        self.link(1)
        with closing(self.board.connect()) as db, write(db):
            ext.save_status(db, 1, "open", "2030-01-01T08:00:00Z")
        code, report = self.scheduled(remaining=38, status=503)
        self.assertEqual(code, 1)
        self.assertTrue(report["errors"])
        self.assertEqual(report["merge_discovery_warning"], "stale")

    def test_hidden_source_does_not_trigger_warning(self):
        self.link(1)
        with closing(self.board.connect()) as db, write(db):
            ext.save_status(db, 1, "open", "2030-01-01T08:00:00Z")
            tasks_ring1.mark_private(db, "T", [])
        code, report = self.scheduled()
        self.assertEqual((code, self.reads), (0, []))
        self.assertEqual(report["merge_coverage"]["unresolved"], 0)
        self.assertIsNone(report["merge_discovery_warning"])
