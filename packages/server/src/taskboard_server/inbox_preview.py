"""Read the signed selections without opening or delivering an Inbox item."""

from datetime import datetime

from taskboard_server.inbox_batch import select_batch_members
from taskboard_server.managed_ready import IDLE_RECOVERY_PROFILES
import tasks_agent_delivery as agent_delivery
import tasks_core as ledger
import tasks_projects as projects
from tasks_queries import BoardQueries
import tasks_ring1 as ring1


def _member(db, principal, project, ticket, kind, source_event, title=None):
    scope = projects.identifier(ticket)[0]
    if (project is not None and scope != project) or not ring1.visible(db, scope, principal):
        return None
    if not title:
        task = ledger.find_task(db, projects.resolve(db, ticket))
        title = task["title"] if task else ticket
    return {"ticket": ticket, "cue_kind": kind, "title": title, "source_event_id": source_event}


def _lane(state, reason, members=()):
    return {"state": state, "reason": reason, "members": list(members)}


def _empty():
    return _lane("empty", "No eligible signed items in this view.")


def _app(db, base, entry, principal, project, wake_at):
    owner = entry["agent_id"]
    status = agent_delivery.status(db, entry, can_edit=False, now=datetime.fromisoformat(wake_at))
    delivery = status["delivery"]
    state = delivery["state"]
    if state == "off":
        return _lane("disabled", "Raft App delivery is off for this agent.")
    if state == "paused":
        return _lane("held", delivery["reason"])
    if state == "stopped":
        return _lane("disabled", "The checked App worker is stopped for this agent.")

    observed = {tuple(row) for row in db.execute(
        "SELECT DISTINCT cue_kind, cue_key FROM inbox_wake_members WHERE recipient = ?", (owner,),
    )}

    def allows_ready(event):
        receipt = db.execute("SELECT recipient, acceptance FROM wake_log WHERE source_event_id = ?", (event,)).fetchone()
        return receipt is None or (receipt["recipient"] == owner and receipt["acceptance"] == "pending")

    recovery = status.get("recovery")
    _, selected, pending_goal, _, _ = select_batch_members(
        db, base, owner, None, wake_at, observed=lambda kind, key: (kind, key) in observed,
        allows_ready=allows_ready, direct=recovery is not None, lane="quiet" if recovery else None,
    )
    recovering = False
    if not selected and not pending_goal and recovery is not None:
        age = IDLE_RECOVERY_PROFILES.get(recovery["profile"])
        if age is not None:
            _, selected, _, _, _ = select_batch_members(
                db, base, owner, None, wake_at, observed=lambda kind, key: (kind, key) in observed,
                allows_ready=allows_ready, direct=True, lane="recovery", ready_recovery_age=age,
            )
            recovering = True
    members = [visible for item in selected if (visible := _member(
        db, principal, project, item.ticket, item.kind, item.source_event, item.title,
    )) is not None]
    if not members:
        if not selected and pending_goal and project is None and principal == owner:
            return _lane("pending", "A previously started Goal delivery is pending in the App worker.")
        return _empty()
    if state == "unknown":
        return _lane("pending", "There is no current worker readback. These are the board’s eligible App items.", members)
    if recovering:
        if recovery["paused"]:
            return _lane("held", "Idle recovery paused after three unanswered wakes.", members)
        if not recovery["remaining"]:
            return _lane("held", "No Idle recovery attempts remain. The final response window is still open.", members)
        return _lane("pending", "This recovery wake depends on verified Idle and the remaining response window.", members)
    if recovery is not None:
        return _lane("selected", "Eligible for quiet Inbox delivery.", members)
    return _lane("selected", "These are the signed App candidates. The worker’s delivery settings determine whether"
                 " it sends one cue or a batch.", members)


def _watcher(db, base, owner, principal, project, wake_at):
    board = BoardQueries(db, base, principal=owner)
    selected = board.inbox_wake_occurrences(owner, project=None, wake_at=wake_at)
    if work := selected.get("work"):
        candidates = [(work["key"], work["kind"], work["source_event"], work["title"])]
    elif ask := selected.get("ask_recheck"):
        candidates = [(ask["ticket"], "ask_recheck", None, "Due request recheck")]
    else:
        candidates = [(item["ticket"], item["key"].split(":", 1)[0], None, None)
                      for item in selected["goal_candidates"]]
    members = [visible for ticket, kind, source, title in candidates if (visible := _member(
        db, principal, project, ticket, kind, source, title,
    )) is not None]
    if not members:
        return _empty()
    return _lane("selected", "These are the signed candidates before the watcher checks its local settings and receipts.",
                 members)


def listing(db, base, entry, principal, project, wake_at):
    owner = entry["agent_id"]
    agent = {"id": owner, "name": entry["name"]}
    if owner.startswith(("local-dri:", "external-agent:")):
        disabled = _lane("disabled", "This agent does not use the signed Raft delivery paths.")
        return {"agent": agent, "observed_at": wake_at, "app": disabled, "watcher": disabled}
    return {
        "agent": agent, "observed_at": wake_at,
        "app": _app(db, base, entry, principal, project, wake_at),
        "watcher": _watcher(db, base, owner, principal, project, wake_at),
    }
