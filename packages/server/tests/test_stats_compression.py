"""Check transport negotiation on the same visible Stats snapshot."""

from datetime import datetime
import gzip
from unittest.mock import patch

import test_tasks_service as fixture


class StatsCompressionTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.app = self.board.app(portal_reader=True)
        self.owner, _ = self.board.login(self.app, "Avery")

    def test_signed_and_public_stats_negotiate_gzip_without_changing_json_or_cache_policy(self):
        with patch("tasks_stats.datetime", wraps=datetime) as clock, patch(
            "tasks_core.timestamp", return_value="2026-12-25T17:00:00Z",
        ):
            clock.now.return_value = datetime.fromisoformat("2026-12-25T17:25:00Z")
            self.board.action(self.owner, "create-task", {"title": "Check the queue", "step": "Check current status."})
            for client, scope in ((self.owner, {"project": "T"}), (self.app.test_client(), {})):
                with self.subTest(scope=scope):
                    def read(encoding=None, method="GET"):
                        headers = {"Accept-Encoding": encoding} if encoding else {}
                        result = self.board.call(client, "/api/v1/stats", method=method, headers=headers,
                                                 query_string={"period": "week", **scope})
                        self.assertIn("Accept-Encoding", result.vary)
                        self.assertEqual(result.headers["Cache-Control"], "no-store")
                        self.assertEqual(result.mimetype, "application/json")
                        return result

                    plain = read()
                    self.assertNotIn("Content-Encoding", plain.headers)
                    encoded = read("br, gzip")
                    self.assertEqual(encoded.headers["Content-Encoding"], "gzip")
                    self.assertEqual(gzip.decompress(encoded.data), plain.data)
                    self.assertEqual(encoded.content_length, len(encoded.data))
                    self.assertLess(encoded.content_length, plain.content_length)
                    head = read("gzip", method="HEAD")
                    self.assertEqual(head.data, b"")
                    self.assertEqual(head.headers["Content-Encoding"], "gzip")
                    self.assertEqual(head.content_length, encoded.content_length)
                    for value in ("identity", "br", "gzip;q=0, *", "gzip;q=0.5, identity;q=1"):
                        declined = read(value)
                        self.assertNotIn("Content-Encoding", declined.headers)
                        self.assertEqual(declined.data, plain.data)

    def test_small_stats_and_errors_remain_plain(self):
        headers = {"Accept-Encoding": "gzip"}
        result = self.board.call(self.owner, "/api/v1/stats?period=invalid", headers=headers, status=400)
        self.assertNotIn("Content-Encoding", result.headers)
        self.assertIn("error", result.json)
        with patch.dict(self.app.view_functions, stats=lambda: {"sample": 1}):
            small = self.board.call(self.owner, "/api/v1/stats", headers=headers)
            self.assertNotIn("Content-Encoding", small.headers)
            self.assertEqual(small.json, {"sample": 1})
