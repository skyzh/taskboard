"""Signed human Inbox selections and watched-update dispositions."""

from datetime import datetime
import json

import tasks_core as ledger
from tasks_queries import (
    ATTENTION_DUE, ATTENTION_SELECT, FYI_EVENTS, PACIFIC, REMINDER_DEFERRED, TASK_REFERENCE,
    pacific_day, reminder_due,
)


WATCHED_DEFERRALS = """
    CREATE TABLE IF NOT EXISTS watched_notification_deferrals (
        recipient TEXT NOT NULL REFERENCES board_principals (ledger_key),
        event_id BIGINT NOT NULL REFERENCES events (id),
        remind_on TEXT NOT NULL,
        PRIMARY KEY (recipient, event_id)
    )
"""
SOURCES = ("decision", "request", "watched")
TYPES = ("question", "fyi", "watched")
STATES = ("open", "deferred", "history")


def watch_visible(board, recipient, event_id):
    scope, bindings = board.project_visibility()
    return board.db.execute(f"""
        SELECT tasks.project_prefix FROM ({FYI_EVENTS}) AS watched
        JOIN tasks ON tasks.id = watched.task_id
        WHERE watched.id = ? AND {scope}
    """, (recipient, recipient, recipient, event_id, *bindings)).fetchone()


def _candidates(board, recipient, *, state, category, project, now, before, limit, event_id, after, count, track_deadline):
    current, bindings = board.current_visible_tasks()
    scope, scope_args = board.project_visibility()
    if state == "history":
        decisions = """
            SELECT answer.at, 'decision', original.id, original.task_id, 'question', NULL, answer.at
            FROM visible JOIN events AS original ON original.task_id = visible.id
            JOIN events AS answer ON answer.task_id = original.task_id AND answer.action = 'decide'
              AND answer.id > original.id AND json_extract(answer.context, '$.request_event_id') = original.id
              AND (answer.actor = original.waiting_on OR json_extract(answer.context, '$.routed_to') = original.waiting_on)
            WHERE original.waiting_on = ? AND original.action IN ('assign-human', 'redirect-decision')
        """
        requests = "request.handled_at IS NOT NULL OR request.canceled_at IS NOT NULL"
        request_at = "COALESCE(request.handled_at, request.canceled_at)"
        watched = """
            SELECT receipt.acknowledged_at, 'watched', events.id, visible.id, 'watched', NULL, receipt.acknowledged_at
            FROM watched_fyi_receipts AS receipt JOIN events ON events.id = receipt.event_id
            JOIN visible ON visible.id = events.task_id WHERE receipt.recipient = ?
        """
    else:
        decisions = """
            SELECT current.at, 'decision', current.event_id, current.id, 'question', reminder.remind_on, NULL
            FROM current JOIN visible ON visible.id = current.id
            LEFT JOIN decision_reminders AS reminder ON reminder.request_event_id = current.event_id
            WHERE current.state = 'human_review' AND current.waiting_on = ?
        """
        requests = "request.handled_at IS NULL AND request.canceled_at IS NULL"
        request_at = "request.raised_at"
        watched = f"""
            SELECT watched.at, 'watched', watched.id, visible.id, 'watched', reminder.remind_on, NULL
            FROM ({FYI_EVENTS}) AS watched JOIN visible ON visible.id = watched.task_id
            LEFT JOIN watched_fyi_receipts AS receipt ON receipt.recipient = ? AND receipt.event_id = watched.id
            LEFT JOIN watched_notification_deferrals AS reminder
              ON reminder.recipient = ? AND reminder.event_id = watched.id
            WHERE receipt.event_id IS NULL
        """

    args = [recipient] * (3 if state == "history" else 7)
    filters = []
    if state in ("open", "deferred"):
        filters.append(REMINDER_DEFERRED if state == "deferred" else ATTENTION_DUE)
        args.extend((pacific_day(now), now))
    if category:
        filters.append("category = ?")
        args.append(category)
    if before:
        filters.append("(at, source, id) < (?, ?, ?)")
        args.extend(before)
    where = "WHERE " + " AND ".join(filters) if filters else ""
    selection = ""
    selection_args = []
    if event_id is not None:
        selection = "WHERE source = 'watched' AND id = ?"
        selection_args.append(event_id)
    elif after:
        selection = """WHERE NOT EXISTS (
            SELECT 1 FROM eligible AS anchor WHERE anchor.source = ? AND anchor.id = ?
            AND (eligible.at, eligible.source, eligible.id) >= (anchor.at, anchor.source, anchor.id)
        )"""
        selection_args.extend(after)
    ordered = f"""
        SELECT *{", COUNT(*) OVER () AS actionable_count" if count else ""}
        FROM eligible {selection} ORDER BY at DESC, source DESC, id DESC LIMIT ?
    """
    deadline_args = ()
    if track_deadline:
        # Compute deadlines for the selected category independently of the cursor.
        date_deadline = ""
        date_projection = ""
        deadline_args = (now,)
        if state == "active":
            date_deadline = """, MIN(CASE WHEN LENGTH(remind_on) = 10 AND remind_on > ? THEN remind_on END)
                AS next_pacific_day"""
            date_projection = ", deadline.next_pacific_day"
            deadline_args += (pacific_day(now),)
        deadline_filter = "WHERE category = ?" if category else ""
        if category:
            deadline_args += (category,)
        ordered = f"""
            SELECT selected.*, deadline.next_timed_at{date_projection}
            FROM (
                SELECT MIN(CASE WHEN LENGTH(remind_on) > 10 AND remind_on > ? THEN remind_on END)
                    AS next_timed_at{date_deadline}
                FROM candidates {deadline_filter}
            ) AS deadline
            LEFT JOIN ({ordered}) AS selected ON TRUE
            ORDER BY selected.at DESC, selected.source DESC, selected.id DESC
        """
    return board.db.execute(f"""
        WITH current AS ({current}),
        visible AS (SELECT id FROM tasks WHERE (? IS NULL OR project_prefix = ?) AND {scope}),
        candidates (at, source, id, task_id, category, remind_on, receipt_at) AS (
            {decisions}
            UNION ALL
            SELECT {request_at}, 'request', request.id, visible.id,
                   CASE WHEN request.intent = 'fyi' THEN 'fyi' ELSE 'question' END,
                   request.remind_on, COALESCE(request.handled_at, request.canceled_at)
            FROM attention_requests AS request JOIN visible ON visible.id = request.task_id
            WHERE request.recipient = ? AND ({requests})
            UNION ALL {watched}
        ),
        eligible AS (SELECT * FROM candidates {where})
        {ordered}
    """, (*bindings, project, project, *scope_args, *args, *deadline_args, *selection_args, limit + 1)).fetchall()


