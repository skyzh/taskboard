"""Rank visible Team work before bounding the response."""

from collections import Counter, defaultdict
from datetime import datetime

import tasks_activity_deletions as deletions
import tasks_core as ledger
import tasks_profiles as profiles
import tasks_projects as projects
from tasks_queries import INBOX_READY_CLAIM_FILTER, pacific_day
from taskboard_server import shared_asks, team_delivery, team_handoffs


MAX_OWNERS = 100
MAX_SECTION = 20
MAX_LINKS = 5


def _rank(row, count, now):
    overdue = bool(row["eta"] and ledger.parse_eta(row["eta"]) < now)
    ready = row["state"] == "ready"
    age = datetime.fromisoformat(row["at"]) if ready else now
    return (ledger.PRIORITIES.index(row["priority"]), not overdue, -count, age)


def _actions(board, project, at, current, args):
    # Apply the same time cutoff, claim and verified-return rules as Inbox in
    # one ordered read for every owner. Never read another user's private Inbox.
    sql = current + f""" AND events.state = 'ready' AND tasks.dri <> ''
        AND {projects.cue_event_sql("tasks.project_prefix", "events.id")}
        AND {INBOX_READY_CLAIM_FILTER}"""
    lanes = defaultdict(list)
    for row in board.inbox_ready_rows(sql, (*args, at), None, None, at):
        lane = lanes[row["dri"]]
        if len(lane) < 2:
            lane.append(row)
    # Standalone reviews and submitted reports precede active work. Peer
    # reviews already have their own Inbox ticket and must not appear twice.
    for run in board.db.execute(f"""
            WITH current AS ({current})
            SELECT current.*, worker_runs.worker, worker_runs.status AS run_status
            FROM worker_runs JOIN current ON current.id = worker_runs.task_id
            WHERE current.display_state <> 'closed'
              AND ((worker_runs.role = 'review' AND worker_runs.status IN ('planned', 'running'))
                   OR worker_runs.status = 'reported')
              AND NOT EXISTS (SELECT 1 FROM peer_asks WHERE review_run_id = worker_runs.id)
            ORDER BY CASE WHEN worker_runs.status = 'reported' THEN 1 ELSE 0 END, worker_runs.id DESC
            """, args):
        report = run["run_status"] == "reported"
        owner = run["dri"] if report else run["worker"]
        if owner and len(lanes[owner]) < 2:
            lanes[owner].append({**dict(run), "dri": owner, "state": "report" if report else "review"})
    for row in board.db.execute(current + f""" AND events.state = 'in_progress' AND tasks.dri <> ''
            AND NOT {board.active_exploration_sql("tasks")} ORDER BY events.id DESC""", args):
        lane = lanes[row["dri"]]
        if len(lane) < 2:
            lane.append(row)
    # Due rechecks precede the signed viewer’s ordinary lanes. Do not infer
    # private reminders from other owners’ tickets or expose their deferrals.
    if board.principal:
        owner = board.principal
        rechecks = board.requested_asks(
            owner, project=project, today=pacific_day(at), now=at, due_only=True,
            all_due=True, feedback_only=bool(lanes.get(owner)),
        )
        pending = []
        for ask in rechecks[:2]:
            task_id = projects.resolve(board.db, ask["ticket"])
            row = board.db.execute(current + " AND tasks.id = ?", (*args, task_id)).fetchone()
            if row:
                pending.append({**dict(row), "state": "recheck", "dri": owner})
        if pending:
            lanes[owner] = (pending + lanes[owner])[:2]
    return lanes


