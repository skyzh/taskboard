"""Reports clocks for visible, current dependencies. No scheduling side effects."""

from collections import defaultdict
from datetime import datetime, timedelta

import tasks_activity_deletions as activity_deletions
import tasks_core as ledger
import tasks_projects as projects
import tasks_ring1 as ring1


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
        "current_wait_seconds": int((now - current).total_seconds()) if started and current <= now else None,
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


def last_activity(db, ids, now):
    """Include ordinary logs without treating them as status transitions."""
    if not ids:
        return {}
    marks = ", ".join("?" for _ in ids)
    rows = db.execute(f"""
        SELECT task_id, MAX({ledger.event_time_sql("at")}) AS latest FROM events
        WHERE task_id IN ({marks}) AND NOT backfill AND {activity_deletions.visible_sql(db)}
        GROUP BY task_id
    """, tuple(ids))
    result = {}
    for row in rows:
        at = datetime.fromisoformat(row["latest"] + "Z")
        if at <= now:
            result[row["task_id"]] = int((now - at).total_seconds())
    return result


def prerequisite(db, row, kind, target, target_id):
    """Only a direct release_linked_waits match can release on completion."""
    if kind == "question":
        return "Decision"
    if kind == "timed":
        return "Scheduled review"
    if kind == "checklist":
        step = target["step"]
        return f"Checklist step {step['position']} · {step['label']}"
    context = ledger.event_context(row)
    if context.get("peer_ask_ticket") is not None:
        return "Peer acknowledgment"
    if context.get("ticket_change_wait"):
        return "Ticket change"
    if (row["state"] == "waiting" and row["dri"] and target["state"] != "done"
            and type(context.get("blocked_by")) is int and context["blocked_by"] == target_id
            and context.get("blocked_by_step") is None and context.get("wait_kind") != "automation"
            and not ring1.crosses_private_boundary(db, target["key"].split("-")[0], projects.row_project(row))):
        return None
    return "Manual review"


def build(db, rows, project, dependency, ticket, as_of):
    now = datetime.fromisoformat(as_of)
    sources = {}
    for row in rows:
        kind, target, target_id = dependency(row)
        if kind == "timed":
            target = ticket(row)
        elif kind not in ("question", "ticket", "checklist"):
            continue
        if project and target["key"].split("-")[0] != project:
            continue
        sources[row["id"]] = row, kind, target, prerequisite(db, row, kind, target, target_id)

    starts = ledger.wait_starts(db, [item[0] for item in sources.values()])
    events = history(db, list(sources))
    activity = last_activity(db, sources, now)
    groups = {}
    for number, (row, kind, target, label) in sources.items():
        key = target["key"]
        group = groups.setdefault(key, {"blocker_id": key, "title": target["title"], "tickets": []})
        if not group["tickets"] or kind == "question":
            group["next_actor_profile"] = target["owner"]
            group["next_actor"] = (target["owner"] or {}).get("name")
        review = ledger.event_context(row).get("defer_until")
        planned = bool(review and datetime.fromisoformat(review) > now)
        started = row["at"] if row["state"] in ("human_review", "parked") else starts.get(number)
        group["tickets"].append({
            "id": projects.row_reference(row), "title": row["title"], "owner": ticket(row)["owner"],
            "review_at": review, "planned_hold": planned,
            "last_activity_seconds": activity.get(number),
            "release_on_done": label is None, "prerequisite_label": label,
            **durations(events[number], now, started),
        })

    for group in groups.values():
        tickets = group["tickets"]
        group.update(
            affected_count=len(tickets),
            current_wait_seconds=max((item["current_wait_seconds"] for item in tickets
                                      if item["current_wait_seconds"] is not None), default=None),
            overdue_review_count=sum(bool(item["review_at"]) and datetime.fromisoformat(item["review_at"]) < now
                                     for item in tickets),
            planned_hold=all(item["planned_hold"] for item in tickets),
        )
    return {"as_of": as_of, "groups": list(groups.values())}
