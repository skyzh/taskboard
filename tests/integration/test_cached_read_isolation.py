"""Exercise request-local Summary snapshots and slow reads on a populated ledger."""

from contextlib import closing
import json
from unittest.mock import patch

from taskboard_server import slow_requests
from tasks_projects import register
from tasks_ring1 import mark_private, set_member
from tasks_storage import write
import test_tasks_service as fixtures


class CachedReadIsolationTest(fixtures.BackendTestCase):
    def setUp(self):
        board = self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        self.app = board.app(portal_reader=True)
        self.owner, self.owner_id = board.login(self.app, "Avery")
        self.member, self.member_id = board.login(self.app, "Blake")
        self.public = self.app.test_client()
        with closing(board.connect()) as db, write(db):
            register(db, "LAB", "Restricted project", self.owner_id)
            mark_private(db, "LAB", [self.owner_id, self.member_id])
        created = board.action(self.owner, "create-task", {
            "project": "LAB", "title": "Confidential ticket", "step": "Review the private draft.",
        })
        board.action(self.owner, "advance-task", {
            "id": created["receipt"].split()[0], "transition": "start", "note": "Check the draft.",
        })

    def test_summary_and_counts_recheck_access_on_each_read(self):
        def check(client, allowed):
            summary = self.board.call(client, "/api/v1/reports?scope=all&summary=true&view=active")
            self.assertTrue(summary.cache_control.no_store)
            self.assertEqual([row["owner"] for row in summary.json["items"]], [self.owner_id] if allowed else [])
            for path in ("/api/v1/reports?project=LAB&summary=true", "/api/v1/stats/counts?project=LAB"):
                response = self.board.call(client, path, status=200 if allowed else 404)
                self.assertTrue(response.cache_control.no_store)

        check(self.owner, True)
        check(self.public, False)
        check(self.member, True)
        for allowed in (False, True):
            with closing(self.board.connect()) as db, write(db):
                self.assertTrue(set_member(db, "LAB", self.member_id, allowed))
            check(self.member, allowed)
            check(self.owner, True)
            check(self.public, False)

    def test_slow_reads_identify_routes_without_exposing_private_content(self):
        for path in ("/api/v1/reports", "/api/v1/stats/counts"):
            with (
                patch("tasks_service.perf_counter_ns", side_effect=(0, 650_000_000)),
                self.assertLogs(self.app.logger, level="WARNING") as logs,
            ):
                self.board.call(self.owner, path, query_string={"project": "LAB", "summary": "true"})
            line, = logs.records
            row = json.loads(line.getMessage().removeprefix(slow_requests.MARKER + " "))
            self.assertEqual(set(row) - {"release"}, {
                "completed_at", "route", "method", "status_class", "app_elapsed_ms",
            })
            summary = slow_requests.summarize([line.getMessage().encode()])
            group, = summary["groups"]
            self.assertEqual(group, {
                "route": path, "method": "GET", "status_class": "2xx", "release": row.get("release"),
                "slow_count": 1, "max_app_elapsed_ms": 650,
            })
