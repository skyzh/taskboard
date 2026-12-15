"""Select current, minimal evidence for the signed hourly work check."""

from datetime import datetime, timedelta, timezone

import tasks_core as ledger
import tasks_peer_asks as peer_asks
import tasks_profiles as profiles
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_wait_changes as wait_changes
import tasks_wait_verifier as wait_verifier
import tasks_workflow_settings as workflow_settings


SCOPES = {
    "parked": ("parked",),
    "waiting": ("waiting", "human_review"),
    "ready": ("ready",),
}


def inventory(board, project, scope, now, *, limit, before, ticket_id=None):
    source, bindings = board.current_visible_tasks()
    states = SCOPES[scope]
    placeholders = ", ".join("?" for _ in states)
    where = [f"project_prefix = ? AND state IN ({placeholders})"]
    args = [*bindings, project, *states]
    if scope == "ready":
        where.append("""EXISTS (
            SELECT 1 FROM board_principals WHERE ledger_key = visible.dri AND kind = 'agent'
        )""")
    if before is not None:
        where.append("event_id < ?")
        args.append(before)
    if ticket_id is not None:
        where.append("id = ?")
        args.append(ticket_id)
    terms = " AND ".join(where)
    rows = board.db.execute(
        f"SELECT * FROM ({source}) AS visible WHERE {terms} ORDER BY event_id DESC LIMIT ?",
        (*args, limit + 1),
    ).fetchall()
    settings = workflow_settings.effective(board.db, project) if scope in {"ready", "parked"} else {}
    items = [
        {
            "ticket": projects.row_reference(row), "event_id": row["event_id"], "state": row["state"],
            "owner": row["dri"] or None, "condition": _condition(board, project, row, now, settings),
        }
        for row in rows[:limit]
    ]
    return {
        "project": project, "scope": scope, "items": items,
        "next_cursor": items[-1]["event_id"] if len(rows) > limit else None,
    }


def _time_condition(kind, due, now, grace_minutes):
    try:
        stamp = datetime.fromisoformat(due)
        if stamp.tzinfo is None:
            raise ValueError
    except (TypeError, ValueError):
        return {"kind": kind, "status": "review"}
    status = "pending"
    if (now - stamp).total_seconds() >= grace_minutes * 60:
        status = "met" if kind == "parked" else "review"
    return {"kind": kind, "status": status, "due_at": stamp.astimezone(timezone.utc).isoformat()}


def _parked(db, project, row, context, now, grace_minutes):
    if ledger.task_goal_kind(db, row["id"]):
        return {"kind": "goal", "status": "pending"}
    if ledger.parked_for_recurrence(db, row, project):
        return {"kind": "recurring", "status": "pending"}
    return _time_condition("parked", context.get("defer_until"), now, grace_minutes)


