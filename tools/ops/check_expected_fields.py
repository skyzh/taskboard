#!/usr/bin/env python3
"""Check expected agent fields on caller-supplied exact Done receipts.

Use only the operator-approved TICKET:EVENT candidates for a prospective UTC
window. Report known partial coverage, measured zero, and missing sources on
stdout. Report incomplete verification on stderr. Unknown or incomplete
findings exit 1. Disabled fields, Closed tickets, and completions outside the
window are excluded.
"""

from argparse import ArgumentParser, ArgumentTypeError
from datetime import datetime, timezone
import json
import re
import subprocess
import sys


CANDIDATE = re.compile(r"(([A-Z][A-Z0-9]{0,7})-[1-9][0-9]{0,18}):([1-9][0-9]{0,18})")
UTC_INSTANT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)")
MAX_ID = 2**63 - 1
MAX_CANDIDATES = 20
ACTIVITY_LIMIT = 100
FIELDS = {"agent_hours": "duration", "agent_cost": "money"}
AMOUNTS = {"duration": re.compile(r"[0-9]{1,12}"), "money": re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,8})?")}


class Unverified(ValueError):
    """The signed reads could not establish the expected scope or field."""


def candidate(value):
    if matched := CANDIDATE.fullmatch(value):
        ticket, project, receipt = matched.groups()
        if max(int(receipt), int(ticket.rsplit("-", 1)[1])) <= MAX_ID:
            return ticket, project, int(receipt)
    raise ArgumentTypeError("Use an exact TICKET:EVENT candidate such as T-2510:26986.")


def instant(value):
    if not isinstance(value, str) or not UTC_INSTANT.fullmatch(value):
        raise ValueError("Use UTC with seconds and a Z or +00:00 suffix.")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def utc_arg(value):
    try:
        return instant(value)
    except ValueError as error:
        raise ArgumentTypeError("Use a UTC date and time such as 2026-11-28T00:00:00Z.") from error


def read_signed(action, **params):
    command = ["raft", "integration", "invoke", "--service", "tasks-board", "--action", action, "--json"]
    for key, value in params.items():
        command.extend(("--param", f"{key}={value}"))
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=30, check=True)
        reply = json.loads(result.stdout)
        if reply["ok"] is True and isinstance(reply["data"]["result"], dict):
            return reply["data"]["result"]
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError):
        pass
    raise Unverified


def index_fields(rows):
    indexed = {}
    if not isinstance(rows, list):
        raise Unverified
    for row in rows:
        key = row["key"]
        if not isinstance(key, str) or key in indexed:
            raise Unverified
        indexed[key] = row
    return indexed


def enabled_fields(project, reader):
    guidance = reader("field-guidance", project=project)
    if guidance["project"] != project or not isinstance(guidance["fields"], dict):
        raise Unverified
    definitions = index_fields(guidance.get("ticket_fields", []))
    enabled = tuple(key for key in FIELDS if key in definitions)
    if any(definitions[key]["kind"] != FIELDS[key] for key in enabled):
        raise Unverified
    return enabled


def owner_name(task):
    key = task["dri"]
    profile = task["dri_profile"]
    if not isinstance(key, str) or not key or profile["id"] != key or profile["kind"] != "agent":
        raise Unverified
    name = profile["name"]
    if not isinstance(name, str) or not name.strip() or not name.isprintable():
        raise Unverified
    return name


def verify_done(ticket, receipt, current, done_at, reader):
    activity = reader("task-activity", id=ticket, limit=ACTIVITY_LIMIT)["items"]
    if any(item["id"] > receipt and item["action"] not in ("log", "source-event") for item in activity):
        raise Unverified
    matches = [item for item in activity if item["id"] == receipt]
    if len(matches) != 1:
        raise Unverified
    done = matches[0]
    signer = done["actor_profile"]
    if (done["task_key"] != ticket or done["task_id"] != current["id"]
            or (done["action"], done["state"]) != ("done", "done") or instant(done["at"]) != done_at
            or not done["actor"] or signer["id"] != done["actor"] or signer["kind"] not in ("agent", "human")):
        raise Unverified


def field_status(field, kind):
    method, value, coverage = field["method"], field["value"], field["coverage"]
    if field["kind"] != kind:
        raise Unverified
    if method == "unknown" and value is None and coverage is None:
        return "unknown"
    amount = str(value)
    if (method not in ("measured", "estimated") or coverage not in ("complete", "partial")
            or not AMOUNTS[kind].fullmatch(amount)):
        raise Unverified
    if coverage == "partial":
        return "known-partial"
    if method == "measured" and not amount.strip("0."):
        return "measured-zero"
    return None


def report(stream, project, ticket, receipt, owner, field, status, *, reason=None):
    row = {"project": project, "ticket": ticket, "event_id": receipt, "owner": owner, "field": field, "status": status}
    if reason is not None:
        row["reason"] = reason
    print(json.dumps(row), file=stream)


def check(candidates, since, until, *, reader, stdout, stderr):
    failed = False
    guidance = {}
    for ticket, project, receipt in candidates:
        owner = None
        try:
            if project not in guidance:
                guidance[project] = enabled_fields(project, reader)
            enabled = guidance[project]
            if not enabled:
                continue
            detail = reader("task", id=ticket)
            current = detail["task"]
            if current["key"] != ticket or current["record_kind"] != "work":
                raise Unverified
            if current.get("display_state") == "closed":
                continue
            if (current["state"] != "done" or current.get("display_state", "done") != "done"
                    or current["action"] != "done" or current["event_id"] != receipt):
                raise Unverified
            done_at = instant(current["at"])
            if not since <= done_at < until:
                continue
            owner = owner_name(current)
            verify_done(ticket, receipt, current, done_at, reader)
            fields = index_fields(detail["ticket_fields"]["fields"])
        except (KeyError, TypeError, ValueError):
            report(stderr, project, ticket, receipt, owner, None, "incomplete", reason="signed-read-or-receipt")
            failed = True
            continue
        for key in enabled:
            try:
                status = field_status(fields[key], FIELDS[key])
            except (KeyError, TypeError, ValueError):
                report(stderr, project, ticket, receipt, owner, key, "incomplete", reason="field-evidence")
                failed = True
                continue
            if status is not None:
                reason = "missing-source" if status == "unknown" else None
                report(stdout, project, ticket, receipt, owner, key, status, reason=reason)
            if status == "unknown":
                failed = True
    return int(failed)


def main(argv=None):
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--since", required=True, type=utc_arg, help="Inclusive UTC start.")
    parser.add_argument("--until", type=utc_arg, help="Exclusive UTC end. Defaults to the current time.")
    parser.add_argument("candidate", nargs="+", type=candidate, help="Operator-approved TICKET:EVENT.")
    args = parser.parse_args(argv)
    if len(args.candidate) > MAX_CANDIDATES or len({ticket for ticket, _, _ in args.candidate}) != len(args.candidate):
        parser.error(f"Supply up to {MAX_CANDIDATES} approved candidates, with one receipt per ticket.")
    until = args.until or datetime.now(timezone.utc)
    if args.since >= until:
        parser.error("The UTC start must precede the end.")
    return check(args.candidate, args.since, until, reader=read_signed, stdout=sys.stdout, stderr=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
