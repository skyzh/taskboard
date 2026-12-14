"""Reports clocks for visible, current dependencies. No scheduling side effects."""

from collections import defaultdict
from datetime import datetime, timedelta

import tasks_core as ledger
import tasks_projects as projects


def durations(events, now, started):
    """Sum status intervals in ledger order, ignoring backfilled commentary."""
    elapsed = defaultdict(timedelta)
    partial = not events or events[0]["action"] != "add"
    first = end = now
    for event in reversed(events):
        at = datetime.fromisoformat(event["at"])
        if at > end:
            partial = True
            continue
        elapsed[event["state"]] += end - at
        first = end = at
    current = datetime.fromisoformat(started) if started else now
    return {
        "age_seconds": int((now - first).total_seconds()),
        "current_wait_seconds": max(0, int((now - current).total_seconds())),
        "wait_seconds": int((elapsed["waiting"] + elapsed["human_review"]).total_seconds()),
        "in_progress_seconds": int(elapsed["in_progress"].total_seconds()),
        "partial_history": partial or not started or current > now,
    }


def history(db, ids):
    events = defaultdict(list)
    if ids:
        marks = ", ".join("?" for _ in ids)
        for row in db.execute(f"""
                SELECT task_id, at, state, action FROM events
                WHERE task_id IN ({marks}) AND NOT backfill AND action NOT IN ('log', 'source-event')
                ORDER BY task_id, id
        """, tuple(ids)):
            events[row["task_id"]].append(row)
    return events


def build(db, rows, project, dependency, ticket, as_of):
    now = datetime.fromisoformat(as_of)
    sources = {}
    for row in rows:
        kind, target, _ = dependency(row)
        if kind == "timed":
            target = ticket(row)
        elif kind not in ("question", "ticket", "checklist"):
            continue
        if project and target["key"].split("-")[0] != project:
            continue
        sources[row["id"]] = row, kind, target

    starts = ledger.wait_starts(db, [row for row, _, _ in sources.values()])
    events = history(db, list(sources))
    groups = {}
    for number, (row, kind, target) in sources.items():
        key = target["key"]
        actor = (target["owner"] or {}).get("name")
        group = groups.setdefault(key, {
            "blocker_id": key, "title": target["title"], "next_actor": actor, "tickets": [],
        })
        if kind == "question":
            group["next_actor"] = actor
        review = ledger.event_context(row).get("defer_until")
        planned = bool(review and datetime.fromisoformat(review) > now)
        started = row["at"] if row["state"] in ("human_review", "parked") else starts.get(number)
        group["tickets"].append({
            "id": projects.row_reference(row), "title": row["title"],
            "review_at": review, "planned_hold": planned,
            **durations(events[number], now, started),
        })

    for group in groups.values():
        tickets = group["tickets"]
        group.update(
            affected_count=len(tickets),
            current_wait_seconds=max(item["current_wait_seconds"] for item in tickets),
            overdue_review_count=sum(bool(item["review_at"]) and datetime.fromisoformat(item["review_at"]) < now
                                     for item in tickets),
            planned_hold=all(item["planned_hold"] for item in tickets),
        )
    return {"as_of": as_of, "groups": list(groups.values())}
