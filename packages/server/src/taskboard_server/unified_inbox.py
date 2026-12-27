"""Signed human Inbox selections and watched-update dispositions."""

from datetime import date, datetime
import json
import sqlite3

import tasks_activity_deletions as activity_deletions
import tasks_capacity as capacity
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
PRIORITY_RANKS = {name: rank for rank, name in enumerate(capacity.PRIORITIES)}
PRIORITY_RANK_SQL = (
    "CASE WHEN category IN ('question', 'fyi') THEN CASE COALESCE(ask_priority, ticket_priority) "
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
    return state in ("active", "open") and category in (None, "question", "fyi")


def _legacy_cursor_priority(board, recipient, project, at, source, number):
    """Recover the position of a legacy cursor, including a settled request."""
    if source == "watched":
        return ledger.DEFAULT_PRIORITY
    if source == "decision":
        join = "JOIN events AS anchor ON anchor.task_id = tasks.id"
        priority = f"COALESCE(json_extract(anchor.context, '$.{ledger.ASK_PRIORITY_FIELD}'), tasks.priority)"
        filter_ask = """anchor.waiting_on = ? AND anchor.at = ?
                        AND anchor.action IN ('assign-human', 'redirect-decision')"""
    else:
        join = "JOIN attention_requests AS anchor ON anchor.task_id = tasks.id"
        priority = f"""CASE WHEN anchor.intent = 'fyi' THEN {tasks_fyi.priority_sql("anchor")}
                       ELSE COALESCE(json_extract(anchor.question, '$.{ledger.ASK_PRIORITY_FIELD}'), tasks.priority) END"""
        filter_ask = "anchor.recipient = ? AND anchor.raised_at = ?"
    visibility, bindings = board.project_visibility()
    row = board.db.execute(f"""
        SELECT {priority} AS priority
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


def _due_order(needed_by, asked_at):
    # All cursor comparisons are descending. A dated Ask comes before undated
    # items of the same urgency, with the oldest request first on a tied date.
    if not needed_by:
        return 0, 0
    return ((date.max - date.fromisoformat(needed_by)).days + 1,
            -int(datetime.fromisoformat(asked_at).timestamp()))


def has_schedule(row):
    return row["needed_by"] is not None or row["revision"] > 0


def recipient_snapshot(db, recipient):
    """Mark the recipient's entire open queue before applying view filters or cursors."""
    state = capacity.snapshot(db, recipient)
    remaining = state["capacity"]["limit"]

    def rank(row):
        # Match the default descending Inbox order, including ties across sources.
        return (PRIORITY_RANKS[row["priority"]], *_due_order(row["needed_by"], row["asked_at"]),
                row["asked_at"], row["kind"], row["id"])

    for row in sorted(state["rows"].values(), key=rank, reverse=True):
        remaining -= row["points"]
        row["over_capacity"] = remaining < 0
    return state


ASK_FIELDS = ("over_capacity", "effort", "points", "needed_by", "time_zone", "overdue", *capacity.URGENCY_FIELDS)


def ask_fields(row):
    fields = {name: row[name] for name in ASK_FIELDS}
    # Legacy Asks can inherit priority from the task. Expose the effort without
    # turning inherited priority into an explicit sender choice.
    if has_schedule(row):
        fields.update(priority=row["priority"], effective_priority=row["priority"])
    return fields


def summary_item(row):
    """Return the Needs you projection without the full Inbox item or answer."""
    item = row["item"]
    decision = row["kind"] == "decision"
    sender = "requester" if decision else "sender"
    return {
        "id": row["key"], "kind": row["kind"], "asked_at": row["at"],
        "ticket": item["key" if decision else "task_key"], "title": item["title" if decision else "task_title"],
        "detail": item["note" if decision else "reason"],
        **({"edited": True} if item.get("edited") else {}),
        "requester": item[sender], "requester_profile": item[sender + "_profile"],
        **({} if decision else {"intent": item["intent"]}),
        **({"has_choices": True} if not decision and item.get("choices") else {}),
        **{key: row[key] for key in ("tags", "priority", "effective_priority", *ASK_FIELDS) if key in row},
    }


def _candidates(board, recipient, *, state, category, project, now, before, limit, event_id, after, count,
                track_deadline, prioritized, include_team, agents, sort, agent_options, dri_group, tag, snapshot, summary):
    current, bindings = board.current_visible_tasks()
    scope, scope_args = board.project_visibility(active_only=summary and project is None)
    request_priority = f"json_extract(request.question, '$.{ledger.ASK_PRIORITY_FIELD}')"
    if state == "history":
        request_priority = capacity.historical_priority("request", "request", "question")
        decisions = f"""
            SELECT answer.at, 'decision', original.id, original.task_id, 'question', NULL, answer.at,
                   {capacity.historical_priority("decision", "original", "context")}, visible.priority,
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
    candidate_args = len(args)
    filters = []
    if state in ("open", "deferred"):
        filters.append(REMINDER_DEFERRED if state == "deferred" else ATTENTION_DUE)
        args.extend((pacific_day(now), now))
    state_filters = len(filters)
    state_args = len(args)
    if summary:
        filters.append("source <> 'watched'")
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
    rank_cte = rank_join = rank_fields = ""
    rank_args = []
    if prioritized:
        scheduled = [(key, row) for key, row in snapshot["rows"].items() if has_schedule(row)]
        rank_fields = f", {PRIORITY_RANK_SQL} AS priority_rank"
        if scheduled or (before and len(before) == 5):
            order = ("due_rank", "age_rank", *order)
            if scheduled:
                # Only rank already-visible candidates. No sender or ticket data
                # from the team-wide capacity snapshot enters the visible feed.
                marks = ", ".join("(?, CAST(? AS INTEGER), CAST(? AS INTEGER), CAST(? AS BIGINT))" for _ in scheduled)
                rank_cte = f"scheduled (ask_key, urgency, due, age) AS (VALUES {marks}),"
                for key, row in scheduled:
                    rank_args.extend((key, PRIORITY_RANKS[row["priority"]], *_due_order(row["needed_by"], row["asked_at"])))
                rank_join = "LEFT JOIN scheduled ON ask_key = source || ':' || CAST(id AS TEXT)"
                rank_fields = (f", COALESCE(urgency, {PRIORITY_RANK_SQL}) AS priority_rank,"
                               " COALESCE(due, 0) AS due_rank, COALESCE(age, 0) AS age_rank")
            else:
                rank_fields += ", 0 AS due_rank, 0 AS age_rank"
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
            if "due_rank" in order:
                args.extend(_due_order(priority[1] if len(priority) > 1 else None, at))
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
                   CASE WHEN request.intent = 'fyi' THEN {tasks_fyi.priority_sql("request")}
                        ELSE {request_priority} END, visible.priority,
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
        {rank_cte}
        ordered_candidates AS (SELECT candidates.*{rank_fields} FROM candidates {rank_join}),
        eligible AS (SELECT * FROM ordered_candidates {where})
        {ordered}
    """, (*base, *args[:candidate_args], *rank_args, *args[candidate_args:], *deadline_args, *selection_args, limit + 1)).fetchall()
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
            agents=(), sort=None, agent_options=False, dri_group=None, tag=None, summary_snapshot=None):
    # The first active page already reports the deadline for the entire list.
    # A later page may be read after that deadline and must not replace it.
    if state == "active" and before is not None:
        track_deadline = False
    snapshot = summary_snapshot
    if snapshot is None and recipient is not None and state != "history" and category in (None, "question"):
        snapshot = recipient_snapshot(board.db, recipient)
    prioritized = priority_ordered(state, category, sort)
    candidates, options, tag_options = _candidates(
        board, recipient, state=state, category=category, project=project,
        now=now, before=before, limit=limit, event_id=event_id, after=after, count=count,
        track_deadline=track_deadline, prioritized=prioritized, include_team=include_team,
        agents=agents, sort=sort, agent_options=agent_options, dri_group=dri_group, tag=tag,
        snapshot=snapshot or {"rows": {}}, summary=summary_snapshot is not None,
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
    urgency_cache = {}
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
        if row["category"] == "fyi":
            effective = row["ask_priority"]
            priority_fields.update(priority=effective, effective_priority=effective)
            priority_fields.update(capacity.urgency(board.db, row["sender_project"], effective, cache=urgency_cache))
        elif row["category"] == "question":
            effective = row["ask_priority"] or row["ticket_priority"]
            if state != "history" or sort:
                priority_fields.update(priority=row["ask_priority"], effective_priority=effective)
            ask = snapshot and snapshot["rows"].get(f"{source}:{number}")
            if ask:
                priority_fields.update(ask_fields(ask))
                if ask["edited"]:
                    item["note" if source == "decision" else "reason"] = ask["reason"]
                    item["edited"] = True
            elif not item.get("rollout_check") and (source == "request" or state == "history"):
                priority_fields.update(capacity.urgency(board.db, row["sender_project"], effective, cache=urgency_cache))
        tags = json.loads(row["request_tags"]) if row["request_tags"] else []
        items.append({
            **({"tags": tags} if tags else {}),
            "key": f"{source}:{number}", "id": number, "type": row["category"], "kind": source,
            "state": row_state, "at": row["at"], "remind_on": row["remind_on"], "item": item, "receipt": receipt,
            **({"audience": "team"} if item.get("audience") == "team" else {}),
            **({"asked_at": row["asked_at"]} if sort else {}),
            **priority_fields,
        })
    if state == "history":
        capacity.correct_prompts(board.db, "request", (
            r["item"] for r in items if r["kind"] == "request"
        ), "id", "reason")
        capacity.correct_prompts(board.db, "decision", (
            r["item"] for r in items if r["kind"] == "decision" and r["item"].get("note")
        ), "decision_request_id", "note")
    cursor = None
    if len(candidates) > limit:
        position = [rows[-1][field] for field in ("asked_at" if sort else "at", "source", "id")]
        if prioritized:
            position.append(items[-1].get("effective_priority", ledger.DEFAULT_PRIORITY))
            if due := items[-1].get("needed_by"):
                position.append(due)
        cursor = json.dumps(position)
    page = {"items": items, "next_cursor": cursor}
    if snapshot:
        page["capacity"] = snapshot["capacity"]
    if agent_options:
        page["agent_options"] = options
        page["tag_options"] = tag_options
    if deadlines:
        page["deferral_refresh_ms"] = round(1000 * (
            min(deadlines) - ledger.parse_eta(now)).total_seconds())
    if count:
        page["actionable_count"] = rows[0]["actionable_count"] if rows else 0
    return page


def save_reminder(connection, recipient, event_id, day):
    """Verify the stored value before the caller bumps revision or commits."""
    key = (recipient, event_id)
    failure = "Could not verify the watched reminder. No changes were saved."
    try:
        if day is None:
            changed = connection.execute(
                "DELETE FROM watched_notification_deferrals WHERE recipient = ? AND event_id = ?", key,
            )
        else:
            changed = connection.execute(
                """INSERT INTO watched_notification_deferrals (recipient, event_id, remind_on) VALUES (?, ?, ?)
                   ON CONFLICT (recipient, event_id) DO UPDATE SET remind_on = excluded.remind_on
                   WHERE watched_notification_deferrals.remind_on <> excluded.remind_on""", (*key, day),
            )
    except Exception as error:
        if isinstance(error, sqlite3.IntegrityError) or (getattr(error, "sqlstate", None) or "")[:2] == "23":
            raise RequestError(failure, 409) from None
        raise
    rows = connection.execute(
        """SELECT recipient, event_id, remind_on FROM watched_notification_deferrals
           WHERE recipient = ? AND event_id = ?""", key,
    ).fetchall()
    if [tuple(row) for row in rows] != ([] if day is None else [(*key, day)]):
        raise RequestError(failure, 409)
    return bool(changed.rowcount)
