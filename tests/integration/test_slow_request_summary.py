"""Summarize a private log selection without repeating unrelated text."""

import json
import subprocess
import sys
import unittest

from tools.checkout import ROOT


MARKER = b"TASKBOARD_SLOW_REQUEST"
PREFIX = b"[2026-11-29 10:51:11,718] WARNING in tasks_service: "
RECORD = {"route": "/api/v1/reports/request-log", "method": "GET", "status_class": "2xx", "app_elapsed_ms": 600}


def record(*, prefix=b"", **fields):
    return prefix + MARKER + b" " + json.dumps(RECORD | fields).encode("ascii")


class SlowRequestSummaryTest(unittest.TestCase):
    def summarize(self, *lines):
        result = subprocess.run(
            [sys.executable, "-B", "-S", str(ROOT / "tools/summarize_slow_requests.py")],
            input=b"\n".join(lines), capture_output=True, check=True,
        )
        self.assertEqual(result.stderr, b"")
        return json.loads(result.stdout)

    def test_groups_valid_records_and_counts_malformed_markers(self):
        commit = "a" * 40
        other_commit = "b" * 64
        route = "/api/v1/goals/<goal_id>/runs/<any(start,complete):stage>"
        summary = self.summarize(
            record(prefix=PREFIX, release=commit),
            record(prefix=b"WARNING:tasks_service:", release=commit, app_elapsed_ms=1011),
            record(release=other_commit),
            record(route=route, method="POST", status_class="5xx", app_elapsed_ms=505),
            record(route="/api/v1/tasks/T-123?code=private-fixture"),
            record(method="TRACE"),
            record(status_class=503),
            record(app_elapsed_ms=499),
            record(app_elapsed_ms=500.5),
            record(release="private-fixture-credential"),
            record(cookie="private-fixture-cookie"),
            record()[:-1] + b',"app_elapsed_ms":900}',
            PREFIX + MARKER,
            MARKER + b' {"route":"\xff"}',
            MARKER + b" {" + b" " * 1024,
            b"proxy GET /api/v1/tasks/private-fixture-id " + record(),
            MARKER + b"ISH " + record(),
        )
        self.assertEqual(summary, {
            "coverage": "records_present",
            "malformed_markers": 11,
            "groups": [
                {"route": route, "method": "POST", "status_class": "5xx", "release": None,
                 "slow_count": 1, "max_app_elapsed_ms": 505},
                {"route": RECORD["route"], "method": "GET", "status_class": "2xx", "release": commit,
                 "slow_count": 2, "max_app_elapsed_ms": 1011},
                {"route": RECORD["route"], "method": "GET", "status_class": "2xx", "release": other_commit,
                 "slow_count": 1, "max_app_elapsed_ms": 600},
            ],
        })

    def test_normal_logs_and_malformed_only_input_report_no_coverage(self):
        self.assertEqual(self.summarize(b"ordinary message", b"proxy " + record(), b"\xff"), {
            "coverage": "no_coverage", "malformed_markers": 0, "groups": [],
        })
        self.assertEqual(self.summarize(MARKER + b" [invalid]"), {
            "coverage": "no_coverage", "malformed_markers": 1, "groups": [],
        })

    def test_accepts_route_labels_with_converters_and_fixed_non_api_paths(self):
        routes = [
            "/", "/.well-known/raft-agent-manifest.json", "/<board_page:page>",
            "/api/v1/projects/<project>/ring1", "/api/v1/raft/set-ring1-member",
            "/assets/<path:asset>", "/personal-codex/revoke",
        ]
        summary = self.summarize(*(record(route=route) for route in routes))
        self.assertEqual([group["route"] for group in summary["groups"]], routes)
        self.assertEqual(summary["malformed_markers"], 0)
