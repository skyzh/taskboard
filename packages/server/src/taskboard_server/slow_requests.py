"""Slow-request log contract and read-only aggregation."""

from datetime import datetime
from hashlib import sha256
import json
import re

from tasks_release_changelog import GIT_COMMIT


MARKER = "TASKBOARD_SLOW_REQUEST"
MIN_APP_MS = 500
WEB_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"})
_LOG_PREFIX = re.compile(
    rb"^(?:\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}\] WARNING in tasks_service: |WARNING:tasks_service:)?"
    + MARKER.encode("ascii") + rb"(?=\s|$)"
)
_CONVERTER = r"(?:board_page|int|path|uuid|any\([a-z-]+(?:,[a-z-]+)*\))"
_ROUTE_WORD = r"(?:ring1|[a-z]+)"
_SEGMENT = rf"(?:{_ROUTE_WORD}(?:-{_ROUTE_WORD})*|<(?:{_CONVERTER}:)?[a-z_]+>)"
_ROUTE = re.compile(
    rf"/(?:api/v1/{_SEGMENT}(?:/{_SEGMENT})*|auth/(?:login|callback|logout)|assets/<path:asset>|<board_page:page>|"
    r"healthz|personal-codex(?:/revoke)?|ask-sw\.js|\.well-known/raft-agent-manifest\.json)?"
)
_SAFE_ROUTES = frozenset({
    "/", "/<board_page:page>", "/healthz", "/api/v1/overview", "/api/v1/release", "/api/v1/reports",
    "/api/v1/reports/request-log", "/api/v1/stats", "/api/v1/stats/counts", "/api/v1/tasks/<number>",
})
# Only literal, registered read actions. Never display arbitrary action names.
_SAFE_RAFT_READS = frozenset({
    "/api/v1/raft/context", "/api/v1/raft/my-next", "/api/v1/raft/my-queue", "/api/v1/raft/task",
})
_REQUIRED = {"completed_at", "route", "method", "status_class", "app_elapsed_ms"}
_STATUSES = ("1xx", "2xx", "3xx", "4xx", "5xx")
_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)")


def utc_timestamp(value):
    if not isinstance(value, str) or not _UTC.fullmatch(value):
        raise ValueError
    return datetime.fromisoformat(value)


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def _record(payload):
    if len(payload) > 1024 or not payload.startswith(b" {"):
        raise ValueError
    row = json.loads(payload.decode("ascii"), object_pairs_hook=_unique_fields)
    if not isinstance(row, dict) or not _REQUIRED <= row.keys() <= _REQUIRED | {"release"}:
        raise ValueError
    route, method, status, elapsed_ms = (row[key] for key in ("route", "method", "status_class", "app_elapsed_ms"))
    if not isinstance(route, str) or not _ROUTE.fullmatch(route):
        raise ValueError
    if not isinstance(method, str) or method not in WEB_METHODS or status not in _STATUSES:
        raise ValueError
    if type(elapsed_ms) is not int or not MIN_APP_MS <= elapsed_ms < 2**63:
        raise ValueError
    release = row.get("release", "")
    if "release" in row and (not isinstance(release, str) or not GIT_COMMIT.fullmatch(release)):
        raise ValueError
    completed = utc_timestamp(row["completed_at"])
    if route not in _SAFE_ROUTES and not (method == "GET" and route in _SAFE_RAFT_READS):
        route = "route-sha256:" + sha256(route.encode("ascii")).hexdigest()
    return (route, method, status, release), elapsed_ms, completed


def summarize(lines, *, window=None):
    """Aggregate only record metadata from the supplied binary log lines."""
    malformed = 0
    groups = {}
    for line in lines:
        marker = _LOG_PREFIX.match(line)
        if marker is None:
            continue
        try:
            group, elapsed_ms, completed = _record(line[marker.end():])
        except (ValueError, RecursionError):
            malformed += 1
            continue
        if window is not None and not window[0] <= completed < window[1]:
            continue
        count, maximum = groups.get(group, (0, 0))
        groups[group] = count + 1, max(maximum, elapsed_ms)
    return {
        "coverage": "records_present" if groups else "no_coverage",
        "malformed_markers": malformed,
        "groups": [
            {"route": route, "method": method, "status_class": status, "release": release or None,
             "slow_count": count, "max_app_elapsed_ms": maximum}
            for (route, method, status, release), (count, maximum) in sorted(groups.items())
        ],
    }