def _payloads(board, rows, state, answer_projection):
    payloads = {}
    for source in SOURCES:
        ids = [row["id"] for row in rows if row["source"] == source]
        if not ids:
            continue
        marks = ", ".join("?" for _ in ids)
        id_field = "id"
        if source == "request":
            sql = ATTENTION_SELECT + f" WHERE attention_requests.id IN ({marks})"
            render = board.attention_rows
        elif source == "decision" and state != "history":
            sql = ledger.current_tasks_sql(board.db) + f" WHERE events.id IN ({marks})"
            render = board.task_rows
            id_field = "event_id"
        else:
            sql = f"""
                SELECT events.*, tasks.title AS task_title, {TASK_REFERENCE} AS task_key
                FROM events JOIN tasks ON tasks.id = events.task_id WHERE events.id IN ({marks})
            """
            def render(records):
                return board.event_rows(records, answer_projection=answer_projection)
        payloads.update(((source, item[id_field]), item) for item in render(board.db.execute(sql, ids).fetchall()))
    return payloads


def listing(board, recipient, *, state, category, project, now, before, limit, answer_projection,
            event_id=None, after=None, count=False, track_deadline=False):
    # The first active page already reports the deadline for the entire list.
    # A later page may be read after that deadline and must not replace it.
    if state == "active" and before is not None:
        track_deadline = False
    candidates = _candidates(board, recipient, state=state, category=category, project=project,
                             now=now, before=before, limit=limit, event_id=event_id, after=after, count=count,
                             track_deadline=track_deadline)
    deadlines = []
    if track_deadline:
        first = candidates[0]
        if first["next_timed_at"]:
            deadlines.append(ledger.parse_eta(first["next_timed_at"]))
        if state == "active" and first["next_pacific_day"]:
            deadlines.append(datetime.fromisoformat(first["next_pacific_day"]).replace(tzinfo=PACIFIC))
    if track_deadline and candidates[0]["id"] is None:
        candidates = []
    rows = candidates[:limit]
    payloads = _payloads(board, rows, state, answer_projection)
    requesters = (board.decision_requesters(row["id"] for row in rows if row["source"] == "decision")
                  if state != "history" else {})
    items = []
    clock = (pacific_day(now), now)
    for row in rows:
        source, number = row["source"], row["id"]
        item = payloads[source, number]
        receipt = None
        if source == "decision":
            item["decision_request_id"] = number
            if number in requesters:
                item.update(requesters[number])
            if state == "history":
                receipt = board.decision_receipt(row["task_id"], number, recipient, answer_projection=answer_projection)
        elif state == "history" and source == "watched":
            receipt = {"status": "read", "at": row["receipt_at"]}
        elif state == "history":
            if item.get("canceled_at"):
                status = "canceled"
            elif row["category"] == "fyi":
                status = "read"
            else:
                status = "answered" if item.get("answer") else "handled"
            receipt = {"status": status, "at": row["receipt_at"]}
        row_state = state
        if state == "active":
            date = row["remind_on"]
            row_state = "deferred" if date is not None and not reminder_due(date, clock) else "open"
        items.append({
            "key": f"{source}:{number}", "id": number, "type": row["category"], "kind": source,
            "state": row_state, "at": row["at"], "remind_on": row["remind_on"], "item": item, "receipt": receipt,
        })
    cursor = json.dumps([rows[-1][field] for field in ("at", "source", "id")]) if len(candidates) > limit else None
    page = {"items": items, "next_cursor": cursor}
    if deadlines:
        page["deferral_refresh_ms"] = round(1000 * (
            min(deadlines) - ledger.parse_eta(now)).total_seconds())
    if count:
        page["actionable_count"] = rows[0]["actionable_count"] if rows else 0
    return page
