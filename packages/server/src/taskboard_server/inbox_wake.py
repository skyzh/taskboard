"""Read the signed wake order and render a bounded Inbox preview."""

from dataclasses import dataclass, replace
import re

from taskboard_client.references import identifier
from taskboard_client.wake_text import APP_DELIVERY_GUIDANCE as GUIDANCE, URL_TOKEN, app_delivery_text, stalled_wake_text
from tasks_queries import BoardQueries


_MAX_SUMMARY = 2000
_MAX_TITLE = 72
_MAX_PARK_REASON = 120
PREVIEW_LIMIT = 3
_CUE_KEY = re.compile(r"[a-z][a-z0-9_-]*:[A-Za-z0-9:._+-]+")
_GOAL_LABELS = {
    "goal_explore": "Explore",
    "goal_advance": "Scheduled Advance",
    "goal_final-review": "Review",
    "goal_review": "Review",
    "goal_timed": "Reminder",
}


@dataclass(frozen=True)
class InboxWakeItem:
    kind: str
    ticket: str
    key: str
    source_event: int | None = None
    title: str = ""
    wait_event: int | None = None
    blocker_event: int | None = None
    blocker_ticket: str | None = None
    checklist_blocker: bool = False
    due_at: str | None = None
    feedback_event: int | None = None
    feedback_previous_park_reason: str = ""
    feedback_recheck_event: int | None = None
    assigned_at: str | None = None


def inbox_wake_items(board: BoardQueries, owner: str, *, project: str | None, wake_at: str,
                     sender_order=False, ready_order_at=None, legacy_ready_order=False,
                     recovery_only=False) -> tuple[InboxWakeItem, ...]:
    """Read inside one ledger snapshot with the recipient as board principal."""
    works, asks = board.mixed_inbox_work(owner, project=project, wake_at=wake_at, delivery=True,
                                         sender_order=sender_order, ready_order_at=ready_order_at,
                                         legacy_ready_order=legacy_ready_order, recovery_only=recovery_only)
    items = [InboxWakeItem("ask_recheck", ask["ticket"], ask["cue_key"],
                           source_event=ask["request_id"] if ask["kind"] in ("conflict", "release", "goal_answer", "team_answer") else None)
             for ask in asks]
    reported_runs = set()
    for work in works:
        kind = work.get("wake_kind", work["kind"])
        source_event = work["source_event"]
        key = work.get("wake_key")
        if kind == "report":
            reported_runs.add(work["worker_run"])
        if kind == "worker_checkpoint":
            if work["check_mode"] == "report" and work["worker_run"] in reported_runs:
                continue
            key = f"{kind}:{work['worker_run']}:{source_event}"
        if kind == "resolved-wait":
            resolution = {field: work[field] for field in ("wait_event", "blocker_event", "blocker_ticket")}
            key = f"{kind}:{source_event}:{work['blocker_event']}"
        else:
            resolution = {}
        title = work["title"] if "goal_run" in work else ""
        if kind == "ready" and work.get("stage"):
            label = "Agent review" if work["stage"] == "agent_review" else "Implementation"
            title = f"{label} · {work['title']}"
        items.append(InboxWakeItem(kind, work["key"], key or f"{kind}:{source_event}", source_event, title,
                                   due_at=work.get("due_at"), feedback_event=work.get("feedback_event"),
                                   feedback_previous_park_reason=work.get("feedback_previous_park_reason") or "",
                                   feedback_recheck_event=work.get("feedback_recheck_event"),
                                   assigned_at=work.get("assigned_at"), **resolution))
    return tuple(items)


def _preview_text(value, limit):
    value = " ".join(word for word in value.split() if word.isprintable() and not URL_TOKEN.search(word))
    return value[:limit - 1].rstrip() + "…" if len(value) > limit else value