def read(board, project, at, *, can_answer, enrollments=None, roster=None):
    now = datetime.fromisoformat(at)
    current, args = board.current_visible_tasks(active_only=True)
    if project is not None:
        current += " AND tasks.project_prefix = ?"
        args = (*args, project)
    result = {"observed_at": at, "project": project, "partial": False,
              "urgent": [], "decisions": [], "questions": [], "timed": [], "conditional": [], "owners": [], "actions": []}
    if project is not None and projects.archived_at(board.db, project) is not None:
        return result

    result["delivery"] = team_delivery.read(board, current, args, now, MAX_SECTION)
    releases = defaultdict(list)
    waits = {edge["source"]["key"]: edge for edge in board.dependency_edges(project)["items"]
             if edge["source"]["state"] == "waiting"}
    for row in board.db.execute(current + " AND events.state IN ('parked', 'waiting') ORDER BY events.id DESC", args):
        key = projects.row_reference(row)
        edge = waits.get(key)
        context = ledger.event_context(row)
        until = context.get("defer_until") or context.get("review_after")
        item = {"ticket": key, "owner": row["dri"], "title": row["title"]}
        if until:
            result["timed"].append({**item, "return_at": until, "reason": "Scheduled review"})
            continue
        targets = []
        if edge and edge["kind"] in ("ticket", "checklist"):
            target = edge["target"]["key"]
            targets.append(target)
            if edge["kind"] == "ticket" and edge.get("wait_trigger", {}).get("kind", "done") == "done":
                releases[target].append(key)
        reason = "Waiting for " + ", ".join(targets) if targets else "Check the return condition"
        if edge and edge["kind"] == "unavailable":
            result["partial"] = True
        result["conditional"].append({**item, "waiting_for": targets, "reason": reason})

    def linked(key):
        keys = releases.get(key, [])
        if len(keys) > MAX_LINKS:
            result["partial"] = True
        return {"releases": keys[:MAX_LINKS], "release_count": len(keys)}

    result["timed"].sort(key=lambda item: item["return_at"])
    for section in ("timed", "conditional"):
        if len(result[section]) > MAX_SECTION:
            result["partial"] = True
            del result[section][MAX_SECTION:]
        for item in result[section]:
            item.update(linked(item["ticket"]))

    needs = {"status": "available" if can_answer and board.principal else "unknown", "items": [], "partial": False}
    result["needs_you"] = needs
    if can_answer and board.principal:
        for kind in ("decision", "question"):
            page = shared_asks.listing(board, project=project, kind=kind, request_id=None, before=None,
                                       limit=MAX_SECTION, count=False, open_recipient=board.principal)
            if page["next_cursor"]:
                needs["partial"] = True
                result["partial"] = True
            for ask in page["items"]:
                key = ask["ticket"]
                needs["items"].append({"kind": kind, "ticket": key, "ask_id": ask["id"], "question": ask["question"]})
                decision = kind == "decision"
                result[kind + "s"].append({
                    "ticket": key, "title": ask["ticket_title"], "owner": ask["sender"],
                    "ask_id": ask["id"], "question": ask["question"],
                    "reason": "Your answer returns this ticket to Ready" if decision else "Nonblocking question",
                    "releases": [key] if decision else [], "release_count": int(decision),
                })

    result["handoffs"] = team_handoffs.cards(board, current, args, now, waits, result, MAX_SECTION)
    result["working"] = team_handoffs.working(board, project, now, enrollments or {}, roster or {}, current, args)
    lanes = _actions(board, project, at, current, args)
    ranks = {owner: _rank(rows[0], len(releases.get(projects.row_reference(rows[0]), [])), now)
             for owner, rows in lanes.items()}
    ties = Counter(ranks.values())
    ordered = sorted(lanes, key=lambda owner: (ranks[owner], owner))
    if len(ordered) > MAX_OWNERS:
        result["partial"] = True
    sections = ("decisions", "questions", "timed", "conditional")
    owner_keys = {item["owner"] for section in sections for item in result[section] if item["owner"]}
    owner_keys.update(ordered[:MAX_OWNERS])
    # Select High work before the per-owner and action limits. Goals have their own risk view.
    urgent = board.db.execute(current + """
        AND tasks.priority = 'high' AND events.state IN ('ready', 'in_progress')
        AND NOT EXISTS (SELECT 1 FROM task_goals WHERE task_id = tasks.id AND retired = 0)
        ORDER BY events.id DESC LIMIT ?
        """, (*args, MAX_SECTION + 1)).fetchall()
    if len(urgent) > MAX_SECTION:
        result["partial"] = True
        urgent = urgent[:MAX_SECTION]
    owner_keys.update(row["dri"] for row in urgent if row["dri"])
    people = profiles.visible_by_keys(board.db, owner_keys, board.base)
    for section in sections:
        for item in result[section]:
            item["owner_profile"] = people.get(item["owner"])
    deleted = deletions.deleted_ids(board.db, (
        row["event_id"] for owner in ordered[:MAX_OWNERS] for row in lanes[owner]
    ))

    deleted.update(deletions.deleted_ids(board.db, (row["event_id"] for row in urgent)))

    def action(row, first):
        key, owner = projects.row_reference(row), row["dri"]
        links = linked(key)
        reasons = []
        if row["priority"] == "high":
            reasons.append("High priority")
        if row["eta"] and ledger.parse_eta(row["eta"]) < now:
            reasons.append("Overdue")
        if links["release_count"]:
            reasons.append(f"Unblocks {links['release_count']}")
        ready = row["state"] == "ready"
        step = {"recheck": "Recheck the request", "report": "Collect the worker report", "review": "Review the assigned work"}.get(row["state"])
        if step:
            reasons.append(step)
        else:
            reasons.append("Ready" if ready else "In progress")
            step = "Review the decision" if row["current_action"] == "decide" else ledger.current_summary(row)[1]
            if row["event_id"] in deleted:
                step = ""
        return {"ticket": key, "title": row["title"], "owner": owner, "owner_profile": people.get(owner),
                "step": step, "ready_since": row["at"] if ready else None,
                "reason": " · ".join(reasons), **links, "order_unset": first and ties[ranks[owner]] > 1}

    result["urgent"] = [{**action(row, False), "stage": row["state"]} for row in urgent]
    for owner in ordered[:MAX_OWNERS]:
        rows = lanes[owner]
        head = action(rows[0], True)
        result["owners"].append({"owner": owner, "owner_profile": people.get(owner), "now": head,
                                 "next": action(rows[1], False) if len(rows) > 1 else None})
        if len(result["actions"]) < 3:
            result["actions"].append(head)
    return result
