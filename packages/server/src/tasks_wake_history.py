"""Compose the agent's wake history from its existing receipt sources."""

import json

import tasks_goal_wake_receipts as goals
import tasks_notification_log as ready


def decode_cursor(before):
    if before is None:
        return {}
    try:
        cursor = json.loads(before)
        if not isinstance(cursor, dict) or cursor.keys() - {"ready", "goals"}:
            raise ValueError
        if "ready" in cursor:
            source = cursor["ready"]
            if (not isinstance(source, list) or len(source) != 2
                    or not isinstance(source[0], str) or type(source[1]) is not int
                    or not 0 < source[1] < 2**63):
                raise ValueError
        if "goals" in cursor and not isinstance(cursor["goals"], str):
            raise ValueError
        return cursor
    except ValueError:
        raise ValueError("Use the cursor returned by Wake history.") from None


def listing(db, project, recipient, *, before, limit, principal, hide_requests=False):
    cursors = decode_cursor(before)
    ready_page = ready.listing(
        db, project, recipient, "all", "wake", before=cursors.get("ready"), limit=limit,
        principal=principal, include_triggers=True, hide_requests=hide_requests, chronological=True,
    )
    goal_page = goals.listing(
        db, project, recipient, before=cursors.get("goals"), limit=limit,
        principal=principal, include_cursors=True,
    )
    rows = [
        (item, "ready", [item["source_at"], item["id"]])
        for item in ready_page["items"]
    ]
    rows.extend((item, "goals", item.pop("cursor")) for item in goal_page["items"])
    # Both streams use UTC. Stable sorting preserves the source cursor order in each second.
    rows.sort(key=lambda row: row[0]["source_at"][:19], reverse=True)
    items = []
    for item, source, cursor in rows[:limit]:
        items.append(item)
        cursors[source] = cursor
    more = len(rows) > limit or ready_page["next_cursor"] is not None or goal_page["next_cursor"] is not None
    return {"items": items, "next_cursor": json.dumps(cursors, separators=(",", ":")) if more else None}