def _reference(item, project, board_url):
    project, number = identifier(item.ticket)
    if item.ticket != f"{project}-{number}" or not _CUE_KEY.fullmatch(item.key):
        raise ValueError("Use exact signed Inbox ticket and cue references.")
    title = _preview_text(item.title, _MAX_TITLE)
    label = f"{item.ticket} — {title}" if title else item.ticket
    if goal_label := _GOAL_LABELS.get(item.kind):
        label += f" ({goal_label})"
    if item.kind == "wait-review" and item.due_at:
        label += " (Waiting review due)"
    if item.kind == "ask_recheck" and item.key.startswith(("question_review:", "decision_review:")):
        label += " (Review unanswered request and related work)"
    if item.kind == "ask_recheck" and item.key.startswith(("question_evidence:", "decision_evidence:")):
        label += " (Linked request evidence changed)"
    if item.kind == "ask_recheck" and item.key.startswith("release:") and board_url:
        label += f" ([Release update]({board_url.rstrip('/')}/activity/events/{item.source_event}))"
    if item.kind == "ask_recheck" and item.key.startswith("team_answer:") and board_url:
        label += f" ([Team Ask answered]({board_url.rstrip('/')}/activity/events/{item.source_event}))"
    if item.kind == "ask_recheck" and item.key.startswith("goal_answer:") and board_url:
        label += f" ([Goal decision answered]({board_url.rstrip('/')}/activity/events/{item.source_event}))"
    if item.kind == "ask_recheck" and item.key.startswith("conflict:") and board_url:
        label += f" ([PR conflicts with main]({board_url.rstrip('/')}/activity/events/{item.source_event}))"
    if item.kind == "ask_recheck" and item.feedback_recheck_event is not None and board_url:
        label += f" ([Feedback recheck due]({board_url.rstrip('/')}/activity/events/{item.feedback_recheck_event}))"
    if item.kind == "ready" and item.feedback_event is not None and board_url:
        label += f" ([Feedback received]({board_url.rstrip('/')}/activity/events/{item.feedback_event}))"
        if reason := _preview_text(item.feedback_previous_park_reason, _MAX_PARK_REASON):
            label += f" (Previously Parked: {reason})"
    if item.blocker_ticket is not None:
        blocker_project, blocker_number = identifier(item.blocker_ticket)
        if item.blocker_ticket != f"{blocker_project}-{blocker_number}":
            raise ValueError("Use the exact completed blocker reference.")
        blocker_label = item.blocker_ticket if project is None or blocker_project == project else "A linked blocker"
        if item.kind == "resolved-wait":
            label += f" ({blocker_label} finished. Confirm the blocker and resume in signed Inbox.)"
        else:
            completion = "met the checklist prerequisite" if item.checklist_blocker else "finished"
            label += f" ({blocker_label} {completion}. Start or continue in signed Inbox.)"
    return label


def _fits(summary):
    return len(summary.encode("utf-16-le")) // 2 <= _MAX_SUMMARY


def inbox_event_summary(items: tuple[InboxWakeItem, ...], *, project: str | None = None, guidance: str = GUIDANCE,
                        ready_refs: tuple[tuple[str, str], ...] = (), stalled_context=None,
                        board_url: str | None = None) -> str:
    if not items:
        raise ValueError("A signed Inbox event needs at least one actionable item.")
    count = len(items)
    noun = "item" if count == 1 else "items"
    if project is not None and any(identifier(item.ticket)[0] != project for item in items):
        raise ValueError("All reported items must belong to the enrolled project.")
    scope = f" · {project}" if project is not None else ""
    header = f"Taskboard notification{scope} · {count} {noun}."
    preview_items = items[:PREVIEW_LIMIT]
    remainder = ", and more" if count > PREVIEW_LIMIT else ""
    tail = "Full queue in signed Inbox. "
    if not stalled_context and any(item.kind == "in_progress" for item in items):
        tail += "Use Still working until on the current step for up to 10 minutes. Park between runs. "
    if any(item.kind == "wait-review" and item.due_at for item in items):
        tail += "Review what still blocks the Waiting ticket and record the outcome in signed Inbox. "
    elif items[0].kind == "wait-review":
        tail += "Review what can proceed now and record the disposition in signed Inbox. "
    if len(ready_refs) == 1:
        ticket, reference = ready_refs[0]
        tail += f"Open the exact Ready offer for {ticket} with `tasks --shared next --wake-member {reference}`. "
    elif ready_refs:
        references = ", ".join(f"{ticket} `{reference}`" for ticket, reference in ready_refs)
        tail += f"Use `tasks --shared next --wake-member REF` for an exact Ready offer. References: {references}. "
    try:
        effective = app_delivery_text(guidance)
    except ValueError:
        effective = GUIDANCE
    previews = [preview_items]
    if any(item.title for item in preview_items):
        previews.append(tuple(replace(item, title="") for item in preview_items))
    if board_url and any(item.feedback_previous_park_reason for item in preview_items):
        previews.extend([
            tuple(replace(item, feedback_previous_park_reason="") for item in preview) for preview in previews
        ])
    listings = [", ".join(_reference(item, project, board_url) for item in preview) for preview in previews]
    contexts = (stalled_wake_text(stalled_context), stalled_wake_text(stalled_context, compact=True))
    for prompt in (effective, GUIDANCE):
        for preview in listings:
            envelope = f"{header} {preview}{remainder}. {tail}"
            for context in contexts:
                summary = envelope + prompt + (f" {context}" if context else "")
                if _fits(summary):
                    return summary
    # The preview is optional. Its length must never prevent the sender from
    # journaling and delivering the exact members of a valid batch.
    fallback = f"{header} Open the full queue in signed Taskboard Inbox."
    if board_url:
        linked = f"{fallback} {board_url.rstrip('/')}/inbox"
        if _fits(linked):
            return linked
    return f"{fallback} Run `tasks --shared next`."
