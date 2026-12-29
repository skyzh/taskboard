from datetime import datetime
import unittest

from selected_storage import empty_database
from taskboard_server.blocker_report import durations, last_activity


class BlockerReportTest(unittest.TestCase):
    def test_repeated_wait_progress_and_imported_history(self):
        now = datetime.fromisoformat("2026-12-14T16:00:00Z")
        events = [
            {"action": action, "state": state, "at": f"2026-12-14T{hour:02}:00:00Z"}
            for hour, action, state in [
                (8, "add", "ready"), (9, "start", "in_progress"), (10, "wait", "waiting"),
                (11, "resume", "in_progress"), (13, "assign-human", "human_review"),
                (14, "decide", "ready"), (15, "wait", "waiting"),
            ]
        ]
        self.assertEqual(durations(events, now, events[-1]["at"]), {
            "age_seconds": 28800, "wait_seconds": 10800, "in_progress_seconds": 10800,
            "current_wait_seconds": 3600, "partial_history": False,
        })
        partial = durations(events[3:], now, None)
        self.assertTrue(partial["partial_history"])
        self.assertEqual((partial["current_wait_seconds"], partial["wait_seconds"]), (None, 7200))

        future = durations(events, now, "2026-12-14T17:00:00Z")
        self.assertTrue(future["partial_history"])
        self.assertIsNone(future["current_wait_seconds"])

    def test_activity_ignores_backfill_and_deleted_events_and_omits_unknown_times(self):
        db = empty_database(self)
        db.execute("CREATE TABLE events (id INTEGER, task_id INTEGER, at TEXT, backfill BOOLEAN)")
        db.execute("CREATE TABLE activity_deletions (event_id INTEGER)")
        db.execute("INSERT INTO activity_deletions VALUES (3)")
        db.execute("""INSERT INTO events VALUES
                (1, 9, '2026-12-14T15:00:00.250000+00:00', FALSE),
                (2, 9, '2026-12-14T15:45:00Z', TRUE),
                (3, 9, '2026-12-14T15:59:00Z', FALSE),
                (4, 8, '2026-12-14T17:00:00Z', FALSE)""")
        now = datetime.fromisoformat("2026-12-14T16:00:00Z")
        self.assertEqual(last_activity(db, [7, 8, 9], now), {9: 3599})