def _ready(db, project, row, now, grace_minutes):
    number, current = row["id"], row["event_id"]
    source = db.execute("""
        SELECT id, at FROM events
        WHERE task_id = ? AND id > COALESCE((
            SELECT MAX(id) FROM events
            WHERE task_id = ? AND id < ? AND state <> 'ready' AND action NOT IN ('source-event', 'log')
        ), 0) AND id >= COALESCE((
            SELECT MAX(id) FROM events WHERE task_id = ? AND id <= ? AND action = 'transfer'
        ), 0)
        AND id <= ? AND state = 'ready' AND action NOT IN ('source-event', 'log')
        ORDER BY id LIMIT 1
    """, (number, number, current, number, current, current)).fetchone()
    ready_at = datetime.fromisoformat(source["at"]).astimezone(timezone.utc)
    minute = timedelta(minutes=1)
    last_utc = datetime.max.replace(tzinfo=timezone.utc)
    due_at = ready_at + minute * min(grace_minutes, (last_utc - ready_at) // minute)
    condition = {"kind": "ready", "status": "pending", "ready_event": source["id"],
                 "ready_at": ready_at.isoformat(), "due_at": due_at.isoformat()}
    if (now - ready_at).total_seconds() < grace_minutes * 60:
        return condition
    evidence = db.execute("""
        SELECT member.acceptance, accepted.start_event_id
        FROM inbox_wake_members AS member
        LEFT JOIN inbox_wake_ready_offers AS accepted ON accepted.member_id = member.id
        WHERE member.project = ? AND member.task_id = ? AND member.recipient = ?
          AND member.cue_kind = 'ready' AND member.source_event_id BETWEEN ? AND ?
        UNION ALL
        SELECT wake.acceptance, wake.start_event_id
        FROM wake_log AS wake JOIN events AS event ON event.id = wake.source_event_id
        WHERE event.task_id = ? AND wake.recipient = ? AND wake.source_event_id BETWEEN ? AND ?
          AND wake.carrier = 'raft_app' AND wake.acceptance <> 'pending'
    """, (project, number, row["dri"], source["id"], current,
          number, row["dri"], source["id"], current)).fetchall()
    if any(item["start_event_id"] is not None for item in evidence):
        return {**condition, "status": "review", "pickup_evidence": "conflicting-start"}
    states = {item["acceptance"] for item in evidence}
    if "accepted" in states:
        state = "accepted-without-start"
    elif "unknown" in states:
        state = "acceptance-unknown"
    elif "rejected" in states:
        state = "app-rejected"
    else:
        state = "no-recorded-app-attempt"
    return {**condition, "status": "met", "pickup_evidence": state}


def _linked(board, project, row, context):
    step = context.get("blocked_by_step")
    kind = "checklist" if step else "ticket"
    blocker = ledger.find_task(board.db, context["blocked_by"])
    if blocker is None or ledger.is_knowledge(blocker) or projects.row_project(blocker) != project:
        return {"kind": kind, "status": "review"}
    if step:
        checked = board.db.execute("""
            SELECT checked FROM task_steps
            WHERE task_id = ? AND position = ? AND label = ? AND removed = 0
        """, (blocker["id"], step.get("position"), step.get("label"))).fetchone()
        if checked is None:
            return {"kind": kind, "status": "review"}
    proof = board.linked_wait_resolution(row["id"], project, row["event_id"])
    if proof is not None:
        return {"kind": kind, "status": "met", "proof_event": proof["blocker_event"]}
    if step and checked["checked"]:
        return {"kind": kind, "status": "review"}
    status = "pending" if blocker["display_state"] not in {"done", "closed"} else "review"
    return {"kind": kind, "status": status}


def _peer(db, project, row):
    ask = peer_asks.current_wait(db, row)
    if ask is None or ask["requester"] != row["dri"]:
        return {"kind": "peer", "status": "review"}
    child = ledger.find_task(db, ask["task_id"])
    if child is None or projects.row_project(child) != project:
        return {"kind": "peer", "status": "review"}
    phase = peer_asks.phase(ask, child)
    if (phase == "acknowledgment" and ask["result_event_id"] == child["event_id"]
            and row["waiting_on"] == projects.row_reference(child)
            and ledger.event_context(row).get("blocked_by") == child["id"]):
        return {"kind": "peer", "status": "met", "proof_event": child["event_id"]}
    pending = phase in {"asked", "in_progress"} and peer_asks.matches_recipient(db, row, ask["recipient"])
    return {"kind": "peer", "status": "pending" if pending else "review"}


def _condition(board, project, row, now, settings):
    db = board.db
    if row["state"] == "ready":
        return _ready(db, project, row, now, settings["ready_pickup_grace_minutes"])
    context = ledger.event_context(row)
    if row["state"] == "parked":
        return _parked(db, project, row, context, now, settings["park_overdue_grace_minutes"])
    if row["state"] == "human_review":
        recipient = profiles.get(db, row["waiting_on"]) if row["waiting_on"] else None
        open_question = (
            row["current_action"] in {"assign-human", "redirect-decision"}
            and recipient is not None and recipient["kind"] == "human"
            and ring1.visible(db, project, row["waiting_on"])
        )
        return {"kind": "question", "status": "pending" if open_question else "review"}
    if context.get("peer_ask_ticket"):
        return _peer(db, project, row)
    kind = context.get("wait_kind")
    if kind == "feedback":
        return {"kind": "feedback", "status": "pending"}
    if kind == "ticket-change":
        watch = context.get("ticket_change_wait", {})
        current = None
        if watch.get("project") == project and type(watch.get("source_id")) is int:
            current = wait_verifier.setting(db, f"{wait_changes.PREFIX}{watch['source_id']}:{row['id']}")
        return {"kind": "ticket-change", "status": "pending" if current == row["event_id"] else "review"}
    if kind == "resource":
        queued = db.execute("""
            SELECT 1 FROM project_resource_queue
            WHERE project = ? AND ticket_id = ? AND wait_event_id = ? AND owner = ? AND state = 'waiting'
        """, (project, row["id"], row["event_id"], row["dri"])).fetchone()
        return {"kind": "resource", "status": "pending" if queued is not None else "review"}
    if kind in {"automation", "external"}:
        due = context.get("defer_until")
        if due:
            return _time_condition("external", due, now, 0)
        if proof := wait_verifier.external_wait_proof(db, row, context):
            return {"kind": "external", "status": "pending", "proof_event": proof}
        return {"kind": "external", "status": "review"}
    if type(context.get("blocked_by")) is int:
        return _linked(board, project, row, context)
    attention = db.execute("""
        SELECT link.ready_event_id, request.handled_at, request.canceled_at
        FROM attention_wait_links AS link
        JOIN attention_requests AS request ON request.id = link.request_id
        WHERE link.event_id = ? AND (
            request.unblocks_task_id = ?
            OR (request.unblocks_task_id IS NULL AND request.task_id = ? AND request.sender = ?)
        )
    """, (row["event_id"], row["id"], row["id"], row["dri"])).fetchone()
    if attention is not None:
        current = all(attention[field] is None for field in ("ready_event_id", "handled_at", "canceled_at"))
        return {"kind": "attention", "status": "pending" if current else "review"}
    return {"kind": "legacy", "status": "review"}
