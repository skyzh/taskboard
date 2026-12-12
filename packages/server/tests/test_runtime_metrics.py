"""Scoped Stats calculations over already authorized timeline and worker evidence."""

import unittest

from tasks_stats import runtime_metrics, utc_text


def interval(start, end, state="working", **extra):
    return {"start_at": utc_text(start), "end_at": utc_text(end), "state": state,
            "readings": [utc_text(start)], **extra}


def agent(name, *intervals):
    return {"id": name.lower(), "name": name, "intervals": intervals}


class RuntimeMetricsTest(unittest.TestCase):
    def test_union_peak_weighted_mean_and_longest_active_span_are_distinct(self):
        rows = [
            agent("Avery", interval(0, 60), interval(60, 120, "unknown", raft_activity="thinking"),
                  interval(120, 180, "unknown"), interval(180, 240), interval(240, 360, "idle")),
            agent("Blake", interval(60, 180), interval(180, 240, "idle")),
        ]
        children = {"avery": ("Avery", [(30, 90), (60, 120)], 1), "casey": ("Casey", [(120, 150)], 0)}
        result = runtime_metrics(rows, children, 30, 270)
        # Half-open intervals touching at 120 do not increase concurrency.
        self.assertEqual(result["agents"], {
            "peak": 2, "average": 270 / 240, "active_seconds": 210, "additive_seconds": 270,
            "covered_seconds": 360, "possible_seconds": 480, "longest_seconds": 120,
        })
        self.assertEqual(result["subagents"], {
            "peak": 2, "average": 150 / 240, "active_seconds": 120, "additive_seconds": 150,
            "measured": 3, "unmeasured": 1,
        })
        avery, blake, casey = result["by_dri"]
        self.assertEqual((avery["active_seconds"], avery["longest_seconds"]), (150, 90))
        self.assertEqual(avery["subagents"]["active_seconds"], 90)
        self.assertEqual(avery["subagents"]["additive_seconds"], 120)
        self.assertIsNone(blake["subagents"]["average"])
        self.assertFalse(casey["in_timeline"])
        self.assertIsNone(casey["active_seconds"])

    def test_missing_conflicting_online_and_directory_samples_are_not_work_or_idle(self):
        samples = [
            interval(0, 60, "unknown", raft_activity="online", raft_status="active; online"),
            interval(60, 120, "unknown", directory_activity="busy"),
            interval(120, 180, "unknown"),
            interval(180, 240, readings=[]),
            interval(240, 300, "unknown", raft_activity="error"),
        ]
        missing = runtime_metrics([agent("Avery", *samples)], {}, 0, 360)
        self.assertEqual(missing["agents"]["covered_seconds"], 0)
        for key in ("agents", "subagents"):
            for field in ("peak", "average", "active_seconds", "additive_seconds"):
                self.assertIsNone(missing[key][field])
        samples.append(interval(300, 360, "unknown", raft_activity="online", raft_status="active; online: Idle"))
        recorded = runtime_metrics([agent("Avery", *samples)], {}, 0, 360)
        self.assertEqual(recorded["agents"]["covered_seconds"], 60)
        self.assertEqual(recorded["agents"]["peak"], 0)
        self.assertEqual(recorded["agents"]["longest_seconds"], 0)

    def test_repeated_identity_and_overlapping_minutes_do_not_add_time(self):
        row = agent("Avery", interval(0, 60), interval(0, 60), interval(30, 90), interval(120, 180))
        result = runtime_metrics([row, row], {}, 0, 180)
        self.assertEqual(result["agents"]["additive_seconds"], 150)
        self.assertEqual(result["agents"]["longest_seconds"], 90)
        self.assertEqual(result["agents"]["peak"], 1)
        self.assertEqual(result["agents"]["possible_seconds"], 180)
