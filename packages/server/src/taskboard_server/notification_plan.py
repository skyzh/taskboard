"""Read a versioned delivery plan from the existing signed Inbox selection."""

from dataclasses import replace

from taskboard_client.wake_text import ticket_document
from taskboard_server.inbox_batch import select_batch_members
from taskboard_server.inbox_wake import inbox_event_summary
import tasks_core as ledger
import tasks_guidance
import tasks_ring1 as ring1


_OTHER_KINDS = {"in_progress": "stalled", "reminder": "parked-wake"}


def _kind(cue_kind, source):
    if cue_kind != "ready":
        return _OTHER_KINDS[cue_kind]
    action = source["action"]
    context = ledger.event_context(source)
    if action == "transfer" and context.get("ownership_action") != "reopen":
        return "assignment"
    if action == "decide":
        return "answered-question"
    if action == "unpark" and context.get("deferred_event_id"):
        return "parked-wake"
    return "ready"


def read_plan(db, board, recipient, project, *, at, guidance, cue_key=None, blocked=()):
    """Read one current shared-project cue without reserving or sending it."""
    if ring1.private(db, project):
        return None
    observed = {tuple(row) for row in db.execute(
        "SELECT DISTINCT cue_kind, cue_key FROM inbox_wake_members WHERE recipient = ?", (recipient,),
    )}

    def allows_ready(event):
        receipt = db.execute(
            "SELECT recipient, acceptance FROM wake_log WHERE source_event_id = ?", (event,),
        ).fetchone()
        return receipt is None or (receipt["recipient"] == recipient and receipt["acceptance"] == "pending")

    members, selected, _, _, _ = select_batch_members(
        db, board, recipient, project, at, observed=lambda kind, key: (kind, key) in observed,
        allows_ready=allows_ready, goal_enabled=False, blocked=blocked,
    )
    for member, item in zip(members, selected, strict=True):
        if cue_key is not None and member.key != cue_key:
            continue
        if member.source_event is None or member.kind not in ("ready", *_OTHER_KINDS):
            continue
        source = db.execute(
            """SELECT events.action, events.context, tasks.title
               FROM events JOIN tasks ON tasks.id = events.task_id
               WHERE events.id = ? AND events.task_id = ?""", (member.source_event, member.task_id),
        ).fetchone()
        if source is None:
            continue
        prompt = guidance.project_prompt(db, project, tasks_guidance.APP_DELIVERY)["prompt"]
        text = inbox_event_summary((replace(item, title=source["title"]),), project=project, guidance=prompt,
                                   board_url=board if item.kind == "ready" and item.feedback_event is not None else None)
        return {
            "board": board,
            "project": project,
            "recipient": recipient,
            "kind": _kind(member.kind, source),
            "cue_kind": member.kind,
            "cue_key": member.key,
            "source_event_id": member.source_event,
            "ticket": member.ticket,
            "ticket_url": ticket_document(board, member.ticket),
            "text": text,
        }
    return None
