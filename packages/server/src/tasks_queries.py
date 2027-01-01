"""Bounded reads for the live board and its agent actions."""

import hashlib
import json
import re
from collections import deque
from contextlib import closing, nullcontext
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from functools import partial
from heapq import nsmallest
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import tasks_activity_deletions as activity_deletions
from taskboard_server import activity_candidates, blocker_report, goal_work, owner_progress
import tasks_ask_policy as ask_policy
from taskboard_server import request_reviews
import tasks_capacity as capacity
import tasks_core as ledger
import tasks_decision_edits as decision_edits
import tasks_feedback
import tasks_fyi
from tasks_github import linked_source
import tasks_goal_cadence as goal_cadence
import tasks_goal_list_evidence as goal_list_evidence
import tasks_goal_offers as goal_offers
import tasks_goal_outcomes as goal_outcomes
import tasks_goal_work_setup as goal_work_setup
import tasks_history as history
import tasks_cue_pauses as cue_pauses
import tasks_goals as goals
import tasks_knowledge as knowledge
import tasks_maintenance as maintenance
import tasks_profiles as profiles
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_peer_asks as peer_asks
import tasks_recurring as recurring
import tasks_releases as releases
import tasks_readiness as readiness
import tasks_resources as resources
import tasks_storage
import tasks_workflow_settings as workflow_settings
import tasks_watch_delivery as watch_delivery
from tasks_wait_verifier import attempt as wait_attempt, external_wait_proof
import tasks_wake_subscriptions as wake_subscriptions
import watches
import workers
from taskboard_server import local_dri, request_evidence, source_icons
from tasks_evidence_preview import raster_path


INBOX_READY_CLAIM_FILTER = f"""({tasks_storage.json_value('events.context', 'resource_claim.claim_id')} IS NULL OR EXISTS (
        SELECT 1 FROM ({resources.CLAIM_HOLDERS}) AS resource
        WHERE resource.project = tasks.project_prefix
          AND resource.project = {tasks_storage.json_value('events.context', 'resource_claim.project')}
          AND resource.resource_key = {tasks_storage.json_value('events.context', 'resource_claim.key')}
          AND {tasks_storage.json_value('resource.holder', 'claim_id')} = {tasks_storage.json_value('events.context', 'resource_claim.claim_id')}
          AND {tasks_storage.json_value('resource.holder', 'queue_id')} = {tasks_storage.json_value('events.context', 'resource_claim.queue_id')}
          AND CAST({tasks_storage.json_value('resource.holder', 'ticket_id')} AS TEXT) = CAST(tasks.id AS TEXT)
          AND {tasks_storage.json_value('resource.holder', 'holder.id')} = tasks.dri
          AND {tasks_storage.json_value('resource.holder', 'expires_at')} > ?
    ))"""


# Older ledger entries do not mark routine replies separately from outcomes.
ROUTINE_ACKNOWLEDGMENT = re.compile(
    r"(?:acknowledged|noted|received|got it|thanks|thank you)[,.!]?"
    r"(?:\s+(?:(?:i|we)(?:['’]ll| will)|will) "
    r"(?:read|take a look|check|follow up|continue(?: with (?:this|the) work)?(?: as planned)?|proceed(?: as planned)?)[.!]?)?",
    re.IGNORECASE,
)
PACIFIC = ZoneInfo("America/Los_Angeles")
TASK_REFERENCE = "tasks.project_prefix || '-' || COALESCE(tasks.project_number, tasks.id)"
COMPLETION_ORDER = ledger.event_time_sql("completion.at", trim_fractional_zeros=True)
SUGGESTION_KEY = re.compile(r"([A-Z][A-Z0-9]{0,7})-([0-9]*)", re.ASCII)
SEARCH_WORDS = re.compile(r"[^\W_]+")
ACTIVITY_EXCERPT_LIMIT = 180
SEARCH_RESULT_TYPES = ("ticket", "activity", "knowledge")
GOAL_OUTCOME_LIMIT = 20
NEEDS_YOU_START = "start"
READY_RETURN_WINDOW = timedelta(minutes=30)
DECISION_RECORD_TAG = knowledge.DECISION_TAG
GITHUB_SOURCE_MATCH = """
    tasks.id IN (
        SELECT task_sources.task_id FROM sources
        JOIN task_sources ON task_sources.source_id = sources.id
        WHERE sources.kind = 'github' AND LOWER(sources.target) IN (?, ?)
    )
"""


def decode_ready_order_cursor(value):
    """Read the frozen clock and exact sort position in an owned Ready cursor."""
    version, priority, bucket, event_id, at = value.split(":", 4)
    if (
        version != "ready1" or priority not in ledger.PRIORITIES or bucket not in ("0", "1", "2")
        or not re.fullmatch(r"[1-9][0-9]{0,18}", event_id) or int(event_id) > 2**63 - 1
    ):
        raise ValueError("Use the cursor from the previous Ready pickup page.")
    if len(at) != 20 or not at.endswith("Z"):
        raise ValueError("Use the cursor from the previous Ready pickup page.")
    instant = datetime.fromisoformat(at)
    earliest = datetime.min.replace(tzinfo=timezone.utc) + READY_RETURN_WINDOW
    if instant < earliest or instant.isoformat(timespec="seconds") != at[:-1] + "+00:00":
        raise ValueError("Use the cursor from the previous Ready pickup page.")
    return at, (priority, int(bucket), int(event_id))


def subagent_receipt(db, *, indexed=False):
    has_context = ledger.has_event_context(db)
    context = "launch.context" if has_context else "'{}'"
    if indexed and has_context:
        action = ledger.WORKER_START_RECEIPT.format(event="launch.")
    else:
        action = f"launch.action = 'log' AND {tasks_storage.json_value(context, 'audit.action')} = 'worker-start'"
    return (
        f"CAST({tasks_storage.json_value(context, 'audit.run_id')} AS BIGINT)",
        f"({action}) AND CAST({tasks_storage.json_value(context, 'audit.subagent')} AS TEXT) IN ('1', 'true')",
    )


def subagent_launch_match(db, *, indexed=False):
    run_id, receipt = subagent_receipt(db, indexed=indexed)
    exclude_peer = ""
    if watches.has_table(db, "peer_asks"):
        exclude_peer = "AND NOT EXISTS (SELECT 1 FROM peer_asks WHERE review_run_id = worker_runs.id)"
    return f"""launch.task_id = worker_runs.task_id
               AND {receipt} AND {run_id} = worker_runs.id {exclude_peer}"""


def subagent_launch_join(db):
    return f"JOIN events AS launch ON {subagent_launch_match(db)}"


def duplicate_title_rank(needle, words, title):
    if title == needle:
        return 0
    if needle in title and len(needle) >= 3:
        return 1
    candidate = set(SEARCH_WORDS.findall(title))
    shared = len(candidate & words)
    # Require at least half of each title to match, then prefer tighter overlaps.
    if shared >= 2 and 2 * shared >= max(len(words), len(candidate)):
        return 2 - shared / len(candidate | words)
    return None


def title_suggestion_rank(needle, words, title):
    if needle in title:
        return 2
    if not words:
        return None
    title_words = SEARCH_WORDS.findall(title)
    if all(any(candidate.startswith(word) or (
        len(word) >= 4 and SequenceMatcher(None, word, candidate).ratio() >= 0.8
    ) for candidate in title_words) for word in words):
        return 3
    return None

ACTIVITY_FIELDS = f"events.*, tasks.title AS task_title, {TASK_REFERENCE} AS task_key"
ACTIVITY_SELECT = f"SELECT {ACTIVITY_FIELDS} FROM events JOIN tasks ON tasks.id = events.task_id"
# Peer acknowledgments record a Done event. Withdrawals and cancellations record updates.
OUTCOME_ACTIONS = "events.action IN ('done', 'decide')"
# Historical assignments only narrow the candidates. Recheck current state and recipient.
REVIEW_CANDIDATES = "tasks.id IN (SELECT task_id FROM events WHERE state = 'human_review' AND waiting_on = ?)"
EXCLUDE_PEER_TASKS = "AND NOT EXISTS (SELECT 1 FROM peer_asks WHERE peer_asks.task_id = tasks.id)"
REMAINING_COUNT_CAP = 10
WORK_STATES = ("human_review", "waiting", "in_progress", "ready")
ACTIVE_STATES = ", ".join(f"'{state}'" for state in WORK_STATES[:-1])
WORK_COUNTS = ", ".join(f"COUNT(CASE WHEN state = '{state}' THEN 1 END) AS {state}" for state in WORK_STATES)
# Existing day-only reminders use the Pacific date. Exact reminders are UTC seconds.
REMINDER_CUTOFF = "CASE WHEN LENGTH(remind_on) = 10 THEN ? ELSE ? END"
REMINDER_DEFERRED = f"remind_on > ({REMINDER_CUTOFF})"
ATTENTION_DUE = f"(remind_on IS NULL OR remind_on <= ({REMINDER_CUTOFF}))"


def reminder_clock(today, now=None):
    return today, ledger.timestamp() if now is None else ledger.normalize_eta(now)[:19] + "Z"


def reminder_due(value, clock):
    today, now = clock
    return value is not None and value <= (today if len(value) == 10 else now)


def decision_deferred_sql(event_id):
    return f"""EXISTS (
        SELECT 1 FROM decision_reminders WHERE request_event_id = {event_id} AND {REMINDER_DEFERRED}
    )"""


ATTENTION_FROM = """
    FROM attention_requests JOIN tasks ON tasks.id = attention_requests.task_id
    LEFT JOIN attention_wait_links AS wait_links ON wait_links.request_id = attention_requests.id
    LEFT JOIN events AS wait_event ON wait_event.id = wait_links.event_id
    LEFT JOIN tasks AS blocked ON blocked.id = COALESCE(attention_requests.unblocks_task_id, wait_event.task_id)
"""
ATTENTION_SELECT = f"""
    SELECT attention_requests.*, tasks.title AS task_title, tasks.priority AS ticket_priority,
           CASE WHEN attention_requests.intent = 'fyi' THEN {tasks_fyi.priority_sql("attention_requests")} END AS fyi_priority,
           CASE WHEN attention_requests.intent = 'fyi' THEN
               (SELECT MAX(id) FROM events WHERE task_id = tasks.id AND {ledger.CURRENT_STATE_EVENT})
           END AS fyi_event,
           {TASK_REFERENCE} AS task_key,
           blocked.id AS blocked_id, blocked.title AS blocked_title,
           blocked.project_prefix || '-' || COALESCE(blocked.project_number, blocked.id) AS blocked_key,
           wait_links.ready_event_id
    {ATTENTION_FROM}
"""
TEAM_ASK_PROJECT = "team_project"
TEAM_ASK_RECHECK_ON = "sender_recheck_on"


def sent_order(row):
    return row["raised_at"], "decision" if row["intent"] == "decision" else "request", row["id"]


def attention_tags(row):
    # ATTENTION_SELECT uses attention_requests.* on both upgraded and older ledgers.
    if tags := tasks_fyi.saved_tags(row):
        return {"tags": tags}
    return {}


request_tag_match = tasks_storage.json_array_contains


def team_ask_scope(alias, project):
    return f"{alias}.recipient = '' AND {tasks_storage.json_value(f'{alias}.question', TEAM_ASK_PROJECT)} = {project}"


TICKET_ASK_VISIBLE = """
    attention_requests.recipient <> '' AND (attention_requests.intent = 'ask' OR blocked.id IS NOT NULL
     OR (attention_requests.intent IS NULL AND attention_requests.recipient = ?))
    AND (attention_requests.handled_at IS NULL OR attention_requests.answer IS NOT NULL)
    AND attention_requests.canceled_at IS NULL
"""
RECORDED_START = """
    COALESCE(TRIM(worker_runs.started_at), '') <> ''
    AND COALESCE(TRIM(worker_runs.handle), '') <> ''
"""
RUNNING = f"worker_runs.status = 'running' AND ({RECORDED_START})"
WORKER_COUNTS = f"""
    COUNT(*) AS recorded_runs,
    COUNT(CASE WHEN current.display_state <> 'closed' AND worker_runs.role = 'build' AND ({RUNNING}) THEN 1 END) AS running_builds,
    COUNT(CASE WHEN worker_runs.role = 'build' AND ({RECORDED_START}) THEN 1 END) AS launched_builds,
    COUNT(CASE WHEN current.display_state <> 'closed' AND worker_runs.role = 'review' AND ({RUNNING}) THEN 1 END) AS running_reviews,
    COUNT(CASE WHEN worker_runs.role = 'review' AND ({RECORDED_START}) THEN 1 END) AS launched_reviews
"""
WORKER_STATE = f"""
    CASE WHEN worker_runs.status = 'running' AND NOT ({RECORDED_START}) THEN 'start_unconfirmed'
         ELSE worker_runs.status END
"""
REVIEW_REQUESTER = f"""
    SELECT events.actor FROM events
    WHERE events.task_id = worker_runs.task_id
      AND CASE WHEN events.action = 'log' THEN
          {tasks_storage.json_value('events.context', 'audit.action')} = 'worker-delegate'
          AND CAST({tasks_storage.json_value('events.context', 'audit.run_id')} AS BIGINT) = worker_runs.id
          ELSE FALSE END
    ORDER BY events.id DESC LIMIT 1
"""
WORKER_ORDER = f"""
    CASE WHEN {RUNNING} THEN 0
         WHEN worker_runs.status = 'reported' THEN 1
         WHEN worker_runs.status = 'planned' THEN 2
         ELSE 3 END
"""


def is_routine_acknowledgment(note):
    return ROUTINE_ACKNOWLEDGMENT.fullmatch(note.strip()) is not None


def stamp_receipt_sql(event):
    return (f"({event}.action = 'log' AND ({event}.actor = 'Stamp' OR "
            f"{event}.actor LIKE 'watcher:%:stamp-reviews'))")


def report_activity_sql(acknowledge, *, project_scoped, action_scoped):
    # A linked worker review already has its own report on the original ticket.
    # Prefer the first imported Stamp receipt to any mirrored result.
    receipt_import = stamp_receipt_sql("receipt")
    event_import = stamp_receipt_sql("events")
    project_match = "AND receipt_task.project_prefix = tasks.project_prefix" if project_scoped else ""
    action_match = "AND receipt.action = events.action" if action_scoped else ""
    return f"""
        (events.action IN ('decide', 'assign-human', 'redirect-decision', 'withdraw-decision', 'wait', 'resume')
         OR (events.action = 'done' AND NOT EXISTS (
             SELECT 1 FROM peer_asks WHERE task_id = events.task_id AND requester = events.actor
         ))
         OR (events.action = 'transfer'
             AND ({tasks_storage.json_value('events.context', 'manual_review_result')} IS NOT NULL OR EXISTS (
                 SELECT 1 FROM peer_asks AS ask
                 WHERE ask.task_id = events.task_id AND ask.review_run_id IS NULL
                   AND (ask.result_event_id = events.id OR {tasks_storage.json_value('events.context', 'stamp_verdict')} IS NOT NULL)
             )))
         OR (events.action IN ('log', 'update') AND TRIM(events.note) <> ''
             AND {tasks_storage.json_value('events.context', 'audit')} IS NULL
             AND {tasks_storage.json_value('events.context', 'watcher_measurements')} IS NULL
             AND {tasks_storage.json_value('events.context', 'worker_disposition_id')} IS NULL
             AND {tasks_storage.json_value('events.context', 'stamp_review')} IS NULL
             AND {tasks_storage.json_value('events.context', 'manual_review')} IS NULL
             AND NOT {acknowledge}))
        AND events.note <> 'The peer result is ready for acknowledgment.'
        AND events.note NOT LIKE 'Opened peer request %.'
        AND events.note NOT LIKE 'Peer result acknowledged in %. Continue the original work.'
        AND events.note NOT LIKE 'Peer request % was %. Check the next step.'
        AND ({tasks_storage.json_value('events.context', 'stamp_verdict.id')} IS NULL OR NOT EXISTS (
            SELECT 1 FROM events AS receipt JOIN tasks AS receipt_task ON receipt_task.id = receipt.task_id
            WHERE {tasks_storage.json_value('receipt.context', 'stamp_verdict.id')} = {tasks_storage.json_value('events.context', 'stamp_verdict.id')}
              AND COALESCE({tasks_storage.json_value('receipt.context', 'stamp_verdict.reviewer')}, receipt.actor)
                  = COALESCE({tasks_storage.json_value('events.context', 'stamp_verdict.reviewer')}, events.actor)
              AND (({receipt_import} AND NOT {event_import})
                   OR ({receipt_import} = {event_import} AND receipt.id < events.id))
              {project_match} {action_match}
        ))
    """


def pacific_day(at):
    return datetime.fromisoformat(at).astimezone(PACIFIC).date().isoformat()


def page(rows, limit, cursor, render, *, include_remaining_count=False):
    visible = rows[:limit]
    result = {
        "items": render(visible),
        "next_cursor": visible[-1][cursor] if len(rows) > limit else None,
    }
    if include_remaining_count:
        result["remaining_count"] = len(rows) - len(visible)
    return result


def matching_window(text, needle):
    folded = text.casefold()
    start = folded.find(needle)
    if start < 0:
        return None
    end = start + len(needle)
    # A folded character such as ß can take more than one position in the match.
    if len(folded) != len(text):
        offsets = [index for index, character in enumerate(text) for _ in character.casefold()]
        start, end = offsets[start], offsets[end - 1] + 1
    if len(text) <= ACTIVITY_EXCERPT_LIMIT:
        return 0, start, end, len(text)
    width = ACTIVITY_EXCERPT_LIMIT - 2
    padding = max(0, width - (end - start)) // 2
    left = max(0, min(start - padding, len(text) - width))
    right = left + width
    return left, start, min(end, right), right


def matching_excerpt(text, needle):
    if (window := matching_window(text, needle)) is None:
        return None
    left, _, _, right = window
    excerpt = " ".join(text[left:right].split())
    return ("…" if left else "") + excerpt + ("…" if right < len(text) else "")


def matching_snippet(text, needle):
    if (window := matching_window(text, needle)) is None:
        return None
    left, start, end, right = window
    prefix = ("…" if left else "") + text[left:start]
    suffix = text[end:right] + ("…" if right < len(text) else "")
    return [{"text": value, "match": match} for value, match in (
        (prefix, False), (text[start:end], True), (suffix, False),
    ) if value]


def first_search_match(fields, needle, render=matching_snippet):
    for field in fields:
        if isinstance(field, str) and (match := render(field, needle)) is not None:
            return match
    return None


def github_search_url(query):
    try:
        return linked_source(query)[1]
    except ValueError:
        return None


def source_additions(db, *urls):
    # A detached source keeps its ID. Match the original audit event, never a
    # label that could also belong to a different link.
    additions = {}
    for url in set(urls):
        if url:
            for row in db.execute(
                "SELECT id FROM sources WHERE kind = 'github' AND LOWER(target) IN (?, ?)",
                (url, url + "/"),
            ):
                additions[row["id"]] = url
    return additions


def activity_search_fields(row, additions, needle):
    """Search projected text and exact GitHub attachments on visible events."""
    event = ledger.activity_event(row)
    context = ledger.event_context(event)
    fields = [event["note"], context.get("activity_details")]
    audit = context.get("audit") or {}
    if (additions and event["action"] == "log" and audit.get("source_kind") == "github"
            and audit.get("action") in ("source-attach", "reference-add")
            and needle and additions.get(audit.get("source_id")) == needle):
        fields.insert(0, f"Source added · {needle}")
    if event["action"] == "decide":
        fields.append(context.get("choice"))
    if event["action"] in ("redirect-decision", "withdraw-decision"):
        fields.append(context.get("decision_reason"))
    return fields


def activity_excerpt(row, needle, *, additions):
    return first_search_match(activity_search_fields(row, additions, needle), needle, matching_excerpt)


def activity_action_filter(action):
    if action == "outcome":
        return OUTCOME_ACTIONS, ()
    if action == "checkpoint":
        return f"events.action = 'log' AND {tasks_storage.json_value('events.context', 'checkpoint')} IS NOT NULL", ()
    if action == "decision":
        return ("(events.action = 'decide' OR "
                f"(events.action = 'log' AND {tasks_storage.json_value('events.context', 'decision')} IS NOT NULL))"), ()
    return "events.action = ?", ("decide" if action == "decision_answered" else action,)


def activity_search_snippet(row, needle, text_contains, additions):
    if text_contains is not None:
        match = first_search_match(activity_search_fields(row, additions, text_contains), text_contains)
        if match is None or needle is None:
            return match
    fields = activity_search_fields(row, additions, needle)
    if needle is not None:
        return first_search_match(fields, needle)
    excerpt = next((field for field in fields if isinstance(field, str) and field.strip()), "")
    if len(excerpt) > ACTIVITY_EXCERPT_LIMIT:
        excerpt = excerpt[:ACTIVITY_EXCERPT_LIMIT - 1] + "…"
    return [{"text": excerpt, "match": False}] if excerpt else []


def maintained_record_scope(db, *, task="tasks", state=None):
    if state is None:
        context = "events.context" if ledger.has_event_context(db) else "'{}'"
        state = ledger.display_state_sql(context)
    legacy = f"""({state} = 'done'
        AND {task}.id IN (SELECT task_id FROM task_tags WHERE tag = ?))"""
    typed = f"{task}.record_kind = 'knowledge' OR " if "record_kind" in ledger.task_columns(db) else ""
    return f"({typed}{legacy})"


def search_hit(kind, number, key, project, title, url, snippet, **extra):
    return {
        "type": kind, "id": number, "ref": f"{kind}:{number}", "key": key,
        "project": project, "title": title, "url": url, "snippet": snippet, **extra,
    }


def search_relevance(hit, needle, *, github_url=None):
    if github_url and hit["type"] == "ticket":
        return 4
    if hit["type"] != "activity":
        if hit["key"].casefold() == needle:
            return 3
        title = hit["title"].casefold()
        if title == needle:
            return 2
        if needle in title:
            return 1
    snippet = "".join(part["text"] for part in (hit["snippet"] or ()))
    return 2 if snippet.casefold() == needle else 0


def task_creation(event):
    creation = {
        "id": event["id"],
        "task_id": event["task_id"],
        "task_title": event["task_title"],
        "creator": (event["actor_profile"] or {}).get("name", event["actor"]),
        "at": event["at"],
    }
    if not event["task_key"].startswith(f"{projects.DEFAULT}-"):
        creation["task_key"] = event["task_key"]
    return creation


def worker_counts(row):
    return {
        "recorded": row["recorded_runs"],
        "running": row["running_builds"],
        "launched": row["launched_builds"],
        "running_reviews": row["running_reviews"],
        "launched_reviews": row["launched_reviews"],
    }


def request_log_item(row, people, db, *, recover_title):
    phase = row["state"]
    if row["kind"] == "peer":
        phase = peer_asks.phase(ask=row, task=row, has_started=row["has_started"])
        if phase in ("asked", "in_progress") and row["state"] in ("parked", "waiting"):
            phase = "waiting"
    next_owner = None
    if phase == "acknowledgment":
        next_owner = row["source_owner"] if row["kind"] == "review" else row["requester"]
    elif phase in ("asked", "waiting", "in_progress", "start_unconfirmed"):
        next_owner = row["recipient"]
    request_title = (row["request_title"] or "").strip() or None
    source_title = (row["source_title"] or "").strip() or None
    pin = peer_asks.pending_stamp_review(db, row["id"]) if recover_title and row["kind"] == "peer" and row["is_review"] else None
    pinned_pull = pin["pull"] if pin else row["manual_pull"]
    if recover_title and not (request_title or source_title):
        request_title = peer_asks.request_title(row["request_note"] or "", "", pull=pinned_pull) or None
    item = {
        "id": f"{row['kind']}:{row['id']}",
        "at": row["at"],
        "phase": phase,
        "review": bool(row["is_review"]),
        "requester": row["requester"],
        "recipient": row["recipient"],
        "requester_profile": people.get(row["requester"]),
        "recipient_profile": people.get(row["recipient"]),
        "next_owner": next_owner,
        "next_owner_profile": people.get(next_owner),
        "source_id": row["source_id"],
        "source_key": row["source_key"],
        "source_title": source_title,
        "request_key": row["request_key"],
        "request_title": request_title,
    }
    if recover_title:
        pulls = [pinned_pull] if pinned_pull else sorted(
            peer_asks.review_pull_requests(json.loads(row["request_links"] or "[]"))
        )
        if pulls:
            item["pull_urls"] = [
                f"https://github.com/{repository}/pull/{number}"
                for repository, number in (pull.split("#") for pull in pulls)
            ]
    if row["result_event_id"] is not None:
        item["response"] = {"id": row["result_event_id"], "at": row["response_at"]}
    if row["resolution_id"] is not None and (
        row["kind"] == "review" or row["review_ack"] or row["display_state"] == "closed" or row["current_action"] == "done"
    ):
        item["resolution"] = {"id": row["resolution_id"], "at": row["resolution_at"]}
    return item


FYI_EVENTS = f"""
    {watch_delivery.TICKET_INBOX_EVENTS} AND {watches.TICKET_ACTIVITY_EVENT_FILTER}
    UNION
    {watch_delivery.GOAL_INBOX_EVENTS}
    UNION
    SELECT events.at, events.id, events.task_id
    FROM extension_notifications JOIN events ON events.id = extension_notifications.event_id
    WHERE extension_notifications.recipient = ?
"""


def ticket_wait_trigger(context):
    if context.get("peer_ask_ticket") or context.get("wait_kind") in ("automation", "external", "resource"):
        return None
    if change := context.get("ticket_change_wait"):
        return {"kind": "ticket_activity", "condition": change["condition"],
                **({"event": change["event"]} if "event" in change else {})}
    if step := context.get("blocked_by_step"):
        return {"kind": "checklist", "step": step}
    if context.get("blocked_by"):
        return {"kind": "done"}
    return None


def without_wait_target(context):
    return {key: value for key, value in context.items()
            if key not in ("blocked_by", "blocked_by_step", "ticket_change_wait", "wait_evidence")}


class BoardQueries:
    report_timing = None
    report_preview_limit = 3
    report_outcome_presence = False

    def __init__(self, db, base, *, local_links=False, project_roster=None,
                 standing_exploration=goals.STANDING_EXPLORATION, principal=None, source_icon_rules=(),
                 public_reader=False, evidence_readers=None):
        self.evidence_readers = evidence_readers or {}
        self.db = db
        self.base = base
        self.local_links = local_links
        self.project_roster = project_roster
        self.standing_exploration = standing_exploration
        self.principal = principal
        self.public_reader = public_reader
        self.source_icon_rules = source_icon_rules
        self.taskboard_source_prefix = source_icons.taskboard_prefix(base)

    def project_visibility(self, column="tasks.project_prefix", *, active_only=False):
        scope, bindings = ring1.visibility(self.db, column, self.principal)
        if active_only and (not self.local_links or tasks_storage.has_table(self.db, "board_settings")):
            scope = f"({scope}) AND {projects.active_sql(column)}"
        return scope, bindings

    def current_visible_tasks(self, *, active_only=False):
        scope, bindings = self.project_visibility(active_only=active_only)
        return ledger.current_tasks_sql(self.db) + f" WHERE {scope}", bindings

    def visible_dependency_ticket(self, number):
        task = ledger.find_task(self.db, number)
        if task is None or ledger.is_knowledge(task) or not ring1.visible(
            self.db, projects.row_project(task), self.principal,
        ):
            return None
        return task

    def dependency_activity(self, task_ids):
        if not task_ids:
            return {}
        marks = ", ".join("?" for _ in task_ids)
        order = ledger.event_time_sql("activity.at")
        rows = self.db.execute(
            ACTIVITY_SELECT + f"""
            WHERE events.id IN (
                SELECT (SELECT activity.id FROM events AS activity WHERE activity.task_id = source.id
                        AND NOT activity.backfill
                        ORDER BY {order} DESC, activity.id DESC LIMIT 1)
                FROM tasks AS source WHERE source.id IN ({marks})
            )
            """, tuple(task_ids),
        )
        rows = list(rows)
        deleted = activity_deletions.deleted_ids(self.db, (row["id"] for row in rows))
        items = {}
        for stored in rows:
            if stored["id"] in deleted:
                continue
            row = ledger.activity_event(stored)
            context = ledger.event_context(row)
            note = row["note"].strip() if row["action"] in ("log", "update", "source-event", "done") else ""
            if len(note) > ACTIVITY_EXCERPT_LIMIT:
                note = note[:ACTIVITY_EXCERPT_LIMIT - 1].rstrip() + "…"
            items[row["task_id"]] = {
                "ticket": row["task_key"], "at": row["at"],
                "label": ledger.event_label(row["action"], context),
                "summary": note or None,
                "url": f"{self.base}/activity/events/{row['id']}",
            }
        return items

    def dependency_edges(self, project, *, goal_id=None, include_details=False, focal=None, blockers=False):
        current, params = self.current_visible_tasks()
        scope = "AND project_prefix = ?" if project is not None else ""
        bindings = (*params, project) if project is not None else params
        if self.principal is None:
            scope += " AND state <> 'human_review'"
        if goal_id is not None:
            scope += f" AND id IN ({goal_work.selection(self.db)})"
            bindings = (*bindings, goal_id)
        if focal is not None:
            focal_id = focal["id"]
            legacy_ref = f"T-{focal_id}" if projects.row_project(focal) == projects.DEFAULT else None
            # Match modern ticket and checklist waits, moved legacy references and exact peer waits.
            scope += f""" AND state = 'waiting' AND (
                id = ? OR CAST({tasks_storage.json_value('context', 'blocked_by')} AS TEXT) = ?
                OR CAST({tasks_storage.json_value('context', 'ticket_change_wait.source_id')} AS TEXT) = ?
                OR UPPER(waiting_on) IN (
                    SELECT 'T-' || project_number FROM task_project_aliases
                    WHERE task_id = ? AND project_prefix = 'T'
                    UNION ALL SELECT ?
                )
                OR EXISTS (SELECT 1 FROM peer_asks WHERE task_id = ?
                           AND source_task_id = current_tasks.id AND source_wait_event_id = current_tasks.event_id)
            )"""
            bindings = (*bindings, focal_id, str(focal_id), str(focal_id), focal_id, legacy_ref, focal_id)
        states = "'waiting', 'human_review', 'parked'" if blockers else "'waiting', 'human_review'"
        rows = self.db.execute(
            f"""
            WITH current_tasks AS ({current})
            SELECT * FROM current_tasks
            WHERE display_state IN ({states}) {scope}
            ORDER BY project_prefix, project_number, id
            """, bindings,
        ).fetchall()

        def person(key, project, kind=None):
            if not key or not ring1.visible(self.db, project, key):
                return None
            profile = (profiles.public_profile(profiles.get(self.db, key), self.base) if kind
                       else profiles.visible_by_keys(self.db, [key], self.base).get(key))
            if profile is None or (kind and profile["kind"] != kind):
                return None
            if blockers:
                return {field: profile[field] for field in ("id", "name", "avatar_url", "kind")}
            return {"id": key, "name": profile["name"]}

        def ticket(task):
            key = projects.row_reference(task)
            return {
                "key": key, "title": task["title"], "state": task["display_state"],
                "owner": person(task["dri"], projects.row_project(task)), "url": f"{self.base}/tickets/{key}",
            }

        def dependency(row):
            context = ledger.event_context(row)
            source_project = projects.row_project(row)
            if row["state"] == "human_review":
                recipient = person(row["waiting_on"], source_project, "human")
                if row["current_action"] not in ("assign-human", "redirect-decision") or not recipient:
                    return "unavailable", None, None
                target = ticket(row)
                event_id = row["event_id"]
                return "question", {
                    **target, "owner": recipient, "event_id": event_id,
                    "url": f"{target['url']}?decision-request={event_id}",
                }, None
            blocker = ledger.ticket_blocker(row) or context.get("ticket_change_wait", {}).get("source_id")
            if isinstance(blocker, str):
                try:
                    blocker = projects.resolve(self.db, blocker)
                except LookupError:
                    return "unavailable", None, None
            if blocker is not None:
                target = self.visible_dependency_ticket(blocker)
                if not target:
                    return "unavailable", None, None
                if step := context.get("blocked_by_step"):
                    return "checklist", {**ticket(target), "step": step}, target["id"]
                return "ticket", ticket(target), target["id"]
            if context.get("peer_ask_ticket"):
                child = self.linked_peer_blocker(row, self.visible_dependency_ticket)
                return ("ticket", ticket(child), child["id"]) if child is not None else ("unavailable", None, None)
            if context.get("defer_until"):
                return "timed", {"at": context["defer_until"]}, None
            if context.get("wait_kind") == "external":
                wait = context.get("external_wait") or {}
                actor = wait.get("actor")
                event = (wait.get("trigger") or {}).get("event")
                target = None
                if self.principal is not None and actor:
                    target = {"name": f"{actor} · {event}" if event else actor}
                return "external", target, None
            return "legacy", None, None

        if blockers:
            return blocker_report.build(self.db, rows, project, dependency, ticket, ledger.timestamp())

        items, details = [], []
        progress_targets = []
        deleted = activity_deletions.deleted_ids(self.db, (row["event_id"] for row in rows)) if include_details else ()
        wait_starts = self.wait_starts(rows) if include_details else {}
        for row in rows:
            event_id = row["event_id"]
            kind, target, target_id = dependency(row)
            if focal is not None and (target_id is None or focal_id not in (row["id"], target_id)):
                continue
            context = ledger.event_context(row)
            if target_id is not None and target["state"] == "in_progress":
                progress_targets.append((target_id, target))
            trigger = ticket_wait_trigger(context) if target and kind in ("ticket", "checklist") else None
            show_external = include_details and self.principal is not None and context.get("wait_kind") == "external"
            proof = external_wait_proof(self.db, row, context) if kind == "external" or show_external else None
            needs_verification = (
                kind == "legacy"
                or (kind == "external" and not proof)
                or (kind == "ticket" and not (context.get("blocked_by") or context.get("peer_ask_ticket") or context.get("ticket_change_wait")))
            )
            items.append({
                "source": ticket(row), "wait": {"event_id": event_id, "url": f"{self.base}/activity/events/{event_id}"},
                "kind": kind, "target": target,
                **({"wait_trigger": trigger} if trigger else {}),
                **({"needs_verification": True} if needs_verification else {}),
            })
            if include_details:
                external = None
                if show_external:
                    external_wait = context.get("external_wait") or {}
                    external = external_wait.get("trigger")
                    if not external and proof:
                        saved = wait_attempt(self.db, row["id"], context["reviewed_wait"]["attempt_id"])
                        external = saved["wait"].get("trigger") if saved else None
                details.append((row["id"], target_id, {
                    "reason": None if kind == "unavailable" or event_id in deleted else row["note"].strip() or None,
                    "started_at": row["at"] if kind == "question" else wait_starts.get(row["id"]),
                    "recheck_at": context.get("defer_until") if kind != "unavailable" else None,
                    "external_event": external.get("event") if external else None,
                    "external_criterion": external.get("evidence") if external else None,
                }))
        owner_progress.attach(self.db, progress_targets, self.principal)
        if include_details:
            activity = self.dependency_activity({number for source, target, _ in details
                                                for number in (source, target) if number is not None})
            for item, (source, target, detail) in zip(items, details, strict=True):
                item["details"] = {
                    **detail, "activity": activity.get(source),
                    "prerequisite_activity": activity.get(target) if target != source else None,
                }
        return {"project": project, "items": items}

    def linked_peer_blocker(self, row, lookup):
        if row["state"] != "waiting" or not ledger.event_context(row).get("peer_ask_ticket"):
            return None
        ask = peer_asks.current_wait(self.db, row)
        if ask is None or ask["recipient"] != row["waiting_on"]:
            return None
        child = lookup(ask["task_id"])
        if child is None or projects.row_project(child) != projects.row_project(row):
            return None
        return child

    def linked_wait_resolution(self, task_id, project, wait_event):
        wait = self.db.execute(f"""
            SELECT context FROM events WHERE id = ? AND task_id = ? AND state = 'waiting'
              AND NOT EXISTS (SELECT 1 FROM worker_runs WHERE worker_runs.task_id = ? AND ({RUNNING}))
        """, (wait_event, task_id, task_id)).fetchone()
        if wait is None:
            return None
        context = ledger.event_context(wait)
        blocker_id = context.get("blocked_by")
        if type(blocker_id) is not int or context.get("peer_ask_ticket") or context.get("wait_kind") == "automation":
            return None
        visible, args = self.current_visible_tasks()
        blocker = self.db.execute(f"SELECT * FROM ({visible}) AS visible WHERE id = ?", (*args, blocker_id)).fetchone()
        if blocker is None:
            return None
        blocker_project = projects.row_project(blocker)
        if ring1.crosses_private_boundary(self.db, project, blocker_project):
            return None
        step = context.get("blocked_by_step")
        if step:
            target = ledger.find_task(self.db, task_id)
            released = ledger.event_context(target) if target is not None and target["state"] == "ready" else {}
            completion = released.get("blocker_completion_event") if released.get("confirmed_blocker_event") == wait_event else None
            if completion is None:
                completion = ledger.checklist_completion_event(self.db, blocker_id, step)
        else:
            completion = ledger.blocker_completion_event(self.db, blocker)
        if completion is None:
            return None
        return {"wait_event": wait_event, "blocker_event": completion, "blocker_ticket": projects.row_reference(blocker)}

    def schedule_report(self, number, owner, as_of, project):
        report = recurring.report(self.db, number, owner, as_of, viewer=self.principal, project=project,
                                  task_scope=self.project_visibility("ticket.project_prefix"),
                                  include_completion_actor=self.principal is not None)
        report.pop("key")
        if self.principal is None:
            report.pop("step")
        occurrences = report["recent_occurrences"]
        actors = [item.pop("completion_actor", None) for item in occurrences]
        people = profiles.visible_by_keys(self.db, [owner, *(actor for actor in actors if actor)], self.base)
        for item, actor in zip(occurrences, actors, strict=True):
            if actor_profile := people.get(actor):
                item.update(actor=actor, actor_profile=actor_profile)
        profile = people.get(owner)
        report["owner_name"] = profile["name"] if profile else "Unknown owner"
        report["owner_profile"] = profile
        return report

    def maintenance_report(self, row, project, as_of):
        report = self.schedule_report(row["id"], row["owner"], as_of, project)
        choices = [dict(person) for person in self.db.execute(
            f"""
            SELECT ledger_key AS id, COALESCE(NULLIF(name, ''), NULLIF(username, ''), 'Unknown owner') AS name
            FROM board_principals ORDER BY {tasks_storage.case_insensitive('name')}, ledger_key
            """,
        )]
        return {**report, **maintenance.describe(row, project)["schedule"]}, choices

    def scheduled_goal_reviews(self, project, owner):
        visibility, bindings = self.project_visibility(active_only=project is None)
        rows = self.db.execute(
            f"""
            SELECT tasks.id, tasks.project_prefix, tasks.project_number, tasks.dri AS owner,
                   tasks.title, tasks.brief, goal.kind, goal.deadline, review.review_time, paused.value AS paused_time
            FROM task_goals AS goal
            JOIN tasks ON tasks.id = goal.task_id
            JOIN events AS current ON current.id = (
                SELECT MAX(id) FROM events WHERE task_id = tasks.id AND action NOT IN ('source-event', 'log')
            )
            LEFT JOIN goal_review_times AS review ON review.task_id = tasks.id
            LEFT JOIN board_settings AS paused ON paused.key = ? || CAST(tasks.id AS TEXT)
            WHERE goal.retired = 0 AND current.state <> 'done'
              AND (? IS NULL OR tasks.project_prefix = ?) AND {visibility}
            ORDER BY tasks.project_prefix, tasks.title, tasks.id
            """, (goal_cadence.INACTIVE_REVIEW, project, project, *bindings),
        ).fetchall()
        people = profiles.visible_by_keys(self.db, [row["owner"] for row in rows], self.base)
        now = datetime.fromisoformat(ledger.timestamp()).astimezone(PACIFIC)
        replacements = goal_outcomes.team_review_summaries(self.db, tuple(row["id"] for row in rows), self.principal, now)
        _, last_completed, _ = goal_cadence.review_history(
            self.db, [row for row in rows if row["review_time"] and row["id"] not in replacements],
        )
        recent = {}
        if self.principal is not None:
            receipts = goal_cadence.completed_schedule_reviews(
                self.db, [row["id"] for row in rows], limit=recurring.HISTORY_LIMIT,
            )
            evidence = self.goal_event_evidence(receipts)
            for event in receipts:
                result = evidence[event["id"]]
                item = {
                    key: result[key] for key in ("event_id", "at", "note", "url")
                }
                legacy_key = ledger.event_context(event).get("goal_occurrence", "")
                legacy_slot = legacy_key.split(":", 2)[-1]
                if due_at := event["review_due_at"] or (legacy_slot if "T" in legacy_slot else None):
                    item["due_at"] = due_at
                if result["actor_profile"] is not None:
                    item.update(actor=result["actor"], actor_profile=result["actor_profile"])
                recent.setdefault(event["task_id"], []).append(item)

        def clock(row):
            if row["id"] in replacements:
                schedule = replacements[row["id"]]
                active_time = schedule.get("review_time") if schedule and schedule["state"] == "active" else None
                return {"review_time": active_time, "review_schedule": schedule}
            return {"review_time": row["review_time"], "review_schedule": goal_cadence.ticket_schedule(
                self.db, row, row["review_time"], row["paused_time"], now=now,
                last_completed=last_completed.get(row["id"]),
            )}

        return [
            {"ticket": projects.row_reference(row), "project": row["project_prefix"],
             "title": row["title"], "description": row["brief"] or None,
             "kind": row["kind"], "deadline": row["deadline"],
             "owner": row["owner"], "owner_name": (people.get(row["owner"]) or {}).get("name"),
             "owner_profile": people.get(row["owner"]),
             **clock(row), "editable": row["owner"] == owner,
             **({"recent_reviews": recent.get(row["id"], [])} if self.principal is not None else {})}
            for row in rows
        ]

    def recurring_schedule_rows(self, project, owner, *, team=False, before=None, limit=None):
        default = projects.default_project(self.db)
        visibility, bindings = self.project_visibility("owned.project", active_only=project is None)
        owner_filter = "1 = 1" if team else "definition.owner = ?"
        owner_bindings = () if team else (owner,)
        cursor_filter = " AND id < ?" if before is not None else ""
        cursor_args = (before,) if before is not None else ()
        order_limit = "ORDER BY id DESC LIMIT ?" if limit is not None else "ORDER BY id"
        limit_args = (limit + 1,) if limit is not None else ()
        return self.db.execute(
            f"""
            WITH owned AS (
                SELECT definition.id, definition.owner, COALESCE(definition.project_prefix, local.project, ?) AS project
                FROM recurring_definitions AS definition
                LEFT JOIN local_dris AS local ON local.actor = definition.owner
                WHERE {owner_filter}
                  AND definition.id NOT IN (SELECT definition_id FROM project_maintenance)
            )
            SELECT id, owner, project FROM owned
            WHERE (? IS NULL OR project = ?) AND {visibility}{cursor_filter} {order_limit}
            """, (default, *owner_bindings, project, project, *bindings, *cursor_args, *limit_args),
        )

    def owned_recurring_schedules(self, project, owner, *, before, limit):
        rows = self.recurring_schedule_rows(project, owner, before=before, limit=limit).fetchall()
        as_of = ledger.timestamp()
        return page(rows, limit, "id", lambda visible: [
            {**self.schedule_report(row["id"], owner, as_of, row["project"]), "project": row["project"]}
            for row in visible
        ])

    def schedules(self, project, owner, *, team=False):
        result = {"recurring": [], "maintenance": {"editable": False, "schedule": None, "owner_choices": []}}
        if owner is None and not team:
            return result
        if team:
            result["goal_reviews"] = self.scheduled_goal_reviews(project, owner)
        as_of = ledger.timestamp()
        definitions = self.recurring_schedule_rows(project, owner, team=team)
        result["recurring"] = [
            {**self.schedule_report(row["id"], row["owner"], as_of, row["project"]),
             **({"project": row["project"]} if team or project is None else {}),
             **({"editable": row["owner"] == owner} if team else {})}
            for row in definitions
        ]
        if project is None:
            visibility, bindings = self.project_visibility("managed.project", active_only=True)
            maintenance_rows = self.db.execute(
                f"""SELECT definition.*, managed.project, managed.members FROM project_maintenance AS managed
                    JOIN recurring_definitions AS definition ON definition.id = managed.definition_id
                    WHERE managed.project IN ({projects.MANAGED_BY}) AND {visibility}
                    ORDER BY managed.project""", (owner, owner, *bindings),
            )
            result["project_maintenance"] = [
                {**self.schedule_report(row["id"], row["owner"], as_of, row["project"]),
                 **maintenance.describe(row, row["project"])["schedule"], "project": row["project"]}
                for row in maintenance_rows
            ]
            return result
        if projects.manages(self.db, project, owner):
            maintenance_view = result["maintenance"]
            maintenance_view["editable"] = True
            row = maintenance.find(self.db, project=project)
            if row is not None:
                maintenance_view["schedule"], maintenance_view["owner_choices"] = self.maintenance_report(
                    row, project, as_of,
                )
        return result

    def visible_schedule(self, number, owner, project=None, *, occurrence=False):
        source = "definition.id = ?"
        if occurrence:
            source = """definition.id = (SELECT definition_id FROM recurring_review_tickets WHERE task_id = ?
                    UNION SELECT definition_id FROM recurring_occurrences WHERE task_id = ?)"""
        default = projects.default_project(self.db)
        visibility, bindings = self.project_visibility("schedule.project")
        return self.db.execute(
            f"""
            WITH schedule AS (
                SELECT definition.id, definition.owner, managed.project AS maintenance_project,
                       COALESCE(managed.project, definition.project_prefix, local.project, ?) AS project,
                       CASE WHEN definition.state = 'active' THEN definition.next_at END AS next_at
                FROM recurring_definitions AS definition
                LEFT JOIN project_maintenance AS managed ON managed.definition_id = definition.id
                LEFT JOIN local_dris AS local ON local.actor = definition.owner
                WHERE {source}
                  AND ((managed.project IS NULL AND (definition.owner = ? OR ?))
                       OR managed.project IN ({projects.MANAGED_BY}))
            )
            SELECT * FROM schedule WHERE (? IS NULL OR project = ?) AND {visibility}
            """, (default, *((number, number) if occurrence else (number,)), owner, not occurrence,
                  owner, owner, project, project, *bindings),
        ).fetchone()

    def schedule_detail(self, number, owner, project=None):
        row = self.visible_schedule(number, owner, project)
        if row is None:
            return None
        as_of = ledger.timestamp()
        if row["maintenance_project"] is not None:
            managed = maintenance.find(self.db, definition_id=number)
            schedule, choices = self.maintenance_report(managed, row["project"], as_of)
            kind = "maintenance"
        else:
            schedule, choices = self.schedule_report(number, row["owner"], as_of, row["project"]), []
            kind = "recurring"
        result = {"project": row["project"], "kind": kind, "schedule": schedule, "owner_choices": choices,
                  "editable": kind == "maintenance" or row["owner"] == owner, "runs": self.schedule_runs(number)}
        if kind == "recurring" and result["editable"]:
            if preview := self.recurrence_adoption(number, owner):
                result["adoption"] = preview
        return result

    def recurring_number_for_ticket(self, number, owner, project=None):
        """Resolve an explicitly bound series when both targets are visible."""
        if not tasks_storage.has_table(self.db, "recurring_review_tickets"):
            return None
        series = "SELECT definition_id, task_id, FALSE AS canonical FROM recurring_review_tickets"
        if tasks_storage.has_table(self.db, "recurring_series_tickets"):
            series += " UNION ALL SELECT definition_id, task_id, TRUE FROM recurring_series_tickets"
        visibility, bindings = self.project_visibility("ticket.project_prefix")
        candidates = self.db.execute(f"""
            SELECT series.definition_id, series.canonical, ticket.project_prefix
            FROM ({series}) AS series JOIN tasks AS ticket ON ticket.id = series.task_id
            WHERE ticket.id = ? AND ({visibility})
        """, (number, *bindings)).fetchall()
        if len({candidate["definition_id"] for candidate in candidates}) != 1:
            return None
        binding = candidates[0]
        definition = binding["definition_id"]
        schedule = self.visible_schedule(definition, owner, project)
        if schedule is None or (all(row["canonical"] for row in candidates) and binding["project_prefix"] != schedule["project"]):
            return None
        return definition

    def schedule_detail_for_ticket(self, number, owner, project=None):
        definition = self.recurring_number_for_ticket(number, owner, project)
        return self.schedule_detail(definition, owner, project) if definition is not None else None

    def recurrence_adoption(self, number, owner):
        series = recurring.review_ticket(self.db, number)
        if maintenance.find(self.db, definition_id=number) is not None or (series and series["task_id"] is not None):
            return None
        definition = recurring.owned(self.db, number, owner)
        unsettled = ledger.unsettled_recurring_tickets(self.db, number)
        return {
            "project": ledger.recurring_project(self.db, definition, None),
            "saved_next_at": definition["next_at"],
            "last_recorded_due_at": self.db.execute(
                "SELECT MAX(due_at) FROM recurring_occurrences WHERE definition_id = ?", (number,),
            ).fetchone()[0],
            "open_tickets": [projects.row_reference(task) for task in unsettled
                             if ring1.visible(self.db, projects.row_project(task), self.principal)],
            "can_adopt": definition["state"] == "paused" and not unsettled,
        }

    def ticket_recurrence(self, number, project, owner):
        definition = ledger.ticket_recurrence_definition(self.db, number)
        if definition is None:
            return None
        ticket_owner = ledger.get_task(self.db, number)["dri"]
        managed = maintenance.find(self.db, definition_id=definition["id"])
        if managed is not None:
            if managed["project"] != project or owner is None or (
                owner != ticket_owner and not projects.manages(self.db, project, owner)
            ):
                return None
            # Changing schedule ownership takes effect at the next issuance.
            # The owner of an already-issued check can still complete it.
            review = {**dict(definition), "owner": ticket_owner}
            editable = False
        else:
            scope = None if definition["state"] == "canceled" else project
            schedule = self.visible_schedule(definition["id"], owner, scope)
            if schedule is None:
                return None
            review = definition
            editable = owner is not None and schedule["project"] == project and owner == definition["owner"] == ticket_owner
        return {
            "id": f"R-{definition['id']}",
            "state": definition["state"],
            "cadence_hours": definition["cadence_hours"],
            "next_at": definition["next_at"] if definition["state"] == "active" else None,
            "editable": editable,
            **recurring.review_fields(self.db, review, owner, project,
                                      self.project_visibility("ticket.project_prefix")),
        }

    def ticket_activity(self, number, owner, *, limit, before, progression=False, brief_changes=False,
                        answer_projection=None, public_knowledge=False):
        result = self.events(number=number, limit=limit, before=before, brief_changes=brief_changes,
                             answer_projection=answer_projection, public_knowledge=public_knowledge)
        if progression and result["items"] and tasks_storage.table_columns(self.db, "task_goals"):
            is_goal = self.db.execute("SELECT 1 FROM task_goals WHERE task_id = ?", (number,)).fetchone()
            if is_goal:
                history = goals.review_history(self.db, (number,))
                outcomes = {event["event_id"] for event, review in goals.review_events(history)
                            if review == "completed"}
                for event in result["items"]:
                    if event["action"] != "deleted" and event["id"] in outcomes:
                        event["goal_review_completed"] = True
        if progression or brief_changes:
            return result
        if before is None and owner is not None:
            task = ledger.get_task(self.db, number)
            project = projects.row_project(task)
            if recurrence := self.ticket_recurrence(number, project, owner):
                definition_id = recurring.recurrence_id(recurrence["id"])
                if maintenance.find(self.db, definition_id=definition_id) is None or projects.manages(self.db, project, owner):
                    result["recurrence_runs"] = self.schedule_runs(definition_id)
        return result

    def recurring_runs(self, number, owner):
        """Read a bounded history from the schedule linked to this occurrence."""
        schedule = self.visible_schedule(number, owner, occurrence=True)
        if schedule is None:
            return None
        return {"current_task_id": number, "next_at": schedule["next_at"], "schedule_id": f"R-{schedule['id']}",
                "project": schedule["project"], "items": self.schedule_runs(schedule["id"], current_task_id=number)}

    def schedule_runs(self, number, *, current_task_id=None):
        visibility, bindings = self.project_visibility("linked.project_prefix")
        rows = self.db.execute(
            f"""
            WITH visible_occurrences AS (
                SELECT occurrence.*
                FROM ({recurring.history_sql(self.db)}) AS occurrence
                LEFT JOIN tasks AS linked ON linked.id = occurrence.task_id
                WHERE occurrence.definition_id = ? AND (occurrence.task_id IS NULL OR ({visibility}))
            ), recent AS (
                SELECT *
                FROM visible_occurrences
                ORDER BY due_at DESC LIMIT ?
            ),
            history AS (
                SELECT * FROM recent
                UNION
                SELECT * FROM visible_occurrences WHERE task_id = ? AND ready_event_id IS NULL
            )
            SELECT history.*,
                   ticket.id, ticket.project_prefix, ticket.project_number,
                   {ledger.display_state_sql("events.context")} AS display_state,
                   {recurring.review_start_sql()} AS started_at,
                   CASE WHEN history.ready_event_id IS NOT NULL THEN COALESCE(history.reviewed_at, history.retired_at)
                   WHEN events.state = 'done' THEN (
                       SELECT at FROM events
                       WHERE events.task_id = history.task_id AND state = 'done'
                         AND (action = 'done' OR {tasks_storage.json_kind('events.context', 'closure')} = 'object')
                       ORDER BY id DESC LIMIT 1
                   ) END AS terminal_at
            FROM history
            LEFT JOIN tasks AS ticket ON ticket.id = history.task_id
            LEFT JOIN events ON events.id = (
                SELECT MAX(id) FROM events
                WHERE task_id = history.task_id AND action NOT IN ('source-event', 'log')
            )
            ORDER BY history.due_at DESC
            """, (number, *bindings, recurring.HISTORY_LIMIT, current_task_id),
        ).fetchall()
        deleted = activity_deletions.deleted_ids(self.db, (row["completed_event_id"] for row in rows
                                                           if row["completed_event_id"] is not None))
        items = []
        for row in rows:
            if row["task_id"] is None:
                state = "missed"
            elif row["ready_event_id"] is not None:
                if row["completed_event_id"] is not None:
                    state = "completed"
                elif row["retired_event_id"] is not None:
                    state = "canceled"
                elif (row["next_ready_event_id"] is not None or row["retirement_at"] is not None
                      or row["display_state"] in ("done", "closed")):
                    state = "missed"
                else:
                    state = "started" if row["started_at"] is not None else "issued"
            elif row["display_state"] == "closed":
                state = "closed"
            elif row["display_state"] == "done":
                state = "completed"
            else:
                state = "started" if row["started_at"] is not None else "issued"
            item = {
                **{field: row[field] for field in ("due_at", "issued_at", "started_at", "terminal_at", "task_id")},
                "state": state,
                "task_key": projects.row_reference(row) if row["id"] is not None else None,
            }
            if row["completed_event_id"] is not None:
                completion = row["completed_event_id"]
                item["outcome"] = {"event_id": completion, "note": "", "details": None}
                if completion not in deleted:
                    item["outcome"].update(note=row["outcome"],
                                           details=json.loads(row["outcome_context"]).get("activity_details"))
            items.append(item)
        return items

    def links(self, pairs, *, event_id=None, allow_slack=False):
        values = []
        for index, (label, url) in enumerate(pairs):
            scheme = urlsplit(url).scheme
            allowed = (scheme in source_icons.DEFAULT_PORTS or (allow_slack and scheme == "slack")
                       or (self.local_links and scheme == "file"))
            link = {"label": label, "url": url if allowed else None, "unavailable": not allowed}
            if self.local_links and event_id is not None and raster_path(url) is not None:
                link["preview_url"] = f"./api/v1/local-evidence/{event_id}/{index}"
            values.append(link)
        return values

    def goal_event_evidence(self, rows, *, answer_projection=None):
        rows = list(rows)
        if answer_projection is not None:
            rows = answer_projection.events(rows)
        actors = list(dict.fromkeys(row["actor"] for row in rows))
        people = {}
        for offset in range(0, len(actors), 100):
            people.update(profiles.visible_by_keys(self.db, actors[offset:offset + 100], self.base))
        evidence = {}
        deleted = activity_deletions.deleted_ids(self.db, (row["id"] for row in rows))
        for stored in rows:
            event = watches.display_event(stored)
            event_id = event["id"]
            context = ledger.event_context(event)
            evidence[event_id] = {
                "event_id": event_id,
                "note": event["note"],
                "details": context.get("activity_details") or None,
                "actor": event["actor"],
                "actor_profile": people.get(event["actor"]) if event["actor"] == stored["actor"] else None,
                "at": event["at"],
                "url": f"{self.base}/#event-{event_id}-log",
                "links": self.links(json.loads(event["links"]), event_id=event_id),
            }
            if event_id in deleted:
                evidence[event_id].update(note="", details=None, links=[])
            elif assessment := context.get("goal_assessment"):
                evidence[event_id]["assessment"] = assessment
        return evidence

    def goal_list_rows(self, records, project, *, owner=None, include_work=True, include_public_pending=False,
                       answer_projection=None):
        if not records:
            return []
        now = goal_outcomes.outcome_timestamp()
        today = now.astimezone(PACIFIC).date().isoformat()
        if include_work:
            anchors = [{"id": row["legacy_task_id"]} for row in records
                       if row["state"] == "open" and row["legacy_task_id"] is not None]
            _, completions, _ = goal_cadence.review_history(self.db, anchors)
        evidence = partial(self.goal_event_evidence, answer_projection=answer_projection)
        originals = {row["legacy_task_id"]: row["goal_id"] for row in records if "legacy_work_ids" in row.keys()}
        saved_ids = [row["goal_id"] for row in records if "legacy_work_ids" not in row.keys()]
        latest = goal_list_evidence.latest_reviews(
            self.db, project, self.principal, goal_ids=saved_ids, event_evidence=evidence,
        ) if saved_ids else {}
        if originals:
            receipts = goal_cadence.completed_schedule_reviews(self.db, tuple(originals), limit=1, visible_only=True)
            originals_evidence = evidence(receipts)
            latest.update({originals[receipt["task_id"]]: originals_evidence[receipt["id"]] for receipt in receipts})
        native_ids = [row["goal_id"] for row in records if row["legacy_task_id"] is None]
        assessments = goal_list_evidence.native_assessments(
            self.db, project, self.principal, goal_ids=native_ids,
        ) if native_ids else {}
        deleted_assessments = activity_deletions.deleted_ids(
            self.db, (row["assessment_event_id"] for row in records if row["assessment_event_id"] is not None),
        )
        pending = set()
        if (self.principal is not None or include_public_pending) and any(
            row["state"] == "open" and row["deadline"] and row["deadline"] < today for row in records
        ):
            pending, pending_originals = goal_list_evidence.pending_first_review_ids(
                self.db, project, self.principal, today, owner=owner, originals=bool(originals),
            )
            pending.update(originals[number] for number in pending_originals if number in originals)
        progress_targets = []
        summaries = (goal_outcomes.list_inputs(self.db, records, self.principal, progress_targets) if include_work
                     else goal_outcomes.summary_inputs(self.db, records, self.principal))
        if not include_work:
            # Summary lists open Goals. Only an effective daily legacy Review
            # uses completion history to choose its next date in presented_schedules.
            daily = []
            for summary in summaries.values():
                config = summary.legacy_config
                if (summary.legacy is not None and config and config["state"] == "active"
                        and config["cadence"] == "daily"
                        and (summary.work_setup or {}).get("review_schedule_id") is None):
                    daily.append({"id": summary.legacy["id"]})
            _, completions, _ = goal_cadence.review_history(self.db, daily)
        dispositions = []
        items = []
        for row in records:
            goal_id = row["goal_id"]
            summary = summaries.get(goal_id)
            item = goal_outcomes.presented(
                self.db, row, self.principal, now, legacy_completions=completions, include_work=include_work,
                deleted_assessments=deleted_assessments, summary=summary, progress_targets=progress_targets,
            )
            if row["legacy_task_id"] is None:
                assessment = assessments.get(goal_id)
                item.update(assessment=assessment, health_status=goals.health_status(
                    assessment, item["deadline"], open_goal=item["state"] == "open", today=today,
                ))
            if goal_id in pending and item["health_status"] == "overdue":
                item["health_status"] = "pending_done"
            setup = goal_work_setup.present(
                self.db, row, item["schedules"], legacy_idle=item["idle_advance"]["enabled"], summary=summary,
            )
            mode = setup["advance_mode"]
            actions = {schedule["action"] for schedule in item["schedules"] if schedule["state"] == "active"}
            enabled = mode == "idle" or (mode == "with_review" and "review" in actions) or (
                mode in ("daily", "interval") and "advance" in actions
            )
            item["advance_mode"] = mode if row["state"] == "open" and enabled else None
            item["first_review_at"] = next((schedule["next_at"] for schedule in item["schedules"]
                if schedule["action"] == "review" and schedule["state"] == "active" and schedule["next_at"]), None)
            item["latest_review"] = latest.get(goal_id)
            if row["state"] != "open" and not item["latest_review"] and not item["assessment"]:
                dispositions.append((row, item))
            items.append(item)
        if dispositions:
            inputs = goal_outcomes.outcome_inputs(self.db, [row for row, _ in dispositions], self.principal)
            _, events = inputs
            deleted = activity_deletions.deleted_ids(self.db, (key for group in events.values() for key in group))

            def timestamps(rows):
                return {event["id"]: {"event_id": event["id"], "at": event["at"]} for event in rows}

            for row, item in dispositions:
                outcome = goal_outcomes.presented_outcome(self.db, row, self.principal, timestamps, inputs=inputs)
                if outcome and outcome["event_id"] not in deleted:
                    item["lifecycle_evidence"] = {key: outcome[key] for key in ("event_id", "at")}
        owner_progress.attach(self.db, progress_targets, self.principal)
        return items

    def summary_goal_rows(self, project, people, legacy, *, answer_projection=None):
        records = goal_outcomes.listing(self.db, project, self.principal, owners=people, open_only=True)
        legacy_tickets = {goal["ticket"] for rows in legacy.values() for goal in rows}
        records = [row for row in records if row["legacy_task_id"] is None or (
            f'{row["project"]}-{row["source_ticket_number"] or row["legacy_task_id"]}' in legacy_tickets
        )]
        items = self.goal_list_rows(
            records, project, include_work=False, include_public_pending=True, answer_projection=answer_projection,
        )
        by_ticket = {item["ticket"]: item for item in items if item["ticket"] is not None}
        fields = ("goal_id", "project", "title", "state", "deadline", "priority", "health_status", "assessment",
                  "advance_mode", "first_review_at", "last_activity_at", "latest_review")
        for rows in legacy.values():
            for goal in rows:
                item = by_ticket.get(goal["ticket"])
                if item:
                    goal.update({field: item[field] for field in fields if field in item})
        for row, item in zip(records, items, strict=True):
            if row["legacy_task_id"] is None:
                legacy.setdefault(row["owner"], []).append({
                    **{field: item[field] for field in fields if field in item},
                    "ticket": None, "kind": "standing" if row["deadline"] is None else "original",
                    "summary": row["title"],
                })
        return legacy

    def with_goal_outcome_links(self, events):
        ids = [event["id"] for event in events
               if event.get("context", {}).get("goal_run", {}).get("stage") == "complete"
               or event.get("context", {}).get("goal_occurrence")]
        if not ids:
            return events
        marks = ", ".join("?" for _ in ids)
        receipts = self.db.execute(f"""
            SELECT events.id, {TASK_REFERENCE} AS ticket, tasks.project_prefix
            FROM events JOIN tasks ON tasks.id = events.task_id
            WHERE events.id IN ({marks}) AND {watch_delivery.GOAL_COMPLETION_SQL}
        """, ids)
        links = {row["id"]: watch_delivery.goal_outcome_href(row["ticket"], row["project_prefix"], row["id"])
                 for row in receipts}
        for event in events:
            if event["id"] in links:
                event["goal_outcome_href"] = links[event["id"]]
        return events

    def wait_starts(self, rows):
        return ledger.wait_starts(self.db, rows)

    def task_rows(self, rows, *, include_report_fields=False, include_release_results=False, include_last_activity=False,
                  answer_projection=None, disclose_answers=True, local_watchers=None):
        if not rows:
            return []
        if answer_projection is not None:
            rows = answer_projection.tasks(rows, disclose=disclose_answers)
        ids = [row["id"] for row in rows]
        deleted = activity_deletions.deleted_ids(self.db, (row["event_id"] for row in rows))
        placeholders = ", ".join("?" for _ in ids)
        requests = peer_asks.source_links(self.db, ids) if watches.has_table(self.db, "peer_asks") else {}
        step_columns = tasks_storage.table_columns(self.db, "task_steps")
        visible_steps = "AND removed = 0" if "removed" in step_columns else ""
        outcomes = (
            "COUNT(CASE WHEN outcome = 'skipped' THEN 1 END) AS skipped, "
            "COUNT(CASE WHEN outcome = 'canceled' THEN 1 END) AS canceled"
            if "outcome" in step_columns else "0 AS skipped, 0 AS canceled"
        )
        progress = {
            row["task_id"]: (row["completed"], row["skipped"], row["canceled"], row["total"])
            for row in self.db.execute(
                f"""
                SELECT task_id, CAST(SUM(checked) AS BIGINT) AS completed, {outcomes}, COUNT(*) AS total
                FROM task_steps WHERE task_id IN ({placeholders}) {visible_steps} GROUP BY task_id
                """, ids,
            )
        }
        with_activity_time = include_report_fields or include_last_activity
        activity_times = {}
        if with_activity_time:
            activity_times = dict(self.db.execute(
                f"""
                SELECT tasks.id, events.at FROM tasks
                JOIN events ON events.id = (
                    SELECT MAX(activity.id) FROM events AS activity WHERE activity.task_id = tasks.id AND NOT activity.backfill
                )
                WHERE tasks.id IN ({placeholders})
                """, ids,
            ))
        stages = ledger.review_handoffs(self.db, [
            row["id"] for row in rows if projects.row_project(row) == "T"
            and not ledger.is_knowledge(row) and row["state"] != "done"
        ])
        owner_keys = [row["dri"] for row in rows]
        owner_keys.extend(stage["return_owner"] for stage in stages.values() if "return_owner" in stage)
        if include_report_fields:
            owner_keys.extend(ask["requester"] for ask in requests.values())
        owners = profiles.visible_by_keys(self.db, owner_keys, self.base)
        progress_targets = []
        recipients = profiles.visible_by_keys(self.db, [row["waiting_on"] for row in rows if row["waiting_on"]], self.base)
        tasks_by_id = {row["id"]: row for row in rows}
        wait_starts = self.wait_starts(rows)
        attention_waits = set()
        attention_events = [row["event_id"] for row in rows
                            if row["state"] == "waiting" and row["waiting_on"] in ("Needs me", "Team")]
        if attention_events and watches.has_table(self.db, "attention_wait_links"):
            marks = ", ".join("?" for _ in attention_events)
            attention_waits = {row[0] for row in self.db.execute(
                f"SELECT event_id FROM attention_wait_links WHERE event_id IN ({marks})", attention_events,
            )}

        def lookup(number):
            if number not in tasks_by_id:
                tasks_by_id[number] = self.visible_dependency_ticket(number)
            return tasks_by_id[number]

        release_ids = [row["id"] for row in rows if projects.release_queue_enabled(projects.row_project(row))]
        release_fields = releases.ticket_fields(self.db, release_ids)
        release_results = releases.ticket_results(self.db, release_ids) if include_release_results else {}
        goal_rows = {}
        if tasks_storage.table_columns(self.db, "task_goals"):
            # Pre-materialization ledgers can still contain only a legacy selection.
            has_work, work_args = "NULL", ()
            if tasks_storage.has_table(self.db, "goal_outcomes"):
                scope, work_args = ring1.visibility(self.db, "contributor.project_prefix", self.principal)
                has_work = f"""(SELECT EXISTS (
                    SELECT 1 FROM {goal_work.source(self.db)} AS link
                    JOIN tasks AS contributor ON contributor.id = link.task_id
                    WHERE link.goal_id = goal_outcomes.goal_id
                        AND {scope}
                ) FROM goal_outcomes WHERE legacy_task_id = task_goals.task_id)"""
            goal_rows = {row["task_id"]: row for row in self.db.execute(
                f"""
                SELECT task_id, kind, deadline, ticket_ids, {has_work} AS has_work,
                       exploration.value AS stopping_criterion FROM task_goals
                LEFT JOIN board_settings AS exploration
                  ON exploration.key = '{goals.EXPLORATION_SETTING}' || CAST(task_goals.task_id AS TEXT)
                WHERE retired = 0 AND task_id IN ({placeholders})
                """, (*work_args, *ids),
            )}
        if local_watchers is None:
            local_watchers = local_dri.ready_pairs(self.db, {
                (row["dri"], projects.row_project(row))
                for row in rows if include_report_fields and row["state"] == "in_progress"
                and owners.get(row["dri"], {}).get("dri_kind") == "local"
            })
        results = []
        for row in rows:
            stage = stages.get(row["id"])
            review = {}
            if stage:
                review["stage"] = stage["stage"]
                if author := stage.get("return_owner"):
                    review.update(return_owner=author, return_owner_profile=owners.get(author))
            label, note = ledger.current_summary(row)
            goal = goal_rows.get(row["id"])
            if goal is not None and row["state"] == "parked":
                guidance = goals.parked_guidance(goal, note, self.standing_exploration)
                if guidance is not None:
                    label, note = guidance
            complete, skipped, canceled, total = progress.get(row["id"], (0, 0, 0, 0))
            resolved = complete + skipped + canceled
            context = ledger.event_context(row)
            details = context.get("activity_details")
            blocker = ledger.ticket_blocker(row)
            if row["state"] == "waiting" and (change := context.get("ticket_change_wait")):
                blocker = change["source_id"]
            child = self.linked_peer_blocker(row, lookup) if blocker is None else None
            blockers = ledger.blocker_chain(self.db, row["id"], child["id"] if child is not None else blocker, lookup)
            wait_trigger = ticket_wait_trigger(context) if blocker is not None else None
            waiting_on = row["waiting_on"]
            if blocker is not None and not blockers:
                wait_trigger = {"kind": "unavailable"}
                waiting_on = None
                context = without_wait_target(context)
            wait_kind = None
            if row["state"] == "human_review":
                wait_kind = "person"
            elif row["state"] == "waiting":
                if blockers:
                    wait_kind = "ticket"
                elif context.get("wait_kind") in ("agent-override", "automation", "external", "feedback"):
                    wait_kind = context["wait_kind"]
                elif row["event_id"] in attention_waits:
                    wait_kind = "attention"
                elif context.get("peer_ask_ticket") and row["waiting_on"] in recipients:
                    wait_kind = "person"
                else:
                    wait_kind = "legacy"
            item = {
                "id": row["id"],
                "key": projects.row_reference(row),
                "title": row["title"],
                **({"record_kind": "knowledge"} if ledger.is_knowledge(row) else {}),
                "dri": row["dri"],
                "priority": row["priority"],
                "dri_profile": owners.get(row["dri"]),
                **review,
                "state": row["state"],
                **({"goal_kind": goal["kind"]} if goal is not None else {}),
                **({"display_state": "closed"} if row["display_state"] == "closed" else {}),
                "note": note,
                "summary_label": label,
                "waiting_on": waiting_on,
                "waiting_profile": recipients.get(waiting_on),
                **({"wait_kind": wait_kind} if wait_kind else {}),
                **({"wait_trigger": wait_trigger} if wait_trigger else {}),
                **({"waiting_since": wait_starts[row["id"]]} if row["id"] in wait_starts else {}),
                **({"blockers": blockers} if blockers else {}),
                "context": {
                    key: value for key, value in context.items()
                    if key not in ("activity_details", "eta", "review_handoff")
                },
                "links": self.links(json.loads(row["current_links"]), event_id=row["event_id"]),
                "at": row["at"],
                **({"completed_at": row["completed_at"]} if "completed_at" in row.keys() else {}),
                "action": row["current_action"],
                "event_id": row["event_id"],
                "checklist_completed": complete,
                "checklist_skipped": skipped,
                "checklist_canceled": canceled,
                "checklist_resolved": resolved,
                "checklist_remaining": total - resolved,
                "checklist_total": total,
                **release_fields.get(row["id"], {}),
            }
            if row["event_id"] in deleted:
                workflow_fields = ("choices", "selection_mode") if row["state"] == "human_review" else (
                    "defer_until", "review_after", "wait_kind",
                )
                item.update(note="", links=[], context={
                    field: context[field] for field in workflow_fields if field in context
                })
                if row["state"] not in ("human_review", "waiting"):
                    item.update(waiting_on=None, waiting_profile=None)
                details = None
            if ask := requests.get(row["id"]):
                item["peer_request"] = {
                    "source_id": ask["source_task_id"], "source_key": projects.row_reference(ask),
                    "phase": peer_asks.phase(ask, row, has_started=ask["has_started"]), "requester": ask["requester"],
                    "asked_at": ask["asked_at"],
                }
                if include_report_fields and (requester := owners.get(ask["requester"])):
                    item["peer_request"]["requester_name"] = requester.get("name") or requester.get("username")
            if with_activity_time:
                item["last_activity_at"] = activity_times.get(row["id"], row["at"])
            owner = owners.get(row["dri"], {})
            local = owner.get("dri_kind") == "local"
            if row["state"] == "in_progress" or (
                include_report_fields and row["state"] == "waiting" and (local or owner.get("kind") == "human")
            ):
                progress_targets.append((row["id"], item))
            if blockers:
                progress_targets.extend((task["id"], task) for task in blockers["tickets"] if task["state"] == "in_progress")
            if include_report_fields:
                if row["state"] == "in_progress" and local:
                    watcher = row["dri"], projects.row_project(row)
                    item["local_watcher"] = "ready_only" if watcher in local_watchers else "off"
                if isinstance(details, str):
                    item["details"] = details
            if receipt := release_results.get(row["id"]):
                item["release_result"] = receipt
                item["release_after_step"] = datetime.fromisoformat(receipt["at"]) > datetime.fromisoformat(row["at"])
            results.append(item)
        owner_progress.attach(self.db, progress_targets, self.principal)
        return results

    def hide_peer_requests(self, hide_requests):
        return hide_requests and watches.has_table(self.db, "peer_asks")

    def ready_peer_work(self, task, state, owner):
        if not watches.has_table(self.db, "peer_asks"):
            return "FALSE"
        return f"""({state} = 'ready' AND EXISTS (
            SELECT 1 FROM peer_asks
            WHERE task_id = {task}.id AND recipient = {owner} AND result_event_id IS NULL
        ))"""

    def summary_current_work(self, task, state, owner):
        return f"({state} IN ({ACTIVE_STATES}) OR {self.ready_peer_work(task, state, owner)})"

    def inbox_ready_rows(self, sql, args, before, limit, at, *, legacy_ready_order=False):
        """Keep aged and proven returns in FIFO order, then take recent Ready events newest first."""
        priority = ledger.PRIORITY_ORDER_SQL.replace("tasks.priority", "priority")
        pickup_event = "event_id" if legacy_ready_order else "CASE WHEN return_rank = 1 THEN -event_id ELSE event_id END"
        future_rank = 1 if legacy_ready_order else 2
        pickup_order = f"{priority}, return_rank, {pickup_event}"
        event_at = ledger.event_time_sql("ready.at")
        instant = datetime.fromisoformat(at)
        cutoff = (instant - READY_RETURN_WINDOW).isoformat(timespec="seconds")
        ranked = f"""SELECT ready.*, CASE
            WHEN {event_at} <= {ledger.event_time_sql('?')} THEN 0
            WHEN {event_at} > {ledger.event_time_sql('?')} THEN {future_rank}
            WHEN ready.current_action = 'unpark' AND EXISTS (
                SELECT 1 FROM events AS deferral
                WHERE deferral.task_id = ready.id AND deferral.state = 'parked'
                  AND deferral.id < ready.event_id
                  AND CAST(deferral.id AS TEXT) = CAST({tasks_storage.json_value('ready.context', 'deferred_event_id')} AS TEXT)
            ) THEN 0
            WHEN ready.current_action = 'update' AND EXISTS (
                SELECT 1 FROM peer_asks AS ask
                JOIN tasks AS request ON request.id = ask.task_id
                JOIN events AS result ON result.id = ask.result_event_id
                WHERE ask.source_task_id = ready.id AND ask.requester = ready.dri
                  AND request.project_prefix || '-' || COALESCE(request.project_number, request.id)
                      = {tasks_storage.json_value('ready.context', 'peer_ask_ticket')}
                  AND (ask.review_run_id IS NOT NULL
                       OR {tasks_storage.json_value('result.context', 'manual_review_result')} IS NOT NULL
                       OR {tasks_storage.json_value('result.context', 'stamp_verdict')} IS NOT NULL)
                  AND EXISTS (
                      SELECT 1 FROM events AS acknowledgment
                      WHERE acknowledgment.task_id = ask.task_id
                        AND acknowledgment.id > result.id AND acknowledgment.id < ready.event_id
                        AND acknowledgment.action = 'done' AND acknowledgment.actor = ask.requester
                  )
            ) THEN 0
            ELSE 1 END AS return_rank
            FROM ({sql}) AS ready"""
        after, cursor = "", ()
        if before is not None:
            priority_name, rank, event_id = before
            after = f" WHERE ({pickup_order}) > (?, ?, ?)"
            event_position = -event_id if rank == 1 and not legacy_ready_order else event_id
            cursor = (ledger.PRIORITIES.index(priority_name), rank, event_position)
        ordered = f"SELECT * FROM ({ranked}) AS ranked{after} ORDER BY {pickup_order}"
        bindings = (cutoff, at, *args, *cursor)
        if limit is None:
            return self.db.execute(ordered, bindings)
        return self.db.execute(ordered + " LIMIT ?", (*bindings, limit + 1)).fetchall()

    def waiting_rows(self, cursor, selector, limit, render):
        """Resolve aliases in batches and exclude redacted dependencies before counting matches."""
        folded = selector.removeprefix("@").casefold()
        rows, items = [], []
        while len(rows) <= limit and (batch := cursor.fetchmany(100)):
            recipients = profiles.visible_by_keys(self.db, [row["waiting_on"] for row in batch], self.base)
            targets = {selector}
            for key, profile in recipients.items():
                if any(folded == alias.casefold() for field in ("id", "name", "username")
                       if (alias := profile.get(field))):
                    targets.add(key)
            candidates = [row for row in batch if row["waiting_on"] in targets]
            if candidates:
                # A hidden blocker or deleted activity can clear the rendered target.
                for row, item in zip(candidates, render(candidates), strict=True):
                    if item["waiting_on"] in targets:
                        rows.append(row)
                        items.append(item)
        return rows, items

    def tasks(self, *, state=None, dri=None, waiting_on=None, before=None, limit=20, now=False,
              decided_by=None, search=None, priority_order=False, review_due=None, project=None, tag=None,
              managed_by=None, hide_requests=False, exclude_goals=False, github_url=None, include_knowledge=False,
              current_work=False, unfinished=False, summary_personal_owner=None, watching_viewer=None,
              exclude_exploration=False, decision_reminder_day=None, decision_deferred=False, wake_at=None,
              inbox_ready_at=None, stalled_before=None, ready_order_at=None, legacy_ready_order=False,
              exclude_recurring=False, include_last_activity=False, answer_projection=None, disclose_answers=True,
              states=(), completion_order=False, open_for_feedback=False, waiting_selector=None,
              include_activity_marks=False, recent_activity=False, dri_group=None, request_tag=None):
        if ready_order_at is not None:
            at = datetime.fromisoformat(ready_order_at)
            if at.tzinfo is None:
                raise ValueError("Ready ordering needs an instant with a UTC offset.")
            ready_order_at = at.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        scope, bindings = self.project_visibility(active_only=project is None or open_for_feedback)
        terms, args = [scope], list(bindings)
        projects.filter_dri_group(terms, args, dri_group, "tasks.project_prefix", "tasks.dri")
        if open_for_feedback:
            terms.append(tasks_feedback.OPEN_FOR_FEEDBACK if ledger.has_event_context(self.db) else "1 = 0")
        if inbox_ready_at is not None or wake_at is not None:
            terms.append(projects.cue_event_sql("tasks.project_prefix", "events.id"))
        if tag == DECISION_RECORD_TAG:
            terms.append(knowledge.active_sql(self.db, "tasks.id"))
        filter_search = None
        scalar_search = search is not None and tasks_storage.supports_scalar_functions(self.db)
        event_context = "events.context" if ledger.has_event_context(self.db) else "'{}'"
        display_state = ledger.display_state_sql(event_context)
        for column, value in (
            (display_state, state),
            ("tasks.dri", dri), ("events.waiting_on", waiting_on),
            ("tasks.project_prefix", project),
        ):
            if value is not None:
                terms.append(f"{column} = ?")
                args.append(value)
        if state == "human_review" and waiting_on is not None:
            # Narrow the candidate tickets before looking up the current event.
            # Keep the current state and recipient checks for superseded assignments.
            terms.append(REVIEW_CANDIDATES)
            args.append(waiting_on)
        if states:
            placeholders = ", ".join("?" for _ in states)
            terms.append(f"{display_state} IN ({placeholders})")
            args.extend(states)
        if self.hide_peer_requests(hide_requests):
            terms.append("NOT EXISTS (SELECT 1 FROM peer_asks WHERE peer_asks.task_id = tasks.id)")
        if current_work:
            terms.append(self.summary_current_work("tasks", "events.state", "tasks.dri"))
        if unfinished:
            terms.append("events.state <> 'done'")
        if watching_viewer:
            scope, bindings = self.watched_person_queue_scope(watching_viewer, project)
            terms.append(scope)
            args.extend(bindings)
            if current_work:
                terms.append(f"NOT {self.ticket_watch_sql('tasks')}")
                args.append(watching_viewer)
        elif ((current_work or unfinished) and dri and dri != summary_personal_owner
                and project in (None, projects.DEFAULT) and self.project_roster is not None):
            writer_roster = projects.writer_roster(self.db, self.project_roster)
            if dri not in projects.roster_owners(self.db, writer_roster):
                terms.append("tasks.project_prefix <> ?")
                args.append(projects.DEFAULT)
        if inbox_ready_at is not None:
            terms.append(INBOX_READY_CLAIM_FILTER)
            args.append(inbox_ready_at)
        if wake_at is not None:
            terms.extend((
                f"NOT EXISTS (SELECT 1 FROM worker_runs WHERE task_id = tasks.id AND ({RUNNING}))",
                """NOT EXISTS (SELECT 1 FROM cue_pauses
                    WHERE task_id = tasks.id AND owner = tasks.dri AND kind = 'goal' AND until_at > ?)""",
            ))
            args.append(wake_at)
            if state == "in_progress":
                terms.extend((
                    "events.waiting_on IS NULL",
                    f"NOT {self.paused_exploration_sql('tasks', dri, wake_at, args)}",
                    f"""NOT EXISTS (SELECT 1 FROM peer_asks
                        JOIN worker_runs ON worker_runs.id = peer_asks.review_run_id
                        WHERE peer_asks.task_id = tasks.id AND ({RUNNING}))""",
                    """NOT EXISTS (SELECT 1 FROM cue_pauses
                        WHERE task_id = tasks.id AND owner = tasks.dri AND kind = 'stalled' AND until_at > ?)""",
                    """NOT EXISTS (SELECT 1 FROM stalled_cue_acknowledgments
                        WHERE task_id = tasks.id AND owner = tasks.dri AND source_event_id = events.id)""",
                ))
                args.append(wake_at)
                if stalled_before is not None:
                    terms.append(f"{ledger.event_time_sql('events.at')} <= ?")
                    args.append(stalled_before.replace(tzinfo=None).isoformat(timespec="microseconds"))
        if exclude_goals:
            terms.append("NOT EXISTS (SELECT 1 FROM task_goals WHERE task_goals.task_id = tasks.id AND retired = 0)")
        if exclude_recurring:
            terms.append("""NOT EXISTS (
                SELECT 1 FROM recurring_review_tickets AS series
                JOIN recurring_definitions AS definition ON definition.id = series.definition_id
                WHERE series.task_id = tasks.id AND definition.state <> 'canceled'
            )""")
        if exclude_exploration:
            terms.append(f"NOT {self.active_exploration_sql('tasks')}")
        if managed_by is not None:
            terms.append(f"tasks.project_prefix IN ({projects.MANAGED_BY})")
            args.extend((managed_by, managed_by))
        if tag is not None:
            terms.append("tasks.id IN (SELECT task_id FROM task_tags WHERE tag = ?)")
            args.append(tag)
        if now:
            terms.append("tasks.dri <> ''")
            terms.append(
                "(events.state = 'in_progress' OR "
                f"(events.state = 'waiting' AND {tasks_storage.json_value('events.context', 'wait_kind')} = 'automation'))"
            )
        if decided_by is not None:
            terms.append("events.state = 'ready' AND events.action = 'decide' AND events.actor = ?")
            args.append(decided_by)
        if request_tag is not None:
            terms.append(request_tag_match(self.db, f"{tasks_storage.json_value('events.context', 'tags')}"))
            args.append(request_tag)
        if decision_reminder_day is not None:
            predicate = decision_deferred_sql("events.id")
            terms.append(predicate if decision_deferred else f"NOT {predicate}")
            args.extend(reminder_clock(decision_reminder_day))
        if review_due is not None:
            terms.extend((
                f"{tasks_storage.json_value('events.context', 'review_after')} <= ?",
                "NOT EXISTS (SELECT 1 FROM goal_review_times WHERE task_id = tasks.id)",
                "NOT EXISTS (SELECT 1 FROM board_settings WHERE key = ? || CAST(tasks.id AS TEXT))",
            ))
            args.extend((review_due, goal_cadence.INACTIVE_REVIEW))
        if github_url is not None:
            terms.append(GITHUB_SOURCE_MATCH)
            args.extend((github_url, github_url + "/"))
        if search is not None:
            needle = search.casefold()
            try:
                task_id = projects.resolve(self.db, search)
            except (ValueError, LookupError):
                task_id = None

            def matches(title, state, action, note, context, activity_visible):
                if needle in title.casefold():
                    return True
                if not activity_visible:
                    return False
                _, summary = ledger.current_summary({
                    "state": state, "current_action": action, "note": note, "context": context,
                })
                return needle in summary.casefold()

            def filter_search(row):
                return row["id"] == task_id or matches(
                    row["title"], row["state"], row["current_action"], row["note"], row["context"],
                    "activity_deleted" not in row.keys(),
                )
        order = "events.id DESC"
        if completion_order:
            order = f"{COMPLETION_ORDER} DESC, completion.id DESC"
            if before is not None:
                terms.append(f"({COMPLETION_ORDER}, completion.id) < (?, ?)")
                args.extend(before)
        elif priority_order and ready_order_at is None:
            rank = ledger.PRIORITY_ORDER_SQL
            order = f"{rank}, events.id"
            if before is not None:
                priority, event_id = before
                terms.append(f"({rank}, events.id) > (?, ?)")
                args.extend((ledger.PRIORITIES.index(priority), event_id))
        elif before is not None and not priority_order:
            terms.append("events.id < ?")
            args.append(before)
        snapshot = tasks_storage.read(self.db) if (
            (waiting_selector is not None or (scalar_search and answer_projection is not None)) and not self.db.in_transaction
        ) else nullcontext()
        with snapshot:
            if scalar_search and (answer_projection is None or not decision_edits.has_tracked_answers(self.db)):
                terms.append(tasks_storage.task_search_sql(
                    self.db, matches, event_context, activity_deletions.visible_sql(self.db),
                ))
                args.append(task_id)
                filter_search = None
            sql = ledger.current_tasks_sql(self.db, include_knowledge=include_knowledge, include_completion=completion_order)
            render = partial(
                self.task_rows, include_report_fields=dri is not None and state in WORK_STATES,
                include_last_activity=include_last_activity, answer_projection=answer_projection,
                disclose_answers=disclose_answers,
            )
            rendered = None
            if filter_search is None:
                where = " WHERE " + " AND ".join(terms) if terms else ""
                if waiting_selector is not None:
                    filtered = sql + where + " AND events.waiting_on IS NOT NULL"
                    if ready_order_at is not None:
                        source = closing(self.inbox_ready_rows(
                            filtered, args, before, None, ready_order_at, legacy_ready_order=legacy_ready_order,
                        ))
                    else:
                        source = tasks_storage.search_cursor(self.db, filtered + f" ORDER BY {order}", args)
                    with source as cursor:
                        rows, rendered = self.waiting_rows(cursor, waiting_selector, limit, render)
                elif ready_order_at is not None:
                    rows = self.inbox_ready_rows(
                        sql + where, args, before, limit, ready_order_at, legacy_ready_order=legacy_ready_order,
                    )
                else:
                    rows = self.db.execute(sql + where + f" ORDER BY {order} LIMIT ?", (*args, limit + 1)).fetchall()
            else:
                rows = self.search_rows(
                    terms, args, order, limit, priority_order, filter_search, base_sql=sql, stream_search=True,
                    answer_projection=answer_projection, completion_order=completion_order, mark_deleted_activity=True,
                )
            result = page(rows, limit, "event_id", render if rendered is None else lambda _: rendered[:limit])
        if open_for_feedback:
            # A reply can also be the current Ready handoff. Keep its contents on detail only.
            for item in result["items"]:
                if item["context"].pop("ticket_feedback", None) is not None:
                    item.pop("details", None)
        if priority_order and result["next_cursor"] is not None:
            last = rows[limit - 1]
            if ready_order_at is None:
                result["next_cursor"] = f"{last['priority']}:{last['event_id']}"
            else:
                result["next_cursor"] = (
                    f"ready1:{last['priority']}:{last['return_rank']}:{last['event_id']}:{ready_order_at}"
                )
        if include_activity_marks:
            self.attach_activity_marks(result["items"], recent=recent_activity)
        if completion_order and result["next_cursor"] is not None:
            last = rows[limit - 1]
            result["next_cursor"] = f"{last['completion_sort_at']}|{last['completion_id']}"
        return result

    def pull_brain(self, project, entry):
        """Use the stored content event for both revision and time, including same-second edits."""
        scope, bindings = self.project_visibility()
        filters = [maintained_record_scope(self.db), knowledge.active_sql(self.db, "tasks.id"), scope]
        args = [DECISION_RECORD_TAG, *bindings]
        if project is not None:
            filters.append("tasks.project_prefix = ?")
            args.append(project)
        if entry is not None:
            filters.append("tasks.id = ?")
            args.append(entry)
        detail = ", tasks.title, tasks.brief" if entry is not None else ""
        rows = self.db.execute(f"""
            SELECT tasks.id, tasks.project_prefix, tasks.project_number,
                   content.id AS version, content.at AS modified_at {detail}
            FROM tasks
            JOIN events ON events.id = (
                SELECT MAX(id) FROM events WHERE task_id = tasks.id AND {ledger.CURRENT_STATE_EVENT}
            )
            JOIN events AS content ON content.id = (
                SELECT MAX(id) FROM events WHERE task_id = tasks.id AND {knowledge.CONTENT_EVENT}
            )
            WHERE {" AND ".join(filters)}
            ORDER BY tasks.id
        """, args).fetchall()
        items = []
        for row in rows:
            item = {"key": projects.row_reference(row), "version": row["version"], "modified_at": row["modified_at"]}
            if entry is not None:
                item.update(title=row["title"], brief=row["brief"] or "")
            items.append(item)
        return {"items": items}

    def maintained_decision_rows(self, *, search=None, entry=None, source_ticket=None, before=None, limit,
                                 github_url=None, project=None, maintenance_dri=None,
                                 include_activity=False, updated_order=False, area=None, unfiled=False,
                                 include_before=False, stream_search=False, active_only=False,
                                 public_knowledge=False):
        scope, bindings = self.project_visibility()
        terms = [maintained_record_scope(self.db), scope]
        if active_only or maintenance_dri is not None or not (search or entry or source_ticket or github_url):
            terms.append(knowledge.active_sql(self.db, "tasks.id"))
        staged_activity = None
        activity_filter = history.public_knowledge_sql(self.db) if public_knowledge else None
        source_bindings = ()
        if include_activity:
            source_scope, source_bindings = self.project_visibility("source.project_prefix")
            if not public_knowledge:
                staged_activity = knowledge.unapplied_stage_activity(self.db, source_scope)
        args = [*(source_bindings if staged_activity else ()), DECISION_RECORD_TAG, *bindings]
        if project is not None:
            terms.append("tasks.project_prefix = ?")
            args.append(project)
        if area is not None or unfiled:
            placement = """SELECT 1 FROM knowledge_entries AS placement
                WHERE placement.task_id = tasks.id AND placement.project = tasks.project_prefix"""
            if area is not None:
                terms.append(f"EXISTS ({placement} AND placement.path = ?)")
                args.append(area)
            else:
                terms.append(f"NOT EXISTS ({placement})")
        if maintenance_dri is not None:
            terms.append("tasks.id IN (SELECT task_id FROM knowledge_maintenance_assignments WHERE dri = ?)")
            args.append(maintenance_dri)
        if before is not None:
            if updated_order:
                cursor = self.db.execute(f"""
                    SELECT {ledger.event_time_sql('events.at')} FROM events
                    JOIN tasks AS source ON source.id = events.task_id
                    WHERE events.id = ? AND {source_scope}
                """, (before, *source_bindings)).fetchone()
                if cursor is None:
                    return []
                terms.append(f"({ledger.event_time_sql('latest_activity.at')}, latest_activity.id) < (?, ?)")
                args.extend((cursor[0], before))
            else:
                terms.append("events.id <= ?" if include_before else "events.id < ?")
                args.append(before)
        if entry is not None:
            terms.append("tasks.id = ?")
            args.append(entry)
        if source_ticket is not None:
            if not watches.has_table(self.db, "task_references"):
                return []
            terms.append(f"""
                (EXISTS (
                    SELECT 1 FROM task_references AS reference
                    JOIN events AS source_event ON reference.url = ? || source_event.id || '-log'
                    WHERE reference.task_id = tasks.id AND source_event.task_id = ?
                ) OR EXISTS (
                    SELECT 1 FROM ({knowledge.stage_rows(self.db)}) AS stage
                    WHERE stage.entry_id = tasks.id AND stage.source_id = ?
                ))
            """)
            args.extend((f"{self.base}/#event-", source_ticket, source_ticket))
        if github_url is not None:
            terms.append(GITHUB_SOURCE_MATCH)
            args.extend((github_url, github_url + "/"))
        order = "activity_sort_at DESC, activity_id DESC" if updated_order else "events.id DESC"
        base = ledger.current_tasks_sql(
            self.db, include_knowledge=True, include_activity=include_activity, staged_activity=staged_activity,
            activity_filter=activity_filter,
            lookup_current=stream_search and tasks_storage.supports_streaming_search(self.db),
        )
        if search:
            needle = search.casefold()
            area_matches = {row["task_id"] for row in self.db.execute("SELECT task_id, path FROM knowledge_entries")
                            if needle in row["path"].casefold()}

            def matches(row):
                return (needle == projects.row_reference(row).casefold()
                        or needle in row["title"].casefold()
                        or needle in (row["brief"] or "").casefold()
                        or row["id"] in area_matches)

            return self.search_rows(terms, args, order, limit, False, matches,
                                    base_sql=base, updated_order=updated_order, stream_search=stream_search)
        where = " WHERE " + " AND ".join(terms)
        return self.db.execute(
            base + where + f" ORDER BY {order} LIMIT ?",
            (*args, limit + 1),
        ).fetchall()

    def maintained_decisions(self, *, actor, search=None, entry=None, source_ticket=None, before=None, limit,
                             project=None, maintenance_dri=None, updated_order=False, area=None, unfiled=False,
                             active_only=False, project_writer=None):
        def render(rows):
            numbers = [row["id"] for row in rows]
            assignments = knowledge.maintenance_assignments(self.db, numbers)
            archive_states = knowledge.archive_states(self.db, numbers)
            managed = {row["prefix"] for row in self.db.execute(projects.MANAGED_BY, (actor, actor))}
            writable = {project for project in {projects.row_project(row) for row in rows}
                        if project_writer is not None and project_writer(project)}
            items = []
            for row in rows:
                number = row["id"]
                state = archive_states.get(number)
                archived = bool(state["archived"]) if state else False
                assignment = assignments.get(number)
                item_project = projects.row_project(row)
                manager = item_project in managed
                writer = item_project in writable
                is_note = ledger.is_knowledge(row)
                owner = not is_note and row["dri"] == actor
                can_maintain = manager or owner or (assignment is not None and assignment["id"] == actor)
                can_apply = not archived and (can_maintain or writer)
                can_place = not archived and (manager or owner or writer)
                placement_advisory = (
                    knowledge.placement_advisory(self.db, row, actor, assignment)
                    if entry is not None and can_place else None
                )
                items.append({
                    "id": number, "key": projects.row_reference(row), "title": row["title"],
                    "project": item_project, "maintenance_dri": assignment,
                    "archived": archived, "archive_revision": state["event_id"] if state else 0,
                    "can_set_archive": can_maintain,
                    **({"stage_entry_revision": knowledge.entry_revision(self.db, row)}
                       if entry is not None and can_maintain and not archived else {}),
                    "can_add_activity": not archived and is_note and (manager or writer),
                    "can_apply_stage": can_apply,
                    "can_assign_maintenance_dri": not archived and (manager or writer),
                    "can_place": can_place,
                    **({"placement_advisory": placement_advisory} if placement_advisory else {}),
                    "can_reconcile": not archived and (manager or owner or writer),
                    "can_withdraw_stage": not archived and can_maintain,
                    "last_activity": {
                        "at": row["activity_at"], "id": row["activity_id"],
                        "label": ledger.event_label(row["activity_action"], json.loads(row["activity_context"])),
                    } if row["activity_at"] else None,
                    "summary": row["brief"], "sources": self.decision_sources(number),
                    **knowledge.metadata(self.db, number, principal=self.principal),
                })
            return items

        with tasks_storage.read(self.db):
            rows = self.maintained_decision_rows(
                search=search, entry=entry, source_ticket=source_ticket, before=before, limit=limit,
                project=project, maintenance_dri=maintenance_dri,
                include_activity=True, updated_order=updated_order, area=area, unfiled=unfiled, active_only=active_only,
            )
            return page(rows, limit, "activity_id" if updated_order else "event_id", render)

    def public_knowledge(self, *, search, entry, project, before, limit, area=None, unfiled=False,
                         source_ticket=None, updated_order=False):
        """Present shared Knowledge and stage history without viewer-owned actions."""
        def render(rows):
            items = []
            states = knowledge.archive_states(self.db, [row["id"] for row in rows])
            for row in rows:
                number = row["id"]
                state = states.get(number)
                meta = knowledge.metadata(self.db, number, principal=None, include_stages=include_detail)
                sources = []
                for source in self.decision_sources(number):
                    target = ledger.find_task(self.db, source["task_id"])
                    if target is not None and ledger.is_knowledge(target):
                        key = source["task_key"]
                        sources.append({"label": source["label"], "entry": key, "url": f"{self.base}/knowledge/{key}"})
                items.append({
                    "id": number, "key": projects.row_reference(row), "project": projects.row_project(row),
                    "title": row["title"], "summary": row["brief"], "sources": sources,
                    "archived": bool(state["archived"]) if state else False, **meta,
                })
                if entry is not None:
                    items[-1].update(
                        maintenance_dri=knowledge.maintenance_assignments(self.db, (number,)).get(number),
                        last_activity={
                            "at": row["activity_at"], "id": row["activity_id"],
                            "label": ledger.event_label(row["activity_action"], json.loads(row["activity_context"])),
                        } if row["activity_at"] else None,
                    )
            return items

        include_detail = entry is not None or source_ticket is not None
        with tasks_storage.read(self.db):
            rows = self.maintained_decision_rows(
                search=search, entry=entry, project=project, before=before, limit=limit,
                area=area, unfiled=unfiled, source_ticket=source_ticket, updated_order=updated_order,
                include_activity=updated_order or entry is not None, public_knowledge=True,
            )
            return page(rows, limit, "activity_id" if updated_order else "event_id", render)

    def search_with_decisions(self, *, before, limit, search=None, github_url=None, project=None, answer_projection=None):
        """Search ordinary T tickets and maintained decisions on the verified board."""
        filters = {"search": search, "github_url": github_url, "before": before}
        with tasks_storage.read(self.db):
            tickets = self.tasks(
                project=project or projects.DEFAULT, limit=limit + 1, **filters,
                answer_projection=answer_projection, disclose_answers=False,
            )["items"]
            records = self.maintained_decision_rows(limit=limit, project=project, **filters)
            mixed = {task["id"]: {
                "id": task["id"], "event_id": task["event_id"], "key": task["key"], "title": task["title"],
                "state": task.get("display_state", task["state"]),
            } for task in tickets}
            # Preserve the extra candidate row when an ordinary T ticket is also a decision.
            mixed.update({
                row["id"]: {
                    "id": row["id"], "event_id": row["event_id"], "key": projects.row_reference(row),
                    "title": row["title"], "state": row["display_state"],
                    **({"record_kind": "knowledge"} if ledger.is_knowledge(row) else {}),
                }
                for row in records
            })
            ordered = sorted(mixed.values(), key=lambda row: row["event_id"], reverse=True)
            decisions = {row["id"]: row for row in records}

            def render(rows):
                result = []
                for row in rows:
                    item = {key: row[key] for key in ("id", "key", "title", "state")}
                    if ledger.is_knowledge(row):
                        item["record_kind"] = "knowledge"
                    if row["id"] in decisions:
                        item["decision"] = {
                            "summary": decisions[row["id"]]["brief"],
                            "sources": self.decision_sources(row["id"]),
                            **knowledge.metadata(self.db, row["id"], principal=self.principal),
                        }
                    result.append(item)
                return result

            return page(ordered, limit, "event_id", render)

    def decision_sources(self, task_id):
        prefix = f"{self.base}/#event-"
        sources = []
        for _, label, url, _, _ in watches.task_source_links(self.db, task_id):
            if match := re.fullmatch(rf"{re.escape(prefix)}([1-9][0-9]{{0,18}})-log", url):
                event_id = int(match[1])
                if event_id > projects.MAX_ID:
                    continue
                event = self.db.execute(
                    "SELECT events.id, events.at, events.task_id, tasks.title AS task_title, tasks.project_prefix, "
                    + TASK_REFERENCE + " AS task_key FROM events JOIN tasks ON tasks.id = events.task_id "
                    "WHERE events.id = ?", (event_id,),
                ).fetchone()
                if event is not None and ring1.visible(self.db, event["project_prefix"], self.principal):
                    sources.append({
                        "label": label, "url": url, "unavailable": False,
                        "event_id": event["id"], "at": event["at"], "task_id": event["task_id"],
                        "task_key": event["task_key"], "task_title": event["task_title"],
                    })
        return sources

    def task_suggestions(self, search, *, project, kind=None, duplicates=False):
        needle = search.casefold()
        key = None if duplicates else SUGGESTION_KEY.fullmatch(search.upper())
        if key and project not in (None, key[1]):
            return []
        project = key[1] if key else project
        prefix = key[1] + "-" + (key[2].lstrip("0") or key[2]) if key else None
        words = SEARCH_WORDS.findall(needle)
        if duplicates:
            words = set(words)
        scope, bindings = self.project_visibility("current.project_prefix", active_only=duplicates)
        maintained = maintained_record_scope(self.db, task="current", state="current.display_state")
        where = f" WHERE {scope}" + (" AND project_prefix = ?" if project else "")
        if duplicates:
            where += " AND current.state <> 'done'"
        params = (DECISION_RECORD_TAG, *bindings, *((project,) if project else ()))
        current = ledger.current_tasks_sql(self.db, include_knowledge=kind is not None)
        query = (f"SELECT id, title, project_prefix, project_number, event_id, CASE WHEN {maintained} "
                 f"THEN 'knowledge' ELSE 'ticket' END AS suggestion_type FROM ({current}) AS current{where}")
        if kind is None:
            result_scope = "suggestion_type = 'ticket'"
        else:
            active = knowledge.active_sql(self.db, "suggestions.id")
            if kind == "knowledge":
                result_scope = f"suggestion_type = 'knowledge' AND {active}"
            else:
                result_scope = f"suggestion_type = 'ticket' OR {active}"

        def matches():
            for row in self.db.execute(f"SELECT * FROM ({query}) AS suggestions WHERE {result_scope}", params):
                reference = projects.row_reference(row)
                if prefix is not None:
                    rank = 0 if reference == prefix else 1 if reference.startswith(prefix) else None
                elif duplicates:
                    rank = duplicate_title_rank(needle, words, row["title"].casefold())
                else:
                    title = row["title"].casefold()
                    rank = 1 if kind is not None and title == needle else title_suggestion_rank(needle, words, title)
                if rank is not None:
                    result = {"id": row["id"], "key": reference, "title": row["title"]}
                    if kind is not None:
                        result["type"] = row["suggestion_type"]
                    yield rank, -row["event_id"], result

        return [row for _, _, row in nsmallest(5 if duplicates else 6, matches(), key=lambda match: match[:2])]

    def search_rows(self, terms, args, order, limit, priority_order, matches, *,
                    include_knowledge=False, base_sql=None, updated_order=False, answer_projection=None,
                    completion_order=False, stream_search=False, mark_deleted_activity=False):
        rows = []
        cursor, bindings = [], ()
        batch_size = max(100, limit + 1)
        snapshot = nullcontext() if self.db.in_transaction else tasks_storage.read(self.db)

        def append_matches(batch):
            if answer_projection is not None:
                batch = answer_projection.tasks(batch, disclose=False)
            if mark_deleted_activity:
                deleted = activity_deletions.deleted_ids(self.db, [row["event_id"] for row in batch])
                if deleted:
                    batch = [{**dict(row), "activity_deleted": True} if row["event_id"] in deleted else row for row in batch]
            rows.extend(row for row in batch if matches(row))

        with snapshot:
            stream_search = stream_search and tasks_storage.supports_streaming_search(self.db)
            base = base_sql or ledger.current_tasks_sql(
                self.db, include_knowledge=include_knowledge, lookup_current=stream_search,
            )
            if stream_search:
                where = " WHERE " + " AND ".join(terms)
                # Keep one ordered plan across sparse pages instead of rebuilding
                # and sorting the latest state for every task at each batch.
                with tasks_storage.search_cursor(self.db, base + where + f" ORDER BY {order}", args) as stream:
                    while len(rows) <= limit and (batch := stream.fetchmany(batch_size)):
                        append_matches(batch)
                return rows[:limit + 1]
            while len(rows) <= limit:
                conditions = terms + cursor
                where = " WHERE " + " AND ".join(conditions) if conditions else ""
                batch = self.db.execute(base + where + f" ORDER BY {order} LIMIT ?",
                                        (*args, *bindings, batch_size)).fetchall()
                append_matches(batch)
                if len(batch) < batch_size:
                    break
                last = batch[-1]
                if priority_order:
                    cursor = [f"({ledger.PRIORITY_ORDER_SQL}, events.id) > (?, ?)"]
                    bindings = (ledger.PRIORITIES.index(last["priority"]), last["event_id"])
                elif updated_order:
                    cursor = [f"({ledger.event_time_sql('latest_activity.at')}, latest_activity.id) < (?, ?)"]
                    bindings = (last["activity_sort_at"], last["activity_id"])
                elif completion_order:
                    cursor = [f"({COMPLETION_ORDER}, completion.id) < (?, ?)"]
                    bindings = (last["completion_sort_at"], last["completion_id"])
                else:
                    cursor, bindings = ["events.id < ?"], (last["event_id"],)
        return rows[:limit + 1]

    def overview(self, *, now_before, decisions_before, limit, recipient, project=projects.DEFAULT):
        visible, bindings = self.project_visibility(active_only=project is None)
        project_term = visible
        if project is not None:
            project_term = f"({visible}) AND tasks.project_prefix = ?"
            bindings = (*bindings, project)
        counts = dict.fromkeys(ledger.STATES, 0)
        counts.update(self.db.execute(
            "SELECT display_state, COUNT(*) FROM (" + ledger.current_tasks_sql(self.db) +
            f" WHERE {project_term}) GROUP BY display_state", bindings,
        ))
        owners = [row[0] for row in self.db.execute(
            f"SELECT DISTINCT dri FROM tasks WHERE {project_term} AND dri <> '' "
            f"AND {ledger.work_records_sql(self.db)} ORDER BY dri LIMIT 256", bindings,
        )]
        return {
            "counts": counts,
            "now": self.tasks(now=True, before=now_before, limit=limit, project=project),
            "decisions": self.tasks(
                state="human_review", waiting_on=recipient, before=decisions_before, limit=limit, project=project,
            ),
            "owners": owners,
            "owner_profiles": profiles.visible_by_keys(self.db, owners, self.base),
            **projects.project_features(project),
        }

    def activity_source_visibility(self, sources):
        from tasks_knowledge_relationships import source_key

        # Only explicit references can establish an Activity source. Pasted evidence cannot.
        events = {source.url: key for source in sources if source.reference
                  and isinstance(key := source_key(source.url, self.base), int)}
        if not events:
            return {}
        terms, args = self.activity_visibility()
        terms.append(activity_deletions.visible_sql(self.db))
        marks = ", ".join("?" for _ in events)
        visible = {row[0] for row in self.db.execute(
            f"SELECT events.id FROM events JOIN tasks ON tasks.id = events.task_id "
            f"WHERE events.id IN ({marks}) AND {' AND '.join(terms)}", (*events.values(), *args),
        )}
        return {url: key in visible for url, key in events.items()}

    def detail(self, number, *, project_extensions=None, owner=None, answer_projection=None, worker_viewer=None,
               link_editor=False):
        row = ledger.get_task(self.db, number)
        link_revision = ledger.link_removal_revision(self.db, number) if link_editor else None
        excluded = ledger.link_exclusions(self.db, number)
        steps = [dict(step) for step in ledger.checklist_rows(self.db, number)]
        attribution = ("started_by", "completed_by", "resolved_by")
        actors = profiles.visible_by_keys(
            self.db, [step[field] for step in steps for field in attribution if step[field]], self.base,
        )
        for step in steps:
            for field in attribution:
                if actor := actors.get(step[field]):
                    step[field + "_name"] = actor.get("name") or actor.get("username")
        # Older state events can still contribute links after pickup.
        history = list(ledger.activity(self.db, number))
        if answer_projection is not None:
            row = answer_projection.task(row)
            history = answer_projection.events(history, disclose=False)
        inline_related, source_links = ledger.task_links(self.db, row, steps, self.base + "/", history,
                                                         principal=self.principal, excluded=excluded)
        related = ledger.listed_related(inline_related, excluded)
        if link_editor:
            related = [
                {**item, "removal_key": ledger.link_removal_key(number, link_revision, "related", item)}
                for item in related
            ]
        sources = []
        github = {}
        extensions = (project_extensions or {}).get(projects.row_project(row), {})
        if extensions.get("github-status"):
            from tasks_extensions import source_states

            github = source_states(self.db, number)
        activity_sources = self.activity_source_visibility(source_links)
        for source in source_links:
            url = source.url
            if activity_sources.get(url) is False:
                continue
            link, = self.links([(source.label, url)], allow_slack=True)
            if link["url"] and urlsplit(url).scheme in source_icons.REFERENCE_SCHEMES:
                link["icon"] = source_icons.resolve(
                    url, source.icon, self.source_icon_rules, taskboard=self.taskboard_source_prefix,
                )
            if (source.source_id is not None and urlsplit(url).scheme in ("https", "http")) or url in activity_sources:
                link["event_source"] = True
            if source.generated:
                link["generated"] = True
            if url in github:
                link["github"] = github[url]
            if link_editor:
                link["row_key"] = ledger.source_row_key(source)
                if blocker := ledger.source_removal_blocker(row, source):
                    link["removal_blocker"] = blocker
                else:
                    link["removal_key"] = ledger.link_removal_key(number, link_revision, "source", source)
            sources.append(link)
        runs = [dict(run) for run in self.db.execute(
            f"""
            SELECT id, worker, role, status, effort, handle, report, result, disposition, brief,
                   assigned_at, started_at, reported_at, finalized_at, {WORKER_STATE} AS execution_state,
                   planned_model, planned_runtime, model, runtime,
                   CASE WHEN ? IN (?, worker) THEN session_id END AS session_id,
                   CASE WHEN ? IN (?, worker) THEN session_url END AS session_url,
                   (SELECT at FROM events WHERE id = ({workers.LATEST_WAKE_CHECK})) AS worker_check_at
            FROM worker_runs WHERE task_id = ?
            ORDER BY {WORKER_ORDER}, id DESC
            """, (worker_viewer, row["dri"], worker_viewer, row["dri"], number),
        )]
        identities = profiles.visible_by_keys(self.db, [run["worker"] for run in runs], self.base)
        deleted_history = activity_deletions.deleted_ids(self.db, (event["id"] for event in history)) if runs else ()
        for run in runs:
            if deleted_history:
                for field, event in (
                    ("report", workers.report_activity(run, history)) if run["report"] else ("report", None),
                    ("disposition", workers.disposition_activity(run, history, row["dri"]))
                    if run["disposition"] else ("disposition", None),
                ):
                    if event is not None and event["id"] in deleted_history:
                        run[field] = None
            run["worker_profile"] = identities.get(run["worker"])
            timestamps = (run.pop("worker_check_at"), run["assigned_at"], run["started_at"],
                          run["reported_at"], run["finalized_at"])
            run["last_activity_at"] = max((at for at in timestamps if at), default=None)
            if worker_viewer is None or worker_viewer not in (row["dri"], run["worker"]):
                run.pop("session_id")
                run.pop("session_url")
        task = {**self.task_rows([row])[0], "record_kind": row["record_kind"], "eta": row["eta"]}
        context = task["context"]
        reminder = None
        if instant := context.get("defer_until"):
            reminder = {"kind": "exact", "at": instant}
        elif day := context.get("review_after"):
            reminder = {"kind": "date", "date": day}
        task["reminder"] = reminder
        if owner and owner == task["dri"] and (peer := task.get("peer_request")):
            peer["review_run_id"] = peer_asks.find(self.db, number)["review_run_id"]
        result = {
            "task": task,
            "brief": row["brief"],
            "checklist": steps,
            "related_tasks": related,
            "sources": sources,
            "goal": goals.ticket_details(self.db, row, principal=self.principal),
            "workers": runs,
            "last_activity": self.last_activity(task_id=number),
        }
        if len(related) != len(inline_related):
            result["inline_related_tasks"] = inline_related
        if owner is not None:
            if (goal := result["goal"]) and row["state"] != "done":
                schedule_id = (goals.read_ticket_work_setup(self.db, number) or {}).get("review_schedule_id")
                goal["schedule_editable"] = schedule_id is None and owner == row["dri"]
                if schedule_id is None:
                    active_time, inactive_time = goal_cadence.schedule_times(self.db, number)
                    goal["review_schedule"] = goal_cadence.ticket_schedule(self.db, row, active_time, inactive_time)
                    if active_time is not None:
                        goal["review_time"] = active_time
                    supersedes_date = active_time is not None or inactive_time is not None
                else:
                    goal["review_schedule"] = goal_outcomes.work_setup_review_summary(
                        self.db, number, schedule_id,
                    )
                    supersedes_date = True
                if supersedes_date:
                    goal["date_reminder_superseded"] = True
                    if reminder and reminder["kind"] == "date":
                        task["reminder"] = None
                        task["context"] = {key: value for key, value in context.items() if key != "review_after"}
            if ledger.can_enable_recurrence(self.db, row, owner):
                result["can_enable_recurrence"] = True
            if recurrence := self.ticket_recurrence(number, projects.row_project(row), owner):
                result["recurrence"] = recurrence
        if owner is not None and (history := self.recurring_runs(number, owner)) is not None:
            result["recurring_runs"] = history
        return result

    def attach_report_updates(self, entries, project, hide_requests):
        """Summarize only the current page, without loading post bodies or Activity rows."""
        owners = [item["owner"] for item in entries if item.get("owner")]
        if not owners:
            return
        marks = ", ".join("?" for _ in owners)
        terms, args = self.activity_visibility()
        terms.append(activity_deletions.visible_sql(self.db))
        if project is not None:
            terms.append("tasks.project_prefix = ?")
            args.append(project)
        else:
            terms.append(projects.active_sql("tasks.project_prefix"))
        if self.hide_peer_requests(hide_requests):
            terms.append("NOT EXISTS (SELECT 1 FROM peer_asks WHERE peer_asks.task_id = tasks.id)")
        now = datetime.fromisoformat(ledger.timestamp()).replace(tzinfo=None)
        since = (now - timedelta(hours=24)).isoformat()
        # Keep the range indexable. A historical import is not new work by the actor.
        counts = dict(self.db.execute(f"""
            SELECT events.actor, COUNT(*) FROM events CROSS JOIN tasks
            WHERE tasks.id = events.task_id AND events.at >= ? AND events.at < ? AND NOT events.backfill
              AND events.actor IN ({marks}) AND {" AND ".join(terms)}
            GROUP BY events.actor
        """, (since, (now + timedelta(seconds=1)).isoformat(), *owners, *args)))
        for item in entries:
            if item.get("owner"):
                item["activity_count_24h"] = counts.get(item["owner"], 0)

        agents = [item["owner"] for item in entries if (item.get("profile") or {}).get("kind") == "agent"
                  and item.get("owner") and not item["owner"].startswith("watcher:")]
        if not agents or not tasks_storage.has_table(self.db, "dri_postboards"):
            return
        scope, bindings = self.project_visibility("post.project", active_only=project is None)
        membership = ring1.principal_column_visibility(self.db, "post.project", "post.dri")
        marks = ", ".join("?" for _ in agents)
        published = self.db.execute(f"""
            SELECT post.dri, post.project FROM dri_postboards AS post
            JOIN board_principals AS person ON person.ledger_key = post.dri AND person.kind = 'agent'
            JOIN dri_postboard_revisions AS revision ON revision.project = post.project AND revision.dri = post.dri
              AND revision.revision_id = (SELECT MAX(r.revision_id) FROM dri_postboard_revisions AS r
                                          WHERE r.project = post.project AND r.dri = post.dri)
            WHERE post.dri IN ({marks}) AND {scope} AND {membership}
              {"AND post.project = ?" if project else ""}
              AND EXISTS (SELECT 1 FROM ({self.assignee_project_sql("post.dri")}) AS related
                          WHERE related.project_prefix = post.project)
            ORDER BY revision.updated_at DESC, post.project
        """, (*agents, *bindings, *((project,) if project else ())))
        latest = {}
        for row in published:
            latest.setdefault(row["dri"], row["project"])
        for item in entries:
            if item.get("owner") in latest:
                item["postboard_project"] = latest[item["owner"]]

    def report_last_activity(self, owners, project):
        if not owners:
            return {}
        visibility, bindings = self.project_visibility()
        marks = ", ".join("?" for _ in owners)
        rows = self.db.execute(
            f"""
            SELECT latest.dri, events.id, events.at
            FROM (
                SELECT tasks.dri, MAX((
                    SELECT e.id FROM events e
                    WHERE e.task_id = tasks.id AND NOT e.backfill
                    ORDER BY e.id DESC LIMIT 1
                )) AS event_id
                FROM tasks
                WHERE tasks.project_prefix = ? AND tasks.dri IN ({marks})
                  AND {ledger.work_records_sql(self.db)} AND {visibility}
                GROUP BY tasks.dri
            ) AS latest JOIN events ON events.id = latest.event_id
            """, (project, *owners, *bindings),
        ).fetchall()
        return {row["dri"]: {"id": row["id"], "at": row["at"]} for row in rows}

    def last_activity(self, *, owner=None, task_id=None, project=None, candidate_id=None):
        column, value = ("tasks.dri", owner) if owner is not None else ("events.task_id", task_id)
        scope = ledger.work_records_sql(self.db) if owner is not None else "TRUE"
        visibility, bindings = self.project_visibility()
        selection = f"""
            SELECT events.id, events.at
            FROM tasks JOIN events ON events.task_id = tasks.id
            WHERE {column} = ? AND (? IS NULL OR tasks.project_prefix = ?) AND {scope} AND {visibility}
              AND NOT events.backfill
        """
        args = (value, project, project, *bindings)
        if candidate_id is not None:
            # In this read snapshot a matching event proves the winner cannot be older.
            # Check the full activity scope since current state can include backfills.
            bounded = (*args, candidate_id)
            if self.db.execute(selection + " AND events.id = ?", bounded).fetchone():
                selection += " AND events.id >= ?"
                args = bounded
        event = self.db.execute(selection + " ORDER BY events.id DESC LIMIT 1", args).fetchone()
        return dict(event) if event else None

    def decision_receipt(self, number, request_id, recipient, *, answer_projection=None,
                         editable_answers=False, answer_history=None):
        if recipient is None:
            recipient_scope = (
                activity_deletions.visible_sql(self.db, "original.id")
                + f" AND {tasks_storage.json_value('original.context', 'human_wait')} IS NULL"
            )
            recipient_args = ()
        else:
            recipient_scope = "(original.waiting_on = ? OR answer.actor = ?)"
            recipient_args = (recipient, recipient)
        answer = self.db.execute(
            f"""
            SELECT answer.id AS event_id, answer.at, answer.note,
                   {tasks_storage.json_value('answer.context', 'choice')} AS choice, answer.actor AS actual_resolver,
                   {tasks_storage.json_value('answer.context', 'routed_to')} AS resolved_route,
                   {tasks_storage.json_value('original.context', 'selection_mode')} AS selection_mode,
                   answer.context AS answer_context
            FROM events AS original
            LEFT JOIN events AS answer
              ON answer.task_id = original.task_id
             AND (answer.actor = original.waiting_on OR {tasks_storage.json_value('answer.context', 'routed_to')} = original.waiting_on)
             AND answer.id > original.id AND answer.action = 'decide'
             AND {tasks_storage.json_value('answer.context', 'request_event_id')} = original.id
            WHERE original.task_id = ? AND original.id = ? AND {recipient_scope}
              AND original.action IN ('assign-human', 'redirect-decision')
            ORDER BY answer.id LIMIT 1
            """,
            (number, request_id, *recipient_args),
        ).fetchone()
        if answer is None:
            return None
        mode = {"selection_mode": "multiple"} if answer["selection_mode"] == "multiple" else {}
        if answer["event_id"] is not None:
            deleted = activity_deletions.contains(self.db, answer["event_id"])
            receipt = dict(answer)
            resolver = receipt.pop("actual_resolver")
            receipt.pop("selection_mode")
            context = json.loads(receipt.pop("answer_context"))
            if route := receipt.pop("resolved_route"):
                receipt.update(resolved_by=resolver, routed_to=route)
            result = {"status": "answered", "answer": receipt, **mode}
            if answer_projection is not None:
                version = answer_projection.answers({answer["event_id"]}, disclose=not deleted).get(answer["event_id"])
                if version is not None:
                    context = ledger.event_context(version)
                    receipt.update(
                        note=version["note"], choice=context.get("choice"), details=context.get("activity_details"),
                        other=bool(context.get("other_answer")),
                    )
                    if recipient is not None:
                        receipt.update(
                            generation=version["generation"],
                            can_edit=editable_answers and resolver == recipient and decision_edits.can_edit_answer(self.db, version),
                        )
                    if answer_history is not None and resolver == recipient:
                        result["history"] = decision_edits.answer_history(self.db, version, **answer_history)
                        question = result["history"]["question"]
                        if not route and question["note"]:
                            capacity.correct_prompts(self.db, "decision", [question], "event_id", "note")
            if deleted:
                receipt.update(note="", choice=None, details=None, other=False, can_edit=False)
            elif "selected_choices" in context:
                receipt["selected_choices"] = context["selected_choices"]
            return result
        current = ledger.find_task(self.db, number)
        active = current is not None and current["event_id"] == request_id and current["state"] == "human_review"
        return {"status": "open" if active else "closed", "answer": None, **mode}

    def deleted_decision_activity(self, rows):
        return activity_deletions.deleted_ids(self.db, (
            event_id for row in rows if row["kind"] in ("decision", "decision_review")
            for event_id in (row["request_id"], row["answer_id"]) if event_id is not None
        ))

    def ask_history(self, recipient, *, project, before, limit, answer_projection=None):
        visibility, bindings = self.project_visibility()
        cursor_filter = "WHERE (at, kind, request_id) < (?, ?, ?)" if before else ""
        rows = self.db.execute(
            f"""
            WITH visible_tasks AS (
                SELECT id, title, project_prefix, project_number FROM tasks
                WHERE (? IS NULL OR project_prefix = ?) AND {visibility}
            ), history AS (
                SELECT answer.at, 'decision' AS kind, original.id AS request_id,
                       task.id, task.title, task.project_prefix, task.project_number,
                       original.note AS question, answer.note AS outcome,
                       {tasks_storage.json_value('answer.context', 'choice')} AS choice, answer.id AS answer_id,
                       {tasks_storage.json_value('original.context', 'selection_mode')} AS selection_mode,
                       answer.context AS answer_context
                FROM visible_tasks AS task
                JOIN events AS original ON original.task_id = task.id
                JOIN events AS answer
                  ON answer.task_id = original.task_id
                 AND (answer.actor = original.waiting_on
                      OR {tasks_storage.json_value('answer.context', 'routed_to')} = original.waiting_on)
                 AND answer.id > original.id AND answer.action = 'decide'
                 AND {tasks_storage.json_value('answer.context', 'request_event_id')} = original.id
                WHERE original.waiting_on = ?
                  AND original.action IN ('assign-human', 'redirect-decision')
                UNION ALL
                SELECT COALESCE(request.handled_at, request.canceled_at), 'attention', request.id,
                       task.id, task.title, task.project_prefix, task.project_number,
                       request.reason,
                       CASE WHEN request.canceled_at IS NOT NULL THEN 'Canceled' ELSE COALESCE(request.answer, 'Handled') END,
                       {tasks_storage.json_value('request.question', 'choice')}, NULL,
                       {tasks_storage.json_value('request.question', 'selection_mode')}, request.question
                FROM visible_tasks AS task
                JOIN attention_requests AS request ON request.task_id = task.id
                WHERE request.recipient = ? AND (request.handled_at IS NOT NULL OR request.canceled_at IS NOT NULL)
            )
            SELECT * FROM history {cursor_filter}
            ORDER BY at DESC, kind DESC, request_id DESC LIMIT ?
            """, (project, project, *bindings, recipient, recipient, *(before or ()), limit + 1),
        ).fetchall()
        visible = rows[:limit]
        deleted = self.deleted_decision_activity(visible)
        versions = {} if answer_projection is None else answer_projection.answers({
            row["answer_id"] for row in visible if row["answer_id"] is not None and row["answer_id"] not in deleted
        })
        items = []
        for row in visible:
            reference = projects.row_reference(row)
            parameter = "decision-request" if row["kind"] == "decision" else "attention-request"
            item = {
                "kind": row["kind"], "request_id": row["request_id"],
                "ticket": reference, "title": row["title"], "question": row["question"],
                "outcome": row["outcome"], "choice": row["choice"], "at": row["at"],
                "source": f"#task-{projects.anchor(row)}?{parameter}={row['request_id']}",
            }
            if row["kind"] in ("decision", "decision_review") and row["request_id"] in deleted:
                item["question"] = ""
            context = json.loads(row["answer_context"]) if row["answer_context"] is not None else {}
            if version := versions.get(row["answer_id"]):
                context = ledger.event_context(version)
                item.update(outcome=version["note"], choice=context.get("choice"))
            if row["selection_mode"] == "multiple":
                item["selection_mode"] = "multiple"
            if row["answer_id"] in deleted:
                item.update(outcome="", choice=None)
            else:
                if row["answer_id"] is not None:
                    item.update(answer_event_id=row["answer_id"], answer_url=f"{self.base}/#event-{row['answer_id']}-log")
                if "selected_choices" in context:
                    item["selected_choices"] = context["selected_choices"]
            items.append(item)
        capacity.correct_history(self.db, items)
        next_cursor = None
        if len(rows) > limit:
            last = rows[limit - 1]
            next_cursor = json.dumps([last["at"], last["kind"], last["request_id"]])
        return {"items": items, "next_cursor": next_cursor}

    def work_event_kinds(self, rows):
        logs = {row["id"]: row for row in rows if row["action"] == "log"}
        if not logs:
            return {}
        marks = ", ".join("?" for _ in logs)
        events = {}
        for row in self.db.execute(
            f"""
            SELECT review_event_id, status_event_id, status
            FROM merge_candidates
            WHERE review_event_id IN ({marks}) OR status_event_id IN ({marks})
            """,
            (*logs, *logs),
        ):
            if row["review_event_id"] is not None:
                events[row["review_event_id"]] = "merge-review"
            if row["status"] == "merged":
                events[row["status_event_id"]] = "local-merge"
        receipt_ids = {f"{self.base}/#event-{event_id}-log": event_id for event_id in logs}
        for receipt in self.db.execute(
            f"""
            SELECT release_events.*, release_batches.release_id, release_batches.candidate
            FROM release_events
            JOIN release_batches ON release_batches.id = release_events.batch_id
            WHERE receipt_url IN ({marks})
            AND status IN ('released', 'fix_forward', 'rolled_back', 'rollback_failed', 'rejected')
            """,
            tuple(receipt_ids),
        ):
            event_id = receipt_ids[receipt["receipt_url"]]
            event = logs[event_id]
            if event["task_id"] != releases.activity_task(self.db, receipt):
                continue
            details = ledger.event_context(event).get("activity_details")
            if releases.matches_activity_outcome(details, event["task_key"], receipt):
                events[event_id] = "release-" + receipt["status"]
        return events

    def team_answer_details(self, contexts):
        # An event moves with its ticket, but a Team ask stays scoped to its original project.
        ids = [context["team_ask_id"] for context in contexts if "team_ask_id" in context]
        if not ids or self.local_links or (self.principal is None and not self.public_reader):
            return {}
        visible, bindings = self.project_visibility()
        rows = self.db.execute(f"""
            SELECT ask.id, ask.task_id, ask.reason, ask.answer, ask.question
            FROM attention_requests AS ask JOIN tasks ON tasks.id = ask.task_id
            WHERE ask.id IN ({", ".join("?" for _ in ids)}) AND ask.answer IS NOT NULL
              AND {team_ask_scope("ask", "tasks.project_prefix")} AND {visible}
        """, (*ids, *bindings))
        details = {}
        for row in rows:
            question = json.loads(row["question"])
            selected = ", ".join(question.get("selected_choices") or []) or question.get("choice")
            answer = row["answer"]
            if selected and selected != answer:
                answer = f"{selected}\n\n{answer}"
            details[row["task_id"], row["id"]] = f"**Question**\n\n{row['reason']}\n\n**Answer**\n\n{answer}"
        return details

    def event_rows(self, rows, *, answer_projection=None, disclose_answers=True, show_deletion_marker=True):
        if answer_projection is not None:
            rows = answer_projection.events(rows, disclose=disclose_answers)
        deleted = activity_deletions.deleted_ids(self.db, (row["id"] for row in rows))
        work_kinds = self.work_event_kinds([row for row in rows if row["id"] not in deleted])
        keys = [row["actor"] for row in rows] + [row["waiting_on"] for row in rows if row["waiting_on"]]
        visible = [ledger.activity_event(row) for row in rows]
        contexts = [ledger.event_context(row) for row in visible]
        team_answers = self.team_answer_details(contexts) if disclose_answers else {}
        owner_keys = ("previous_dri", "next_dri")
        keys.extend(context[key] for context in contexts for key in owner_keys
                    if isinstance(context.get(key), str) and context[key])
        people = profiles.visible_by_keys(self.db, keys, self.base)
        resolve_references = ledger.task_reference_resolver(self.db, self.base + "/", principal=self.principal)
        events = []
        wait_targets = {}
        for stored, row, context in zip(rows, visible, contexts, strict=True):
            if stored["id"] in deleted:
                event = activity_deletions.marker(stored)
                if not show_deletion_marker:
                    event.update(action=stored["action"], label="Activity", note="")
                events.append(event)
                continue
            if self.principal is None:
                context.get("audit", {}).get("rollout", {}).pop("stages", None)
            if handoff := context.pop("review_handoff", None):
                context["review_action"] = handoff["request"]["action"]
            details = context.pop("activity_details", None)
            if request_id := context.pop("team_ask_id", None):
                details = team_answers.get((row["task_id"], request_id))
            if row["id"] in work_kinds:
                context["work_kind"] = work_kinds[row["id"]]
            actor_profile = people.get(row["actor"]) if row["actor"] == stored["actor"] else None
            links = self.links(json.loads(row["links"]), event_id=row["id"])
            waiting_on = row["waiting_on"]
            trigger = ticket_wait_trigger(context) if row["action"] == "wait" else None
            if trigger:
                target = context.get("ticket_change_wait", {}).get("source_id") or context.get("blocked_by")
                if target not in wait_targets:
                    wait_targets[target] = self.visible_dependency_ticket(target)
                if source := wait_targets[target]:
                    trigger["source"] = {"id": source["id"], "key": projects.row_reference(source)}
                else:
                    waiting_on = None
                    context = without_wait_target(context)
                    trigger = {"kind": "unavailable"}
            event = {
                **{key: row[key] for key in (
                    "id", "task_id", "task_key", "task_title", "at", "actor", "action", "state", "note",
                )},
                "waiting_on": waiting_on,
                "label": ledger.event_label(row["action"], context),
                "context": context,
                "links": links,
                "actor_profile": actor_profile,
                "waiting_profile": people.get(waiting_on),
                **({"wait_trigger": trigger} if trigger else {}),
                **{f"{key}_profile": people.get(context.get(key)) for key in owner_keys if key in context},
                "related_tasks": resolve_references(
                    row["task_id"], (row["note"], details, *(link["url"] for link in links)),
                ),
            }
            if "backfill" in row.keys() and row["backfill"]:
                event["at"] = row["occurred_at"]
                if not row["state"]:
                    event.pop("state")
                if self.principal is not None:
                    event.update(backfill=True, written_at=row["at"], source=json.loads(row["backfill_source"]))
            if details is not None:
                event.update(headline=row["note"], details=details or None)
            events.append(event)
        return events

    def outcome_day_sql(self, time_zone):
        return tasks_storage.outcome_day_sql(self.db, time_zone)

    def outcome_rows(self, rows, *, answer_projection):
        outcomes = self.event_rows(rows, answer_projection=answer_projection)
        completions = {event["id"]: event for event in outcomes if event["action"] == "done"}
        if not completions or not watches.has_table(self.db, "peer_asks"):
            return outcomes

        # Keep the acknowledgment as the outcome's identity and time. Fetch
        # only the responses for the visible page so the calendar and cursors
        # continue to use the same events as the ordinary Done and Decision rows.
        response_scope, response_args = self.project_visibility()
        source_scope, source_args = self.project_visibility("source.project_prefix")
        placeholders = ", ".join("?" for _ in completions)
        responses = self.db.execute(
            f"""
            SELECT events.*, tasks.title AS task_title, {TASK_REFERENCE} AS task_key,
                   acknowledgment.id AS acknowledgment_id, source.title AS source_title,
                   source.project_prefix || '-' || COALESCE(source.project_number, source.id) AS source_key
            FROM events AS acknowledgment
            JOIN peer_asks AS ask ON ask.task_id = acknowledgment.task_id
            JOIN events ON events.id = COALESCE(
                CAST({tasks_storage.json_value('acknowledgment.context', 'peer_correction.response_event')} AS BIGINT),
                ask.result_event_id
            ) AND events.task_id IN (ask.task_id, ask.source_task_id)
              AND events.id < acknowledgment.id AND events.actor = ask.recipient
            JOIN tasks ON tasks.id = events.task_id
            LEFT JOIN tasks AS source ON source.id = ask.source_task_id AND {source_scope}
            WHERE acknowledgment.id IN ({placeholders}) AND {response_scope}
              AND acknowledgment.id = COALESCE({peer_asks.review_ack_sql('ask')}, acknowledgment.id)
            """, (*source_args, *completions, *response_args),
        ).fetchall()
        results = self.event_rows(responses, answer_projection=answer_projection, show_deletion_marker=False)
        for row, result in zip(responses, results, strict=True):
            detail = {"result": result}
            if key := row["source_key"]:
                detail["source_ticket"] = {
                    "key": key, "title": row["source_title"], "url": f"{self.base}/tickets/{key}",
                }
            completions[row["acknowledgment_id"]]["peer_request_outcome"] = detail
        return outcomes

    def attach_activity_marks(self, items, *, recent=False):
        """Keep the three-mark response for older clients. Ongoing opts into a five-minute window."""
        targets = {item["id"]: item for item in items if item["state"] == "in_progress"}
        if not targets:
            return
        terms, args = self.activity_visibility()
        terms.append(activity_deletions.visible_sql(self.db))
        order = ledger.event_time_sql("COALESCE(events.occurred_at, events.at)", trim_fractional_zeros=True)
        marks = ", ".join("?" for _ in targets)
        if recent:
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            rows = self.db.execute(f"""
                {ACTIVITY_SELECT}
                WHERE events.task_id IN ({marks}) AND {" AND ".join(terms)}
                    AND {order} BETWEEN ? AND ?
                ORDER BY events.task_id, {order}, events.id
            """, (*targets, *args, (now - timedelta(minutes=5)).isoformat(), now.isoformat())).fetchall()
        else:
            rows = self.db.execute(f"""
                WITH ranked AS (
                    SELECT events.id, ROW_NUMBER() OVER (
                        PARTITION BY events.task_id ORDER BY {order} DESC, events.id DESC
                    ) AS position
                    FROM events JOIN tasks ON tasks.id = events.task_id
                    WHERE events.task_id IN ({marks}) AND {" AND ".join(terms)}
                )
                {ACTIVITY_SELECT} JOIN ranked ON ranked.id = events.id
                WHERE ranked.position <= 3 ORDER BY events.task_id, ranked.position DESC
            """, (*targets, *args)).fetchall()
        work = self.work_event_kinds(rows)
        for row in rows:
            # Only send the discriminators ActivityMark needs, never notes, links or audit payloads.
            context = ledger.event_context(row)
            flags = {name: True for name in (
                "closure", "worker_report_id", "worker_disposition_id", "decision", "checkpoint",
                "manual_review_result", "stamp_verdict", "stamp_review", "peer_correction",
                "peer_ask_ticket", "ownership_action",
            ) if context.get(name)}
            if audit := context.get("audit"):
                flags["audit"] = {"action": audit.get("action")}
            if row["id"] in work:
                flags["work_kind"] = work[row["id"]]
            if context.get("extension") == "github-events" or context.get("source_kind") == "github":
                for field in ("extension", "github_event", "source_kind", "event_kind", "pull_closed_without_merge"):
                    if field in context:
                        flags[field] = context[field]
                links = json.loads(row["links"])
                if links and re.fullmatch(r"https://github[.]com/[^/]+/[^/]+/pull/[1-9][0-9]*/?", links[0][1]):
                    flags["pull_source"] = True
            targets[row["task_id"]].setdefault("activity_marks", []).append({
                **({"at": row["occurred_at"] or row["at"]} if recent else {}),
                "action": row["action"], "label": ledger.event_label(row["action"], context), "context": flags,
            })

    def activity_visibility(self, *, public_knowledge=False):
        scope, bindings = self.project_visibility()
        terms, args = [scope], list(bindings)
        if public_knowledge:
            terms.append(history.public_knowledge_sql(self.db))
        elif self.public_reader:
            terms.append(knowledge.public_stage_activity_sql(self.db))
        elif self.principal is not None:
            stage_scope, stage_args = knowledge.stage_activity_scope(self.db, self.principal)
            terms.append(stage_scope)
            args.extend(stage_args)
        return terms, args

    def _recent_activity(self, where, args, event_time, count, before):
        # A visible backfill changes the whole feed to occurrence order. Narrow
        # the sort with the write-time index, keeping the entire boundary second
        # for fractional timestamps and equivalent +00:00/Z spellings.
        upper, end = "", ()
        cursor, key = "", ()
        if before is not None:
            instant = self.db.execute(
                f"SELECT {event_time} FROM events JOIN tasks ON tasks.id = events.task_id"
                + where + " AND events.id = ?", (*args, before),
            ).fetchone()
            if instant is None:
                return []
            upper, end = "WHERE at <= ?", (instant[0][:19] + "Z",)
            cursor, key = f"AND ({event_time}, events.id) < (?, ?)", (instant[0], before)

        size = count * 2
        order = f"ORDER BY {event_time} DESC, events.id DESC LIMIT ?"
        while True:
            edge = self.db.execute(
                f"SELECT at FROM events {upper} ORDER BY at DESC LIMIT 1 OFFSET ?", (*end, size - 1),
            ).fetchone()
            if edge is None:
                return self.db.execute(
                    ACTIVITY_SELECT + where + f" {cursor} {order}", (*args, *key, count),
                ).fetchall()
            start = edge[0][:19]
            # Include backfills independently of write time, then rank IDs
            # before applying the full visibility and context predicates.
            candidates = f"""
                SELECT id FROM (
                    SELECT id, at, occurred_at FROM events {upper or "WHERE TRUE"} AND at >= ? AND NOT backfill
                    UNION ALL SELECT id, at, occurred_at FROM events WHERE backfill
                ) AS events WHERE COALESCE(occurred_at, at) >= ? {cursor} {order}
            """
            rows = self.db.execute(
                ACTIVITY_SELECT + where + f" AND events.id IN ({candidates}) {order}",
                (*args, *end, start, start, *key, size, count),
            ).fetchall()
            if len(rows) == count:
                return rows
            size *= 4

    def events(self, *, number=None, event_id=None, actor=None, action=None, before=None,
               limit=20, outcomes=False, watcher=None, owner_or_watcher=None,
               dri=None, feed=None, day=None, project=None, time_zone=PACIFIC, hide_requests=False, work_only=False,
               newest_first=False, answer_projection=None, include_remaining_count=False, omit_deleted=False,
               brief_changes=False, public_knowledge=False, dri_group=None):
        unfiltered = (number is None and actor is None and action is None and dri_group is None
                      and day is None and not brief_changes)
        terms, args = self.activity_visibility(public_knowledge=public_knowledge)
        visible_activity = activity_deletions.visible_sql(self.db)
        if omit_deleted or brief_changes or outcomes or feed in ("outcomes", "reports") or actor is not None or dri_group is not None:
            terms.append(visible_activity)
        if brief_changes:
            terms.append(history.BRIEF_CHANGE_SQL)
        historical = watcher is None and owner_or_watcher is None and dri is None and not outcomes and feed not in (
            "outcomes", "reports",
        )
        if not historical:
            terms.append("NOT events.backfill")
        if work_only or dri is not None:
            terms.append(ledger.work_records_sql(self.db))
        if self.hide_peer_requests(hide_requests):
            terms.append("NOT EXISTS (SELECT 1 FROM peer_asks WHERE peer_asks.task_id = tasks.id)")
        goal_delivery = ((watcher is not None or owner_or_watcher is not None)
                         and watches.has_table(self.db, "goal_outcome_runs")
                         and watches.has_table(self.db, "goal_watches"))
        if watcher is not None:
            sources = watch_delivery.TICKET_INBOX_EVENTS
            args.append(watcher)
            if goal_delivery:
                sources += f" UNION ALL {watch_delivery.GOAL_INBOX_EVENTS}"
                args.append(watcher)
            terms.append(f"""events.id IN (
                SELECT watched.id FROM ({sources}) AS watched
            )""")
        if owner_or_watcher is not None:
            related = f"""(tasks.dri = ? AND {ledger.work_records_sql(self.db)}) OR EXISTS (
                    SELECT 1 FROM task_watches
                    WHERE task_watches.task_id = tasks.id AND task_watches.watcher = ?
                      AND {watches.SUMMARY_MODE_SQL} AND events.id > task_watches.after_event
                )"""
            args.extend((owner_or_watcher, owner_or_watcher))
            if goal_delivery:
                related += f""" OR (EXISTS (
                    SELECT 1 FROM goal_watches
                    WHERE goal_watches.task_id = tasks.id AND goal_watches.watcher = ?
                      AND {watches.GOAL_SUMMARY_MODE_SQL} AND events.id > goal_watches.after_event
                ) AND {watch_delivery.GOAL_COMPLETION_SQL})"""
                args.append(owner_or_watcher)
            terms.append(f"({related})")
            terms.append("(events.action <> 'source-event' OR events.actor IN ('GitHub', 'TaskNote'))")
        if actor == watches.LOCAL_FILE:
            terms.append("(events.actor = ? OR (events.action = 'source-event' AND events.actor = 'TaskNote'))")
            args.append(actor)
            actor = None
        if dri_group is not None:
            matches = []
            projects.filter_dri_group(matches, args, dri_group, "tasks.project_prefix", "events.actor")
            if feed == "reports":
                reviewer = f"{tasks_storage.json_value('events.context', 'stamp_verdict.reviewer')}"
                projects.filter_dri_group(matches, args, dri_group, "tasks.project_prefix", reviewer)
                matches[1] = f"({stamp_receipt_sql('events')} AND {matches[1]})"
            terms.append("(" + " OR ".join(matches) + ")")
        if actor is not None and feed == "reports":
            terms.append(
                f"(events.actor = ? OR ({stamp_receipt_sql('events')} "
                f"AND {tasks_storage.json_value('events.context', 'stamp_verdict.reviewer')} = ?))"
            )
            args.extend((actor, actor))
            actor = None
        if action == "deleted":
            terms.append(f"NOT ({visible_activity})")
        elif action is not None:
            action_term, action_args = activity_action_filter(action)
            terms.extend((visible_activity, action_term))
            args.extend(action_args)
        for column, value in (
            ("events.task_id", number), ("events.id", event_id), ("events.actor", actor),
            ("tasks.dri", dri), ("tasks.project_prefix", project),
        ):
            if value is not None:
                terms.append(f"{column} = ?")
                args.append(value)
        if day is not None:
            day_sql = self.outcome_day_sql(time_zone)
            terms.append(f"{day_sql} = ?")
            args.append(day.isoformat())
        if outcomes:
            terms.append(OUTCOME_ACTIONS)
        elif feed in ("outcomes", "reports"):
            acknowledge, parameters = tasks_storage.acknowledgment_sql(
                self.db, ROUTINE_ACKNOWLEDGMENT.pattern, is_routine_acknowledgment,
            )
            args.extend(parameters)
            if feed == "reports":
                terms.append(report_activity_sql(
                    acknowledge, project_scoped=project is not None, action_scoped=action is not None,
                ))
            else:
                terms.append(
                    "(events.action IN ('done', 'decide', 'wait', 'resume', 'assign-human', "
                    "'redirect-decision', 'withdraw-decision', 'transfer', 'park', 'unpark', 'source-event') "
                    "OR (events.action IN ('log', 'update') AND ("
                    f"{tasks_storage.json_value('events.context', 'ownership_action')} IS NOT NULL "
                    f"OR {tasks_storage.json_kind('events.context', 'closure')} = 'object' "
                    f"OR {tasks_storage.json_value('events.context', 'worker_report_id')} IS NOT NULL "
                    f"OR {tasks_storage.json_value('events.context', 'worker_disposition_id')} IS NOT NULL "
                    "OR EXISTS (SELECT 1 FROM merge_candidates AS merge "
                    "WHERE merge.review_event_id = events.id OR (merge.status = 'merged' AND merge.status_event_id = events.id)) "
                    f"OR (({tasks_storage.array_length('events.links')} > 0 "
                    f"OR {tasks_storage.json_kind('events.context', 'activity_details')} = 'text') "
                    f"AND NOT {acknowledge}))))"
                )
        elif (feed != "all" and action is None and number is None and event_id is None
              and watcher is None and owner_or_watcher is None):
            routine = ", ".join("?" for _ in ledger.ROUTINE_AUDIT_ACTIONS)
            terms.append(
                "events.action NOT IN ('add', 'start') "
                f"AND COALESCE({tasks_storage.json_value('events.context', 'audit.action')}, '') NOT IN ({routine})"
            )
            args.extend(ledger.ROUTINE_AUDIT_ACTIONS)
        occurrence_order = brief_changes
        if historical and event_id is None and not occurrence_order:
            scope = " AND ".join(terms)
            occurrence_order = self.db.execute(f"""
                SELECT 1 FROM events JOIN tasks ON tasks.id = events.task_id
                WHERE events.backfill AND {scope} LIMIT 1
            """, args).fetchone() is not None
        recent = occurrence_order and unfiltered
        if before is not None and not (newest_first or occurrence_order):
            terms.append("events.id < ?")
            args.append(before)
        order = "events.id DESC"
        if newest_first or occurrence_order:
            event_time = ledger.event_time_sql("COALESCE(events.occurred_at, events.at)" if occurrence_order else "events.at",
                                              trim_fractional_zeros=occurrence_order)
            order = f"{event_time} DESC, events.id DESC"
            if before is not None and not recent:
                # The cursor must resolve within the same visible feed. Event IDs
                # break ties between outcomes recorded in the same second.
                cursor_scope = " AND ".join(terms)
                terms.append(
                    f"({event_time}, events.id) < (SELECT {event_time}, events.id FROM events "
                    f"JOIN tasks ON tasks.id = events.task_id WHERE events.id = ? AND {cursor_scope})"
                )
                args.extend((before, *args))
        where = " WHERE " + " AND ".join(terms)
        # Read beyond the page in its existing filtered query. At the cap the
        # count means "at least ten"; only the requested page gets serialized.
        lookahead = REMAINING_COUNT_CAP if include_remaining_count else 1
        if recent:
            rows = self._recent_activity(where, args, event_time, limit + lookahead, before)
        else:
            sql = ACTIVITY_SELECT + where + f" ORDER BY {order} LIMIT ?"
            rows = self.db.execute(sql, (*args, limit + lookahead)).fetchall()
        render = self.outcome_rows if outcomes else self.event_rows

        def present(visible):
            items = render(visible, answer_projection=answer_projection)
            if public_knowledge:
                for item in items:
                    for key in ("waiting_on", "waiting_profile", "wait_trigger"):
                        item.pop(key, None)
                    item["context"] = {}
            return self.with_goal_outcome_links(items) if goal_delivery else items

        return page(
            rows, limit, "id", present,
            include_remaining_count=include_remaining_count,
        )

    def _activity_search_matches(self, needle, *, project, through, limit, render, answer_projection,
                                 ticket=None, action=None, candidate=None):
        scope, bindings = self.project_visibility()
        project_filter = " AND tasks.project_prefix = ?" if project is not None else ""
        project_args = (project,) if project is not None else ()
        fields = f"""events.id, events.actor, events.action, COALESCE(events.occurred_at, events.at) AS at,
                     events.note, events.links,
                     events.context, tasks.project_prefix, tasks.title, {TASK_REFERENCE} AS task_key"""
        through = projects.MAX_ID if through is None else through
        event_terms, event_args = ["events.id <= ?", activity_deletions.visible_sql(self.db)], []
        if ticket is not None:
            event_terms.append("events.task_id = ?")
            event_args.append(ticket)
        if action is not None:
            action_term, action_args = activity_action_filter(action)
            event_terms.append(action_term)
            event_args.extend(action_args)
        event_filter = " AND ".join(event_terms)

        def collect(batches):
            matches = []
            for batch in batches:
                if answer_projection is not None:
                    batch = answer_projection.events(batch, disclose=False)
                for row in batch:
                    if row["id"] is not None and (match := render(row, needle)) is not None:
                        matches.append((row, match))
                        if len(matches) > limit:
                            return matches
            return matches

        if tasks_storage.supports_streaming_search(self.db):
            predicate, params = activity_candidates.candidates(candidate)
            sql = f"""
                SELECT {fields}
                FROM events JOIN tasks ON tasks.id = events.task_id
                WHERE {event_filter}{project_filter} AND {scope}{predicate}
                ORDER BY events.id DESC
            """
            with tasks_storage.search_cursor(self.db, sql, (through, *event_args, *project_args, *bindings, *params)) as stream:
                return collect(iter(lambda: stream.fetchmany(500), []))

        # Page by primary key before joining in SQLite so a sparse search does
        # not sort the entire project's history for every batch.
        sql = f"""
            WITH batch AS (
                SELECT id, task_id FROM events WHERE {event_filter} ORDER BY id DESC LIMIT ?
            )
            SELECT batch.id AS scan_id, {fields}
            FROM batch
            LEFT JOIN tasks ON tasks.id = batch.task_id{project_filter} AND {scope}
            LEFT JOIN events ON events.id = batch.id AND tasks.id IS NOT NULL
            ORDER BY batch.id DESC
        """
        def batches():
            cursor = through
            batch_size = 100
            while True:
                rows = self.db.execute(sql, (cursor, *event_args, batch_size, *project_args, *bindings)).fetchall()
                yield rows
                if len(rows) < batch_size:
                    break
                cursor = rows[-1]["scan_id"] - 1

        return collect(batches())

    def watcher_attribution(self, matches):
        keys = {row["actor"] for row, _ in matches if (row["actor"] or "").startswith(("watcher:", "external-agent:"))}
        return {key: {"actor": key, "actor_profile": person}
                for key, person in profiles.visible_by_keys(self.db, keys, self.base).items()}

    def search_activity(self, search, *, project, before, limit, answer_projection=None):
        with tasks_storage.read(self.db):
            url = github_search_url(search)
            results = self._activity_search_matches(
                url or search.casefold(), project=project, through=None if before is None else before - 1,
                limit=limit, render=partial(activity_excerpt, additions=source_additions(self.db, url)),
                candidate=None if url else search.casefold(),
                answer_projection=answer_projection,
            )
            watchers = self.watcher_attribution(results)
            matches = [{
                "id": row["id"], "task_key": row["task_key"], "excerpt": excerpt,
                "url": f"{self.base}/#event-{row['id']}-log", **watchers.get(row["actor"], {}),
            } for row, excerpt in results]
        if answer_projection is not None:
            answer_projection.disclose_loaded(item["id"] for item in matches[:limit])
        return page(matches, limit, "id", list)

    def _ticket_search_hits(self, search, *, github_url, project, through, limit, answer_projection):
        scope, bindings = self.project_visibility()
        terms = [scope, f"NOT {maintained_record_scope(self.db)}"]
        args = [*bindings, DECISION_RECORD_TAG]
        if project is not None:
            terms.append("tasks.project_prefix = ?")
            args.append(project)
        if through is not None:
            terms.append("events.id <= ?")
            args.append(through)
        if github_url:
            terms.append(GITHUB_SOURCE_MATCH)
            args.extend((github_url, github_url + "/"))
        try:
            exact_id = projects.resolve(self.db, search)
        except (ValueError, LookupError):
            exact_id = None
        needle = search.casefold()

        def snippet(row):
            key = projects.row_reference(row)
            if github_url:
                return matching_snippet(f"Current source · {github_url}", github_url), False
            if row["id"] == exact_id:
                match = matching_snippet(key, needle) or [{"text": key, "match": False}]
                return match, False
            match = first_search_match((row["title"], row["brief"]), needle)
            if match is not None or "activity_deleted" in row.keys():
                return match, False
            return matching_snippet(ledger.current_summary(row)[1], needle), row["current_action"] == "decide"

        rows = self.search_rows(
            terms, args, "events.id DESC", limit, False, lambda row: snippet(row)[0] is not None,
            answer_projection=answer_projection, stream_search=True, mark_deleted_activity=True,
        )
        hits = []
        for row in rows:
            key = projects.row_reference(row)
            match, disclose = snippet(row)
            hits.append((row["event_id"], search_hit(
                "ticket", row["id"], key, projects.row_project(row), row["title"],
                f"{self.base}/tickets/{key}", match, state=row["display_state"], priority=row["priority"],
            ), disclose))
        return hits

    def _knowledge_search_hits(self, search, *, project, through, limit):
        rows = self.maintained_decision_rows(
            search=search, project=project, before=through, limit=limit, include_before=True, stream_search=True,
        )
        if not rows:
            return []
        marks = ", ".join("?" for _ in rows)
        areas = dict(self.db.execute(
            f"SELECT task_id, path FROM knowledge_entries WHERE task_id IN ({marks})",
            tuple(row["id"] for row in rows),
        ))
        needle = search.casefold()
        hits = []
        for row in rows:
            key = projects.row_reference(row)
            key_field = key if key.casefold() == needle else None
            snippet = first_search_match((key_field, row["title"], row["brief"], areas.get(row["id"])), needle)
            hits.append((row["event_id"], search_hit(
                "knowledge", row["id"], key, projects.row_project(row), row["title"], f"{self.base}/knowledge/{key}", snippet,
            ), False))
        return hits

    def search_results(self, search, *, project, kind, before, limit, answer_projection=None, include_rank=False,
                       ticket=None, activity_type=None, text_contains=None):
        def cutoff(source):
            if before is None:
                return None
            event, prior_source = before
            # All types share an ordered ledger, but a current record and its
            # latest Activity can both match at the same event ID.
            return event - (source >= prior_source)

        hits = []
        github_url = github_search_url(search)
        with tasks_storage.read(self.db):
            if kind in (None, "ticket"):
                hits.extend(self._ticket_search_hits(
                    search, github_url=github_url, project=project, through=cutoff("ticket"),
                    limit=limit, answer_projection=answer_projection,
                ))
            if kind in (None, "knowledge"):
                hits.extend(self._knowledge_search_hits(search, project=project, through=cutoff("knowledge"), limit=limit))
            if kind in (None, "activity"):
                filtered = any(value is not None for value in (ticket, activity_type, text_contains))
                filter_url = github_search_url(text_contains)
                required_text = filter_url or (text_contains and text_contains.casefold())
                additions = source_additions(self.db, github_url, filter_url)
                matches = self._activity_search_matches(
                    github_url or (search and search.casefold()),
                    project=project, through=cutoff("activity"), limit=limit,
                    render=lambda row, needle: activity_search_snippet(row, needle, required_text, additions),
                    answer_projection=answer_projection, ticket=ticket, action=activity_type,
                    candidate=(search and search.casefold()) if not github_url and search else (
                        None if filter_url else required_text),
                )
                watchers = self.watcher_attribution(matches)
                hits.extend((row["id"], search_hit(
                    "activity", row["id"], row["task_key"], row["project_prefix"], row["title"],
                    f"{self.base}/#event-{row['id']}-log", snippet,
                    **watchers.get(row["actor"], {}),
                    **({"at": row["at"], "action": row["action"],
                        "label": ledger.event_label(row["action"], ledger.event_context(row))} if filtered else {}),
                ), row["action"] == "decide" and bool(snippet)) for row, snippet in matches)
        hits.sort(key=lambda match: (match[0], match[1]["type"]), reverse=True)
        visible = hits[:limit]
        if answer_projection is not None:
            answer_projection.disclose_loaded(event for event, _, disclose in visible if disclose)
        items = [item for _, item, _ in visible]
        if include_rank:
            needle = (search or text_contains or "").casefold()
            items = [{**item, "score": search_relevance(item, needle, github_url=github_url) if needle else 0,
                      "order": str(event)}
                     for event, item, _ in visible]
        return {
            "items": items,
            "next_cursor": f"{visible[-1][0]}:{visible[-1][1]['type']}" if len(hits) > limit else None,
        }

    def outcome_days(self, *, dri, before, limit, actor=None, project=None, time_zone=PACIFIC, week_ending=None, week_days=7):
        day_sql = self.outcome_day_sql(time_zone)
        if actor is not None:
            terms, args = self.activity_visibility()
            terms.extend(("events.actor = ?", "NOT events.backfill", activity_deletions.visible_sql(self.db)))
            args.append(actor)
        else:
            scope, bindings = self.project_visibility()
            terms, args = [scope], list(bindings)
        terms.append(OUTCOME_ACTIONS)
        if dri is not None:
            terms.extend(("tasks.dri = ?", ledger.work_records_sql(self.db)))
            args.append(dri)
        if project is not None:
            terms.append("tasks.project_prefix = ?")
            args.append(project)
        week = {}
        if week_ending is not None:
            calendar = [(week_ending - timedelta(days=offset)).isoformat() for offset in range(week_days - 1, -1, -1)]
            counts = dict(self.db.execute(
                f"SELECT {day_sql} AS day, COUNT(*) "
                "FROM events JOIN tasks ON tasks.id = events.task_id "
                f"WHERE {' AND '.join(terms)} AND {day_sql} BETWEEN ? AND ? GROUP BY day",
                (*args, calendar[0], calendar[-1]),
            ).fetchall())
            week = {"week": [{"day": day, "count": counts.get(day, 0)} for day in calendar]}
        if before is not None:
            terms.append(f"{day_sql} < ?")
            args.append(before.isoformat())
        where = " AND ".join(terms)
        days = [
            row[0] for row in self.db.execute(
                f"SELECT DISTINCT {day_sql} AS day "
                "FROM events JOIN tasks ON tasks.id = events.task_id "
                f"WHERE {where} ORDER BY day DESC LIMIT ?", (*args, limit + 1),
            )
        ]
        return {"days": days[:limit], "next_day": days[limit - 1] if len(days) > limit else None, **week}

    def related_activity(self, person, *, before, limit, project=None, answer_projection=None, omit_deleted=False):
        result = self.events(before=before, limit=limit, owner_or_watcher=person, project=project,
                             answer_projection=answer_projection, omit_deleted=omit_deleted)
        visibility, bindings = self.project_visibility()
        failures = self.db.execute(
            f"""
            SELECT sources.source_key, intake_errors.error, intake_errors.at
            FROM intake_errors JOIN sources ON sources.id = intake_errors.source_id
            WHERE EXISTS (
                SELECT 1 FROM task_sources
                JOIN tasks ON tasks.id = task_sources.task_id
                LEFT JOIN task_watches ON task_watches.task_id = tasks.id AND task_watches.watcher = ?
                    AND {watches.SUMMARY_MODE_SQL}
                WHERE task_sources.source_id = sources.id AND (? IS NULL OR tasks.project_prefix = ?)
                    AND {visibility}
                    AND (task_watches.watcher IS NOT NULL OR (tasks.dri = ? AND {ledger.work_records_sql(self.db)}))
            )
            ORDER BY intake_errors.at DESC, sources.source_key LIMIT 20
            """, (person, project, project, *bindings, person),
        )
        return {**result, "source_errors": [dict(error) for error in failures]}

    def owner_workers(self, owner, *, before, limit, order_execution=False, project=None):
        order = "worker_runs.id DESC"
        cursor, parameters = "worker_runs.id < ?", (before or 2**63 - 1,)
        if order_execution:
            order = f"{WORKER_ORDER}, worker_runs.id DESC"
            cursor, parameters = "", ()
            if before is not None:
                rank, run_id = before
                cursor = f"({WORKER_ORDER}, -worker_runs.id) > (?, ?)"
                parameters = (rank, -run_id)
        where = f" AND {cursor}" if cursor else ""
        visibility, bindings = self.project_visibility()
        rows = self.db.execute(
            f"""
            SELECT worker_runs.id, worker_runs.worker, worker_runs.role, worker_runs.status,
                   worker_runs.brief, worker_runs.effort, worker_runs.result, worker_runs.assigned_at, worker_runs.started_at,
                   worker_runs.reported_at, worker_runs.finalized_at, {WORKER_STATE} AS execution_state,
                   {WORKER_ORDER} AS execution_rank,
                   COALESCE(worker_runs.finalized_at, worker_runs.reported_at,
                            worker_runs.started_at, worker_runs.assigned_at) AS updated_at,
                   tasks.id AS task_id, tasks.title AS task_title, {TASK_REFERENCE} AS task_key
            FROM worker_runs JOIN tasks ON tasks.id = worker_runs.task_id
            {subagent_launch_join(self.db)}
            WHERE launch.actor = ? AND (? IS NULL OR tasks.project_prefix = ?)
                AND {visibility} AND {ledger.work_records_sql(self.db)}{where}
            ORDER BY {order} LIMIT ?
            """, (owner, project, project, *bindings, *parameters, limit + 1),
        ).fetchall()

        def render(visible):
            people = profiles.visible_by_keys(self.db, [row["worker"] for row in visible], self.base)
            return [{**{key: row[key] for key in row.keys() if key != "execution_rank"},
                     "worker_profile": people.get(row["worker"])} for row in visible]

        result = page(rows, limit, "id", render)
        if order_execution and result["next_cursor"] is not None:
            last = rows[limit - 1]
            result["next_cursor"] = f"{last['execution_rank']}:{last['id']}"
        return result

    def actionable_reviews(self, person, *, before, limit, project=None, unlinked=False, for_wake=False, task_id=None):
        unlinked_filter = ""
        if unlinked and watches.has_table(self.db, "peer_asks"):
            unlinked_filter = "AND NOT EXISTS (SELECT 1 FROM peer_asks WHERE review_run_id = worker_runs.id)"
        visibility, bindings = self.project_visibility(active_only=True)
        rows = self.db.execute(
            f"""
            WITH current AS ({ledger.current_tasks_sql(self.db)})
            SELECT worker_runs.id, worker_runs.status, worker_runs.brief,
                   {"worker_runs.assigned_at," if for_wake else ""}
                   tasks.id AS task_id, tasks.title AS task_title, {TASK_REFERENCE} AS task_key
            FROM worker_runs JOIN tasks ON tasks.id = worker_runs.task_id
            JOIN current ON current.id = tasks.id
            WHERE worker_runs.worker = ? AND worker_runs.role = 'review'
                AND worker_runs.status IN ('planned', 'running') AND worker_runs.id < ?
                AND (NOT ? OR NOT ({RUNNING}))
                AND current.display_state <> 'closed'
                AND (? IS NULL OR tasks.project_prefix = ?) AND (? IS NULL OR tasks.id = ?)
                AND {visibility} {unlinked_filter}
            ORDER BY worker_runs.id DESC LIMIT ?
            """, (person, before or projects.MAX_ID, for_wake, project, project, task_id, task_id,
                  *bindings, limit + 1),
        ).fetchall()
        return page(rows, limit, "id", lambda visible: [dict(row) for row in visible])

    def wake_workers(self, person, status, *, before, limit, project=None, wake_at=None):
        """Return minimal wake routing for the signed worker, using current task state."""
        mode = f"{tasks_storage.json_value('wake.context', 'audit.mode')}"
        check_at = f"{tasks_storage.json_value('wake.context', 'audit.at')}"
        assigned = "worker_runs.worker = ?"
        if status == "planned":
            eligible = f"{assigned} AND worker_runs.status = 'planned' AND worker_runs.role = 'review'"
            params = (person,)
        elif status == "running":
            eligible = (f"{assigned} AND ({RUNNING}) AND current.display_state = 'in_progress' "
                        f"AND COALESCE({mode}, 'clear') = 'clear'")
            params = (person,)
        else:
            # Filter terminal and planned runs before looking up the current task and check event.
            eligible = f"""
                worker_runs.status IN ('running', 'reported') AND (
                    ({assigned} AND ({RUNNING}) AND {mode} = 'at' AND {check_at} <= ?)
                    OR (current.dri = ? AND worker_runs.status = 'reported' AND {mode} = 'report')
                )
            """
            params = (person, wake_at or ledger.timestamp(), person)
        unlinked = ""
        if watches.has_table(self.db, "peer_asks"):
            unlinked = "AND NOT EXISTS (SELECT 1 FROM peer_asks WHERE review_run_id = worker_runs.id)"
        visibility, bindings = self.project_visibility()
        rows = self.db.execute(
            f"""
            WITH current AS ({ledger.current_tasks_sql(self.db)})
            SELECT worker_runs.id, tasks.id AS task_id, {TASK_REFERENCE} AS task_key,
                   CASE WHEN current.dri = ? THEN 1 ELSE 0 END AS coordinator,
                   wake.id AS check_event, {mode} AS check_mode
            FROM worker_runs JOIN tasks ON tasks.id = worker_runs.task_id
            JOIN current ON current.id = tasks.id
            LEFT JOIN events AS wake ON wake.id = ({workers.LATEST_WAKE_CHECK})
            WHERE current.display_state IN ('ready', 'in_progress') AND worker_runs.id < ?
              AND ({eligible}) AND (? IS NULL OR tasks.project_prefix = ?) AND {visibility} {unlinked}
            ORDER BY worker_runs.id DESC LIMIT ?
            """, (person, before or projects.MAX_ID, *params, project, project, *bindings, limit + 1),
        ).fetchall()
        return page(rows, limit, "id", lambda visible: [dict(row) for row in visible])

    def queued_reviews(self, *, before, limit, project=projects.DEFAULT):
        requester = f"({REVIEW_REQUESTER})" if ledger.has_event_context(self.db) else "NULL"
        rows = self.db.execute(
            f"""
            WITH current AS ({ledger.current_tasks_sql(self.db)})
            SELECT worker_runs.id, worker_runs.task_id, worker_runs.worker, worker_runs.status,
                   worker_runs.assigned_at AS at, {requester} AS requester,
                   tasks.title AS task_title, {TASK_REFERENCE} AS task_key, {WORKER_STATE} AS execution_state
            FROM worker_runs JOIN tasks ON tasks.id = worker_runs.task_id
            JOIN current ON current.id = tasks.id
            WHERE worker_runs.role = 'review' AND worker_runs.status IN ('planned', 'running')
              AND current.display_state <> 'closed'
              AND tasks.project_prefix = ? AND worker_runs.id < ?
            ORDER BY worker_runs.id DESC LIMIT ?
            """, (project, before or projects.MAX_ID, limit + 1),
        ).fetchall()

        def render(visible):
            people = profiles.visible_by_keys(
                self.db, [key for row in visible for key in (row["worker"], row["requester"]) if key], self.base,
            )
            linked = peer_asks.review_links(self.db, [row["id"] for row in visible]) if watches.has_table(self.db, "peer_asks") else {}
            return [{
                "id": row["id"], "task_id": row["task_id"], "task_title": row["task_title"],
                "task_key": row["task_key"],
                "recipient": people.get(row["worker"], {}).get("name") or row["worker"],
                "requester": people.get(row["requester"], {}).get("name") or row["requester"],
                "at": row["at"], "state": row["status"],
                "execution_state": row["execution_state"],
                **({"linked_request": linked[row["id"]]} if row["id"] in linked else {}),
            } for row in visible]

        return page(rows, limit, "id", render)

    _PEER_WAIT_JOIN = f"""
        JOIN board_principals AS peer ON peer.ledger_key = {peer_asks.legacy_recipient_sql('tasks.waiting_on')}
    """
    _PEER_WAIT_CONDITIONS = f"""
        tasks.state = 'waiting' AND peer.kind = 'agent' AND peer.ledger_key <> tasks.dri
        AND COALESCE({tasks_storage.json_value('tasks.context', 'wait_kind')}, '') <> 'automation'
        AND {tasks_storage.json_value('tasks.context', 'blocked_by')} IS NULL
        AND ({tasks_storage.json_value('tasks.context', 'named_peer_wait')} IS NOT NULL OR NOT EXISTS (
            SELECT 1 FROM worker_runs
            WHERE task_id = tasks.id AND worker = peer.ledger_key AND role = 'review'
              AND status IN ('planned', 'running')
        ))
    """

    def queued_peer_waits(self, *, before, limit, project=projects.DEFAULT, legacy_recipient=None, watcher=None):
        legacy = "" if legacy_recipient is None else (
            f"AND peer.ledger_key = ? AND {tasks_storage.json_value('tasks.context', 'peer_ask_ticket')} IS NULL"
        )
        args = () if legacy_recipient is None else (legacy_recipient,)
        if watcher:
            legacy += f" AND NOT {self.ticket_watch_sql('tasks')}"
            args += (watcher,)
        rows = self.db.execute(
            f"""
            WITH current AS ({ledger.current_tasks_sql(self.db)} WHERE tasks.project_prefix = ?)
            SELECT tasks.event_id AS id, tasks.id AS task_id, tasks.title AS task_title,
                   {TASK_REFERENCE} AS task_key, tasks.at, request_event.actor AS requester,
                   {tasks_storage.json_value('tasks.context', 'peer_ask_ticket')} AS linked_request,
                   (SELECT task_id FROM peer_asks WHERE source_wait_event_id = tasks.event_id
                    AND {tasks_storage.json_value('tasks.context', 'named_peer_wait')} IS NOT NULL) AS linked_request_id,
                   COALESCE(NULLIF(peer.name, ''), NULLIF(peer.username, ''), peer.ledger_key) AS recipient
            FROM current AS tasks
            JOIN events AS request_event ON request_event.id = tasks.event_id
            {self._PEER_WAIT_JOIN}
            WHERE {self._PEER_WAIT_CONDITIONS} AND tasks.event_id < ? {legacy}
            ORDER BY tasks.event_id DESC LIMIT ?
            """, (project, before or projects.MAX_ID, *args, limit + 1),
        ).fetchall()
        def render(visible):
            people = profiles.visible_by_keys(self.db, [row["requester"] for row in visible], self.base)
            return [{
                **{key: row[key] for key in row.keys() if key not in ("linked_request", "linked_request_id") or row[key]},
                "requester": people.get(row["requester"], {}).get("name") or row["requester"],
            } for row in visible]

        return page(rows, limit, "id", render)

    def recent_peer_responses(self, project):
        if not watches.has_table(self.db, "peer_asks"):
            return {"items": []}
        rows = self.db.execute(
            f"""
            SELECT response.id, response.at, response.actor, peer_asks.requester,
                   tasks.id AS task_id, {TASK_REFERENCE} AS task_key, source.title AS task_title
            FROM peer_asks
            JOIN events AS response ON response.id = peer_asks.result_event_id
            JOIN tasks ON tasks.id = peer_asks.task_id
            JOIN tasks AS source ON source.id = peer_asks.source_task_id
            WHERE tasks.project_prefix = ?
            ORDER BY response.at DESC, response.id DESC LIMIT 5
            """, (project,),
        ).fetchall()
        people = profiles.visible_by_keys(
            self.db, [key for row in rows for key in (row["actor"], row["requester"])], self.base,
        )
        return {"items": [{
            "id": row["id"], "at": row["at"], "task_id": row["task_id"],
            "task_key": row["task_key"], "task_title": row["task_title"],
            "recipient": people.get(row["requester"], {}).get("name") or row["requester"],
            "responder": people.get(row["actor"], {}).get("name") or row["actor"],
        } for row in rows]}

    def peer_request_history(self, *, project, before=None, limit=20):
        if not watches.has_table(self.db, "peer_asks"):
            return {"items": [], "next_cursor": None}
        rows = self.db.execute(
            f"""
            WITH requests AS ({ledger.current_tasks_sql(self.db)})
            SELECT requests.id, requests.state, requests.display_state,
                   ack.id AS review_ack, COALESCE(ack.id, requests.event_id) AS latest_id, requests.current_action,
                   COALESCE(ack.at, requests.at) AS latest_at, requests.context,
                   ask.requester, ask.recipient, ask.result_event_id,
                   source.id AS source_id, source.title AS source_title,
                   source.project_prefix || '-' || COALESCE(source.project_number, source.id) AS source_key,
                   requests.project_prefix || '-' || COALESCE(requests.project_number, requests.id) AS task_key,
                   response.at AS response_at,
                   (SELECT event.at FROM events AS event
                    WHERE event.task_id = requests.id AND event.action = 'add'
                    ORDER BY event.id LIMIT 1) AS asked_at,
                   EXISTS (SELECT 1 FROM events AS event
                           WHERE event.task_id = requests.id AND event.action = 'start') AS has_started
            FROM peer_asks AS ask
            JOIN requests ON requests.id = ask.task_id
            JOIN tasks AS source ON source.id = ask.source_task_id
            LEFT JOIN events AS response ON response.id = ask.result_event_id AND response.task_id = requests.id
            LEFT JOIN events AS ack ON ack.id = {peer_asks.review_ack_sql('ask')}
            WHERE requests.project_prefix = ? AND source.project_prefix = ? AND requests.id < ?
            ORDER BY requests.id DESC LIMIT ?
            """, (project, project, before or projects.MAX_ID, limit + 1),
        ).fetchall()

        def render(visible):
            participants = {row[field] for row in visible for field in ("requester", "recipient")}
            people = profiles.visible_by_keys(self.db, participants, self.base)
            items = []
            for row in visible:
                state = peer_asks.phase(ask=row, task=row, has_started=row["has_started"])
                item = {
                    "id": row["id"], "task_key": row["task_key"], "phase": state,
                    "requester": people.get(row["requester"], {}).get("name") or row["requester"],
                    "recipient": people.get(row["recipient"], {}).get("name") or row["recipient"],
                    "source_id": row["source_id"], "source_key": row["source_key"],
                    "source_title": row["source_title"], "asked_at": row["asked_at"],
                }
                if row["response_at"] is not None:
                    item["response"] = {"id": row["result_event_id"], "at": row["response_at"]}
                if row["review_ack"] or row["display_state"] == "closed" or (state == "done" and row["current_action"] == "done"):
                    item["resolution"] = {"id": row["latest_id"], "at": row["latest_at"]}
                items.append(item)
            return items

        return page(rows, limit, "id", render)

    def request_log(self, *, project, before=None, limit=20, actionable_reviewer=None, recover_title=False,
                    count_only=False, exclude_project=None):
        scope, bindings = self.project_visibility(active_only=actionable_reviewer is not None)
        project_filter = f"WHERE {scope}" + (" AND tasks.project_prefix = ?" if project is not None else "")
        args = list(bindings)
        if project is not None:
            args.append(project)
        if exclude_project is not None:
            project_filter += " AND tasks.project_prefix <> ?"
            args.append(exclude_project)

        peer_source = "JOIN tasks ON tasks.id = ask.source_task_id AND tasks.project_prefix = request.project_prefix"
        peer_created = """
            JOIN events AS created ON created.id = (
                SELECT MIN(CASE WHEN action = 'add' THEN id END) FROM events WHERE task_id = request.id)
        """
        # Keep action checks inside each ticket's indexed history.
        peer_is_review = f"""
            (ask.review_run_id IS NOT NULL OR {tasks_storage.json_value('created.context', 'manual_review')} IS NOT NULL OR (
                SELECT COUNT(*) FILTER (
                    WHERE action = 'log' AND {tasks_storage.json_value('context', 'stamp_review')} IS NOT NULL
                ) > 0 FROM events WHERE task_id = request.id))
        """
        review_state = f"""
            CASE WHEN worker_runs.status = 'planned' AND tasks.display_state <> 'closed' THEN 'asked'
                 WHEN tasks.display_state = 'closed' AND worker_runs.status IN ('planned', 'running') THEN 'closed'
                 WHEN worker_runs.status = 'running' AND ({RECORDED_START}) THEN 'in_progress'
                 WHEN worker_runs.status = 'running' THEN 'start_unconfirmed'
                 WHEN worker_runs.status = 'reported' THEN 'acknowledgment'
                 WHEN worker_runs.status = 'collected' THEN 'done'
                 WHEN worker_runs.status = 'stopped' THEN 'canceled' END
        """
        peer_filter, review_filter = "", ""
        waits = f"""
            UNION ALL
            SELECT 'wait', tasks.event_id, tasks.at
            FROM current AS tasks
            JOIN events AS event ON event.id = tasks.event_id
            {self._PEER_WAIT_JOIN}
            WHERE {self._PEER_WAIT_CONDITIONS} AND {tasks_storage.json_value('tasks.context', 'peer_ask_ticket')} IS NULL
        """
        if actionable_reviewer is not None:
            peer_filter = f"""
                WHERE ask.recipient = ? AND {peer_is_review} AND request.state IN ('ready', 'in_progress')
                  AND NOT EXISTS (
                      SELECT 1 FROM events WHERE id = ask.result_event_id AND task_id = request.id)
            """
            review_filter = f"""
                AND worker_runs.worker = ? AND ({review_state}) IN ('asked', 'in_progress', 'start_unconfirmed')
            """
            args.extend((actionable_reviewer, actionable_reviewer))
            waits = ""

        candidates = f"""
            WITH current AS ({ledger.current_tasks_sql(self.db)} {project_filter}),
            request_keys AS (
                SELECT 'peer' AS kind, request.id, created.at
                FROM peer_asks AS ask
                JOIN current AS request ON request.id = ask.task_id
                {peer_source}
                {peer_created}
                {peer_filter}
                {waits}
                UNION ALL
                SELECT 'review', worker_runs.id, worker_runs.assigned_at
                FROM worker_runs JOIN current AS tasks ON tasks.id = worker_runs.task_id
                WHERE worker_runs.role = 'review'
                  AND NOT EXISTS (SELECT 1 FROM peer_asks WHERE review_run_id = worker_runs.id)
                  {review_filter}
            )
        """
        cursor = "WHERE (at, kind, id) < (?, ?, ?)" if before else ""
        if before:
            args.extend(before)
        if count_only:
            return self.db.execute(f"{candidates} SELECT COUNT(*) AS total FROM request_keys {cursor}", args).fetchone()["total"]

        requester = f"({REVIEW_REQUESTER})" if ledger.has_event_context(self.db) else "NULL"
        # Materialize the small inputs so both planners restrict the rows before
        # evaluating the correlated display lookups.
        rows = self.db.execute(
            f"""
            {candidates},
            picked AS MATERIALIZED (
                SELECT kind, id, at FROM request_keys {cursor}
                ORDER BY at DESC, kind DESC, id DESC LIMIT ?
            ),
            page_asks AS MATERIALIZED (
                SELECT peer_asks.* FROM peer_asks JOIN picked
                ON picked.kind = 'peer' AND picked.id = peer_asks.task_id
            ),
            page_workers AS MATERIALIZED (
                SELECT worker_runs.* FROM worker_runs JOIN picked
                ON picked.kind = 'review' AND picked.id = worker_runs.id
            ),
            page_current AS MATERIALIZED (
                SELECT * FROM current
                WHERE id IN (SELECT task_id FROM page_asks UNION ALL SELECT task_id FROM page_workers)
                   OR event_id IN (SELECT id FROM picked WHERE kind = 'wait')
            ),
            hydrated AS (
                SELECT 'peer' AS kind, request.id, created.at, tasks.id AS source_id,
                       {TASK_REFERENCE} AS source_key, tasks.title AS source_title,
                       ask.requester, ask.recipient, tasks.dri AS source_owner, request.state, request.display_state,
                       request.context, request.current_action,
                       (SELECT COUNT(*) FILTER (WHERE action = 'start') > 0
                        FROM events WHERE task_id = request.id) AS has_started,
                       response.id AS result_event_id, response.at AS response_at,
                       COALESCE(ack.id, request.event_id) AS resolution_id, COALESCE(ack.at, request.at) AS resolution_at,
                       request.project_prefix || '-' || COALESCE(request.project_number, request.id) AS request_key,
                       request.title AS request_title, created.note AS request_note, created.links AS request_links,
                       {tasks_storage.json_value('created.context', 'manual_review.pull')} AS manual_pull,
                       {peer_is_review} AS is_review, ack.id AS review_ack
                FROM page_asks AS ask
                JOIN page_current AS request ON request.id = ask.task_id
                {peer_source}
                {peer_created}
                LEFT JOIN events AS response ON response.id = ask.result_event_id AND response.task_id = request.id
                LEFT JOIN events AS ack ON ack.id = {peer_asks.review_ack_sql('ask')}
                UNION ALL
                SELECT 'wait', tasks.event_id, tasks.at, tasks.id, {TASK_REFERENCE}, tasks.title,
                       event.actor, peer.ledger_key, tasks.dri, 'waiting', NULL, NULL, NULL, FALSE,
                       NULL, NULL, NULL, NULL, NULL, NULL, event.note, event.links, NULL, FALSE, NULL
                FROM page_current AS tasks
                JOIN picked ON picked.kind = 'wait' AND picked.id = tasks.event_id
                JOIN events AS event ON event.id = tasks.event_id
                {self._PEER_WAIT_JOIN}
                UNION ALL
                SELECT 'review', worker_runs.id, worker_runs.assigned_at, tasks.id, {TASK_REFERENCE}, tasks.title,
                       {requester}, worker_runs.worker, tasks.dri,
                       {review_state},
                       NULL, NULL, NULL, FALSE, response.id, response.at, resolved.id, resolved.at,
                       NULL, NULL, worker_runs.brief, NULL, NULL, TRUE, NULL
                FROM page_workers AS worker_runs JOIN page_current AS tasks ON tasks.id = worker_runs.task_id
                LEFT JOIN events AS response ON response.id = (
                    SELECT MAX(id) FROM events WHERE task_id = tasks.id
                    AND CASE WHEN action = 'log' THEN
                        {tasks_storage.json_value('context', 'worker_report_id')} = worker_runs.id ELSE FALSE END)
                LEFT JOIN events AS resolved ON resolved.id = (
                    SELECT MAX(id) FROM events WHERE task_id = tasks.id
                    AND CASE WHEN action = 'log' THEN
                        {tasks_storage.json_value('context', 'worker_disposition_id')} = worker_runs.id ELSE FALSE END)
            )
            SELECT * FROM hydrated ORDER BY at DESC, kind DESC, id DESC
            """, (*args, limit + 1),
        ).fetchall()
        visible = rows[:limit]
        keys = {row[person] for row in visible for person in ("requester", "recipient", "source_owner") if row[person]}
        people = profiles.visible_by_keys(self.db, keys, self.base)
        return {
            "items": [request_log_item(row, people, self.db, recover_title=recover_title) for row in visible],
            "next_cursor": json.dumps([visible[-1][key] for key in ("at", "kind", "id")])
            if len(rows) > limit else None,
        }

    def combined_active_outcomes(self, rows_by_project, hide_requests):
        # Only page-selected owners and visible projects reach this point.
        outcomes = {(project, row["dri"]): [] for project, rows in rows_by_project.items() for row in rows}
        pairs = list(outcomes)
        exclude_requests = ""
        if hide_requests and watches.has_table(self.db, "peer_asks"):
            exclude_requests = EXCLUDE_PEER_TASKS
        # Each batch needs at most the final preview size per owner.
        for start in range(0, len(pairs), 64):
            batch = pairs[start:start + 64]
            rows = self.db.execute(
                f"""
                WITH selected_owners(prefix, owner) AS (VALUES {", ".join("(?, ?)" for _ in batch)}),
                ranked AS (
                    SELECT events.id, ROW_NUMBER() OVER (PARTITION BY tasks.dri ORDER BY events.id DESC) AS rank
                    FROM tasks JOIN events ON events.task_id = tasks.id
                    JOIN selected_owners ON tasks.project_prefix = selected_owners.prefix
                        AND tasks.dri = selected_owners.owner
                    WHERE {OUTCOME_ACTIONS} AND {ledger.work_records_sql(self.db)} {exclude_requests}
                        AND {activity_deletions.visible_sql(self.db)}
                )
                SELECT tasks.project_prefix AS outcome_project, tasks.dri AS outcome_owner, {ACTIVITY_FIELDS}
                FROM events JOIN tasks ON tasks.id = events.task_id
                WHERE events.id IN (SELECT id FROM ranked WHERE rank <= ?)
                ORDER BY events.id DESC
                """, (*(value for pair in batch for value in pair), self.report_preview_limit),
            ).fetchall()
            for row in rows:
                event = dict(row)
                outcomes[event.pop("outcome_project"), event.pop("outcome_owner")].append(event)
        return outcomes

    def active_project_outcomes(self, people, project, exclude_requests):
        # Merge the two action scans in descending ID order. A busy owner can
        # crowd out the others, so spend at most twice the page's capacity.
        limit = self.report_preview_limit
        outcomes = {(project, person): [] for person in people}
        remaining = dict.fromkeys(people, limit)
        cap = 2 * len(remaining) * limit
        branch = f"""
            SELECT events.id AS eid, tasks.dri FROM events
            CROSS JOIN tasks ON tasks.id = events.task_id
            WHERE events.action = ? AND tasks.project_prefix = ?
                AND tasks.dri IN ({", ".join("?" for _ in people)})
                AND {ledger.work_records_sql(self.db)} {exclude_requests}
                AND {activity_deletions.visible_sql(self.db)}
        """
        args = (project, *people)
        winners = {}
        cutoff = None
        with closing(self.db.execute(
            f"{branch} UNION ALL {branch} ORDER BY eid DESC", ("done", *args, "decide", *args),
        )) as rows:
            for count, (event_id, person) in enumerate(rows, 1):
                if person in remaining:
                    winners[event_id] = person
                    remaining[person] -= 1
                    if not remaining[person]:
                        del remaining[person]
                if not remaining:
                    break
                if count == cap:
                    # Resume below the last yielded row, even if it was surplus.
                    cutoff = event_id
                    break

        if winners:
            marks = ", ".join("?" for _ in winners)
            for row in self.db.execute(
                f"{ACTIVITY_SELECT} WHERE events.id IN ({marks}) ORDER BY events.id DESC", tuple(winners),
            ):
                outcomes[project, winners[row["id"]]].append(row)
        if cutoff is not None:
            for person, needed in remaining.items():
                outcomes[project, person].extend(self.recent_report_outcomes(
                    person, project, exclude_requests=exclude_requests, before_id=cutoff, limit=needed,
                ))
        return outcomes

    def report_outcome_owners(self, owners, project, exclude_requests, watcher):
        """Read presence for the selected page without fetching any event bodies."""
        if not owners:
            return set()
        marks = ", ".join("?" for _ in owners)
        exclude_watched = f"AND NOT {self.ticket_watch_sql('tasks')}" if watcher else ""
        watch_args = (watcher,) if watcher else ()
        rows = self.db.execute(
            f"""
            SELECT DISTINCT tasks.dri FROM tasks
            WHERE tasks.project_prefix = ? AND tasks.dri IN ({marks})
              AND {ledger.work_records_sql(self.db)} {exclude_requests} {exclude_watched}
              AND EXISTS (
                  SELECT 1 FROM events WHERE events.task_id = tasks.id
                    AND {OUTCOME_ACTIONS} AND {activity_deletions.visible_sql(self.db)}
              )
            """, (project, *owners, *watch_args),
        )
        return {row["dri"] for row in rows}

    def recent_report_outcomes(self, owner, project, *, exclude_requests="", watcher=None, combined_active=False,
                               before_id=None, limit=None):
        exclude_watched = f"AND NOT {self.ticket_watch_sql('tasks')}" if watcher else ""
        watch_args = (watcher,) if watcher else ()
        scope = f"""tasks.dri = ? AND tasks.project_prefix = ?
            AND {ledger.work_records_sql(self.db)} {exclude_requests} {exclude_watched}
            AND {activity_deletions.visible_sql(self.db)}"""
        if combined_active and not tasks_storage.batch_combined_outcomes(self.db):
            # Keep SQLite's outer scan on this owner's tasks as the combined view traverses projects.
            return self.db.execute(
                f"""
                WITH recent AS (
                    SELECT events.id FROM tasks CROSS JOIN events
                    WHERE events.task_id = tasks.id AND events.action IN ('done', 'decide') AND {scope}
                    ORDER BY events.id DESC LIMIT ?
                )
                {ACTIVITY_SELECT}
                WHERE events.id IN (SELECT id FROM recent)
                ORDER BY events.id DESC
                """, (owner, project, *watch_args, self.report_preview_limit),
            ).fetchall()

        # Read each action in event ID order before combining the small results.
        args = (owner, project, *watch_args)
        if before_id is not None:
            scope += " AND events.id < ?"
            args += (before_id,)
        if limit is None:
            limit = self.report_preview_limit
        recent_ids = f"""
            SELECT events.id FROM events JOIN tasks ON tasks.id = events.task_id
            WHERE events.action = ? AND {scope}
            ORDER BY events.id DESC LIMIT ?
        """
        return self.db.execute(
            f"""
            WITH completions AS ({recent_ids}), decisions AS ({recent_ids})
            {ACTIVITY_SELECT}
            WHERE events.id IN (SELECT id FROM completions UNION ALL SELECT id FROM decisions)
            ORDER BY events.id DESC LIMIT ?
            """, ("done", *args, limit, "decide", *args, limit, limit),
        ).fetchall()

    @staticmethod
    def ticket_watch_sql(task):
        return f"""EXISTS (
            SELECT 1 FROM task_watches WHERE watcher = ? AND task_id = {task}.id
        )"""

    def watch_owner_scope(self, project, owner, *, require_profile=False):
        if project == projects.DEFAULT and self.project_roster is not None:
            writers = projects.writer_roster(self.db, self.project_roster)
            roster = tuple(projects.roster_owners(self.db, writers))
            members = f" OR {owner} IN ({', '.join('?' for _ in roster)})" if roster else ""
            return f"""(EXISTS (
                SELECT 1 FROM board_principals WHERE ledger_key = {owner} AND kind = 'human'
            ){members})""", roster
        if require_profile:
            return f"""(
                EXISTS (SELECT 1 FROM board_principals WHERE ledger_key = {owner})
                OR EXISTS (SELECT 1 FROM board_assignee_imports WHERE ledger_key = {owner})
            )""", ()
        return "TRUE", ()

    def watchable_assignee(self, owner, project):
        scope, args = self.watch_owner_scope(project, "candidate.owner", require_profile=True)
        return self.db.execute(
            f"WITH candidate(owner) AS (VALUES (CAST(? AS TEXT))) SELECT 1 FROM candidate WHERE {scope}",
            (owner, *args),
        ).fetchone() is not None

    def watched_person_queue_scope(self, watcher, project):
        scopes, args = [], [watcher]
        for prefix in [project] if project is not None else self.report_projects():
            scope, bindings = self.watch_owner_scope(prefix, "tasks.dri", require_profile=True)
            scopes.append(f"(tasks.project_prefix = ? AND ({scope}))")
            args.extend((prefix, *bindings))
        followed = "EXISTS (SELECT 1 FROM assignee_watches WHERE watcher = ? AND owner = tasks.dri)"
        return f"{followed} AND ({' OR '.join(scopes) or 'FALSE'})", args

    def watched_ticket_scope(self, watcher, project, task, hide_requests):
        clauses, args = [], [watcher, watcher]
        for prefix in [project] if project is not None else self.report_projects():
            scope, bindings = self.watch_owner_scope(prefix, f"{task}.dri")
            clauses.append(f"({task}.project_prefix = ? AND ({task}.dri = '' OR ({scope})))")
            args.extend((prefix, *bindings))
        goal_watch = f"""EXISTS (
            SELECT 1 FROM goal_watches WHERE watcher = ? AND task_id = {task}.id
              AND {self.watchable_goal_sql(task)}
        )"""
        scope = f"({self.ticket_watch_sql(task)} OR {goal_watch}) AND ({' OR '.join(clauses) or 'FALSE'})"
        if hide_requests:
            scope += f" AND NOT EXISTS (SELECT 1 FROM peer_asks WHERE task_id = {task}.id)"
        return scope, args

    @staticmethod
    def watchable_goal_sql(task):
        return f"""(
            EXISTS (SELECT 1 FROM task_goals WHERE task_id = {task}.id AND retired = 0)
            OR EXISTS (SELECT 1 FROM goal_outcomes WHERE legacy_task_id = {task}.id
                AND project = {task}.project_prefix AND work_conversion_event_id IS NULL)
        )"""

    def watched_tickets(self, watcher, owner, project, *, before, limit, hide_requests=False, answer_projection=None,
                        local_watchers=None):
        scope, args = self.watched_ticket_scope(watcher, project, "current", hide_requests)
        cursor = "AND id < ?" if before is not None else ""
        cursor_args = (before,) if before is not None else ()
        rows = self.db.execute(
            f"""WITH current AS ({ledger.current_tasks_sql(self.db)})
                SELECT current.*,
                    (SELECT {watches.PROJECTED_WATCH_MODE_SQL}
                     FROM task_watches WHERE task_id = current.id AND watcher = ?) AS watch_mode,
                    (SELECT {watches.GOAL_PROJECTED_WATCH_MODE_SQL}
                     FROM goal_watches WHERE task_id = current.id AND watcher = ?
                       AND {self.watchable_goal_sql("current")}) AS goal_watch_mode
                FROM current WHERE {scope} AND dri = ? {cursor}
                ORDER BY id DESC LIMIT ?""",
            (watcher, watcher, *args, owner, *cursor_args, limit + 1),
        ).fetchall()

        def render(visible):
            tasks = self.report_task_rows(visible, answer_projection=answer_projection, local_watchers=local_watchers)
            for task, row in zip(tasks, visible, strict=True):
                task["watch_mode"] = row["watch_mode"] or watches.WATCH_OFF
                task["goal_watch_mode"] = row["goal_watch_mode"] or watches.WATCH_OFF
            return tasks

        return page(rows, limit, "id", render)

    def watching_reports(self, watcher, *, project, before, limit, hide_requests, summary=False,
                         answer_projection=None):
        followed, renderers = {}, {}
        group = {}
        prefixes = [project] if project is not None else self.report_projects()
        for prefix in prefixes:
            rows, _, render = self.project_reports(
                "watching", None, None, prefix, hide_requests, None, watcher=watcher,
                summary_view="watching" if summary else None, viewer=watcher, answer_projection=answer_projection,
            )
            renderers[prefix] = render
            for row in rows:
                followed.setdefault(row["dri"], {})[prefix] = row
                group.setdefault(row["dri"], set()).add(prefix)

        scope, args = self.watched_ticket_scope(watcher, project, "tasks", hide_requests)
        ticket_groups = self.db.execute(
            f"""SELECT DISTINCT tasks.dri, tasks.project_prefix FROM tasks
                WHERE {scope} AND {ledger.work_records_sql(self.db)}""", args,
        )
        for row in ticket_groups:
            group.setdefault(row["dri"], set()).add(row["project_prefix"])

        # Paginate the union of the eligible, deduplicated owner keys.
        ordered = sorted(("0:" + owner, owner) for owner in group if before is None or "0:" + owner > before)
        selected = [owner for _, owner in ordered[:limit]]
        local_watchers = local_dri.ready_pairs(self.db, {
            (owner, prefix)
            for owner in selected if owner.startswith("local-dri:")
            for prefix in group[owner]
        })
        items = []
        for owner in selected:
            scopes = followed.get(owner, {})
            entries = [
                renderers[prefix]([row], combining=project is None, local_watchers=local_watchers)[0]
                for prefix, row in scopes.items()
            ]
            if entries and project is None:
                entry = self.combine_project_reports(
                    owner, scopes, entries, hide_requests, summary_view="watching" if summary else None,
                    answer_projection=answer_projection,
                )
            elif entries:
                entry = entries[0]
            else:
                entry = {"owner": owner, "profile": profiles.visible_by_keys(self.db, [owner], self.base).get(owner)}
            entry.update(
                watching_person=bool(entries),
                watched_tickets=self.watched_tickets(
                    watcher, owner, project, before=None, limit=10, hide_requests=hide_requests,
                    answer_projection=answer_projection, local_watchers=local_watchers,
                ),
                projects=sorted(group[owner]),
            )
            items.append(entry)
        result = {"items": items, "next_cursor": ordered[limit - 1][0] if len(ordered) > limit else None}
        if summary and project is None:
            result["visibility_id"] = self.report_visibility_id(prefixes)
        return result

    def report_task_rows(self, rows, *, answer_projection=None, disclose_answers=True, local_watchers=None):
        tasks = self.task_rows(rows, include_report_fields=True, include_release_results=True,
                               answer_projection=answer_projection, disclose_answers=disclose_answers,
                               local_watchers=local_watchers)
        for task in tasks:
            if task["state"] == "human_review":
                # Pending questions are available in the recipient's notifications.
                task.pop("details", None)
                task.update(note="", waiting_on=None, waiting_profile=None, context={}, links=[], event_id=None)
        return tasks

    def summary_actionable(self, viewer):
        if viewer is None:
            return "FALSE", ()
        ready = self.ready_peer_work("current", "state", "dri")
        decision = "(state = 'human_review' AND waiting_on = ?)"
        peer = f"({ready} AND dri = ?)"
        attention = f"""(state IN ('waiting', 'in_progress') AND EXISTS (
            SELECT 1 FROM attention_requests WHERE task_id = current.id AND recipient = ?
              AND handled_at IS NULL AND canceled_at IS NULL AND {ATTENTION_DUE}
        ))"""
        return f"({decision} OR {peer} OR {attention})", (viewer, viewer, viewer, *reminder_clock(pacific_day(ledger.timestamp())))

    def summary_rank_sql(self, actionable, owners_sql, current_work):
        ready_peer = self.ready_peer_work("current", "state", "dri")
        priority = ledger.PRIORITY_ORDER_SQL.replace("tasks.priority", "current.priority")
        timestamp = ledger.event_time_sql
        return f"""work AS (
                        SELECT current.*, {actionable} AS actionable,
                               CASE WHEN state = 'in_progress' THEN 0 WHEN {ready_peer} THEN 1 ELSE 2 END AS bucket,
                               {priority} AS priority_rank,
                               {tasks_storage.greatest(self.db)}({timestamp('current.at')}, COALESCE((
                                   SELECT {timestamp('progress.at')} FROM events AS progress
                                   WHERE progress.id = ({owner_progress.event_sql(self.db, 'current')})
                               ), '')) AS meaningful_at
                        FROM current WHERE dri IN ({owners_sql}) AND ({current_work})
                    ), ranked AS (
                        SELECT work.*,
                               ROW_NUMBER() OVER (
                                   PARTITION BY dri, bucket, (bucket = 2 AND actionable)
                                   ORDER BY priority_rank, meaningful_at DESC, event_id DESC
                               ) AS bucket_rank,
                               ROW_NUMBER() OVER (
                                   PARTITION BY dri, actionable ORDER BY priority_rank, meaningful_at DESC, event_id DESC
                               ) AS action_rank
                        FROM work
                    )
                SELECT * FROM ranked WHERE bucket_rank <= ? OR (actionable AND action_rank = 1)"""

    def summary_report_candidates(self, current, project, owners, current_work, watch_args, viewer):
        actionable, action_args = self.summary_actionable(viewer)
        marks = ", ".join("?" for _ in owners)
        ranked = self.summary_rank_sql(actionable, marks, current_work)
        return self.db.execute(
            f"WITH current AS ({current}),\n                    {ranked}",
            (project, *action_args, *owners, *watch_args, self.report_preview_limit),
        ).fetchall()

    def fits_public_summary(self, names, view, summary_view, before, limit, hide_requests,
                            personal_owner, owner, watcher, viewer):
        return (
            tasks_storage.share_summary_previews(self.db) and self.public_reader and self.principal is None
            and view == summary_view == "active" and before is None and limit is not None
            and not hide_requests and personal_owner is None and owner is None and watcher is None
            and viewer is None and self.report_preview_limit == 3 and len(names) <= limit
        )

    def roster_summary_rows(self, statement, page, parameters, ready_peer):
        # Reuse the materialized current rows for previews. Keep owners with no preview.
        ranked = self.summary_rank_sql(
            "FALSE", "SELECT dri FROM page_rows WHERE task_count > 0", f"state = 'in_progress' OR {ready_peer}",
        )
        cursor = self.db.execute(
            f"""{statement}, page_rows AS MATERIALIZED ({page}), previews AS (WITH {ranked})
                SELECT page_rows.*, NULL AS preview_start, previews.* FROM page_rows
                LEFT JOIN previews ON previews.dri = page_rows.dri ORDER BY page_rows.dri""",
            (*parameters, self.report_preview_limit),
        )
        # Both halves contain dri. Split by position before mapping either half by name.
        columns = [column[0] for column in cursor.description]
        split = columns.index("preview_start")
        rows, previews = [], {}
        for item in cursor:
            person = item["dri"]
            if person not in previews:
                rows.append(dict(zip(columns[:split], item[:split])))
                previews[person] = []
            if item[split + 1] is not None:
                previews[person].append(dict(zip(columns[split + 1:], item[split + 1:])))
        return rows, previews

    @staticmethod
    def summary_ranked_rows(rows, tasks):
        return [
            (row["bucket"], (row["priority_rank"], -datetime.fromisoformat(row["meaningful_at"] + "+00:00").timestamp(),
                             -row["event_id"]), bool(row["actionable"]), task)
            for row, task in zip(rows, tasks, strict=True)
        ]

    def summary_preview(self, rows, view):
        candidates = list(rows)
        reserved = min((row for row in candidates if row[2]), default=None, key=lambda row: row[1])
        ordered = sorted(
            (row for row in candidates if row is not reserved and (row[0] < 2 or (view != "active" and not row[2]))),
            key=lambda row: row[:2],
        )
        result = [reserved[3]] if reserved is not None else []
        if result and result[0]["state"] == "human_review":
            result[0] = {**result[0], "summary_needs_decision": True}
        return result + [row[3] for row in ordered[:self.report_preview_limit - len(result)]]

    def reports(self, *, view, before, limit, project=projects.DEFAULT, hide_requests=False, personal_owner=None,
                summary=False, viewer=None, answer_projection=None):
        summary_view = view if summary else None
        human_cutoff, goal_window = None, None
        if summary_view in ("active", "all"):
            now = datetime.fromisoformat(ledger.timestamp()).replace(tzinfo=None)
            cutoff = now - timedelta(hours=24)
            goal_window = (cutoff.isoformat(), now.isoformat())
            if summary_view == "active":
                human_cutoff = cutoff.isoformat(timespec="microseconds")
        if project is None:
            return self.all_project_reports(
                view, before, limit, hide_requests, personal_owner, summary_view=summary_view, viewer=viewer,
                human_cutoff=human_cutoff, goal_window=goal_window, answer_projection=answer_projection,
            )
        rows, order, render = self.project_reports(
            view, before, limit, project, hide_requests, personal_owner, summary_view=summary_view, viewer=viewer,
            human_cutoff=human_cutoff, goal_window=goal_window, answer_projection=answer_projection,
        )
        return page(rows, limit, order, render)

    def report_projects(self):
        scope, bindings = self.project_visibility("projects.prefix")
        if not self.local_links or tasks_storage.has_table(self.db, "board_settings"):
            # One unique settings key per project. Avoid a hash anti-join over all settings.
            scope = f"""({scope}) AND COALESCE((
                SELECT {projects.RESTORED_AT_SQL} IS NOT NULL FROM board_settings AS lifecycle
                WHERE {projects.lifecycle_key_sql("projects.prefix")}
            ), TRUE)"""
        return [row["prefix"] for row in self.db.execute(
            f"SELECT prefix FROM projects WHERE {scope} ORDER BY prefix", bindings,
        )]

    def report_visibility_id(self, prefixes):
        # Compare pages using the same ordered project selection that produced the rows.
        return hashlib.sha256(json.dumps([self.principal, prefixes]).encode()).hexdigest()

    def all_project_reports(self, view, before, limit, hide_requests, personal_owner, *, summary_view=None,
                            viewer=None, human_cutoff=None, goal_window=None, answer_projection=None):
        timing = self.report_timing
        scopes = {}
        owners = {}
        scoped_view = "recent" if view == "recent" else "all"
        prefixes = self.report_projects()
        for project in prefixes:
            rows, _, render = self.project_reports(
                scoped_view, None, None, project, hide_requests, personal_owner,
                summary_view=summary_view, viewer=viewer, human_cutoff=human_cutoff, goal_window=goal_window,
                answer_projection=answer_projection,
            )
            scopes[project] = render
            for row in rows:
                owners.setdefault(row["dri"], {})[project] = row

        def cursor(owner, rows):
            if personal_owner == owner:
                return "0:" + owner
            if view == "all" or personal_owner:
                rank = int(not any(row["is_active"] for row in rows.values())) + int(bool(personal_owner))
                return f"{rank}:{owner}"
            return owner

        # Combined Last activity uses the highest visible event ID, even for imported timestamps.
        ordered = sorted(
            (cursor(owner, rows), owner) for owner, rows in owners.items()
            if self.report_owner_visible(owner, rows, view, personal_owner)
            and (human_cutoff is None or max(
                rows.values(), key=lambda row: row["summary_activity_id"] or 0,
            )["summary_activity_recent"])
        )
        remaining = [(key, owner) for key, owner in ordered if before is None or key > before]
        selected = [owner for _, owner in remaining[:limit]]
        rows_by_project = {}
        for owner in selected:
            for project, row in owners[owner].items():
                rows_by_project.setdefault(project, []).append(row)
        outcomes = None
        if summary_view == "active" and tasks_storage.batch_combined_outcomes(self.db):
            if timing is not None:
                started = timing.begin()
            outcomes = self.combined_active_outcomes(rows_by_project, hide_requests)
            if timing is not None:
                timing.add("recent", started)
        defer_tasks = self.report_outcome_presence and summary_view == "all" and len(rows_by_project) > 1
        by_project = {
            project: {entry["owner"]: entry for entry in scopes[project](
                rows, combining=True, outcomes_by_pair=outcomes, defer_tasks=defer_tasks,
            )}
            for project, rows in rows_by_project.items()
        }
        pending_pages = None
        if summary_view == "active":
            pending_pages = self.summary_pending_pages({
                owner: owners[owner] for owner in selected
                if any(row["report_count"] for row in owners[owner].values())
            }, combined=True, hide_requests=hide_requests)
        previews = self.combined_team_previews(selected, owners, by_project, answer_projection) if defer_tasks else {}
        items = []
        for owner in selected:
            project_rows = owners[owner]
            entries = [by_project[project][owner] for project in project_rows]
            items.append(self.combine_project_reports(
                owner, project_rows, entries, hide_requests, summary_view=summary_view, answer_projection=answer_projection,
                pending_pages=pending_pages, preview=previews.get(owner),
            ))
        return {
            "items": items,
            "next_cursor": remaining[limit - 1][0] if len(remaining) > limit else None,
            **({"visibility_id": self.report_visibility_id(prefixes)} if summary_view else {}),
        }

    def combined_team_previews(self, selected, owners, by_project, answer_projection):
        # Rank across visible projects first. Only load details for the returned
        # tasks (at most 20 owners times 10 tasks), in the same order.
        previews = {owner: [] for owner in selected}
        rows = []
        for owner in selected:
            work = (rank for project in owners[owner] for rank in by_project[project][owner]["ranked_work"])
            rows.extend(self.summary_preview(work, "all"))
        tasks = self.report_task_rows(rows, answer_projection=answer_projection, disclose_answers=False)
        for row, task in zip(rows, tasks, strict=True):
            if "summary_needs_decision" in row.keys():
                task["summary_needs_decision"] = True
            previews[row["dri"]].append(task)
        return previews

    def combine_project_reports(self, owner, project_rows, entries, hide_requests, *, summary_view=None,
                                answer_projection=None, pending_pages=None, preview=None):
        work = (row for entry in entries for row in entry["ranked_work"])
        if summary_view:
            selected = preview if preview is not None else self.summary_preview(work, summary_view)
        else:
            selected = [task for _, _, task in sorted(work, key=lambda row: row[:2])[:10]]
        outcomes = sorted((event for entry in entries for event in entry.get("recent_outcomes", ())),
                          key=lambda event: event["id"], reverse=True)[:self.report_preview_limit]
        if summary_view and outcomes:
            # Combined summaries only render the outcomes they return.
            outcomes = self.event_rows(outcomes, answer_projection=answer_projection, disclose_answers=False)
        if answer_projection is not None:
            answer_projection.disclose_loaded(task["event_id"] for task in selected)
            answer_projection.disclose_loaded(event["id"] for event in outcomes)
        waits = sorted((wait for entry in entries for wait in entry["legacy_peer_waits"]),
                       key=lambda wait: wait["id"], reverse=True)
        activity = [entry["last_activity"] for entry in entries if entry["last_activity"]]
        as_of = [entry["as_of"] for entry in entries if entry["as_of"]]
        report_count = sum(entry["report_count"] for entry in entries)
        pending = {"items": [], "next_cursor": None}
        if report_count:
            pending = pending_pages[owner] if pending_pages is not None else self.pending_reports(
                owner, project_prefixes=project_rows, unlinked=True, hide_requests=hide_requests,
            )
        return {
            "owner": owner,
            "projects": list(project_rows),
            "profile": next((entry["profile"] for entry in entries if entry["profile"]), None),
            "goals": [goal for entry in entries for goal in entry["goals"]],
            "as_of": max(as_of, default=None),
            "last_activity": max(activity, key=lambda event: event["id"], default=None),
            "tasks": selected,
            **({"project_unfinished_counts": {
                project: row["unfinished_count"] for project, row in project_rows.items()
            }} if summary_view else {}),
            "legacy_peer_waits": waits[:10],
            "task_count": sum(entry["task_count"] for entry in entries),
            "task_counts": {state: sum(entry["task_counts"][state] for entry in entries) for state in WORK_STATES},
            **({"has_recent_outcomes": any(entry["has_recent_outcomes"] for entry in entries)}
               if self.report_outcome_presence else {"recent_outcomes": outcomes}),
            "worker_counts": {key: sum(entry["worker_counts"][key] for entry in entries)
                              for key in entries[0]["worker_counts"]},
            "pending_reports": pending["items"],
            "pending_reports_before": pending["next_cursor"],
            "report_count": report_count,
        }

    def project_reports(self, view, before, limit, project, hide_requests, personal_owner, *, owner=None, watcher=None,
                        summary_view=None, viewer=None, human_cutoff=None, goal_window=None, answer_projection=None):
        timing = self.report_timing
        shared_goal_rows = bool(summary_view and (self.principal is not None or self.public_reader))
        current = ledger.current_tasks_sql(self.db) + " WHERE tasks.project_prefix = ?"
        peer_work = watches.has_table(self.db, "peer_asks")
        exclude_requests = ""
        if hide_requests and peer_work:
            exclude_requests = EXCLUDE_PEER_TASKS
            current += " " + exclude_requests
        active_state = f"state IN ({ACTIVE_STATES})"
        unlinked_reports = ""
        if peer_work:
            unlinked_reports = "AND NOT EXISTS (SELECT 1 FROM peer_asks WHERE review_run_id = worker_runs.id)"
            if not hide_requests:
                active_state += " OR (state = 'ready' AND id IN (SELECT task_id FROM peer_asks))"
                active_state += """ OR (state = 'parked' AND EXISTS (
                    SELECT 1 FROM peer_asks WHERE task_id = current.id
                      AND recipient = current.dri AND result_event_id IS NULL))"""
        work_columns = ", ".join(f"COALESCE(work.{state}, 0) AS {state}" for state in WORK_STATES)
        roster = project == projects.DEFAULT and self.project_roster is not None
        names = projects.roster_owners(
            self.db, projects.writer_roster(self.db, self.project_roster),
        ) if roster else {}
        local_dris = watches.has_table(self.db, "local_dris")
        team_only = "AND ledger_key NOT IN (SELECT actor FROM local_dris)" if local_dris else ""
        owner_source = f"""SELECT dri FROM project_tasks WHERE dri <> ''
                           UNION SELECT ledger_key FROM board_principals WHERE kind = 'agent' AND ? = 'T' {team_only}
                           UNION {projects.PROJECT_OWNERS}
                           UNION SELECT recipient FROM legacy_waits
                           UNION SELECT dri FROM runs"""
        owner_args = (project, project, project)
        if local_dris:
            owner_source += " UNION SELECT actor FROM local_dris WHERE project = ?"
            owner_args += (project,)
        if shared_goal_rows:
            owner_source += """
                UNION SELECT owner FROM goal_outcomes
                WHERE project = ? AND legacy_task_id IS NULL AND state = 'open'
            """
            owner_args += (project,)
        if roster:
            owner_args = tuple(names)
            if personal_owner and personal_owner not in names:
                owner_args += (personal_owner,)
            if not owner_args and view not in ("recent", "watching"):
                return [], "dri", lambda visible: []
            owner_source = ("VALUES " + ", ".join("(?)" for _ in owner_args)
                            if owner_args else "SELECT CAST(NULL AS TEXT) WHERE FALSE")
        roster_cte = ""
        if roster and watcher:
            roster_cte = f"roster_members(dri) AS ({owner_source}),"
            owner_args += (project, project)
            owner_source = "SELECT dri FROM roster_members UNION " + """
                    SELECT project_tasks.dri FROM project_tasks
                    JOIN board_principals AS person ON person.ledger_key = project_tasks.dri
                    WHERE person.kind = 'human'
                    UNION SELECT member.dri FROM projects AS member
                    JOIN board_principals AS person ON person.ledger_key = member.dri
                    WHERE person.kind = 'human' AND member.prefix = ?
                    UNION SELECT ownership.principal FROM project_owner_grants AS ownership
                    JOIN board_principals AS person ON person.ledger_key = ownership.principal
                    WHERE person.kind = 'human' AND ownership.project = ?
                """
        elif not roster and personal_owner:
            owner_source += " UNION SELECT ?"
            owner_args += (personal_owner,)
        order = "cursor" if view == "all" or personal_owner else "dri"
        filter_args = () if view == "all" else (view == "active",)
        view_filter = "" if view == "all" else " AND is_active = ?"
        current_work = active_state
        exclude_watched_waits = ""
        watch_args = ()
        if watcher:
            scope, args = self.watch_owner_scope(project, "ordered.dri", require_profile=True)
            view_filter = f""" AND {scope} AND EXISTS (
                SELECT 1 FROM assignee_watches WHERE watcher = ? AND owner = ordered.dri
            )"""
            filter_args = (*args, watcher)
            current_work = f"({active_state}) AND NOT {self.ticket_watch_sql('current')}"
            exclude_watched_waits = f"AND NOT {self.ticket_watch_sql('tasks')}"
            watch_args = (watcher,)
        summary_fields, summary_args, summary_total = "", (), ""
        owner_active = """(COALESCE(work.task_count, 0) > 0 OR reports.dri IS NOT NULL
                            OR legacy_waits.recipient IS NOT NULL
                            OR COALESCE(runs.running_builds, 0) > 0 OR COALESCE(runs.running_reviews, 0) > 0)"""
        if summary_view:
            compact_work = self.summary_current_work("current", "state", "dri")
            current_work = compact_work if not watcher else f"({compact_work}) AND NOT {self.ticket_watch_sql('current')}"
            actionable, summary_args = self.summary_actionable(viewer)
            ready_peer = self.ready_peer_work("current", "state", "dri")
            summary_fields = f""", COUNT(CASE WHEN state <> 'done' THEN 1 END) AS unfinished_count,
                COUNT(CASE WHEN state = 'in_progress' OR {ready_peer} OR {actionable} THEN 1 END) AS active_count"""
            summary_total = ", COALESCE(work.unfinished_count, 0) AS unfinished_count"
            owner_active = "(COALESCE(work.active_count, 0) > 0)"
        rank = "CASE WHEN is_active THEN '0:' ELSE '1:' END"
        rank_args = ()
        if personal_owner:
            rank = "CASE WHEN dri = ? THEN '0:' WHEN is_active THEN '1:' ELSE '2:' END"
            rank_args = (personal_owner,)
            if view not in ("all", "recent"):
                view_filter = " AND (is_active = ? OR dri = ?)"
                filter_args += (personal_owner,)
        recent_cte, recent_args = "", ()
        recent_cutoff = None
        summary_owners = "owners"
        goal_cte, goal_join, goal_args = "", "", ()
        if goal_window is not None:
            goal_actors, goal_args = goal_list_evidence.recent_completion_actors_sql(
                self.db, project, self.principal, goal_window,
            )
            goal_cte = f"recent_goal_actors AS ({goal_actors}),"
            goal_join = "LEFT JOIN recent_goal_actors AS goal_work ON goal_work.dri = owners.dri"
            owner_active = f"({owner_active} OR goal_work.dri IS NOT NULL)"
            if not roster:
                summary_owners = "(SELECT dri FROM owners UNION SELECT dri FROM recent_goal_actors) AS owners"
        if view == "recent":
            recent_cutoff = (datetime.fromisoformat(ledger.timestamp()) - timedelta(hours=1)).isoformat(
                timespec="seconds",
            ).replace("+00:00", "Z")
            linked_reviews = ""
            if peer_work and not hide_requests:
                linked_reviews = f"""
                    UNION SELECT current.dri
                    FROM current JOIN peer_asks ON peer_asks.task_id = current.id
                    JOIN tasks AS source ON source.id = peer_asks.source_task_id
                      AND source.project_prefix = current.project_prefix
                    WHERE current.state IN ('ready', 'waiting', 'in_progress', 'parked')
                      AND (peer_asks.review_run_id IS NOT NULL OR (
                          SELECT COUNT(*) FILTER (
                              WHERE (action = 'add' AND {tasks_storage.json_value('context', 'manual_review')} IS NOT NULL)
                                 OR (action = 'log' AND {tasks_storage.json_value('context', 'stamp_review')} IS NOT NULL)
                          ) > 0 FROM events WHERE task_id = current.id))
                """
            recent_cte = f"""recent_signals AS (
                SELECT current.dri
                FROM current JOIN board_principals AS person ON person.ledger_key = current.dri
                JOIN events AS progress ON progress.id = ({owner_progress.event_sql(self.db, 'current')})
                WHERE current.state IN ('waiting', 'in_progress') AND progress.at >= ?
                  AND (person.kind = 'human' OR (person.kind = 'agent' AND current.dri LIKE 'local-dri:%'))
                UNION SELECT dri FROM current WHERE state = 'human_review'
                UNION SELECT current.dri FROM current JOIN worker_runs ON worker_runs.task_id = current.id
                WHERE current.display_state <> 'closed' AND worker_runs.role = 'review'
                  AND worker_runs.status IN ('planned', 'running', 'reported') {unlinked_reports}
                {linked_reviews}
            ),"""
            recent_args = (recent_cutoff,)
            eligible = [
                "dri IN (SELECT dri FROM recent_signals)",
                """dri IN (SELECT ledger_key FROM board_principals
                           WHERE kind = 'agent' AND ledger_key NOT LIKE 'local-dri:%')""",
            ]
            if roster:
                summary_owners = "(SELECT dri FROM owners UNION SELECT dri FROM recent_signals) AS owners"
                eligible.append("""dri IN (
                    SELECT dri FROM owners WHERE dri NOT LIKE 'local-dri:%'
                      AND dri NOT IN (SELECT ledger_key FROM board_principals WHERE kind = 'human')
                )""")
            view_filter = " AND (" + " OR ".join(eligible) + ")"
            filter_args = ()
        owner_filter = "" if owner is None else " AND dri = ?"
        owner_filter_args = () if owner is None else (owner,)
        roster_filter, roster_args = "", ()
        if tasks_storage.has_table(self.db, "project_dri_removals"):
            roster_filter = """ AND NOT EXISTS (
                SELECT 1 FROM project_dri_removals AS removal
                WHERE removal.project = ? AND removal.principal = ordered.dri
            )"""
            roster_args = (project,)
        paging = "" if limit is None else "LIMIT ?"
        paging_args = () if limit is None else (limit + 1,)
        activity_fields, activity_join, activity_args = "", "", ()
        if human_cutoff is not None:
            # Match last_activity's work-record scope before applying the page limit.
            # Guard the lookup itself so SQLite skips it for nonhuman owners.
            activity_fields = f""",
                COALESCE(person.kind = 'human', FALSE) AS summary_human,
                latest.id AS summary_activity_id, latest.at AS summary_activity_at,
                CASE WHEN person.kind = 'human' THEN COALESCE({ledger.event_time_sql('latest.at')} > ?, FALSE)
                     ELSE TRUE END AS summary_activity_recent"""
            activity_join = f"""LEFT JOIN board_principals AS person ON person.ledger_key = summary.dri
                LEFT JOIN events AS latest ON latest.id = CASE WHEN person.kind = 'human' THEN (
                    {tasks_storage.summary_human_activity_sql(self.db)}
                ) END"""
            activity_args = (human_cutoff,)
            if view == "active":
                view_filter += " AND summary_activity_recent"
        # Only Project T has a resolved roster bounding every owner before ranking.
        share_current = roster and self.fits_public_summary(
            names, view, summary_view, before, limit, hide_requests, personal_owner, owner, watcher, viewer,
        )
        rollup_current = f"current AS ({current})"
        if summary_view == "active" and not watcher and tasks_storage.narrow_rollup(self.db, view):
            # A shared preview needs complete task rows. Other reads hydrate selected owners later.
            columns = "*" if share_current else "id, dri, state, display_state, at, context, waiting_on, project_prefix"
            rollup_current = f"""current AS MATERIALIZED (
                SELECT {columns}
                FROM ({current}){tasks_storage.active_rollup_filter(self.db)}
            )"""
        if timing is not None:
            started = timing.begin()
        run_id, receipt = subagent_receipt(self.db, indexed=True)
        statement = f"""
            WITH {rollup_current},
                 project_tasks AS (
                     SELECT id, dri FROM tasks WHERE project_prefix = ? AND {ledger.work_records_sql(self.db)}
                 ),
                 legacy_waits AS (
                     SELECT peer.ledger_key AS recipient, MAX(tasks.at) AS updated
                     FROM current AS tasks {self._PEER_WAIT_JOIN}
                     WHERE {self._PEER_WAIT_CONDITIONS}
                       AND {tasks_storage.json_value('tasks.context', 'peer_ask_ticket')} IS NULL
                       {exclude_watched_waits}
                     GROUP BY peer.ledger_key
                 ),
                 work AS (
                     SELECT dri, {WORK_COUNTS},
                            COUNT(CASE WHEN {current_work} THEN 1 END) AS task_count,
                            MAX(CASE WHEN {active_state} THEN at END) AS updated {summary_fields}
                     -- Completed work contributes neither counts nor an active update.
                     FROM current WHERE state <> 'done' GROUP BY dri
                 ),
                 reports AS (
                     SELECT current.dri, COUNT(*) AS report_count, MAX(worker_runs.reported_at) AS updated
                     -- Filter reported runs before looking up their current task state.
                     FROM worker_runs CROSS JOIN current
                     WHERE worker_runs.status = 'reported' AND current.id = worker_runs.task_id
                       AND current.display_state <> 'closed'
                       {unlinked_reports}
                     GROUP BY current.dri
                 ),
                 launches AS MATERIALIZED (
                     -- Parse receipts once per scoped task. Repeated launch events count separately.
                     SELECT launch.task_id, launch.actor, {run_id} AS run_id, current.display_state
                     FROM (SELECT DISTINCT task_id FROM worker_runs) AS run_tasks
                     CROSS JOIN current CROSS JOIN events AS launch
                     WHERE current.id = run_tasks.task_id AND launch.task_id = run_tasks.task_id
                       AND {receipt}
                 ),
                 runs AS (
                     SELECT current.actor AS dri, {WORKER_COUNTS}
                     FROM launches AS current CROSS JOIN worker_runs
                     WHERE worker_runs.id = current.run_id AND worker_runs.task_id = current.task_id
                       {unlinked_reports}
                     GROUP BY current.actor
                 ),
                 {roster_cte}
                 owners(dri) AS ({owner_source}),
                 {recent_cte}
                 {goal_cte}
                 summary AS (
                     SELECT owners.dri, {work_columns}, COALESCE(work.task_count, 0) AS task_count,
                            COALESCE(reports.report_count, 0) AS report_count,
                            COALESCE(runs.recorded_runs, 0) AS recorded_runs,
                            COALESCE(runs.running_builds, 0) AS running_builds,
                            COALESCE(runs.launched_builds, 0) AS launched_builds,
                            COALESCE(runs.running_reviews, 0) AS running_reviews,
                            COALESCE(runs.launched_reviews, 0) AS launched_reviews,
                            legacy_waits.recipient IS NOT NULL AS has_legacy_waits,
                            NULLIF({tasks_storage.greatest(self.db)}(
                                COALESCE(work.updated, ''), COALESCE(reports.updated, ''), COALESCE(legacy_waits.updated, '')
                            ), '') AS as_of,
                            {owner_active} AS is_active {summary_total}
                     FROM {summary_owners}
                     LEFT JOIN work ON work.dri = owners.dri
                     LEFT JOIN reports ON reports.dri = owners.dri
                     LEFT JOIN runs ON runs.dri = owners.dri
                     LEFT JOIN legacy_waits ON legacy_waits.recipient = owners.dri
                     {goal_join}
                 ),
                 ordered AS (
                     SELECT summary.*, ({rank}) || dri AS cursor {activity_fields}
                     FROM summary {activity_join}
                 )
            """
        page_sql = f"""SELECT * FROM ordered WHERE {order} > ?{view_filter}{owner_filter}{roster_filter}
            ORDER BY {order} {paging}
            """
        parameters = (project, project, *watch_args, *watch_args, *summary_args, *owner_args, *recent_args, *goal_args,
                      *rank_args, *activity_args, before or "", *filter_args, *owner_filter_args, *roster_args,
                      *paging_args)
        previews = None
        if share_current:
            rows, previews = self.roster_summary_rows(statement, page_sql, parameters, ready_peer)
        else:
            rows = tasks_storage.summary_rows(
                self.db, statement + page_sql, parameters, prepare=summary_view == "active" and not watcher and not roster,
            )
        if timing is not None:
            timing.add("owner", started)

        def render(visible, *, combining=False, local_watchers=None, outcomes_by_pair=None, defer_tasks=False):
            people = [row["dri"] for row in visible]
            if (summary_view == "active" and project and not combining and not watcher
                    and not self.report_outcome_presence and tasks_storage.batch_project_outcomes(self.db, len(people))):
                if timing is not None:
                    started = timing.begin()
                outcomes_by_pair = self.active_project_outcomes(people, project, exclude_requests)
                if timing is not None:
                    timing.add("recent", started)
            activities = None
            if self.report_outcome_presence:
                # Activity covers all work, while outcomes respect request and watch filters.
                activities = self.report_last_activity(people, project)
                outcome_owners = self.report_outcome_owners(people, project, exclude_requests, watcher)
            elif summary_view == "active" and project:
                eligible = [
                    row["dri"] for row in visible if human_cutoff is None or not row["summary_human"]
                ]
                if tasks_storage.batch_last_activity(self.db, len(eligible)):
                    if timing is not None:
                        started = timing.begin()
                    activities = self.report_last_activity(eligible, project)
                    if timing is not None:
                        timing.add("last", started)
            directory = profiles.visible_by_keys(self.db, people, self.base)
            if not summary_view and local_watchers is None:
                local_watchers = local_dri.ready_pairs(self.db, {
                    (row["dri"], project)
                    for row in visible if row["in_progress"] and row["task_count"]
                    and directory.get(row["dri"], {}).get("dri_kind") == "local"
                })
            goal_summaries = goals.report_summaries(
                self.db, project, people, exclude_watched_by=watcher,
                include_latest_review=shared_goal_rows or self.principal is not None,
                summary_rows=shared_goal_rows, principal=self.principal,
                review_evidence=partial(self.goal_event_evidence, answer_projection=answer_projection) if shared_goal_rows else None,
            )
            if shared_goal_rows:
                goal_summaries = self.summary_goal_rows(
                    project, people, goal_summaries, answer_projection=answer_projection,
                )
            summaries = {}
            if summary_view and (active_people := [row["dri"] for row in visible if row["task_count"]]):
                # Public Active has no viewer reservation. Skip rows summary_preview
                # would discard, without narrowing the rollup or its counts.
                preview_work = current_work
                if self.public_reader and summary_view == "active" and viewer is None and not watcher:
                    preview_work = f"(state = 'in_progress' OR {ready_peer})"
                if timing is not None:
                    started = timing.begin()
                if previews is None:
                    candidates = self.summary_report_candidates(
                        current, project, active_people, preview_work, watch_args, viewer,
                    )
                else:
                    candidates = [item for person in active_people for item in previews[person]]
                if timing is not None:
                    timing.add("rank", started)
                tasks = candidates if defer_tasks else self.report_task_rows(
                    candidates, answer_projection=answer_projection, disclose_answers=False, local_watchers=local_watchers,
                )
                ranked_candidates = self.summary_ranked_rows(candidates, tasks)
                for row, ranked in zip(candidates, ranked_candidates, strict=True):
                    summaries.setdefault(row["dri"], []).append(ranked)
            pending_pages = None
            if summary_view == "active" and project and not combining and not watcher:
                pending_pages = self.summary_pending_pages({
                    row["dri"]: (project,) for row in visible if row["report_count"]
                }, hide_requests=hide_requests)
            results = []
            for row in visible:
                person = row["dri"]
                profile = directory.get(person)
                active = []
                if row["task_count"] and not summary_view:
                    work_order = "CASE state WHEN 'human_review' THEN 0 WHEN 'waiting' THEN 1 WHEN 'parked' THEN 1 ELSE 2 END"
                    work_args = ()
                    if recent_cutoff and profile and (profile["kind"] == "human" or profile.get("dri_kind") == "local"):
                        work_order = f"""CASE WHEN state = 'human_review' THEN 0
                            WHEN state IN ('waiting', 'in_progress') AND (
                                SELECT at FROM events AS progress
                                WHERE progress.id = ({owner_progress.event_sql(self.db, 'current')})
                            ) >= ? THEN 1
                            WHEN state IN ('waiting', 'parked') THEN 2 ELSE 3 END"""
                        work_args = (recent_cutoff,)
                    active = self.db.execute(
                        f"""WITH current AS ({current})
                            SELECT current.*, {work_order} AS report_rank
                            FROM current WHERE dri = ? AND ({current_work})
                            ORDER BY report_rank, event_id DESC LIMIT 10""",
                        (project, *work_args, person, *watch_args),
                    ).fetchall()
                pending = {"items": [], "next_cursor": None}
                if not combining and row["report_count"]:
                    pending = pending_pages[person] if pending_pages is not None else self.pending_reports(
                        person, project=project, unlinked=True, hide_requests=hide_requests,
                    )
                if profile is None and person in names:
                    profile = projects.roster_profile(person, names[person])
                if summary_view:
                    ranked = summaries.get(person, [])
                    owned = [rank[3] for rank in ranked]
                else:
                    owned = self.report_task_rows(active, answer_projection=answer_projection, disclose_answers=False,
                                                  local_watchers=local_watchers)
                    ranked = [(source["report_rank"], -source["event_id"], task)
                              for source, task in zip(active, owned, strict=True)]
                if human_cutoff is not None and row["summary_human"]:
                    last_activity = {"id": row["summary_activity_id"], "at": row["summary_activity_at"]} if (
                        row["summary_activity_id"] is not None
                    ) else None
                elif activities is not None:
                    last_activity = activities.get(person)
                else:
                    if timing is not None:
                        started = timing.begin()
                    candidate_id = None
                    if summary_view == "active" and project and not watcher:
                        candidate_id = tasks_storage.ranked_activity_bound(self.db, ranked)
                    last_activity = self.last_activity(owner=person, project=project, candidate_id=candidate_id)
                    if timing is not None:
                        timing.add("last", started)
                tasks = self.summary_preview(ranked, summary_view) if summary_view and not combining else owned
                if self.report_outcome_presence:
                    has_outcomes = person in outcome_owners
                    outcomes = []
                elif outcomes_by_pair is None:
                    if timing is not None:
                        started = timing.begin()
                    outcomes = self.recent_report_outcomes(
                        person, project, exclude_requests=exclude_requests, watcher=watcher,
                        combined_active=combining and summary_view == "active",
                    )
                    if timing is not None:
                        timing.add("recent", started)
                else:
                    outcomes = outcomes_by_pair[project, person]
                if not self.report_outcome_presence and not (summary_view and combining):
                    outcomes = self.event_rows(outcomes, answer_projection=answer_projection, disclose_answers=False)
                if answer_projection is not None and not combining:
                    answer_projection.disclose_loaded(task["event_id"] for task in tasks)
                    answer_projection.disclose_loaded(event["id"] for event in outcomes)
                results.append({
                    "owner": person,
                    "profile": profile,
                    "goals": goal_summaries.get(person, []),
                    "as_of": row["as_of"],
                    "last_activity": last_activity,
                    "tasks": tasks,
                    **({"project_unfinished_counts": {project: row["unfinished_count"]}} if summary_view else {}),
                    "legacy_peer_waits": self.queued_peer_waits(
                        before=None, limit=10, project=project, legacy_recipient=person, watcher=watcher,
                    )["items"] if row["has_legacy_waits"] else [],
                    "task_count": row["task_count"],
                    "task_counts": {state: row[state] for state in WORK_STATES},
                    **({"has_recent_outcomes": has_outcomes} if self.report_outcome_presence else {"recent_outcomes": outcomes}),
                    "worker_counts": worker_counts(row),
                    "pending_reports": pending["items"],
                    "pending_reports_before": pending["next_cursor"],
                    "report_count": row["report_count"],
                    **({"ranked_work": ranked} if combining else {}),
                })
            return results

        return rows, order, render

    def report_project_prefixes(self, owner, view, hide_requests, personal_owner, *, watcher=None, project=None):
        scoped_view = view if view in ("recent", "watching") else "all"
        scopes = {}
        for prefix in [project] if project is not None else self.report_projects():
            rows, _, _ = self.project_reports(
                scoped_view, None, 1, prefix, hide_requests, personal_owner if not watcher else None,
                owner=owner, watcher=watcher,
            )
            if rows:
                scopes[prefix] = rows[0]
        return list(scopes) if watcher or self.report_owner_visible(owner, scopes, view, personal_owner) else []

    def report_owner_visible(self, owner, rows, view, personal_owner):
        return (view in ("all", "recent") or owner == personal_owner
                or any(row["is_active"] for row in rows.values()) == (view == "active"))

    def owner_goal_activity(self, owner, project, *, personal_owner=None, watcher=None, include_public_evidence=False):
        prefixes = self.report_project_prefixes(
            owner, "watching" if watcher else "all", False, personal_owner, watcher=watcher, project=project,
        )
        by_project = {}
        for row in goals.goal_rows(self.db, [owner], project, exclude_watched_by=watcher):
            by_project.setdefault(row["project_prefix"], []).append(row["id"])
        return {"items": [
            item for prefix in prefixes if prefix in by_project
            for item in self.goal_activity(
                prefix, goal_ids=by_project[prefix], include_public_evidence=include_public_evidence,
            )["items"]
        ]}

    def goal_activity(self, project, *, goal_ids=None, include_public_evidence=False):
        """Summarize observed goal starts, outcomes and idle offers in one project."""
        roster = None
        if project == projects.DEFAULT and self.project_roster is not None:
            roster = projects.roster_owners(self.db, self.project_roster)
            if not roster and goal_ids is None:
                return {"items": []}
        goal_filter, filter_args = "", ()
        if goal_ids is not None or roster:
            column, filter_args = ("tasks.id", goal_ids) if goal_ids is not None else ("tasks.dri", roster)
            marks = ", ".join("?" for _ in filter_args)
            goal_filter = f"AND {column} IN ({marks})"
        context = "events.context" if ledger.has_event_context(self.db) else "'{}'"
        rows = self.db.execute(
            f"""
            SELECT tasks.id, {TASK_REFERENCE} AS key, tasks.dri AS owner, tasks.title AS summary, tasks.priority,
                   tasks.project_prefix, tasks.project_number,
                   goal.kind, goal.deadline, exploration.value IS NOT NULL AS keep_exploring,
                   events.id AS event_id, events.action, events.state,
                   events.at, events.note, events.links, {context} AS context,
                   {ledger.display_state_sql(context)} AS display_state,
                   {activity_deletions.visible_sql(self.db)} AS activity_visible
            FROM task_goals AS goal
            JOIN tasks ON tasks.id = goal.task_id
            LEFT JOIN board_settings AS exploration
              ON exploration.key = '{goals.EXPLORATION_SETTING}' || CAST(tasks.id AS TEXT)
            LEFT JOIN events ON events.task_id = tasks.id AND (
                events.action NOT IN ('source-event', 'log')
                OR (events.action = 'log' AND (
                    {tasks_storage.json_value(context, 'goal_occurrence')} LIKE 'explore:%'
                    OR {tasks_storage.json_value(context, 'goal_occurrence')} LIKE 'review:%'
                ))
            )
            WHERE tasks.project_prefix = ? AND goal.retired = 0 {goal_filter}
            ORDER BY tasks.dri, CASE goal.kind WHEN 'standing' THEN 0 ELSE 1 END,
                     goal.deadline, tasks.title, tasks.id, events.id
            """, (project, *filter_args),
        )
        goals_by_id = {}
        task_rows = {}
        include_evidence = self.principal is not None or include_public_evidence
        for event, review in goals.review_events(rows):
            number = event["id"]
            if number not in goals_by_id:
                task_rows[number] = event
                goals_by_id[number] = {
                    **{key: event[key] for key in ("id", "key", "owner", "summary", "kind", "deadline")},
                    "project": project, "state": None, "starts": 0, "completed_checks": 0,
                    "idle_advance": {"enabled": bool(event["keep_exploring"])},
                    "created_at": None, "last_completed_at": None, "outcomes": deque(maxlen=GOAL_OUTCOME_LIMIT),
                }
            row = goals_by_id[number]
            if include_evidence and event["at"] is not None and event["activity_visible"]:
                row["last_activity_at"] = event["at"]
            if event["action"] == "add" and row["created_at"] is None:
                row["created_at"] = event["at"]
            if event["action"] is not None and event["action"] != "log":
                row["state"] = {"done": "completed", "closed": "stopped"}.get(event["display_state"], "open")
            if review == "start":
                row["starts"] += 1
            elif review == "completed":
                row["completed_checks"] += 1
                row["last_completed_at"] = event["at"]
                row["outcomes"].append({
                    "id": event["event_id"], "at": event["at"], "kind": event["action"],
                    "note": event["note"] if event["activity_visible"] else "",
                    "links": self.links(json.loads(event["links"]), event_id=event["event_id"])
                    if event["activity_visible"] else [],
                })
        people = profiles.visible_by_keys(self.db, [row["owner"] for row in goals_by_id.values()], self.base)
        offers = goal_offers.idle_offer_counts(self.db, list(goals_by_id))
        health_owners = {row["owner"] for row in goals_by_id.values()}
        if self.principal is None and roster is not None:
            writers = projects.writer_roster(self.db, self.project_roster)
            health_owners.intersection_update(projects.roster_owners(self.db, writers))
        summaries = goals.report_summaries(self.db, project, sorted(health_owners), principal=self.principal)
        health = {summary["ticket"]: summary for group in summaries.values() for summary in group}
        latest_reviews = {}
        if include_evidence:
            review_ids = tuple(number for number, row in goals_by_id.items() if row["owner"] in health_owners)
            receipts = goal_cadence.completed_schedule_reviews(self.db, review_ids, limit=1, visible_only=True)
            evidence = self.goal_event_evidence(receipts)
            latest_reviews = {
                receipt["task_id"]: {key: evidence[receipt["id"]][key] for key in ("event_id", "at", "note", "url")}
                for receipt in receipts
            }
        for number, row in goals_by_id.items():
            owner = row["owner"]
            profile = people.get(owner)
            if profile is None and roster and owner in roster:
                profile = projects.roster_profile(owner, roster[owner])
            row.update(profile=profile, idle_offers=offers.get(number), outcomes=list(reversed(row["outcomes"])))
            summary = health.get(row["key"], {})
            assessment = summary.get("assessment")
            row["health_status"] = summary.get("health_status")
            if include_evidence:
                row.update(assessment=assessment, latest_review=latest_reviews.get(number))
                if owner not in health_owners:
                    row.pop("last_activity_at", None)
                row["priority"] = task_rows[number]["priority"]
                row["advance_mode"] = "idle" if (
                    row["state"] == "open" and goals.active_exploration_criterion(self.db, number) is not None
                ) else None
                if owner in health_owners and row["state"] == "open" and not row["latest_review"] and not assessment:
                    row["first_review_at"] = goal_cadence.first_ticket_review_at(self.db, task_rows[number])
            elif assessment is not None:
                row["assessment"] = {"status": assessment["status"]}
        return {"items": list(goals_by_id.values())}

    def assignee_project_sql(self, owner):
        # Postboards only need one matching relationship. Check current ownership before event history.
        local = (f"UNION ALL SELECT project FROM local_dris WHERE actor = {owner}"
                 if watches.has_table(self.db, "local_dris") else "")
        return f"""
            SELECT project_prefix FROM tasks WHERE dri = {owner}
            UNION ALL SELECT prefix FROM projects WHERE dri = {owner}
            UNION ALL SELECT project FROM project_owner_grants WHERE principal = {owner}
            {local}
            UNION ALL SELECT tasks.project_prefix FROM events JOIN tasks ON tasks.id = events.task_id
                      WHERE events.actor = {owner} AND {ledger.work_records_sql(self.db)}
        """

    def assignee_projects(self, owner):
        visibility, bindings = self.project_visibility("projects.prefix")
        return [row["prefix"] for row in self.db.execute(
            f"""
            WITH selected(owner) AS (VALUES (CAST(? AS TEXT))),
                 related(project) AS ({self.assignee_project_sql("(SELECT owner FROM selected)")})
            SELECT prefix FROM projects WHERE prefix IN (SELECT project FROM related) AND {visibility}
            ORDER BY projects.title, projects.prefix
            """, (owner, *bindings),
        )]

    def assignee_goals(self, owner, project):
        result = {"goal": None, "milestones": [], "standing_goal": None, "standing_goals": []}
        setups = goals.owner_work_setups(self.db, owner, project)
        rows = goals.goal_rows(self.db, [owner], project)
        today = datetime.fromisoformat(ledger.timestamp()).astimezone(goals.PACIFIC).date().isoformat()
        pending = goals.pending_legacy_reviews(self.db, project, self.principal, rows, today, owner=owner)
        for row in rows:
            if row["kind"] == "standing":
                view = goals.standing_summary(row, include_ticket=True)
                key = "standing_goal"
            else:
                view = goals.dated_goal(self.db, project, owner, row,
                                        pending_first_review=row["state"] != "closed" and row["id"] in pending)
                key = "goal" if row["kind"] == "original" else "milestones"
            if setup := setups.get(row["id"]):
                view["work_setup"] = {"advance_mode": goal_work_setup.profile_advance_mode(self.db, row["id"], setup)}
            if key == "standing_goal":
                result["standing_goals"].append(view)
                if result[key] is None:
                    result[key] = view
            elif key == "milestones":
                result[key].append({**view, "ticket": projects.row_reference(row)})
            elif result[key] is None:
                result[key] = view
        return result

    def assignee(self, owner, *, project=projects.DEFAULT, include_projects=False):
        if owner.startswith("watcher:"):
            owning_project = owner.split(":", 2)[1]
            if project not in (None, owning_project) or not ring1.visible(self.db, owning_project, self.principal):
                return None
        profile = profiles.visible_by_keys(self.db, [owner], self.base).get(owner)
        if profile is None and project in (None, projects.DEFAULT) and self.project_roster:
            name = projects.roster_owners(self.db, self.project_roster).get(owner)
            if name:
                profile = projects.roster_profile(owner, name)
        current, visible_args = self.current_visible_tasks(active_only=project is None)
        current += " AND (? IS NULL OR tasks.project_prefix = ?)"
        current_args = (*visible_args, project, project)
        counts = self.db.execute(
            f"""
            WITH current AS ({current})
            SELECT {WORKER_COUNTS}
            FROM worker_runs JOIN current ON current.id = worker_runs.task_id
            {subagent_launch_join(self.db)}
            WHERE launch.actor = ?
            """, (*current_args, owner),
        ).fetchone()
        visibility, bindings = self.project_visibility()
        if profile is None and not counts["recorded_runs"] and not self.db.execute(
            f"SELECT 1 FROM tasks WHERE dri = ? AND {ledger.work_records_sql(self.db)} AND {visibility} LIMIT 1",
            (owner, *bindings),
        ).fetchone():
            return None
        count = self.db.execute(
            f"""
            WITH current AS ({current})
            SELECT COUNT(*) FROM worker_runs JOIN current ON current.id = worker_runs.task_id
            WHERE current.dri = ? AND worker_runs.status = 'reported' AND current.display_state <> 'closed'
            """, (*current_args, owner),
        ).fetchone()[0]
        reports = self.pending_reports(owner, project=project)
        task_counts = dict(self.db.execute(
            f"""
            SELECT {WORK_COUNTS},
                   COUNT(CASE WHEN display_state = 'parked' THEN 1 END) AS parked,
                   COUNT(CASE WHEN display_state = 'done' THEN 1 END) AS done,
                   COUNT(CASE WHEN display_state = 'closed' THEN 1 END) AS closed
            FROM ({current} AND tasks.dri = ?)
            """, (*current_args, owner),
        ).fetchone())
        has_outcomes = self.db.execute(
            "SELECT 1 FROM events JOIN tasks ON tasks.id = events.task_id "
            "WHERE tasks.dri = ? AND (? IS NULL OR tasks.project_prefix = ?) "
            f"AND {visibility} AND {OUTCOME_ACTIONS} AND {ledger.work_records_sql(self.db)} LIMIT 1",
            (owner, project, project, *bindings),
        ).fetchone() is not None
        info = {
            "profile": profile, "report_count": count,
            "pending_reports": reports["items"], "pending_reports_before": reports["next_cursor"],
            "in_progress": task_counts["in_progress"] > 0, "task_counts": task_counts,
            "has_outcomes": has_outcomes, "worker_counts": worker_counts(counts),
        }
        if include_projects or project is None:
            info["projects"] = self.assignee_projects(owner)
        if project is None:
            project_goals = []
            for prefix in info["projects"]:
                bundle = self.assignee_goals(owner, prefix)
                if any(bundle.values()):
                    project_goals.append({"project": prefix, **bundle})
            info["project_goals"] = project_goals
        else:
            info.update(self.assignee_goals(owner, project))
        return info

    def pending_report_filter(self, unlinked, hide_requests):
        if not (unlinked or hide_requests) or not watches.has_table(self.db, "peer_asks"):
            return ""
        clause = "AND NOT EXISTS (SELECT 1 FROM peer_asks WHERE review_run_id = worker_runs.id)" if unlinked else ""
        return clause + " " + EXCLUDE_PEER_TASKS if hide_requests else clause

    def summary_pending_pages(self, scopes, *, combined=False, hide_requests=False, limit=10):
        pairs = [(owner, project) for owner, projects in scopes.items() for project in projects]
        if not pairs:
            return {}
        visibility, bindings = self.project_visibility(active_only=combined)
        filters = self.pending_report_filter(True, hide_requests)
        marks = ", ".join("(?, ?)" for _ in pairs)
        args = [value for pair in pairs for value in pair]
        rows = self.db.execute(f"""
            WITH selected(person, prefix) AS (VALUES {marks}),
                 current AS ({ledger.current_tasks_sql(self.db)}),
                 ranked AS (
                     SELECT worker_runs.*, tasks.title AS task_title, {TASK_REFERENCE} AS task_key,
                            tasks.dri AS report_owner,
                            ROW_NUMBER() OVER (PARTITION BY tasks.dri ORDER BY worker_runs.id DESC) AS position
                     FROM worker_runs JOIN tasks ON tasks.id = worker_runs.task_id
                     JOIN selected ON selected.person = tasks.dri AND selected.prefix = tasks.project_prefix
                     JOIN current ON current.id = tasks.id
                     WHERE worker_runs.status = 'reported' AND current.display_state <> 'closed'
                       AND worker_runs.id < ? AND {visibility} {filters}
                 )
            SELECT * FROM ranked WHERE position <= ? ORDER BY report_owner, position
        """, (*args, projects.MAX_ID, *bindings, limit + 1))
        grouped = {owner: [] for owner in scopes}
        for row in rows:
            grouped[row["report_owner"]].append(row)
        visible = [run for runs in grouped.values() for run in runs[:limit]]
        receipts = self.summary_receipts(visible)

        def render(runs):
            return self.report_rows(runs, receipts)

        return {owner: page(runs, limit, "id", render) for owner, runs in grouped.items()}

    def summary_receipts(self, runs):
        candidates = {run["id"]: [] for run in runs}
        for start in range(0, len(runs), 100):
            chunk = runs[start:start + 100]
            query = f"""
                SELECT CAST(? AS BIGINT) AS matched_run, events.* FROM events
                WHERE task_id = ? AND action = 'log' AND actor = ?
                    AND ({tasks_storage.json_value('context', 'worker_report_id')} = ? OR note = ?)
            """
            args = [arg for run in chunk for arg in (
                run["id"], run["task_id"], run["worker"], run["id"], workers.report_note(run),
            )]
            for event in self.db.execute(" UNION ALL ".join([query] * len(chunk)) + " ORDER BY id DESC", args):
                candidates[event["matched_run"]].append(event)
        matched = {run["id"]: workers.report_activity(run, candidates[run["id"]]) for run in runs}
        deleted = activity_deletions.deleted_ids(self.db, [event["id"] for event in matched.values() if event is not None])
        return {key: (event, event is not None and event["id"] in deleted) for key, event in matched.items()}

    def pending_reports(self, person, *, before=None, limit=10, project=None, project_prefixes=None, unlinked=False,
                        hide_requests=False):
        if project_prefixes is not None and not project_prefixes:
            return {"items": [], "next_cursor": None}
        scope = "(? IS NULL OR tasks.project_prefix = ?)"
        scope_args = (project, project)
        if project_prefixes is not None:
            marks = ", ".join("?" for _ in project_prefixes)
            scope = f"tasks.project_prefix IN ({marks})"
            scope_args = tuple(project_prefixes)
        unlinked_filter = self.pending_report_filter(unlinked, hide_requests)
        visibility, bindings = self.project_visibility(active_only=project is None)
        runs = self.db.execute(
            f"""
            WITH current AS ({ledger.current_tasks_sql(self.db)})
            SELECT worker_runs.*, tasks.title AS task_title, {TASK_REFERENCE} AS task_key
            FROM worker_runs JOIN tasks ON tasks.id = worker_runs.task_id
            JOIN current ON current.id = tasks.id
            WHERE tasks.dri = ? AND worker_runs.status = 'reported'
                AND current.display_state <> 'closed'
                AND worker_runs.id < ? AND {scope} AND {visibility}
            {unlinked_filter}
            ORDER BY worker_runs.id DESC LIMIT ?
            """, (person, before or 2**63 - 1, *scope_args, *bindings, limit + 1),
        ).fetchall()

        return page(runs, limit, "id", self.report_rows)

    def report_rows(self, runs, receipts=None):
        directory = profiles.visible_by_keys(self.db, [run["worker"] for run in runs], self.base)
        results = []
        for run in runs:
            if receipts is not None:
                event, deleted = receipts[run["id"]]
            else:
                events = self.db.execute(
                    f"""
                    SELECT * FROM events
                    WHERE task_id = ? AND action = 'log' AND actor = ?
                        AND ({tasks_storage.json_value('context', 'worker_report_id')} = ? OR note = ?)
                    ORDER BY id DESC
                    """, (run["task_id"], run["worker"], run["id"], workers.report_note(run)),
                )
                event = workers.report_activity(run, events)
                deleted = event is not None and activity_deletions.contains(self.db, event["id"])
            results.append({
                **{key: run[key] for key in ("task_id", "task_key", "task_title", "worker", "result", "reported_at")},
                "report": None if deleted else run["report"],
                "run_id": run["id"],
                "worker_profile": directory.get(run["worker"]),
                "event_id": event["id"] if event is not None else None,
                "links": self.links(json.loads(event["links"]), event_id=event["id"])
                if event is not None and not deleted else [],
            })
        return results

    def next_decision(self, recipient, *, project, today):
        current, bindings = self.current_visible_tasks()
        row = self.db.execute(
            f"""
            WITH current_tasks AS ({current} AND {REVIEW_CANDIDATES})
            SELECT id, project_prefix, project_number, event_id, COUNT(*) OVER () AS total
            FROM current_tasks
            WHERE state = 'human_review' AND waiting_on = ?
              AND (? IS NULL OR project_prefix = ?)
              AND NOT {decision_deferred_sql("event_id")}
            ORDER BY event_id DESC LIMIT 1
            """, (*bindings, recipient, recipient, project, project, *reminder_clock(today)),
        ).fetchone()
        if row is None:
            return {"count": 0, "next": None}
        return {"count": row["total"], "next": {
            "id": row["id"], "key": projects.row_reference(row), "decision_request_id": row["event_id"],
        }}

    def requested_asks(self, requester, *, project, today, exact=None, due_only=False, all_due=False,
                       answer_projection=None, now=None, timed=True, feedback_rechecks=True, feedback_only=False):
        active = due_only or bool(exact and exact[0] in request_reviews.KINDS)
        current, current_bindings = self.current_visible_tasks(active_only=active)
        visible, visible_bindings = self.project_visibility(active_only=active)
        clock = reminder_clock(today, now)
        if exact:
            predicate = "asks.kind = ? AND asks.request_id = ? AND asks.remind_on = ?"
            parameters = exact
        elif due_only:
            predicate = f"""asks.pending AND asks.remind_on <= ({REMINDER_CUTOFF})
                AND NOT EXISTS (SELECT 1 FROM ask_recheck_acknowledgments AS ack
                    WHERE ack.requester = ? AND ack.cue_key = asks.kind || ':' ||
                          CAST(asks.request_id AS TEXT) || ':' || asks.remind_on)
                AND NOT EXISTS (SELECT 1 FROM ask_recheck_deferrals AS deferral
                    WHERE deferral.requester = ? AND deferral.cue_key = asks.kind || ':' ||
                          CAST(asks.request_id AS TEXT) || ':' || asks.remind_on AND deferral.deferred_until > ?)"""
            if not timed:
                predicate += " AND LENGTH(asks.remind_on) = 10"
            parameters = (*clock, requester, requester, clock[1])
        else:
            predicate, parameters = "asks.pending", ()
        recheck_source = ""
        recheck_args = ()
        if (due_only and timed and feedback_rechecks) or (exact and exact[0] == "feedback"):
            recheck_source = f"""
                UNION ALL
                SELECT 'feedback', original.id, task.id, task.project_prefix, task.project_number,
                       COALESCE({tasks_storage.json_value('original.context', 'activity_details')}, original.note),
                       original.at, TRUE, NULL, NULL
                FROM visible_tasks AS task CROSS JOIN events AS original
                WHERE task.dri = ? AND original.task_id = task.id AND original.action IN ('log', 'resume')
                  AND {tasks_storage.json_kind('original.context', 'ticket_feedback.owner_recheck')} IS NOT NULL
                  AND {activity_deletions.visible_sql(self.db, 'original.id')}
                  AND {projects.cue_event_sql('task.project_prefix', 'original.id')}
                """
            recheck_args = (requester,)
        if (due_only and timed) or (exact and exact[0] == "team_answer"):
            recheck_source += f"""
                UNION ALL
                SELECT 'team_answer', answer.id, task.id, task.project_prefix, task.project_number,
                       original.answer, answer.at, TRUE, original.question, NULL
                FROM attention_requests AS original
                JOIN events AS answer ON answer.task_id = original.task_id
                  AND answer.id = CAST({tasks_storage.json_value('original.question', 'team_answer_event')} AS BIGINT)
                JOIN visible_tasks AS task ON task.id = original.task_id
                WHERE original.sender = ? AND {team_ask_scope("original", "task.project_prefix")}
                  AND {activity_deletions.visible_sql(self.db, 'answer.id')}
                  AND {projects.cue_event_sql('task.project_prefix', 'answer.id')}
                """
            recheck_args += (requester,)
        if (due_only and timed) or (exact and exact[0] == "goal_answer"):
            # Address the original asker even when ownership changed before the answer.
            recheck_source += f"""
                UNION ALL
                SELECT 'goal_answer', answer.id, task.id, task.project_prefix, task.project_number,
                       answer.note, answer.at, TRUE, answer.context, NULL
                FROM events AS original
                JOIN events AS answer ON answer.task_id = original.task_id AND answer.action = 'decide'
                  AND {tasks_storage.json_value('answer.context', 'request_event_id')} = original.id
                JOIN visible_tasks AS task ON task.id = original.task_id
                  AND task.project_prefix = {tasks_storage.json_value('answer.context', 'goal_answer_project')}
                WHERE original.actor = ? AND original.action IN ('assign-human', 'redirect-decision')
                  AND {activity_deletions.visible_sql(self.db, 'original.id')}
                  AND {activity_deletions.visible_sql(self.db, 'answer.id')}
                  AND {projects.cue_event_sql('task.project_prefix', 'answer.id')}
                """
            recheck_args += (requester,)
        if ((due_only and timed and not feedback_only)
                or (exact and exact[0] == "conflict")):
            watched = [(task_id, int(event.rsplit(":", 1)[1]))
                       for _, task_id, event in wake_subscriptions.conflict_watches(self.db, requester)]
            if watched:
                # The episode join drops resolved or superseded events before
                # each send, including a retry of an unconfirmed envelope.
                values = ", ".join("(?, ?)" for _ in watched)
                recheck_source += f"""
                    UNION ALL
                    SELECT 'conflict', original.id, task.id, task.project_prefix, task.project_number,
                           original.note, original.at, TRUE, NULL, NULL
                    FROM visible_tasks task
                    JOIN (VALUES {values}) AS subscribed ON subscribed.column1 = task.id
                    JOIN task_sources link ON link.task_id = task.id
                    JOIN github_pull_conflicts pr ON pr.source_id = link.source_id
                        AND pr.project = task.project_prefix AND pr.state = 'conflict'
                    JOIN events original ON original.task_id = task.id AND original.id > subscribed.column2
                    WHERE {tasks_storage.json_value('original.context', 'conflict_episode')} =
                          CAST(pr.source_id AS TEXT) || ':' || CAST(pr.episode AS TEXT)
                      AND {activity_deletions.visible_sql(self.db, 'original.id')}
                      AND {projects.cue_event_sql('task.project_prefix', 'original.id')}
                """
                recheck_args += tuple(value for pair in watched for value in pair)
        if ((due_only and timed) or (exact and exact[0] == "release")) and tasks_storage.has_table(
                self.db, "github_release_watches"):
            # Select the live registration again on retries. An old receipt must not
            # survive unlinking, revocation, a new watch generation or a newer result.
            recheck_source += f"""
                UNION ALL
                SELECT 'release', events.id, task.id, task.project_prefix, task.project_number,
                       events.note, events.at, TRUE, NULL, NULL
                FROM github_release_watches registration
                JOIN visible_tasks task ON task.id = registration.task_id
                JOIN task_sources link ON link.task_id = task.id AND link.source_id = registration.source_id
                JOIN task_watches ON task_watches.task_id = task.id
                JOIN events ON events.id = registration.last_event_id AND events.task_id = task.id
                WHERE task_watches.watcher = ? AND {watches.INBOX_EVENT_SQL}
                  AND events.action = 'log' AND NOT events.backfill
                  AND NOT EXISTS (SELECT 1 FROM project_ring1 WHERE project = task.project_prefix)
                  AND events.actor = 'watcher:' || task.project_prefix || ':github-events'
                  AND {tasks_storage.json_value('events.context', 'extension')} = 'github-events'
                  AND {tasks_storage.json_value('events.context', 'release_watch.condition')} = registration.condition
                  AND CAST({tasks_storage.json_value('events.context', 'release_watch.source_id')} AS BIGINT) = registration.source_id
                  AND CAST({tasks_storage.json_value('events.context', 'release_watch.generation')} AS BIGINT) = registration.generation
                  AND COALESCE({tasks_storage.json_value('events.context', 'release_watch.ready_owner')}, '') <> task_watches.watcher
                  AND NOT EXISTS (SELECT 1 FROM project_dri_removals removed
                                  WHERE removed.project = task.project_prefix AND removed.principal = events.actor)
                  AND {activity_deletions.visible_sql(self.db, 'events.id')}
                  AND {projects.cue_event_sql('task.project_prefix', 'events.id')}
                """
            recheck_args += (requester,)
        if self.evidence_readers and ((due_only and timed) or (exact and exact[0] in request_evidence.KINDS)):
            changes = list(request_evidence.notices(self, requester, project, exact, clock[1]))
            if changes:
                values = ", ".join("(?, ?, ?, ?, ?)" for _ in changes)
                recheck_source += f"""
                    UNION ALL
                    SELECT notice.column1, CAST(notice.column2 AS BIGINT), task.id, task.project_prefix,
                           task.project_number, notice.column4, notice.column5, TRUE, NULL, NULL
                    FROM (VALUES {values}) AS notice
                    JOIN visible_tasks task ON task.id = CAST(notice.column3 AS BIGINT)
                """
                recheck_args += tuple(value for change in changes for value in change)
        reviews = tasks_storage.has_table(self.db, "requester_reviews")
        # Reuse exact signed selection and delivery. A recipient reminder is not
        # the requester's deadline. Team deadlines previously lived in JSON.
        team_due = f"{tasks_storage.json_value('original.question', TEAM_ASK_RECHECK_ON)}"
        if reviews:
            team_due = f"""CASE WHEN NOT EXISTS (
                SELECT 1 FROM requester_reviews WHERE kind = 'attention' AND request_id = original.id
            ) THEN {team_due} END"""
        if reviews and ((due_only and timed) or (exact and exact[0] in request_reviews.KINDS)):
            recheck_source += f"""
                UNION ALL
                SELECT 'question_review', original.id, task.id, task.project_prefix, task.project_number,
                       original.reason, review.due_at, TRUE, NULL, NULL
                FROM attention_requests AS original
                JOIN requester_reviews AS review ON review.kind = 'attention' AND review.request_id = original.id
                JOIN visible_tasks AS task ON task.id = original.task_id
                WHERE original.sender = ? AND original.handled_at IS NULL AND original.canceled_at IS NULL
                  AND (original.recipient <> '' OR ({team_ask_scope("original", "task.project_prefix")}))
                UNION ALL
                SELECT 'decision_review', original.id, task.id, task.project_prefix, task.project_number,
                       original.note, review.due_at, TRUE, NULL, NULL
                FROM events AS original
                JOIN requester_reviews AS review ON review.kind = 'decision' AND review.request_id = original.id
                JOIN visible_tasks AS task ON task.id = original.task_id
                WHERE original.actor = ? AND EXISTS (
                    SELECT 1 FROM current_tasks WHERE current_tasks.id = task.id
                    AND current_tasks.state = 'human_review' AND current_tasks.event_id = original.id
                )
            """
            recheck_args += (requester, requester)
        if feedback_only:
            predicate += " AND asks.kind IN ('feedback', 'release', 'goal_answer', 'team_answer', 'question_evidence', 'decision_evidence', 'question_review', 'decision_review')"
        limit = 1 if exact or due_only else 100
        if due_only and all_due and not exact:
            limit = projects.MAX_ID
        # Start with requests, then check visibility and current state by task ID.
        # A left join on current_tasks can materialize the whole board per recipient.
        rows = self.db.execute(
            f"""
            WITH current_tasks AS ({current}),
            visible_tasks AS NOT MATERIALIZED (
                SELECT id, project_prefix, project_number, dri FROM tasks
                WHERE (? IS NULL OR project_prefix = ?) AND {visible}
            ), asks AS (
                SELECT 'decision' AS kind, original.id AS request_id, task.id, task.project_prefix, task.project_number,
                       original.note AS question, reminder.remind_on,
                       EXISTS (SELECT 1 FROM current_tasks WHERE current_tasks.id = task.id
                               AND current_tasks.state = 'human_review' AND current_tasks.event_id = original.id)
                           AS pending, answer.note AS outcome, answer.id AS answer_id
                FROM events AS original CROSS JOIN visible_tasks AS task
                LEFT JOIN decision_reminders AS reminder ON reminder.request_event_id = original.id
                LEFT JOIN events AS answer ON answer.task_id = original.task_id AND answer.action = 'decide'
                     AND (answer.actor = original.waiting_on
                          OR {tasks_storage.json_value('answer.context', 'routed_to')} = original.waiting_on)
                     AND {tasks_storage.json_value('answer.context', 'request_event_id')} = original.id
                WHERE original.task_id = task.id AND original.actor = ?
                  AND original.action IN ('assign-human', 'redirect-decision')
                UNION ALL
                SELECT 'attention', original.id, task.id, task.project_prefix, task.project_number, original.reason,
                       CASE WHEN original.recipient = ''
                            THEN {team_due}
                            ELSE original.remind_on END,
                       original.handled_at IS NULL AND original.canceled_at IS NULL,
                       CASE WHEN original.handled_at IS NULL THEN NULL ELSE 'Handled' END, NULL
                FROM attention_requests AS original CROSS JOIN visible_tasks AS task
                WHERE original.task_id = task.id AND original.sender = ?
                  AND (original.recipient <> '' OR ({team_ask_scope("original", "task.project_prefix")}))
                {recheck_source}
            )
            SELECT asks.* FROM asks WHERE {predicate}
            ORDER BY CASE WHEN remind_on IS NULL THEN 1 ELSE 0 END, remind_on, kind, request_id
            LIMIT ?
            """, (*current_bindings, project, project, *visible_bindings, requester, requester, *recheck_args,
                  *parameters, limit),
        ).fetchall()
        deleted = self.deleted_decision_activity(rows)
        answers = {} if answer_projection is None else answer_projection.answers({
            row["answer_id"] for row in rows
            if not row["pending"] and row["answer_id"] is not None and row["answer_id"] not in deleted
        })
        result = []
        for row in rows:
            ticket = projects.row_reference(row)
            remind_on = row["remind_on"]
            pending = row["pending"]
            if not pending:
                state = "handled" if row["kind"] == "attention" else "answered" if row["answer_id"] else "closed"
            else:
                state = "deferred" if remind_on and not reminder_due(remind_on, clock) else "open"
            source_url = (f"{self.base}/#event-{row['request_id']}-log" if row["kind"] in ("decision", "feedback", "conflict", "release", "goal_answer", "team_answer")
                          else f"{self.base}/tickets/{ticket}")
            cue_key = f"{row['kind']}:{row['request_id']}:{remind_on}" if pending and reminder_due(remind_on, clock) else None
            item = {"kind": row["kind"], "request_id": row["request_id"], "ticket": ticket,
                    "question": row["question"], "remind_on": remind_on, "state": state,
                    "source_url": source_url, "cue_key": cue_key}
            if row["kind"] in ("goal_answer", "team_answer"):
                context = json.loads(row["outcome"])
                choice = context.get("choice") or ", ".join(context.get("selected_choices", []))
                if choice and choice != item["question"]:
                    item["question"] = f"{choice} · {item['question']}"
            if row["kind"] in ("decision", "decision_review") and row["request_id"] in deleted:
                item["question"] = ""
            if exact and cue_key:
                deferral = self.db.execute(
                    """SELECT deferred_until FROM ask_recheck_deferrals
                       WHERE requester = ? AND cue_key = ? AND deferred_until > ?""",
                    (requester, cue_key, clock[1]),
                ).fetchone()
                if deferral is not None:
                    item["deferred_until"] = deferral["deferred_until"]
            if not pending:
                answer = answers.get(row["answer_id"])
                item["outcome"] = answer["note"] if answer is not None else (
                    "" if row["answer_id"] in deleted else row["outcome"]
                )
            result.append(item)
        capacity.correct_history(self.db, result)
        if reviews and not due_only and not exact:
            for kind in ("attention", "decision"):
                by_id = {item["request_id"]: item for item in result if item["kind"] == kind}
                if by_id:
                    marks = ", ".join("?" for _ in by_id)
                    for review in self.db.execute(
                        f"SELECT request_id, due_at FROM requester_reviews WHERE kind = ? AND request_id IN ({marks})",
                        (kind, *by_id),
                    ):
                        by_id[review["request_id"]]["review_at"] = review["due_at"]
        return result

    def open_notification_count(self, recipient, *, today, project=None, exclude_project=None):
        scope, bindings = self.project_visibility(active_only=True)
        if exclude_project is not None:
            scope += " AND tasks.project_prefix <> ?"
            bindings = (*bindings, exclude_project)
        clock = reminder_clock(today)
        decisions_and_requests = self.db.execute(
            f"""
            WITH current_tasks AS ({ledger.current_tasks_sql(self.db)} WHERE {REVIEW_CANDIDATES}),
            visible_tasks AS (SELECT id FROM tasks WHERE (? IS NULL OR project_prefix = ?) AND {scope})
            SELECT
                (SELECT COUNT(*) FROM current_tasks JOIN visible_tasks ON visible_tasks.id = current_tasks.id
                 WHERE state = 'human_review' AND waiting_on = ?
                   AND NOT {decision_deferred_sql("current_tasks.event_id")})
                +
                (SELECT COUNT(*) FROM attention_requests JOIN visible_tasks ON visible_tasks.id = attention_requests.task_id
                 WHERE recipient = ? AND handled_at IS NULL AND canceled_at IS NULL AND {ATTENTION_DUE}) AS open_count
            """, (recipient, project, project, *bindings, recipient, *clock, recipient, *clock),
        ).fetchone()["open_count"]
        reviews = self.request_log(
            project=project, actionable_reviewer=recipient, count_only=True, exclude_project=exclude_project,
        )
        return decisions_and_requests + reviews

    def can_acknowledge_fyi(self, recipient, event_id):
        scope, bindings = self.project_visibility()
        return self.db.execute(
            f"""SELECT 1 FROM ({FYI_EVENTS}) AS watched JOIN tasks ON tasks.id = watched.task_id
                WHERE watched.id = ? AND {scope}""",
            (recipient, recipient, recipient, event_id, *bindings),
        ).fetchone() is not None

    def inbox(self, recipient, *, creations, today, before, limit, project=None, include_actions=True,
              fyi_history=False, actionable=False, can_acknowledge_watched=False, watched_event_id=None,
              after_item=None):
        active_only = project is None or actionable
        current_tasks, bindings = self.current_visible_tasks(active_only=active_only)
        scope, visibility_bindings = self.project_visibility(active_only=active_only)
        if fyi_history:
            watched = """
                SELECT events.at, 'event', events.id, 'watched'
                FROM watched_fyi_receipts AS fyi JOIN events ON events.id = fyi.event_id
                JOIN visible_tasks ON visible_tasks.id = events.task_id
                WHERE fyi.recipient = ?
            """
            watched_args = (recipient,)
        else:
            watched = f"""
                SELECT watched.at, 'event', watched.id, 'watched'
                FROM ({FYI_EVENTS}) AS watched JOIN visible_tasks ON visible_tasks.id = watched.task_id
                LEFT JOIN watched_fyi_receipts AS fyi ON fyi.event_id = watched.id AND fyi.recipient = ?
                WHERE fyi.event_id IS NULL AND {activity_deletions.visible_sql(self.db, "watched.id")}
                  {"AND ?" if actionable else ""}
            """
            watched_args = (recipient, recipient, recipient, recipient)
            if actionable:
                watched_args += (can_acknowledge_watched,)
        include_actions = include_actions and not fyi_history
        args = [*bindings, project, project, *visibility_bindings]
        readiness_cte = creation_candidates = readiness_candidates = ""
        if not actionable:
            readiness_cte = f"{readiness.CANDIDATES},"
            creation_candidates = f"""
                SELECT events.at, 'event', events.id, 'creation'
                FROM events JOIN visible_tasks ON visible_tasks.id = events.task_id
                JOIN current_tasks ON current_tasks.id = events.task_id
                WHERE action = 'add' AND {activity_deletions.visible_sql(self.db)} AND ?
                UNION ALL
            """
            readiness_candidates = """
                UNION ALL
                SELECT at, 'readiness', id, 'readiness' FROM readiness_pending WHERE NOT ?
            """
            args.extend((recipient, project, project, creations and not fyi_history))
        args.extend((*watched_args, include_actions, recipient))
        decision_filter = ""
        clock = reminder_clock(today)
        if actionable:
            decision_filter = f"AND NOT {decision_deferred_sql('event_id')}"
            args.extend(clock)
        args.extend((include_actions, recipient, *clock))
        if not actionable:
            args.append(fyi_history)
        cursor_filter = ""
        if watched_event_id is not None:
            cursor_filter = "WHERE kind = 'watched' AND id = ?"
            args.append(watched_event_id)
        elif after_item is not None:
            # Anchor only on this recipient's current visible queue. If the
            # item left that queue, start at the first item that is still open.
            cursor_filter = """WHERE NOT EXISTS (
                SELECT 1 FROM candidates AS anchor WHERE anchor.kind = ? AND anchor.id = ?
                AND (candidates.at, candidates.source, candidates.id) >= (anchor.at, anchor.source, anchor.id)
            )"""
            args.extend(after_item)
        elif before is not None:
            cursor_filter = "WHERE (at, source, id) < (?, ?, ?)"
            args.extend(before)
        rows = self.db.execute(
            f"""
            WITH current_tasks AS ({current_tasks}),
            visible_tasks AS (SELECT id FROM tasks WHERE (? IS NULL OR project_prefix = ?) AND {scope}),
            {readiness_cte}
            candidates (at, source, id, kind) AS (
                {creation_candidates}
                {watched}
                UNION ALL
                SELECT at, 'decision', event_id, 'decision'
                FROM current_tasks JOIN visible_tasks ON visible_tasks.id = current_tasks.id
                WHERE ? AND state = 'human_review' AND waiting_on = ? {decision_filter}
                UNION ALL
                SELECT raised_at, 'request', attention_requests.id, 'request'
                FROM attention_requests JOIN visible_tasks ON visible_tasks.id = attention_requests.task_id
                WHERE ? AND recipient = ? AND handled_at IS NULL AND canceled_at IS NULL AND {ATTENTION_DUE}
                {readiness_candidates}
            )
            SELECT *{", COUNT(*) OVER () AS actionable_count" if actionable else ""}
            FROM candidates {cursor_filter}
            ORDER BY at DESC, source DESC, id DESC LIMIT ?
            """, (*args, limit + 1),
        ).fetchall()
        visible = rows[:limit]
        by_source = {
            "event": lambda rows: self.event_rows(rows, show_deletion_marker=False),
            "decision": self.task_rows,
            "request": self.attention_rows,
            "readiness": None,
        }
        payloads = {}
        for source, render in by_source.items():
            ids = [row["id"] for row in visible if row["source"] == source]
            if not ids:
                continue
            placeholders = ", ".join("?" for _ in ids)
            if source == "readiness":
                sql = readiness.query(current_tasks) + f" WHERE id IN ({placeholders})"
                records = self.db.execute(sql, (*bindings, recipient, project, project, *ids))
                payloads.update((("readiness", row["id"]), readiness.item(row)) for row in records)
                continue
            if source == "event":
                sql = (f"SELECT events.*, tasks.title AS task_title, {TASK_REFERENCE} AS task_key "
                       "FROM events JOIN tasks ON tasks.id = events.task_id "
                       f"WHERE events.id IN ({placeholders})")
            elif source == "decision":
                sql = ledger.current_tasks_sql(self.db) + f" WHERE events.id IN ({placeholders})"
            else:
                sql = ATTENTION_SELECT + f" WHERE attention_requests.id IN ({placeholders})"
            records = render(self.db.execute(sql, ids).fetchall())
            id_field = "event_id" if source == "decision" else "id"
            payloads.update({(source, item[id_field]): item for item in records})
        items = []
        for row in visible:
            item = payloads[(row["source"], row["id"])]
            if row["kind"] == "creation":
                item = task_creation(item)
            items.append({"kind": row["kind"], "id": row["id"], "at": row["at"], "item": item})
        return {
            "items": items,
            **({"actionable_count": visible[0]["actionable_count"] if visible else 0} if actionable else {}),
            "next_cursor": json.dumps([visible[-1][field] for field in ("at", "source", "id")])
            if len(rows) > limit else None,
        }

    def _fallback_wait_review_due(self, row, now):
        hours = row["review_hours"]
        if not hours:
            return None
        # Older named waits can carry a project-qualified reference without a binding.
        label = row["waiting_on"] or ""
        if "-" in label:
            try:
                project, number = projects.identifier(label)
                target = projects.resolve(self.db, label) if label.upper() == f"{project}-{number}" else None
            except (LookupError, ValueError):
                target = None
            if target is not None and self.visible_dependency_ticket(target):
                return None
        start = datetime.fromisoformat(row["at"])
        interval = hours * 3600
        slots = (now - start) // timedelta(seconds=1) // interval
        if slots < 1:
            return None
        # Coalesce any missed intervals to the current occurrence.
        return recurring.utc_text(start + timedelta(seconds=slots * interval))

    def wait_review_candidates(self, owner, project, *, for_delivery=False, after=0, verified_only=False,
                               ticket=None, include_reviewed=False, now=None):
        visible, scope = self.current_visible_tasks()
        instant = datetime.fromisoformat(now or ledger.timestamp())
        rows = self.db.execute(
            f"""WITH current AS ({visible}), candidates AS (
                SELECT current.id, current.dri, current.title, current.event_id, current.project_prefix,
                       current.project_number, current.waiting_on, current.note, current.at,
                       blocker.event_id AS blocker_event, series.definition_id,
                       CASE WHEN {tasks_storage.json_value('current.context', 'defer_until')} IS NULL
                             AND {tasks_storage.json_value('current.context', 'review_after')} IS NULL
                             AND {tasks_storage.json_value('current.context', 'external_wait.recheck_at')} IS NULL
                            THEN (SELECT MIN(slot.due_at) FROM recurring_occurrences AS slot
                                  JOIN recurring_definitions AS definition ON definition.id = slot.definition_id
                                  WHERE slot.definition_id = series.definition_id AND definition.state = 'active'
                                    AND slot.due_at > current.at AND slot.issued_at IS NULL)
                       END AS recurring_due,
                       {tasks_storage.json_value('current.context', 'external_wait')} IS NOT NULL AS external_wait,
                       CASE WHEN peer.kind = 'agent' THEN peer.ledger_key END AS recipient,
                       CASE WHEN current.state = 'waiting'
                           AND COALESCE({tasks_storage.json_value('current.context', 'wait_kind')}, '') NOT IN ('external', 'ticket-change', 'resource', 'feedback')
                           AND ({tasks_storage.json_value('current.context', 'blocked_by')} IS NULL OR blocker.event_id > current.event_id)
                           AND (NOT ? OR peer.ledger_key IS NOT NULL OR blocker.id IS NOT NULL)
                           AND (NOT ? OR (
                               COALESCE({tasks_storage.json_value('current.context', 'wait_kind')}, '') <> 'automation'
                               AND NOT EXISTS (
                                   SELECT 1 FROM worker_runs WHERE worker_runs.task_id = current.id AND ({RUNNING})
                               )
                               AND NOT EXISTS (
                                   SELECT 1 FROM task_goals AS goal WHERE goal.task_id = current.id AND goal.retired = 0
                               )
                           ))
                       THEN 'wait-review:' || current.event_id ||
                           CASE WHEN blocker.id IS NULL THEN '' ELSE ':' || blocker.event_id END END AS legacy_key,
                       CASE WHEN current.state = 'waiting' AND cadence.value IS NOT NULL
                           AND {tasks_storage.json_value('current.context', 'blocked_by')} IS NULL
                           AND {tasks_storage.json_value('current.context', 'prerequisite_ticket')} IS NULL
                           AND {tasks_storage.json_value('current.context', 'defer_until')} IS NULL
                           AND {tasks_storage.json_value('current.context', 'review_after')} IS NULL
                           AND {tasks_storage.json_value('current.context', 'reviewed_wait')} IS NULL
                           AND {tasks_storage.json_value('current.context', 'external_wait.trigger')} IS NULL
                           AND {tasks_storage.json_value('current.context', 'external_wait.github')} IS NULL
                           AND COALESCE({tasks_storage.json_value('current.context', 'wait_kind')}, '')
                               NOT IN ('automation', 'ticket-change', 'resource', 'feedback')
                           AND NOT EXISTS (
                               SELECT 1 FROM worker_runs WHERE worker_runs.task_id = current.id AND ({RUNNING})
                           )
                           AND NOT EXISTS (
                               SELECT 1 FROM task_goals AS goal WHERE goal.task_id = current.id AND goal.retired = 0
                           )
                           AND NOT EXISTS (
                               SELECT 1 FROM recurring_review_tickets AS series
                               JOIN recurring_definitions AS definition ON definition.id = series.definition_id
                               WHERE series.task_id = current.id AND definition.state <> 'canceled'
                           )
                       THEN CAST({tasks_storage.json_value('cadence.value', 'settings.waiting_review_hours')} AS BIGINT)
                       END AS review_hours
                FROM current
                LEFT JOIN recurring_review_tickets AS series ON series.task_id = current.id
                LEFT JOIN current AS blocker
                    ON CAST(blocker.id AS TEXT) = CAST({tasks_storage.json_value('current.context', 'blocked_by')} AS TEXT)
                   AND blocker.display_state = 'parked'
                LEFT JOIN board_principals AS peer ON peer.ledger_key = COALESCE(
                    (SELECT ledger_key FROM board_principals WHERE ledger_key = current.waiting_on),
                    (SELECT MIN(ledger_key) FROM board_principals
                     WHERE username <> '' AND LOWER(username) = LOWER(current.waiting_on)
                     HAVING COUNT(*) = 1)
                ) AND peer.kind IN ('agent', 'human') AND peer.ledger_key <> current.dri
                  AND COALESCE({tasks_storage.json_value('current.context', 'wait_kind')}, '') <> 'automation'
                LEFT JOIN board_settings AS cadence
                    ON cadence.key = 'project:' || current.project_prefix || ':advanced_settings'
                WHERE current.dri = ? AND current.event_id > ?
                  AND (current.state = 'waiting' OR (current.state = 'human_review' AND series.task_id IS NOT NULL))
                  AND {tasks_storage.json_value('current.context', 'peer_ask_ticket')} IS NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM attention_wait_links AS link
                      WHERE link.event_id = current.event_id AND link.ready_event_id IS NULL
                  )
                  AND (? IS NULL OR current.project_prefix = ?)
                  AND (? IS NULL OR current.id = ?)
                )
                SELECT candidates.* FROM candidates
                WHERE recurring_due IS NOT NULL OR review_hours > 0 OR legacy_key IS NOT NULL AND (? OR NOT EXISTS (
                    SELECT 1 FROM events AS review
                    WHERE review.task_id = candidates.id AND review.actor = candidates.dri
                      AND review.action = 'log' AND review.id > candidates.event_id
                      AND {tasks_storage.json_value('review.context', 'wait_review_key')} = candidates.legacy_key
                ))
                ORDER BY event_id""",
            (*scope, verified_only, for_delivery, owner, after, project, project, ticket, ticket, include_reviewed),
        )
        selected = []
        for row in rows:
            due = self._fallback_wait_review_due(row, instant)
            key = f"wait-review:{row['event_id']}:fallback:{due}" if due else row["legacy_key"]
            # Reuse the first missed slot across later ticks without resolving the blocker.
            if row["recurring_due"] and datetime.fromisoformat(row["recurring_due"]) <= instant:
                run = recurring.active_review(self.db, row["definition_id"])
                if recurring.started_review_for_task(run, row):
                    due = row["recurring_due"]
                    key = f"wait-review:{row['event_id']}:recurring:{run['ready_event_id']}"
            if not key:
                continue
            if not include_reviewed and (row["review_hours"] or row["recurring_due"]) and self.db.execute(
                f"""SELECT 1 FROM events
                   WHERE task_id = ? AND actor = ? AND action = 'log' AND id > ?
                     AND {tasks_storage.json_value('context', 'wait_review_key')} = ?""",
                (row["id"], owner, row["event_id"], key),
            ).fetchone():
                continue
            selected.append((row, key, due))
            if len(selected) == 5:
                break
        deleted = activity_deletions.deleted_ids(self.db, (row["event_id"] for row, _, _ in selected))
        return [{
            "key": projects.row_reference(row), "title": row["title"], "wait_event": row["event_id"],
            "waiting_on": row["waiting_on"], "step": "" if row["event_id"] in deleted else row["note"],
            "cue_key": key,
            "may_resume": row["blocker_event"] is None and not (due and row["recurring_due"]) and (
                due is None or not row["external_wait"] and ledger.ticket_id_from_label(row["waiting_on"]) is None
            ),
            **({"ask_recipient": row["recipient"]} if row["recipient"] else {}),
            **({"due_at": due} if due else {}),
        } for row, key, due in selected]

    def virtual_ticket_cues(self, owner, *, project, now, limit, waiting_only=False):
        """Derive the signed recovery order from current work and its bound results."""
        visible, bindings = self.current_visible_tasks()
        pause_args = []
        priority = ledger.PRIORITY_ORDER_SQL.replace("tasks.priority", "owned.priority")
        rows = self.db.execute(
            f"""WITH current AS NOT MATERIALIZED ({visible}),
                owned AS (
                    SELECT task.* FROM current AS task
                    WHERE task.dri = ? AND (? IS NULL OR task.project_prefix = ?)
                      AND (NOT ? OR task.state = 'waiting')
                      AND (task.state = 'in_progress' OR NOT EXISTS (
                          SELECT 1 FROM task_goals AS goal WHERE goal.task_id = task.id AND goal.retired = 0
                      ))
                      AND NOT EXISTS (
                          SELECT 1 FROM worker_runs WHERE worker_runs.task_id = task.id AND ({RUNNING})
                      )
                ),
                eligible AS (
                    SELECT owned.*, CASE
                        WHEN owned.state = 'in_progress'
                         AND owned.waiting_on IS NULL
                         AND NOT {self.paused_exploration_sql('owned', owner, now, pause_args)}
                         AND NOT EXISTS (
                             SELECT 1 FROM peer_asks AS review
                             JOIN worker_runs ON worker_runs.id = review.review_run_id
                             WHERE review.task_id = owned.id AND ({RUNNING})
                         )
                         AND NOT EXISTS (
                             SELECT 1 FROM cue_pauses AS pause
                             WHERE pause.task_id = owned.id AND pause.owner = owned.dri
                               AND pause.kind IN ('stalled', 'goal') AND pause.until_at > ?
                         )
                         AND NOT EXISTS (
                             SELECT 1 FROM stalled_cue_acknowledgments AS ack
                             WHERE ack.task_id = owned.id AND ack.owner = owned.dri
                               AND ack.source_event_id = owned.event_id
                         ) THEN 1
                        WHEN owned.state = 'waiting'
                         AND {tasks_storage.json_value('owned.context', 'peer_ask_ticket')} IS NULL
                         AND {tasks_storage.json_value('owned.context', 'blocked_by_step.position')} IS NULL
                         AND EXISTS (
                             SELECT 1 FROM current AS blocker
                             WHERE CAST(blocker.id AS TEXT) = CAST({tasks_storage.json_value('owned.context', 'blocked_by')} AS TEXT)
                               AND blocker.state = 'done'
                         ) THEN 2
                        WHEN owned.state = 'ready' AND EXISTS (
                             SELECT 1 FROM peer_asks AS ask
                             JOIN current AS source ON source.id = ask.source_task_id
                             WHERE ask.task_id = owned.id AND ask.requester = owned.dri
                               AND ask.result_event_id = owned.event_id
                               AND source.state = 'waiting' AND source.dri = owned.dri
                               AND source.event_id = ask.source_wait_event_id
                         ) THEN 3
                        WHEN owned.state = 'ready'
                         AND {tasks_storage.json_value('owned.context', 'confirmed_blocker_event')} IS NOT NULL THEN 4
                        WHEN owned.state = 'ready' THEN 5
                    END AS cue_rank, {priority} AS priority_rank
                    FROM owned
                )
                SELECT * FROM eligible WHERE cue_rank IS NOT NULL
                ORDER BY cue_rank, CASE WHEN cue_rank = 5 THEN priority_rank ELSE 0 END, event_id
                LIMIT ?""",
            (*bindings, owner, project, project, waiting_only, *pause_args, now, projects.MAX_ID if limit is None else limit),
        ).fetchall()
        kinds = {
            1: ("recovery", "resume-work"),
            2: ("resolved-wait", "confirm-blocker"),
            3: ("peer-result", "acknowledge-peer-result"),
            4: ("released-wait", "start"),
            5: ("ready", "start"),
        }
        items = []
        for row in rows:
            kind, action = kinds[row["cue_rank"]]
            resolution = {}
            if kind == "resolved-wait":
                resolution = self.linked_wait_resolution(row["id"], row["project_prefix"], row["event_id"])
                if resolution is None:
                    continue
            items.append({
                "id": f"{kind}:{row['event_id']}", "kind": kind, "action": action,
                "ticket": projects.row_reference(row), "title": row["title"], "event_id": row["event_id"],
                **resolution,
            })
        remaining = None if limit is None else min(5, limit - len(items))
        after = 0
        while remaining is None or remaining:
            waits = self.wait_review_candidates(owner, project, for_delivery=True, after=after,
                                                verified_only=waiting_only, now=now)
            if not waits:
                break
            after = waits[-1]["wait_event"]
            for row in waits:
                if "due_at" not in row and row["may_resume"] and ledger.ticket_id_from_label(row["waiting_on"]) is not None:
                    continue
                items.append({
                    "id": row["cue_key"], "kind": "wait-review", "action": "review-wait",
                    "ticket": row["key"], "title": row["title"], "event_id": row["wait_event"],
                    "may_resume": row["may_resume"],
                    **({"due_at": row["due_at"]} if "due_at" in row else {}),
                })
                if remaining is not None:
                    remaining -= 1
                    if not remaining:
                        break
        return items

    def inbox_selection(self, owner, **options):
        work, ask, _ = self.inbox_selection_with_ranking(owner, **options)
        return work, ask

    def inbox_selection_with_ranking(
        self, owner, *, project, today, wake_at=None, delivery=False, ordinary_only=False,
        pickup_at=None, ready_order_at=None, timed_asks=True, feedback_rechecks=True,
    ):
        """Return any ranking already computed for this selection within the same read snapshot."""
        ranking = None
        pickup_at = pickup_at or wake_at or ledger.timestamp()
        work = next(self.actionable_work(owner, today=today, project=project, wake_at=wake_at, delivery=delivery,
                                         ordinary_only=ordinary_only, pickup_at=pickup_at, ready_order_at=ready_order_at), None)
        reviewing_wait = work is not None and work["kind"] == "wait-review"
        if reviewing_wait or (work is None and self.actionable_goal_runs(
                owner, project=project, at=wake_at or ledger.timestamp(), delivery=delivery)):
            ranked, asks = self.mixed_inbox_work(owner, project=project, wake_at=wake_at, delivery=delivery,
                                               pickup_at=pickup_at, ready_order_at=ready_order_at, timed_asks=timed_asks,
                                               feedback_rechecks=feedback_rechecks)
            ranking = ranked, asks
            if asks:
                return None, asks[0], ranking
            if ranked and "goal_run" in ranked[0]:
                return ranked[0], None, ranking
        exploration = work is not None and self.is_exploration_work(work)
        if work is None or exploration:
            asks = self.requested_asks(owner, project=project, today=today, due_only=True, now=pickup_at,
                                       timed=timed_asks, feedback_rechecks=feedback_rechecks)
            if asks:
                return None, asks[0], ranking
        return work, None, ranking

    def is_exploration_work(self, work):
        return (work["kind"] == "in_progress"
                and goals.active_exploration_criterion(self.db, work["id"]) is not None)

    def active_exploration_sql(self, task):
        active_setup = ""
        if tasks_storage.has_table(self.db, "goal_outcomes"):
            # Only the matching setup row is JSON. The planner may scan plain settings first.
            matches = "setup.key = 'goal:' || goal.goal_id || ':work_setup'"
            active_setup = f"""AND NOT EXISTS (
                SELECT 1 FROM goal_outcomes AS goal
                JOIN board_settings AS setup ON {matches}
                WHERE goal.legacy_task_id = {task}.id AND goal.project = {task}.project_prefix
                  AND CASE WHEN {matches}
                           THEN COALESCE({tasks_storage.json_value('setup.value', 'advance_mode')}, '') <> 'idle'
                           ELSE FALSE END
            )"""
        return f"""EXISTS (
            SELECT 1 FROM board_settings AS exploration
            WHERE exploration.key = '{goals.EXPLORATION_SETTING}' || CAST({task}.id AS TEXT)
            {active_setup}
        )"""

    def paused_exploration_sql(self, task, owner, now, args):
        paused = workflow_settings.routine_explore_paused_sql(f"{task}.project_prefix")
        paused += " OR " + cue_pauses.explore_paused_sql(task, "?")
        args.append(now)
        held = workflow_settings.manager_paused_projects(self.db, owner, now)
        if held:
            paused += f" OR {task}.project_prefix IN ({','.join('?' for _ in held)})"
            args.extend(held)
        return f"(({paused}) AND {self.active_exploration_sql(task)})"

    def stalled_wake_context(self, owner, *, project, wake_at, before=None):
        """Preview the signed stalled lane before delivery receipt filtering."""
        preview = self.tasks(dri=owner, state="in_progress", project=project, wake_at=wake_at,
                             stalled_before=before, limit=3)
        if not preview["items"]:
            return {}
        tickets = [row["key"] for row in preview["items"]
                   if not ring1.private(self.db, projects.identifier(row["key"])[0])]
        return {"tickets": tickets, "more": len(tickets) < len(preview["items"]) or preview["next_cursor"] is not None}

    def inbox_wake_occurrences(self, owner, *, project, wake_at, timed_asks=True, feedback_rechecks=True):
        """Return the signed delivery choice or the ordered exact goal cues."""
        now = datetime.fromisoformat(wake_at).astimezone(PACIFIC)
        work, ask = self.inbox_selection(
            owner, project=project, today=now.date().isoformat(), wake_at=wake_at,
            delivery=True, ordinary_only=True, timed_asks=timed_asks, feedback_rechecks=feedback_rechecks,
        )
        if ask:
            return {"ask_recheck": ask}
        if work:
            if "goal_run" in work:
                return {"goal_candidates": [{"ticket": work["key"], "key": work["occurrence_key"]}]}
            return {"work": work}
        return {"goal_candidates": self.goal_wake_candidates(owner, project=project, wake_at=wake_at)}

    def goal_delivery_exclusions(self, owner, wake_at):
        pauses = cue_pauses.active(self.db, owner, wake_at, "goal")
        active_workers = self.db.execute(
            f"""SELECT DISTINCT tasks.id, tasks.project_prefix, tasks.project_number
                FROM tasks JOIN worker_runs ON worker_runs.task_id = tasks.id
                WHERE tasks.dri = ? AND ({RUNNING})""", (owner,),
        )
        return {projects.row_reference(row) for row in pauses} | {
            projects.row_reference(row) for row in active_workers
        }

    def goal_wake_candidates(self, owner, *, project, wake_at, delivery=True):
        """Return eligible exact legacy goal cues, with reviews before exploration."""
        excluded = self.goal_delivery_exclusions(owner, wake_at) if delivery else set()
        return self._legacy_goal_candidates(owner, project, wake_at, excluded)

    def _legacy_goal_candidates(self, owner, project, wake_at, excluded):
        now = datetime.fromisoformat(wake_at).astimezone(PACIFIC)
        _, due = goal_cadence.due_reviews(self.db, owner, project, now, principal=self.principal)
        occurrences = [item for item in goal_cadence.occurrences(self.db, owner, project, now, review_cues=due)
                       if item["ticket"] not in excluded]
        reviews = [item for item in occurrences if item["kind"] == "review"]
        fallback = [cue for cue in due if cue["ticket"] not in excluded and cue["kind"] == "timed"]
        explore = [item for item in occurrences if item["kind"] == "explore"]
        return [
            {"ticket": item["ticket"], "key": item["key"]} for item in (*reviews, *fallback, *explore)
        ]

    def mixed_inbox_work(self, owner, *, project, wake_at=None, delivery=False, pickup_at=None, ready_order_at=None,
                         timed_asks=True, sender_order=False, legacy_ready_order=False, feedback_rechecks=True):
        instant = pickup_at or wake_at or ledger.timestamp()
        today = pacific_day(instant)
        ordinary, continuations, wait_reviews = [], [], []
        for work in self.actionable_work(owner, project=project, today=today, wake_at=wake_at,
                                         delivery=delivery, all_ordinary=True, pickup_at=instant, batch_states=sender_order and delivery,
                                         ready_order_at=ready_order_at, legacy_ready_order=legacy_ready_order):
            if work["kind"] == "wait-review":
                wait_reviews.append(work)
            elif self.is_exploration_work(work):
                continuations.append(work)
            else:
                ordinary.append(work)
        feedback_only = bool(ordinary and not sender_order)
        asks = [] if feedback_only and not feedback_rechecks else self.requested_asks(
            owner, project=project, today=today, due_only=True, all_due=True, now=instant, timed=timed_asks,
            feedback_rechecks=feedback_rechecks, feedback_only=feedback_only,
        )
        reviews, explores = [], []
        excluded = self.goal_delivery_exclusions(owner, instant) if delivery else set()
        for occurrence in self._legacy_goal_candidates(owner, project, instant, excluded):
            ticket, key = occurrence["ticket"], occurrence["key"]
            task = ledger.find_task(self.db, projects.resolve(self.db, ticket))
            kind = key.split(":", 1)[0]
            wake_kind = f"goal_{kind}"
            (explores if kind == "explore" else reviews).append({
                "kind": wake_kind if kind in ("explore", "timed") else "goal_review", "key": ticket,
                "id": task["id"], "title": task["title"], "occurrence_key": key,
                "source_event": None, "wake_kind": wake_kind, "wake_key": key,
            })
        for run in self.actionable_goal_runs(owner, project=project, at=instant, delivery=delivery):
            if run["ticket"] in excluded:
                continue
            review = run["action"] == "review"
            kind = "goal_review" if review else "goal_advance"
            (reviews if review else explores).append({
                "kind": kind, "key": run["ticket"], "id": run["id"], "title": run["title"],
                "occurrence_key": run["key"], "source_event": None, "wake_key": run["key"],
                "goal_run": {field: value for field, value in run.items() if field != "id"},
            })
        if sender_order:
            # The sender can only tell which ordinary candidates it can send after applying its own filters.
            ordinary.extend({
                "kind": "ask_recheck", "key": ask["ticket"], "wake_key": ask["cue_key"],
                "title": "", "source_event": None,
                **({"feedback_recheck_event": ask["request_id"], "due_at": ask["remind_on"]}
                   if ask["kind"] == "feedback" else {}),
                **({"source_event": ask["request_id"], "due_at": ask["remind_on"]}
                   if ask["kind"] in ("conflict", "release", "goal_answer", "team_answer") else {}),
            } for ask in asks)
            asks = []
            if ordinary or reviews or continuations or explores:
                # Due fallback cues share the existing delivery batch even when other work is offered.
                ordinary.extend(review for review in wait_reviews if "due_at" in review)
        work = ordinary + reviews + continuations + explores
        return (wait_reviews if not work and not asks else work), asks

    def actionable_goal_runs(self, owner, *, project, at, delivery=False):
        return goal_outcomes.actionable_runs(
            self.db, owner, project=project, principal=self.principal, at=at, delivery=delivery,
        )

    def owned_ready_counts(self, owner, *, at, project=None):
        scope, bindings = self.project_visibility()
        if project is not None:
            scope += " AND tasks.project_prefix = ?"
            bindings += (project,)
        rows = self.db.execute(
            f"""SELECT project_prefix, COUNT(*) AS total FROM (
                {ledger.current_tasks_sql(self.db)}
                WHERE {scope} AND tasks.dri = ? AND events.state = 'ready'
                  AND {INBOX_READY_CLAIM_FILTER}
            ) AS owned_ready GROUP BY project_prefix""", (*bindings, owner, at),
        )
        return {row["project_prefix"]: row["total"] for row in rows}

    def actionable_work(self, owner, *, today, project, ordinary_only=False, include_goal_reviews=True,
                        wake_at=None, delivery=False, all_ordinary=False, all_owned_ready=False, pickup_at=None,
                        ready_order_at=None, legacy_ready_order=False, batch_states=False):
        """Yield actionable lanes in pickup order, defaulting to one item per lane."""
        if project is not None and projects.archived_at(self.db, project) is not None:
            return
        ordinary_only = ordinary_only or all_ordinary
        scope = {"project": project, "limit": 1}
        queues = (
            ("ready", self.tasks, {"dri": owner, "state": "ready", "priority_order": True}),
            ("review", self.actionable_reviews, {"person": owner, "before": None, "unlinked": True}),
            ("report", self.pending_reports, {"person": owner, "unlinked": True}),
            ("readiness", self.readiness, {"owner": owner, "before": None}),
            ("request", self.attention, {"recipient": owner, "state": "open", "today": today, "before": None}),
            ("decision", self.tasks, {"waiting_on": owner, "state": "human_review"}),
            ("reminder", self.tasks, {"dri": owner, "state": "parked", "review_due": today}),
            ("in_progress", self.tasks, {"dri": owner, "state": "in_progress"}),
            ("shared_ready", self.tasks, {"dri": "", "state": "ready", "priority_order": True, "managed_by": owner}),
        )

        def lane(query, filters, *, paginate=all_ordinary, **kwargs):
            if not paginate:
                yield from query(**scope, **filters, **kwargs)["items"]
                return
            before = filters.get("before")
            while True:
                page = query(project=project, limit=50, **{**filters, "before": before}, **kwargs)
                yield from page["items"]
                before = page["next_cursor"]
                if before is None:
                    return
                if filters.get("ready_order_at") is not None:
                    _, before = decode_ready_order_cursor(before)
                elif filters.get("priority_order"):
                    priority, event_id = before.split(":")
                    before = priority, int(event_id)

        exploration = []
        paused = goals.exploration_pauses(self.db, owner, pickup_at or wake_at or ledger.timestamp())
        # One conservative existence check in this sender read transaction.
        # Keep full selection for every possible lane and recheck on every preflight.
        owned_states = None
        if batch_states and owner:
            visible, bindings = self.current_visible_tasks()
            owned_states = {row[0] for row in self.db.execute(
                f"""SELECT DISTINCT state FROM ({visible}) AS visible_work
                    WHERE dri = ? AND state IN ('ready','parked','in_progress','waiting','human_review')""",
                (*bindings, owner),
            )}
        for kind, query, filters in queues:
            if owned_states is not None and kind in ("ready", "reminder", "in_progress") and filters["state"] not in owned_states:
                continue
            if kind == "ready":
                filters["inbox_ready_at"] = pickup_at or wake_at or ledger.timestamp()
                filters["ready_order_at"] = ready_order_at or pickup_at
                filters["legacy_ready_order"] = legacy_ready_order
            if delivery and kind in ("ready", "in_progress", "shared_ready", "reminder"):
                filters["wake_at"] = wake_at
            if delivery and kind == "review":
                filters["for_wake"] = True
            if ordinary_only and not all_ordinary and (kind == "reminder" or (kind == "in_progress" and not delivery)):
                filters["exclude_goals"] = True
            for item in lane(query, filters, paginate=all_ordinary or (all_owned_ready and kind == "ready")):
                work = {
                    "kind": kind,
                    "id": item.get("task_id", item.get("id")),
                    "key": item.get("task_key") or item["key"],
                    "title": item.get("task_title") or item["title"],
                }
                if "stage" in item:
                    work["stage"] = item["stage"]
                    if "return_owner" in item:
                        work["return_owner"] = item["return_owner"]
                if wake_at is not None:
                    work["source_event"] = item.get("event_id") or item.get("id")
                if kind == "ready" and (feedback := item.get("context", {}).get("ticket_feedback")):
                    work.update(tasks_feedback.ready_cue(self.db, item, feedback))
                if delivery and kind == "review":
                    work["assigned_at"] = item["assigned_at"]
                if all_ordinary:
                    if kind in ("review", "request"):
                        work.update(wake_key=f"{kind}:{item['id']}", source_event=None)
                    elif kind == "report":
                        work["wake_key"] = f"report:{item['run_id']}"
                        work["worker_run"] = item["run_id"]
                        if item["event_id"] is not None:
                            work["wake_key"] += f":{item['event_id']}"
                    elif kind == "readiness":
                        work["wake_key"] = f"readiness:{item['id']}:{item['event_id']}"
                if self.is_exploration_work(work):
                    if not paused(projects.identifier(work["key"])[0], work["id"]):
                        exploration.append(work)
                    if not all_ordinary:
                        for current in self.tasks(**scope, **filters, exclude_exploration=True)["items"]:
                            replacement = {"kind": kind, "id": current["id"], "key": current["key"],
                                           "title": current["title"]}
                            if wake_at is not None:
                                replacement["source_event"] = current["event_id"]
                            yield replacement
                else:
                    yield work
        if wake_at is not None:
            workers = lane(self.wake_workers, {"person": owner, "status": "checkpoint", "before": None},
                           wake_at=wake_at)
            for item in workers:
                task = ledger.find_task(self.db, item["task_id"])
                yield {"kind": "worker_checkpoint", "id": item["task_id"], "key": item["task_key"],
                       "title": task["title"], "source_event": item["check_event"], "worker_run": item["id"],
                       "check_mode": item["check_mode"], "coordinator": bool(item["coordinator"])}
        if include_goal_reviews and not ordinary_only:
            now = datetime.fromisoformat(ledger.timestamp()).astimezone(PACIFIC)
            _, due = goal_cadence.due_reviews(self.db, owner, project, now, principal=self.principal)
            if delivery:
                paused = {projects.row_reference(row) for row in cue_pauses.active(self.db, owner, wake_at, "goal")}
                due = [cue for cue in due if cue["ticket"] not in paused]
            if due:
                cue = due[0]
                number = projects.resolve(self.db, cue["ticket"])
                work = {"kind": "goal_review", "id": number, "key": cue["ticket"], "title": cue["summary"]}
                if cue["kind"] == "timed":
                    work.update(kind="goal_timed", occurrence_key=cue["key"])
                yield work
        # Recurring reviews may still be awaiting a human.
        if wake_at is not None and (owned_states is None or owned_states & {"waiting", "human_review"}):
            for item in self.virtual_ticket_cues(owner, project=project, now=wake_at,
                                                 limit=None if all_ordinary else 1, waiting_only=True):
                work = {"kind": item["kind"], "id": projects.resolve(self.db, item["ticket"]), "key": item["ticket"],
                        "title": item["title"], "source_event": item["event_id"]}
                if item["kind"] == "resolved-wait":
                    work.update({field: item[field] for field in ("wait_event", "blocker_event", "blocker_ticket")})
                elif item["kind"] == "wait-review":
                    work.update(wake_key=item["id"], may_resume=item["may_resume"])
                    if "due_at" in item:
                        work["due_at"] = item["due_at"]
                yield work
        yield from exploration

    def decision_requesters(self, event_ids):
        ids = tuple(event_ids)
        if not ids:
            return {}
        placeholders = ", ".join("?" for _ in ids)
        actors = dict(self.db.execute(f"SELECT id, actor FROM events WHERE id IN ({placeholders})", ids))
        people = profiles.visible_by_keys(self.db, set(actors.values()), self.base)
        return {event_id: {"requester": actor, "requester_profile": people.get(actor)}
                for event_id, actor in actors.items()}

    def has_pending_fyi(self, recipient, project):
        visibility, args = self.project_visibility(active_only=project is None)
        return self.db.execute(f"""
            SELECT 1 FROM attention_requests AS request JOIN tasks ON tasks.id = request.task_id
            WHERE request.recipient = ? AND request.intent = 'fyi'
              AND request.handled_at IS NULL AND request.canceled_at IS NULL
              AND (? IS NULL OR tasks.project_prefix = ?) AND {visibility} LIMIT 1
        """, (recipient, project, project, *args)).fetchone() is not None

    def needs_you(self, actor, *, today, project, before, limit, reviews_only=False, tag=None):
        owner = actor["ledger_key"]
        decision_before, request_before, review_before = before or (NEEDS_YOU_START,) * 3
        remaining = limit

        def take(fetch, cursor, **filters):
            nonlocal remaining
            if cursor is None:
                return {"items": [], "next_cursor": None}
            start = None if cursor == NEEDS_YOU_START else cursor
            # When the page is full, check whether this stream has work without advancing it.
            size = 2 if remaining is None else max(1, remaining)
            result = fetch(before=start, limit=size, project=project, **filters)
            if remaining == 0:
                return {"items": [], "next_cursor": cursor if result["items"] else None}
            if remaining is not None:
                remaining -= len(result["items"])
            return result

        decisions = requests = reviews = {"items": [], "next_cursor": None}
        snapshot = None
        ranked = None
        if actor["kind"] == "human" and not reviews_only:
            from taskboard_server import unified_inbox
            snapshot = unified_inbox.recipient_snapshot(self.db, owner)
            # Continue legacy per-source cursors on their original streams. A
            # dated Ask, extended urgency or pending FYI needs one order across Decisions and requests.
            if isinstance(decision_before, tuple) or (
                not before and (any(unified_inbox.has_schedule(row) or row["priority"] not in ledger.PRIORITIES
                                    for row in snapshot["rows"].values()) or self.has_pending_fyi(owner, project))
            ):
                ranked = unified_inbox.listing(
                    self, owner, state="open", category=None, project=project, now=ledger.timestamp(),
                    before=decision_before if before else None, limit=limit or 4, answer_projection=None,
                    tag=tag, summary_snapshot=snapshot,
                )
                if remaining is not None:
                    remaining -= len(ranked["items"])
            else:
                decisions = take(self.tasks, decision_before, state="human_review", waiting_on=owner,
                                 decision_reminder_day=today, request_tag=tag)
                requests = take(self.attention, request_before, recipient=owner, state="open", today=today,
                                with_ticket_priority=True, request_tag=tag)
        if tag is None:
            reviews = take(self.request_log, review_before, actionable_reviewer=owner, recover_title=True)

        decision_rows = decisions["items"]
        requesters = self.decision_requesters(item["event_id"] for item in decision_rows)
        items = [
            {
                "id": f"decision:{item['event_id']}", "kind": "decision",
                "ticket": item["key"], "title": item["title"], "asked_at": item["at"],
                "detail": item["note"],
                **({"tags": item["context"]["tags"]} if item["context"].get("tags") else {}),
                "effective_priority": item["context"].get(ledger.ASK_PRIORITY_FIELD) or item["priority"],
                **requesters[item["event_id"]],
            }
            for item in decision_rows
        ]
        items.extend(
            {
                "id": f"request:{item['id']}", "kind": "request",
                "ticket": item["task_key"], "title": item["task_title"], "asked_at": item["raised_at"],
                "requester": item["sender"], "requester_profile": item["sender_profile"],
                "intent": item["intent"], "detail": item["reason"],
                **({"tags": item["tags"]} if item.get("tags") else {}),
                "effective_priority": item.get("priority") or item["ticket_priority"],
                **({"priority": item["priority"]} if item["intent"] == "fyi" else {}),
                **({"has_choices": True} if item.get("choices") else {}),
            }
            for item in requests["items"]
        )
        if ranked:
            items = [unified_inbox.summary_item(row) for row in ranked["items"]]
        elif snapshot:
            urgency_cache = {}
            for item in items:
                if ask := snapshot["rows"].get(item["id"]):
                    item.update(unified_inbox.ask_fields(ask))
                    if ask["edited"]:
                        item.update(detail=ask["reason"], edited=True)
                elif item.get("intent") in ("ask", "fyi") and item["requester"] != "Taskboard":
                    # Older personal requests without choices can predate capacity tracking.
                    prefix, _ = projects.identifier(item["ticket"])
                    item.update(capacity.urgency(self.db, prefix, item["effective_priority"], cache=urgency_cache))
        items.extend(
            {
                "id": f"review:{item['id']}", "kind": "review",
                "ticket": item["request_key"] or item["source_key"],
                "title": item["request_title"] or item["source_title"],
                "asked_at": item["at"],
                "requester": item["requester"], "requester_profile": item["requester_profile"],
            }
            for item in reviews["items"]
        )
        cursors = [result["next_cursor"] for result in (decisions, requests, reviews)]
        if ranked and ranked["next_cursor"]:
            cursors[0] = json.loads(ranked["next_cursor"])
        return {"items": items, "next_cursor": json.dumps(cursors) if any(cursors) else None,
                **({"capacity": snapshot["capacity"]} if snapshot else {})}

    def readiness(self, owner, *, project, before, limit):
        current_tasks, bindings = self.current_visible_tasks(active_only=True)
        return readiness.page(self.db, current_tasks, owner, project, before, limit, bindings=bindings)

    def attention_rows(self, rows, *, with_ticket_priority=False):
        people = profiles.visible_by_keys(self.db, {
            key for row in rows for key in (row["sender"], row["resolved_by"] if not row["recipient"] else None) if key
        }, self.base)
        fyi_revisions = tasks_fyi.revisions(self.db, [row["id"] for row in rows if row["intent"] == "fyi"])
        items = []
        for row in rows:
            rollout_check = row["sender"] == "Taskboard" and (row["request_key"] or "").startswith("rollout-")
            suggestion = tasks_fyi.suggestion(row)
            question = json.loads(row["question"]) if row["intent"] != "fyi" and row["question"] else None
            team_project = question.get(TEAM_ASK_PROJECT) if question and not row["recipient"] else None
            items.append({
                **{key: row[key] for key in (
                    "id", "task_id", "task_key", "task_title", "sender", "reason", "raised_at", "handled_at", "remind_on",
                )},
                "sender_profile": people.get(row["sender"]),
                **attention_tags(row),
                "intent": "ask" if row["blocked_id"] is not None or rollout_check else row["intent"] or "ask",
                **({"audience": "team", "project": team_project, "resolved_by": row["resolved_by"],
                    "resolver_profile": people.get(row["resolved_by"])} if team_project else {}),
                **({"choices": question["choices"], "answer_choice": question.get("choice")} if question else {}),
                **({key: question[key] for key in ("selection_mode", "selected_choices") if key in question}
                   if question else {}),
                **({"priority": question[ledger.ASK_PRIORITY_FIELD]} if question and ledger.ASK_PRIORITY_FIELD in question
                   else {}),
                **({"ticket_priority": row["ticket_priority"]} if with_ticket_priority else {}),
                **({"revision": fyi_revisions.get(row["id"], 0), "priority": row["fyi_priority"],
                    "fyi_target": tasks_fyi.fingerprint(row), "ticket_event": row["fyi_event"]}
                   if row["intent"] == "fyi" else {}),
                **({"suggestion": suggestion["text"]} if suggestion else {}),
                **({"canceled_at": row["canceled_at"]} if row["canceled_at"] is not None else {}),
                **({"answer": row["answer"]} if row["answer"] is not None else {}),
                **({"rollout_check": True} if rollout_check else {}),
                "links": self.links(json.loads(row["links"])),
                "unblocks": {
                    "id": row["blocked_id"], "key": row["blocked_key"], "title": row["blocked_title"],
                    "ready_event_id": row["ready_event_id"],
                } if row["blocked_id"] is not None else None,
            })
        return items

    def attention(self, recipient, *, state, today, before, limit, task_id=None, project=None,
                  request_id=None, with_ticket_priority=False, request_tag=None):
        visibility, bindings = self.project_visibility(active_only=project is None and request_id is None)
        args = [recipient, before or 2**63 - 1, project, project, *bindings]
        filters = []
        if request_tag is not None:
            if not tasks_fyi.has_tags(self.db):
                return {"items": [], "next_cursor": None}
            filters.append(request_tag_match(self.db, "attention_requests.tags"))
            args.append(request_tag)
        if request_id is None:
            filters.append("handled_at IS NOT NULL" if state == "handled"
                           else "handled_at IS NULL AND canceled_at IS NULL")
        else:
            filters.append("attention_requests.id = ?")
            args.append(request_id)
        if state == "deferred":
            filters.append(REMINDER_DEFERRED)
            args.extend(reminder_clock(today))
        elif state == "open":
            filters.append(ATTENTION_DUE)
            args.extend(reminder_clock(today))
        if task_id is not None:
            filters.append("tasks.id = ?")
            args.append(task_id)
        conditions = " AND ".join(filters)
        rows = self.db.execute(
            f"""
            {ATTENTION_SELECT}
            WHERE recipient = ? AND attention_requests.id < ?
            AND (? IS NULL OR tasks.project_prefix = ?) AND {visibility} AND {conditions}
            ORDER BY attention_requests.id DESC LIMIT ?
            """, (*args, limit + 1),
        ).fetchall()

        result = page(rows, limit, "id", partial(self.attention_rows, with_ticket_priority=with_ticket_priority))
        capacity.correct_prompts(self.db, "request", result["items"], "id", "reason")
        return result

    def ticket_asks(self, task_id, viewer, *, include_person, team_can_resolve):
        visibility, bindings = self.project_visibility("blocked.project_prefix")
        team_scope = team_ask_scope("attention_requests", "tasks.project_prefix")
        scope = f"(({TICKET_ASK_VISIBLE}) OR ({team_scope}))" if include_person else team_scope
        viewers = (viewer,) if include_person else ()
        rows = self.db.execute(
            f"""
            {ATTENTION_SELECT}
            WHERE attention_requests.task_id = ?
              AND {scope} AND (blocked.id IS NULL OR ({visibility}))
            ORDER BY attention_requests.id DESC
            """, (task_id, *viewers, *bindings),
        ).fetchall()
        people = profiles.visible_by_keys(
            self.db, list({key for row in rows for key in (row["recipient"], row["resolved_by"]) if key}), self.base,
        )
        result = []
        urgency_cache = {}
        items = self.attention_rows(rows)
        config = None
        edits = capacity.correct_prompts(self.db, "request", (
            item for row, item in zip(rows, items, strict=True) if viewer in (row["sender"], row["recipient"])
        ), "id", "reason", include_priority=True)
        for row, item in zip(rows, items, strict=True):
            if item.get("rollout_check"):
                continue
            if viewer and viewer == row["recipient"] and not item["handled_at"] and row["question"]:
                config = config or capacity.policy(self.db)
                item.update(capacity.ticket_schedule(json.loads(row["question"]), row["ticket_priority"],
                                                     edits.get(item["id"], {}), config))
            if item.get("audience") == "team" or viewer in (row["sender"], row["recipient"]):
                prefix, _ = projects.identifier(item["task_key"])
                item.update(capacity.urgency(self.db, prefix, item.get("priority") or row["ticket_priority"],
                                             cache=urgency_cache))
            if item.get("audience") == "team":
                result.append({**item, "assigned_to_viewer": False,
                               "can_resolve": team_can_resolve and row["handled_at"] is None and row["canceled_at"] is None})
                continue
            resolved_by = (row["resolved_by"] or row["recipient"]) if row["answer"] is not None else None
            result.append({
                **item, "recipient": row["recipient"], "recipient_profile": people.get(row["recipient"]),
                "resolved_by": resolved_by, "resolver_profile": people.get(resolved_by),
                "assigned_to_viewer": row["recipient"] == viewer, "can_resolve": row["handled_at"] is None,
            })
        return result

    def sent_rows(self, sender, task_id, *, before, limit, include_answered, include_fyi_history, exact=None):
        """Page both request types by send time, keeping the original numeric open-request cursor."""
        visibility, bindings = self.project_visibility("blocked.project_prefix")
        mixed = include_answered and not isinstance(before, int)
        cursor = "AND (raised_at, 'request', attention_requests.id) < (?, ?, ?)" if mixed else "AND attention_requests.id < ?"
        bounds = before if mixed else (before,)
        if before is None:
            cursor, bounds = "", ()
        rows = []
        if not exact or exact[0] == "ask":
            rows = self.db.execute(
                f"""
                {ATTENTION_SELECT}
                WHERE attention_requests.sender = ? AND attention_requests.task_id = ?
                  AND attention_requests.recipient <> ''
                  AND ((handled_at IS NULL AND canceled_at IS NULL) OR (? AND answer IS NOT NULL)
                       OR (? AND attention_requests.intent = 'fyi'))
                  AND (blocked.id IS NULL OR ({visibility}))
                  {cursor}
                  {"AND attention_requests.id = ? AND answer IS NOT NULL" if exact else ""}
                ORDER BY {"raised_at DESC," if mixed else ""} attention_requests.id DESC LIMIT ?
                """, (sender, task_id, include_answered, include_fyi_history, *bindings, *bounds,
                       *((exact[1],) if exact else ()), limit + 1),
            ).fetchall()
        if not mixed or (exact and exact[0] != "decision"):
            return rows
        decisions = self.db.execute(
            f"""
            SELECT original.id, original.at AS raised_at, original.note AS reason, original.context AS question,
                   original.waiting_on AS recipient, 'decision' AS intent, NULL AS blocked_id,
                   {capacity.historical_priority("decision", "original", "context")} AS final_priority,
                   answer.id AS answer_event_id, answer.at AS handled_at, answer.note AS answer,
                   answer.context AS answer_context
            FROM events AS original
            JOIN events AS answer ON answer.task_id = original.task_id AND answer.action = 'decide'
              AND answer.id > original.id AND {tasks_storage.json_value('answer.context', 'request_event_id')} = original.id
              AND (answer.actor = original.waiting_on OR {tasks_storage.json_value('answer.context', 'routed_to')} = original.waiting_on)
            WHERE original.task_id = ? AND original.actor = ?
              AND original.action IN ('assign-human', 'redirect-decision')
              AND {tasks_storage.json_value('original.context', 'human_wait')} IS NULL
              AND {activity_deletions.visible_sql(self.db, "original.id")}
              AND {activity_deletions.visible_sql(self.db, "answer.id")}
              {"AND (original.at, 'decision', original.id) < (?, ?, ?)" if before else ""}
              {"AND answer.id = ?" if exact else ""}
            ORDER BY original.at DESC, original.id DESC LIMIT ?
            """, (task_id, sender, *bounds, *((exact[1],) if exact else ()), limit + 1),
        ).fetchall()
        return sorted([*rows, *decisions], key=sent_order, reverse=True)

    def ask_context(self, number, pickup, projection):
        """Reuse visible ticket links and project references without replaying pickup instructions."""
        task = ledger.get_task(self.db, number)
        history = list(ledger.activity(self.db, number))
        if projection is not None:
            task = projection.task(task)
            history = projection.events(history, disclose=False)
        excluded = ledger.link_exclusions(self.db, number)
        board = self.base + "/"
        related, _ = ledger.task_links(self.db, task, ledger.checklist_rows(self.db, number), board,
                                       history, principal=self.principal, excluded=excluded)
        refs = ledger.resolve_task_references(self.db, number, [pickup], board, principal=self.principal)
        candidates = {item["id"]: item for item in [*refs, *ledger.listed_related(related, excluded)]}
        entries = []
        if candidates:
            marks = ", ".join("?" for _ in candidates)
            active = self.db.execute(f"""
                SELECT tasks.id FROM tasks JOIN events ON events.id = (
                    SELECT MAX(id) FROM events WHERE task_id = tasks.id AND {ledger.CURRENT_STATE_EVENT}
                )
                WHERE tasks.id IN ({marks}) AND {maintained_record_scope(self.db)}
                  AND {knowledge.active_sql(self.db, "tasks.id")}
            """, (*candidates, DECISION_RECORD_TAG))
            ids = {row["id"] for row in active}
            entries = [item for key, item in candidates.items() if key in ids]
        return {
            "ticket": projects.row_reference(task), "title": task["title"], "state": task["state"],
            "url": f"{board}#task-{projects.anchor(task)}", "knowledge": entries,
            "guidance": (
                "Before asking a human, read the current handoff, latest corrections and prior answers. "
                "Check linked Knowledge and search for relevant standing approvals. Confirm the failure "
                "with the owner and try a safe alternative within existing authority. If still blocked, "
                "cite the rule, observed failure, alternative tried and smallest remaining human decision. "
                "Do not delay urgent requests or ask for secrets."
            ),
        }

    def sent_attention(self, sender, task_id, *, before, limit, include_answered=False, include_fyi_history=False,
                       answer_projection=None):
        task = ledger.get_task(self.db, task_id)
        done_locked = ledger.work_ticket_locked(task)
        rows = self.sent_rows(sender, task_id, before=before, limit=limit, include_answered=include_answered,
                              include_fyi_history=include_fyi_history)

        def render(visible):
            recipients = profiles.visible_by_keys(self.db, [row["recipient"] for row in visible], self.base)
            fyi_revisions = tasks_fyi.revisions(self.db, [row["id"] for row in visible if row["intent"] == "fyi"])
            versions = {} if answer_projection is None else answer_projection.answers({
                row["answer_event_id"] for row in visible if row["intent"] == "decision"
            })
            items = []
            for row in visible:
                item = {key: row[key] for key in ("id", "recipient", "reason", "raised_at")}
                item.update(attention_tags(row))
                item.update(recipient_profile=recipients.get(row["recipient"]),
                            intent="ask" if row["blocked_id"] is not None else row["intent"] or "request")
                if row["answer"] is not None:
                    item.update(answer=row["answer"], handled_at=row["handled_at"], response_ref=f"ask:{row['id']}")
                if row["intent"] != "fyi" and row["question"] is not None:
                    question = json.loads(row["question"])
                    if row["intent"] == "decision":
                        event = row["answer_event_id"]
                        version = versions.get(event)
                        context = ledger.event_context(version) if version else json.loads(row["answer_context"])
                        item.update(answer_event_id=event, response_ref=f"decision:{event}",
                                    answer_url=f"{self.base}/#event-{event}-log",
                                    answer=version["note"] if version else row["answer"])
                        if details := context.get("activity_details"):
                            item["answer_details"] = details
                        question.update({key: context[key] for key in ("choice", "selected_choices") if key in context})
                    item.update({key: question[key] for key in ("selection_mode", "selected_choices") if key in question})
                    if row["answer"] is not None and question.get("choices"):
                        item.update(choices=question["choices"], answer_choice=question.get("choice"))
                    priority = row["final_priority"] if row["intent"] == "decision" else question.get(ledger.ASK_PRIORITY_FIELD)
                    if priority:
                        item["priority"] = priority
                if row["intent"] == "fyi":
                    item.update(priority=row["fyi_priority"], revision=fyi_revisions.get(row["id"], 0), links=self.links(json.loads(row["links"])),
                                remind_on=row["remind_on"], handled_at=row["handled_at"], canceled_at=row["canceled_at"],
                                can_edit=not done_locked and row["handled_at"] is None and row["canceled_at"] is None)
                items.append(item)
            receipts = {f"sent-ack:{item['response_ref']}": item for item in items if "response_ref" in item}
            if receipts:
                marks = ", ".join("?" for _ in receipts)
                for saved in self.db.execute(f"SELECT key, value FROM board_settings WHERE key IN ({marks})", tuple(receipts)):
                    receipts[saved["key"]]["acknowledged_at"] = saved["value"]
            return items

        result = page(rows, limit, "id", render)
        if include_answered and not isinstance(before, int) and result["next_cursor"] is not None:
            result["next_cursor"] = json.dumps(sent_order(rows[limit - 1]))
        project = projects.row_project(task)
        urgency_cache = {}
        for item in result["items"]:
            if item["intent"] in ("ask", "decision", "request"):
                item.update(capacity.urgency(self.db, project, item.get("priority") or task["priority"],
                                             cache=urgency_cache))
        settings = workflow_settings.effective(self.db, project)
        count, ticket = self.ask_summary(sender, task_id, settings, ledger.timestamp())
        result["ask_count"] = count
        result["ask_policy"] = {"ticket": ticket}
        if ticket["warning"]:
            result["ask_warning"] = ticket["warning"]
        return result

    def ask_summary(self, sender, task_id, settings, now):
        visibility, bindings = self.project_visibility("blocked.project_prefix")
        days = settings["ask_warning_days"]
        scope, bounds = "TRUE", ()
        if days is not None:
            at = ledger.event_time_sql("at", trim_fractional_zeros=True)
            scope, bounds = f"{at} > ? AND {at} <= ?", ask_policy.time_range(now, days)
        # Count original requests on the ticket independently of their result or current page.
        counts = self.db.execute(
            f"""
            WITH asks AS (
                SELECT DISTINCT attention_requests.id, attention_requests.raised_at AS at {ATTENTION_FROM}
                WHERE attention_requests.sender = ? AND attention_requests.task_id = ?
                  AND attention_requests.recipient <> ''
                  AND (attention_requests.intent = 'ask' OR attention_requests.intent IS NULL OR blocked.id IS NOT NULL)
                  AND (blocked.id IS NULL OR ({visibility}))
                UNION ALL
                SELECT id, at FROM events WHERE actor = ? AND task_id = ? AND action = 'assign-human'
                  AND {tasks_storage.json_value('context', 'human_wait')} IS NULL
                  AND {tasks_storage.json_value('context', 'attention_escalation')} IS NULL
            )
            SELECT COUNT(*) AS lifetime, COUNT(CASE WHEN {scope} THEN 1 END) AS current FROM asks
            """, (sender, task_id, *bindings, sender, task_id, *bounds),
        ).fetchone()
        return counts["lifetime"], ask_policy.ticket(counts["current"], settings["ask_warning_count"], days)

    def milestones(self, *, before, limit, project=None, answer_projection=None):
        scope, bindings = self.project_visibility()
        rows = self.db.execute(
            f"""
            SELECT task_id, workstream, prerequisites
            FROM milestones JOIN tasks ON tasks.id = milestones.task_id
            WHERE task_id < ? AND (? IS NULL OR tasks.project_prefix = ?) AND {scope}
            ORDER BY task_id DESC LIMIT ?
            """, (before or 2**63 - 1, project, project, *bindings, limit + 1),
        ).fetchall()

        def render(visible):
            references = {row["task_id"]: json.loads(row["prerequisites"]) for row in visible}
            ids = list(dict.fromkeys(number for task, deps in references.items() for number in (task, *deps)))
            tasks = {}
            for start in range(0, len(ids), 100):
                chunk = ids[start:start + 100]
                marks = ", ".join("?" for _ in chunk)
                related = self.db.execute(
                    ledger.current_tasks_sql(self.db) + f" WHERE tasks.id IN ({marks}) AND (? IS NULL OR tasks.project_prefix = ?) AND {scope}",
                    (*chunk, project, project, *bindings),
                ).fetchall()
                tasks.update({task["id"]: task for task in self.task_rows(related, answer_projection=answer_projection)})
            return [{
                "task": tasks[row["task_id"]],
                "workstream": row["workstream"],
                "prerequisites": [tasks[number] for number in references[row["task_id"]] if number in tasks],
            } for row in visible]

        return page(rows, limit, "task_id", render)
