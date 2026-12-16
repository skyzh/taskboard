"""Signed human Inbox selections and watched-update dispositions."""

from datetime import datetime
import json

import tasks_activity_deletions as activity_deletions
import tasks_core as ledger
import tasks_fyi
import tasks_projects as projects
import tasks_profiles as profiles
from .request_fields import RequestError, text
from tasks_queries import (
    ATTENTION_DUE, ATTENTION_SELECT, FYI_EVENTS, PACIFIC, REMINDER_DEFERRED, TASK_REFERENCE,
    pacific_day, reminder_due, request_tag_match, team_ask_scope,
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
PRIORITY_RANKS = {name: rank for rank, name in enumerate(reversed(ledger.PRIORITIES))}
PRIORITY_RANK_SQL = (
    "CASE WHEN category = 'question' THEN CASE COALESCE(ask_priority, ticket_priority) "
    + " ".join(f"WHEN '{name}' THEN {rank}" for name, rank in PRIORITY_RANKS.items())
    + f" END ELSE {PRIORITY_RANKS[ledger.DEFAULT_PRIORITY]} END"
)


def list_filters(data):
    sort = data.get("sort")
    if sort not in (None, "priority", "newest", "oldest"):
        raise RequestError("Choose priority, newest or oldest for Inbox order.")
    agents = ()
    if "agent" in data:
        agents = data.getlist("agent") if hasattr(data, "getlist") else [data["agent"]]
    if any(not isinstance(key, str) or not key.strip() for key in agents):
        raise RequestError("Choose an agent or omit the agent filter.")
    return dict(sort=sort, agents=tuple(dict.fromkeys(agents)), agent_options=data.get("agent_options") == "true",
                tag=text(data, "tag", optional=True, maximum=120))


def priority_ordered(state, category, sort=None):
    if sort is not None:
        return sort == "priority"
    return state in ("active", "open") and category in (None, "question")


def _legacy_cursor_priority(board, recipient, project, at, source, number):
    """Recover the position of an old Ask link, including one now settled."""
    if source == "watched":
        return ledger.DEFAULT_PRIORITY
    if source == "decision":
        join = "JOIN events AS anchor ON anchor.task_id = tasks.id"
        context = "anchor.context"
        filter_ask = """anchor.waiting_on = ? AND anchor.at = ?
                        AND anchor.action IN ('assign-human', 'redirect-decision')"""
    else:
        join = "JOIN attention_requests AS anchor ON anchor.task_id = tasks.id"
        context = "anchor.question"
        filter_ask = "anchor.recipient = ? AND anchor.raised_at = ? AND COALESCE(anchor.intent, 'ask') = 'ask'"
    visibility, bindings = board.project_visibility()
    row = board.db.execute(f"""
        SELECT COALESCE(json_extract({context}, '$.{ledger.ASK_PRIORITY_FIELD}'), tasks.priority) AS priority
        FROM tasks {join}
        WHERE anchor.id = ? AND {filter_ask} AND (? IS NULL OR tasks.project_prefix = ?) AND {visibility}
    """, (number, recipient, at, project, project, *bindings)).fetchone()
    return row["priority"] if row else ledger.DEFAULT_PRIORITY


def watch_visible(board, recipient, event_id):
    scope, bindings = board.project_visibility()
    return board.db.execute(f"""
        SELECT tasks.project_prefix FROM ({FYI_EVENTS}) AS watched
        JOIN tasks ON tasks.id = watched.task_id
        WHERE watched.id = ? AND {scope}
    """, (recipient, recipient, recipient, event_id, *bindings)).fetchone()


def _candidates(board, recipient, *, state, category, project, now, before, limit, event_id, after, count,
                track_deadline, prioritized, include_team, agents, sort, agent_options, dri_group, tag):
    current, bindings = board.current_visible_tasks()
    scope, scope_args = board.project_visibility()
    if state == "history":
        decisions = f"""
            SELECT answer.at, 'decision', original.id, original.task_id, 'question', NULL, answer.at,
                   json_extract(original.context, '$.{ledger.ASK_PRIORITY_FIELD}'), visible.priority,
                   original.actor, original.at, visible.project_prefix, json_extract(original.context, '$.tags')
            FROM visible JOIN events AS original ON original.task_id = visible.id
            JOIN events AS answer ON answer.task_id = original.task_id AND answer.action = 'decide'
              AND answer.id > original.id AND json_extract(answer.context, '$.request_event_id') = original.id
              AND (answer.actor = original.waiting_on OR json_extract(answer.context, '$.routed_to') = original.waiting_on)
            WHERE original.waiting_on = ? AND original.action IN ('assign-human', 'redirect-decision')
        """
        requests = "request.handled_at IS NOT NULL OR request.canceled_at IS NOT NULL"
        request_at = "COALESCE(request.handled_at, request.canceled_at)"
        watched = """
            SELECT receipt.acknowledged_at, 'watched', events.id, visible.id, 'watched', NULL, receipt.acknowledged_at,
                   NULL, NULL, events.actor, events.at, visible.project_prefix, NULL
            FROM watched_fyi_receipts AS receipt JOIN events ON events.id = receipt.event_id
            JOIN visible ON visible.id = events.task_id WHERE receipt.recipient = ?
        """
    else:
        decisions = f"""
            SELECT current.at, 'decision', current.event_id, current.id, 'question', reminder.remind_on, NULL,
                   json_extract(current.context, '$.{ledger.ASK_PRIORITY_FIELD}'), visible.priority,
                   original.actor, current.at, visible.project_prefix, json_extract(current.context, '$.tags')
            FROM current JOIN visible ON visible.id = current.id
            JOIN events AS original ON original.id = current.event_id
            LEFT JOIN decision_reminders AS reminder ON reminder.request_event_id = current.event_id
            WHERE current.state = 'human_review' AND current.waiting_on = ?
        """
        requests = "request.handled_at IS NULL AND request.canceled_at IS NULL"
        request_at = "request.raised_at"
        watched = f"""
            SELECT watched.at, 'watched', watched.id, visible.id, 'watched', reminder.remind_on, NULL, NULL, NULL,
                   original.actor, watched.at, visible.project_prefix, NULL
            FROM ({FYI_EVENTS}) AS watched JOIN visible ON visible.id = watched.task_id
            JOIN events AS original ON original.id = watched.id
            LEFT JOIN watched_fyi_receipts AS receipt ON receipt.recipient = ? AND receipt.event_id = watched.id
            LEFT JOIN watched_notification_deferrals AS reminder
              ON reminder.recipient = ? AND reminder.event_id = watched.id
            WHERE receipt.event_id IS NULL AND {activity_deletions.visible_sql(board.db, "watched.id")}
        """

    audience = "request.recipient = ?"
    if include_team:
        team = team_ask_scope("request", "visible.project_prefix")
        if state != "history":
            team = f"({team}) AND {projects.active_sql('visible.project_prefix')}"
        audience = f"({audience} OR ({team}))"
    args = [recipient] * (3 if state == "history" else 7)
    filters = []
    if state in ("open", "deferred"):
        filters.append(REMINDER_DEFERRED if state == "deferred" else ATTENTION_DUE)
        args.extend((pacific_day(now), now))
    state_filters = len(filters)
    state_args = len(args)
    if category:
        filters.append("category = ?")
        args.append(category)
    # Options cover the whole visible selection, even on an empty filtered page.
    option_where = " AND ".join([*filters, "sender IS NOT NULL"])
    option_args = tuple(args)
    if tag is not None:
        filters.append(request_tag_match(board.db, "request_tags"))
        args.append(tag)
    if agents:
        filters.append("sender IN (" + ", ".join("?" for _ in agents) + ")")
        args.extend(agents)
    projects.filter_dri_group(filters, args, dri_group, "sender_project", "sender")
    deadline_filters = filters[state_filters:]
    deadline_values = args[state_args:]
    order = ("asked_at" if sort else "at", "source", "id")
    if prioritized:
        order = ("priority_rank", *order)
    ascending = sort == "oldest"
    direction = "ASC" if ascending else "DESC"
    comparison = ">" if ascending else "<"
    order_fields = ", ".join(order)
    if before:
        at, source, number, *priority = before
        if prioritized:
            saved_priority = priority[0] if priority else _legacy_cursor_priority(
                board, recipient, project, at, source, number,
            )
            # The same ticket may have changed rank since its cursor was saved.
            filters.append("NOT (source = ? AND id = ?)")
            args.extend((source, number, PRIORITY_RANKS[saved_priority]))
        filters.append(f"({order_fields}) {comparison} ({', '.join('?' for _ in order)})")
        args.extend((at, source, number))
    where = "WHERE " + " AND ".join(filters) if filters else ""
    selection = ""
    selection_args = []
    if event_id is not None:
        selection = "WHERE source = 'watched' AND id = ?"
        selection_args.append(event_id)
    elif after:
        row_order = ", ".join(f"eligible.{field}" for field in order)
        anchor_order = ", ".join(f"anchor.{field}" for field in order)
        selection = f"""WHERE NOT EXISTS (
            SELECT 1 FROM eligible AS anchor WHERE anchor.source = ? AND anchor.id = ?
            AND ({row_order}) {"<=" if ascending else ">="} ({anchor_order})
        )"""
        selection_args.extend(after)
    ordering = ", ".join(f"{field} {direction}" for field in order)
    ordered = f"""
        SELECT *{", COUNT(*) OVER () AS actionable_count" if count else ""}
        FROM eligible {selection} ORDER BY {ordering} LIMIT ?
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
        deadline_filter = "WHERE " + " AND ".join(deadline_filters) if deadline_filters else ""
        deadline_args += tuple(deadline_values)
        ordered = f"""
            SELECT selected.*, deadline.next_timed_at{date_projection}
            FROM (
                SELECT MIN(CASE WHEN LENGTH(remind_on) > 10 AND remind_on > ? THEN remind_on END)
                    AS next_timed_at{date_deadline}
                FROM candidates {deadline_filter}
            ) AS deadline
            LEFT JOIN ({ordered}) AS selected ON TRUE
            ORDER BY {', '.join(f'selected.{field} {direction}' for field in order)}
        """
    tags_column = "request.tags" if tasks_fyi.has_tags(board.db) else "'[]'"
    candidates = f"""
        WITH current AS ({current}),
        visible AS (SELECT id, priority, project_prefix FROM tasks WHERE (? IS NULL OR project_prefix = ?) AND {scope}),
        candidates (at, source, id, task_id, category, remind_on, receipt_at,
                    ask_priority, ticket_priority, sender, asked_at, sender_project, request_tags) AS (
            {decisions}
            UNION ALL
            SELECT {request_at}, 'request', request.id, visible.id,
                   CASE WHEN request.intent = 'fyi' THEN 'fyi' ELSE 'question' END,
                   request.remind_on, COALESCE(request.handled_at, request.canceled_at),
                   json_extract(request.question, '$.{ledger.ASK_PRIORITY_FIELD}'), visible.priority,
                   request.sender, request.raised_at, visible.project_prefix, {tags_column}
            FROM attention_requests AS request JOIN visible ON visible.id = request.task_id
            WHERE {audience} AND ({requests})
            UNION ALL {watched}
        )
    """
    base = (*bindings, project, project, *scope_args)
    options = []
    tags = set()
    if agent_options:
        keys = {}
        for row in board.db.execute(
            f"{candidates} SELECT DISTINCT sender, request_tags FROM candidates WHERE {option_where} ORDER BY sender",
            (*base, *option_args),
        ):
            keys[row["sender"]] = None
            if row["request_tags"]:
                tags.update(json.loads(row["request_tags"]))
        people = profiles.visible_by_keys(board.db, keys, board.base)
        options = [{"key": key, "profile": people.get(key)} for key in keys if key]
    rows = board.db.execute(f"""
        {candidates},
        ordered_candidates AS (SELECT *{f', {PRIORITY_RANK_SQL} AS priority_rank' if prioritized else ''} FROM candidates),
        eligible AS (SELECT * FROM ordered_candidates {where})
        {ordered}
    """, (*base, *args, *deadline_args, *selection_args, limit + 1)).fetchall()
    return rows, options, sorted(tags)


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
                items = board.event_rows(records, answer_projection=answer_projection, show_deletion_marker=False)
                return board.with_goal_outcome_links(items) if source == "watched" else items
        payloads.update(((source, item[id_field]), item) for item in render(board.db.execute(sql, ids).fetchall()))
    return payloads


def listing(board, recipient, *, state, category, project, now, before, limit, answer_projection,
            event_id=None, after=None, count=False, track_deadline=False, include_team=False,
            agents=(), sort=None, agent_options=False, dri_group=None, tag=None):
    # The first active page already reports the deadline for the entire list.
    # A later page may be read after that deadline and must not replace it.
    if state == "active" and before is not None:
        track_deadline = False
    prioritized = priority_ordered(state, category, sort)
    candidates, options, tag_options = _candidates(
        board, recipient, state=state, category=category, project=project,
        now=now, before=before, limit=limit, event_id=event_id, after=after, count=count,
        track_deadline=track_deadline, prioritized=prioritized, include_team=include_team,
        agents=agents, sort=sort, agent_options=agent_options, dri_group=dri_group, tag=tag,
    )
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
        priority_fields = {}
        if row["category"] == "question" and (state != "history" or sort):
            priority_fields = {
                "priority": row["ask_priority"],
                "effective_priority": row["ask_priority"] or row["ticket_priority"],
            }
        tags = json.loads(row["request_tags"]) if row["request_tags"] else []
        items.append({
            **({"tags": tags} if tags else {}),
            "key": f"{source}:{number}", "id": number, "type": row["category"], "kind": source,
            "state": row_state, "at": row["at"], "remind_on": row["remind_on"], "item": item, "receipt": receipt,
            **({"audience": "team"} if item.get("audience") == "team" else {}),
            **({"asked_at": row["asked_at"]} if sort else {}),
            **priority_fields,
        })
    cursor = None
    if len(candidates) > limit:
        position = [rows[-1][field] for field in ("asked_at" if sort else "at", "source", "id")]
        if prioritized:
            position.append(items[-1].get("effective_priority", ledger.DEFAULT_PRIORITY))
        cursor = json.dumps(position)
    page = {"items": items, "next_cursor": cursor}
    if agent_options:
        page["agent_options"] = options
        page["tag_options"] = tag_options
    if deadlines:
        page["deferral_refresh_ms"] = round(1000 * (
            min(deadlines) - ledger.parse_eta(now)).total_seconds())
    if count:
        page["actionable_count"] = rows[0]["actionable_count"] if rows else 0
    return page
