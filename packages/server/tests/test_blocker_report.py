from datetime import datetime
import unittest

from taskboard_server.blocker_report import durations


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
        self.assertEqual((partial["current_wait_seconds"], partial["wait_seconds"]), (0, 7200))
