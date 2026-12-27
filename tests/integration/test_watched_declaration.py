"""Pin the pre-extraction CLI input independently of the current schema builder."""

from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
import tempfile
import unittest

import tasks_service
from taskboard_server import unified_inbox


class WatchedDeclarationTest(unittest.TestCase):
    def test_original_sql(self):
        self.assertEqual(sha256(unified_inbox.WATCHED_DEFERRALS.encode()).hexdigest(),
                         "39aca8bfe9236058e0abf5b8d4884f73166397e55f4a2a2e150dbd5077a6068f")

    def test_stock_preview_then_promotion(self):
        # Dump of stock c098ac46 historical fixture_ledger with one fictional ticket.
        sql = Path(__file__).with_name("fixtures") / "cli_c098ac46.sql"
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "stock.sqlite3"
            with closing(sqlite3.connect(path)) as db:
                db.executescript(sql.read_text(encoding="utf-8"))
                self.assertIsNone(db.execute(
                    "SELECT 1 FROM sqlite_schema WHERE name='watched_notification_deferrals'"
                ).fetchone())
            original = path.read_bytes()
            app = tasks_service.create_app(path, public_url="http://127.0.0.1", local_readonly=True)
            try:
                client = app.test_client()
                self.assertEqual(client.get("/api/v1/tasks/1").json["task"]["note"], "Read")
                self.assertEqual(client.get("/api/v1/notifications/inbox").status_code, 403)
            finally:
                app.extensions["local_preview"].cleanup()
            self.assertEqual(path.read_bytes(), original)
            tasks_service.prepare(path, None, None)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT note FROM events").fetchall(), [("Read",)])
                self.assertEqual(db.execute("SELECT * FROM watched_notification_deferrals").fetchall(), [])
