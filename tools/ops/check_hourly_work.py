#!/usr/bin/env python3
"""Check the signed hourly work inventory for one project.

Emit JSON lines for confirmed conditions, manual review, and incomplete checks.
Confirmed or incomplete checks exit 1. Manual review alone exits 0.
The hourly reviewer can pass previously reported Ready events with --seen-ready.
"""

from argparse import ArgumentParser
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import re
import subprocess


SCOPES = {"parked": {"parked"}, "waiting": {"waiting", "human_review"}}
READY_EVIDENCE = {
    "accepted-without-start", "acceptance-unknown", "app-rejected",
    "no-recorded-app-attempt", "conflicting-start",
}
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
    ready_event: int | None = None
    ready_at: datetime | None = None
    pickup_evidence: str | None = None


@dataclass(frozen=True)
class Candidate:
    ticket: str
    event_id: int
    state: str
    condition: Condition
    owner: str | None = None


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


def utc(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() != timedelta(0):
        raise ValueError("Inventory timestamp must be UTC.")
    return stamp


def candidate(row, project, scope):
    ticket, state, owner = row["ticket"], row["state"], row["owner"]
    states = {"ready"} if scope == "ready" else SCOPES[scope]
    if (not re.fullmatch(rf"{project}-[1-9][0-9]*", ticket) or state not in states
            or (owner is not None and not isinstance(owner, str))):
        raise ValueError("Invalid inventory item.")
    raw = row["condition"]
    kind, status = raw["kind"], raw["status"]
    event = positive_id(row["event_id"])
    if scope == "ready":
        source = positive_id(raw["ready_event"])
        ready_at, due_at = utc(raw["ready_at"]), utc(raw["due_at"])
        evidence = raw.get("pickup_evidence")
        if (kind != "ready" or status not in STATUSES or not owner or source > event or due_at <= ready_at
                or (status == "pending" and evidence is not None)
                or (status != "pending" and evidence not in READY_EVIDENCE)):
            raise ValueError("Invalid Ready pickup evidence.")
        return Candidate(ticket, event, state, Condition(kind, status, due_at, None, source, ready_at, evidence), owner)
    if kind not in KINDS or status not in STATUSES:
        raise ValueError("Invalid inventory condition.")
    due_at, proof = raw.get("due_at"), raw.get("proof_event")
    if due_at is not None:
        due_at = utc(due_at)
    if proof is not None:
        proof = positive_id(proof)
    if status == "met" and (
        (scope == "parked" and (kind != "parked" or due_at is None))
        or (scope == "waiting" and (kind in {"parked", "goal", "recurring", "legacy"} or proof is None))
    ):
        raise ValueError("Missing exact condition evidence.")
    return Candidate(ticket, event, state, Condition(kind, status, due_at, proof))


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
        if row.condition.ready_event is not None:
            ready_at = row.condition.ready_at
            result.update(owner=row.owner, ready_event=row.condition.ready_event, ready_at=ready_at.isoformat(),
                          age_seconds=max(0, int((datetime.now(timezone.utc) - ready_at).total_seconds())),
                          pickup_evidence=row.condition.pickup_evidence,
                          notice_key=f"ready:{project}:{row.condition.ready_event}")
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
            key = project, row.condition.ready_event or row.event_id, row.condition.kind
            if key in seen:
                continue
            if row.condition.status == "review" and scope != "ready":
                seen.add(key)
                report(project, scope, "review", row)
                continue
            try:
                current, _ = projection(project, scope, ticket=row.ticket)
            except READ_ERRORS:
                failed = True
                report(project, scope, "incomplete", row, reason="exact-read")
                continue
            if scope == "ready" and not current:
                continue
            if current != [row]:
                failed = True
                report(project, scope, "incomplete", row, reason="changed-evidence")
                continue
            seen.add(key)
            if row.condition.status == "review":
                report(project, scope, "review", row)
            else:
                failed = True
                report(project, scope, "confirmed", row)
        if before is None:
            return failed


def main(argv=None):
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--project", required=True, choices=("T",))
    parser.add_argument("--include-ready", action="store_true", help="Also report overdue agent-owned Ready pickups.")
    parser.add_argument("--seen-ready", action="append", default=[], type=int, metavar="EVENT",
                        help="Suppress a Ready occurrence already reported by the hourly review. Repeat as needed.")
    args = parser.parse_args(argv)
    if any(event <= 0 for event in args.seen_ready) or (args.seen_ready and not args.include_ready):
        parser.error("--seen-ready requires --include-ready and a positive event ID.")
    seen = {(args.project, event, "ready") for event in args.seen_ready}
    scopes = (*SCOPES, "ready") if args.include_ready else SCOPES
    failed = [check_scope(args.project, scope, seen) for scope in scopes]
    return int(any(failed))


if __name__ == "__main__":
    raise SystemExit(main())
