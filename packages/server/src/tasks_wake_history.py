"""Compose the agent's wake history from its existing receipt sources."""

import json

import tasks_goal_wake_receipts as goals
import tasks_notification_log as ready
import tasks_wake_members as members


# Ready pickups outside the source-keyed legacy receipt use the exact member stream.
MEMBER_KINDS = ("ready", "in_progress", "resolved-wait", "ask_recheck", "report", "worker_checkpoint")


def decode_cursor(before):
    if before is None:
        return {}
    try:
        cursor = json.loads(before)
        if not isinstance(cursor, dict) or cursor.keys() - {"ready", "goals", "members"}:
            raise ValueError
        if "ready" in cursor:
            source = cursor["ready"]
            if (not isinstance(source, list) or len(source) != 2
                    or not isinstance(source[0], str) or type(source[1]) is not int
                    or not 0 < source[1] < 2**63):
                raise ValueError
        if any(not isinstance(cursor[key], str) for key in ("goals", "members") if key in cursor):
            raise ValueError
        return cursor
    except ValueError:
        raise ValueError("Use the cursor returned by Wake history.") from None


def member_item(row):
    item = {
        "id": f"member:{row['id']}", "kind": "wake", "reason": row["cue_kind"], "task": row["ticket"],
        "recipient": row["recipient"]["name"], "carrier": row["carrier"], "receipt_ref": row["receipt_ref"],
        "source_at": row["sort_key"][0], "source_event_id": row["source_event_id"],
        "acceptance": row["acceptance"], "acceptance_at": row["accepted_at"],
    }
    if row["disposition_at"] is not None:
        item["request_acknowledgment"] = {"at": row["disposition_at"], "id": row["disposition_event_id"]}
    if row.get("offered_at") is not None:
        item.update(next_result="offered", next_at=row["offered_at"],
                    start_event_id=row["start_event_id"], started_at=row["started_at"])
    return item


def listing(db, project, recipient, *, before, limit, principal, hide_requests=False, dri_group=None):
    cursors = decode_cursor(before)
    ready_page = ready.listing(
        db, project, recipient, "all", "wake", before=cursors.get("ready"), limit=limit,
        dri_group=dri_group, principal=principal, include_triggers=True, hide_requests=hide_requests, chronological=True, exact_pickups=True,
    )
    goal_page = goals.listing(
        db, project, recipient, before=cursors.get("goals"), limit=limit,
        dri_group=dri_group, principal=principal, include_cursors=True,
    )
    member_page = members.listing(
        db, project, recipient, before=cursors.get("members"), limit=limit,
        dri_group=dri_group, principal=principal, cue_kinds=MEMBER_KINDS, hide_requests=hide_requests, ready_offers_only=True,
    )
    rows = [
        (item, "ready", [item["source_at"], item["id"]])
        for item in ready_page["items"]
    ]
    rows.extend((item, "goals", item.pop("cursor")) for item in goal_page["items"])
    rows.extend((member_item(member), "members", json.dumps(member["sort_key"]))
                for member in member_page["items"])
    # Each stream uses UTC. Stable sorting preserves its cursor order within a second.
    rows.sort(key=lambda row: row[0]["source_at"][:19], reverse=True)
    items = []
    for item, source, cursor in rows[:limit]:
        items.append(item)
        cursors[source] = cursor
    more = len(rows) > limit or any(page["next_cursor"] is not None for page in (ready_page, goal_page, member_page))
    return {"items": items, "next_cursor": json.dumps(cursors, separators=(",", ":")) if more else None}
