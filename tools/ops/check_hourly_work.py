#!/usr/bin/env python3
"""Check the signed hourly Parked and Waiting inventory for one project.

Emit JSON lines for confirmed conditions, manual review, and incomplete checks.
Confirmed or incomplete checks exit 1. Manual review alone exits 0.
"""

from argparse import ArgumentParser
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import re
import subprocess


SCOPES = {"parked": {"parked"}, "waiting": {"waiting", "human_review"}}
KINDS = {
    "parked", "goal", "recurring", "ticket", "checklist", "peer", "question", "resource", "external",
    "ticket-change", "attention", "legacy",
}
STATUSES = {"pending", "met", "review"}
PAGE_LIMIT = 100


@dataclass(frozen=True)
class Condition:
    kind: str
    status: str
    due_at: datetime | None
    proof_event: int | None


@dataclass(frozen=True)
class Candidate:
    ticket: str
    event_id: int
    state: str
    condition: Condition


def read_inventory(project, scope, **selector):
    command = [
        "raft", "integration", "invoke", "--service", "tasks-board", "--action", "hourly-alert-inventory",
        "--param", f"project={project}", "--param", f"scope={scope}", "--param", f"limit={PAGE_LIMIT}",
    ]
    for key, value in selector.items():
        command.extend(("--param", f"{key}={value}"))
    result = subprocess.run([*command, "--json"], capture_output=True, text=True, timeout=45)
    if result.returncode:
        raise ValueError("Signed inventory read failed.")
    reply = json.loads(result.stdout)
    if reply["ok"] is not True:
        raise ValueError("Signed inventory read failed.")
    return reply["data"]["result"]


def positive_id(value):
    if type(value) is not int or value <= 0:
        raise ValueError("Invalid event ID or cursor.")
    return value


def candidate(row, project, scope):
    ticket, state, owner = row["ticket"], row["state"], row["owner"]
    if (not re.fullmatch(rf"{project}-[1-9][0-9]*", ticket) or state not in SCOPES[scope]
            or (owner is not None and not isinstance(owner, str))):
        raise ValueError("Invalid inventory item.")
    raw = row["condition"]
    kind, status = raw["kind"], raw["status"]
    if kind not in KINDS or status not in STATUSES:
        raise ValueError("Invalid inventory condition.")
    due_at, proof = raw.get("due_at"), raw.get("proof_event")
    if due_at is not None:
        due_at = datetime.fromisoformat(due_at)
        if due_at.utcoffset() != timedelta(0):
            raise ValueError("Inventory due time must be UTC.")
    if proof is not None:
        proof = positive_id(proof)
    if status == "met" and (
        (scope == "parked" and (kind != "parked" or due_at is None))
        or (scope == "waiting" and (kind in {"parked", "goal", "recurring", "legacy"} or proof is None))
    ):
        raise ValueError("Missing exact condition evidence.")
    return Candidate(ticket, positive_id(row["event_id"]), state, Condition(kind, status, due_at, proof))


def projection(project, scope, **selector):
    result = read_inventory(project, scope, **selector)
    items, cursor = result["items"], result["next_cursor"]
    if (result["project"] != project or result["scope"] != scope
            or not isinstance(items, list) or len(items) > PAGE_LIMIT):
        raise ValueError("Wrong inventory projection.")
    if "ticket" in selector:
        if cursor is not None or len(items) > 1:
            raise ValueError("Wrong exact inventory result.")
    elif cursor is not None:
        positive_id(cursor)
        if "before" in selector and cursor >= selector["before"]:
            raise ValueError("Inventory cursor did not advance.")
    return [candidate(item, project, scope) for item in items], cursor


def report(project, scope, status, row=None, *, reason=None):
    result = {"project": project, "scope": scope, "status": status}
    if row is not None:
        result.update(ticket=row.ticket, event_id=row.event_id, condition=row.condition.kind)
        if row.condition.proof_event is not None:
            result["proof_event"] = row.condition.proof_event
    if reason is not None:
        result["reason"] = reason
    print(json.dumps(result))


READ_ERRORS = (OSError, subprocess.TimeoutExpired, KeyError, TypeError, ValueError)


def check_scope(project, scope, seen):
    before = None
    failed = False
    while True:
        try:
            selector = {} if before is None else {"before": before}
            rows, before = projection(project, scope, **selector)
        except READ_ERRORS:
            report(project, scope, "incomplete", reason="inventory")
            return True
        for row in rows:
            if row.condition.status == "pending":
                continue
            key = project, row.event_id, row.condition.kind
            if key in seen:
                continue
            seen.add(key)
            if row.condition.status == "review":
                report(project, scope, "review", row)
                continue
            failed = True
            try:
                current, _ = projection(project, scope, ticket=row.ticket)
            except READ_ERRORS:
                report(project, scope, "incomplete", row, reason="exact-read")
                continue
            if current != [row]:
                report(project, scope, "incomplete", row, reason="changed-evidence")
                continue
            report(project, scope, "confirmed", row)
        if before is None:
            return failed


def main(argv=None):
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--project", required=True, choices=("T",))
    args = parser.parse_args(argv)
    seen = set()
    failed = [check_scope(args.project, scope, seen) for scope in SCOPES]
    return int(any(failed))


if __name__ == "__main__":
    raise SystemExit(main())
