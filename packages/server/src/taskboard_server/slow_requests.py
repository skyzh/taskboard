"""Slow-request log contract and read-only aggregation."""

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
_REQUIRED = {"route", "method", "status_class", "app_elapsed_ms"}
_STATUSES = ("1xx", "2xx", "3xx", "4xx", "5xx")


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
    return (route, method, status, release), elapsed_ms


def summarize(lines):
    """Aggregate only record metadata from the supplied binary log lines."""
    malformed = 0
    groups = {}
    for line in lines:
        marker = _LOG_PREFIX.match(line)
        if marker is None:
            continue
        try:
            group, elapsed_ms = _record(line[marker.end():])
        except (ValueError, RecursionError):
            malformed += 1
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
