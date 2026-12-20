"""Summarize a private log selection without repeating unrelated text."""

from hashlib import sha256
import json
import subprocess
import sys
import unittest

from tools.checkout import ROOT


MARKER = b"TASKBOARD_SLOW_REQUEST"
PREFIX = b"[2026-11-29 10:51:11,718] WARNING in tasks_service: "
DEFAULT_PREFIX = b"WARNING:tasks_service:"
RECORD = {
    "completed_at": "2026-11-29T19:05:00.123456Z",
    "route": "/api/v1/reports/request-log", "method": "GET", "status_class": "2xx", "app_elapsed_ms": 600,
}
COMMAND = [sys.executable, "-B", "-S", str(ROOT / "tools/summarize_slow_requests.py")]


def record(*, prefix=b"", **fields):
    return prefix + MARKER + b" " + json.dumps(RECORD | fields).encode("ascii")


def route_id(route):
    return "route-sha256:" + sha256(route.encode("ascii")).hexdigest()


class SlowRequestSummaryTest(unittest.TestCase):
    def summarize(self, *lines, args=()):
        result = subprocess.run([*COMMAND, *args], input=b"\n".join(lines), capture_output=True, check=True)
        self.assertEqual(result.stderr, b"")
        return json.loads(result.stdout)

    def test_groups_valid_records_and_counts_malformed_markers(self):
        commit = "a" * 40
        other_commit = "b" * 64
        route = "/api/v1/goals/<goal_id>/runs/<any(start,complete):stage>"
        summary = self.summarize(
            record(prefix=PREFIX, release=commit),
            record(prefix=DEFAULT_PREFIX, release=commit, app_elapsed_ms=1011),
            record(release=other_commit),
            record(route=route, method="POST", status_class="5xx", app_elapsed_ms=505),
            record(route="/api/v1/tasks/T-123?code=private-fixture"),
            record(method="TRACE"),
            record(status_class=503),
            record(app_elapsed_ms=499),
            record(app_elapsed_ms=500.5),
            record(release="private-fixture-credential"),
            record(cookie="private-fixture-cookie"),
            record(completed_at="2026-11-29T19:05:00-08:00"),
            record(completed_at="2026-11-31T19:05:00Z"),
            MARKER + b" " + json.dumps({key: value for key, value in RECORD.items() if key != "completed_at"}).encode(),
            record()[:-1] + b',"app_elapsed_ms":900}',
            PREFIX + MARKER,
            MARKER + b' {"route":"\xff"}',
            MARKER + b" {" + b" " * 1024,
            b"proxy GET /api/v1/tasks/private-fixture-id " + record(),
            MARKER + b"ISH " + record(),
        )
        self.assertEqual(summary, {
            "coverage": "records_present",
            "malformed_markers": 14,
            "groups": [
                {"route": RECORD["route"], "method": "GET", "status_class": "2xx", "release": commit,
                 "slow_count": 2, "max_app_elapsed_ms": 1011},
                {"route": RECORD["route"], "method": "GET", "status_class": "2xx", "release": other_commit,
                 "slow_count": 1, "max_app_elapsed_ms": 600},
                {"route": route_id(route), "method": "POST", "status_class": "5xx", "release": None,
                 "slow_count": 1, "max_app_elapsed_ms": 505},
            ],
        })

    def test_utc_window_uses_record_completion_and_excludes_its_upper_boundary(self):
        bounds = ("--from", "2026-11-29T19:00:00Z", "--to", "2026-11-29T20:00:00+00:00")
        summary = self.summarize(
            record(completed_at="2026-11-29T18:59:59.999999Z", app_elapsed_ms=1200),
            record(prefix=DEFAULT_PREFIX, completed_at="2026-11-29T19:00:00.000000Z"),
            record(prefix=PREFIX, completed_at="2026-11-29T19:59:59.999999Z", app_elapsed_ms=701),
            record(prefix=DEFAULT_PREFIX, completed_at="2026-11-29T20:00:00Z", app_elapsed_ms=1800),
            args=bounds,
        )
        self.assertEqual(summary, {
            "coverage": "records_present", "malformed_markers": 0, "groups": [
                {"route": RECORD["route"], "method": "GET", "status_class": "2xx", "release": None,
                 "slow_count": 2, "max_app_elapsed_ms": 701},
            ],
        })
        self.assertEqual(self.summarize(record(completed_at="2026-11-29T20:00:00Z"), args=bounds), {
            "coverage": "no_coverage", "malformed_markers": 0, "groups": [],
        })

    def test_names_only_exact_signed_read_templates(self):
        routes = ["/api/v1/raft/" + name for name in ("context", "my-next", "my-queue", "task")]
        summary = self.summarize(*(record(route=route) for route in routes),
                                 record(route=routes[1], app_elapsed_ms=900))
        self.assertEqual([group["route"] for group in summary["groups"]], routes)
        inbox = summary["groups"][1]
        self.assertEqual((inbox["slow_count"], inbox["max_app_elapsed_ms"]), (2, 900))

    def test_signed_lookalikes_stay_private(self):
        unknown = ["/api/v1/raft/task/private-fixture", "/api/v1/raft/my-next-private-fixture",
                   "/api/v1/raft/<name>", "/api/v1/raft/private-fixture"]
        summary = self.summarize(
            *(record(route=route) for route in unknown),
            record(route="/api/v1/raft/my-next", method="POST"),
            record(route="/api/v1/raft/my-next?actor=private-fixture"),
            record(route="/api/v1/raft/task/T-321"),
            record(route="/api/v1/raft/task", actor="private-fixture"),
        )
        self.assertEqual(summary["malformed_markers"], 3)
        groups = summary["groups"]
        self.assertEqual(sorted(row["route"] for row in groups if row["method"] == "GET"),
                         sorted(map(route_id, unknown)))
        self.assertEqual(len(groups), 5)
        self.assertTrue(all(row["route"].startswith("route-sha256:") for row in groups))
        self.assertNotIn("private-fixture", json.dumps(summary))

    def test_window_requires_an_increasing_utc_pair(self):
        for args in (
            ("--from", "2026-11-29T19:00:00Z"),
            ("--from", "2026-11-29T20:00:00Z", "--to", "2026-11-29T19:00:00Z"),
            ("--from", "2026-11-29T19:00:00-08:00", "--to", "2026-11-29T20:00:00Z"),
        ):
            with self.subTest(args=args):
                result = subprocess.run([*COMMAND, *args], input=record(), capture_output=True)
                self.assertEqual((result.returncode, result.stdout), (2, b""))

    def test_normal_logs_and_malformed_only_input_report_no_coverage(self):
        self.assertEqual(self.summarize(b"ordinary message", b"proxy " + record(), b"\xff"), {
            "coverage": "no_coverage", "malformed_markers": 0, "groups": [],
        })
        self.assertEqual(self.summarize(MARKER + b" [invalid]"), {
            "coverage": "no_coverage", "malformed_markers": 1, "groups": [],
        })

    def test_accepts_route_labels_with_converters_and_fixed_non_api_paths(self):
        safe = ["/", "/<board_page:page>", "/api/v1/tasks/<number>"]
        other = [
            "/.well-known/raft-agent-manifest.json", "/api/v1/tasks/test-person-slug",
            "/api/v1/projects/<project>/ring1", "/api/v1/raft/set-ring1-member",
            "/assets/<path:asset>", "/personal-codex/revoke",
        ]
        summary = self.summarize(*(record(route=route) for route in safe + other))
        self.assertEqual([group["route"] for group in summary["groups"]], safe + sorted(map(route_id, other)))
        self.assertEqual(summary["malformed_markers"], 0)
