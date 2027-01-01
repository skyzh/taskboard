"""Opt-in, sender-scoped local snapshots for private request rechecks."""

import tasks_storage
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re
from typing import Callable

import tasks_activity_deletions as deletions
import tasks_projects as projects
import tasks_ask_policy as policy


KINDS = ("question_evidence", "decision_evidence")


@dataclass(frozen=True)
class Connector:
    """Read a current, access-checked timestamp by sender and provider-local ID only."""

    kind: str
    prefix: str
    latest: Callable[[str, str], str | None]

    def __post_init__(self):
        if self.kind not in ("pull", "reply") or not re.fullmatch(
                r"https://[A-Za-z0-9.-]+(?::[0-9]+)?/(?:[A-Za-z0-9_-]+/)*", self.prefix):
            raise ValueError("Choose pull or reply and a fixed HTTPS path ending in a slash.")

    def observe(self, sender, url):
        if not url.startswith(self.prefix):
            return None
        identifier = url[len(self.prefix):].removesuffix("/")
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", identifier):
            return None
        try:
            value = self.latest(sender, identifier)
            if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value):
                return None
            at = datetime.fromisoformat(value).astimezone(timezone.utc)
        except (OSError, ValueError, OverflowError):
            return None
        return at, "Linked pull request changed." if self.kind == "pull" else "Linked discussion received a reply."


def notices(board, requester, project, exact, now):
    """Resolve current access again on selection, delivery preflight and acknowledgment."""
    if requester != board.principal:
        return
    for prefix, connectors in board.evidence_readers.items():
        if not connectors or (project and project != prefix):
            continue
        current, args = board.current_visible_tasks(active_only=True)
        rows = board.db.execute(f"""
            WITH live AS ({current} AND tasks.project_prefix = ?)
            SELECT 'question_evidence' AS kind, q.id AS request_id, q.task_id, q.links, q.raised_at AS at,
                   {tasks_storage.json_value('q.question', policy.PROJECT_FIELD)} AS original_project
            FROM attention_requests q JOIN live ON live.id = q.task_id
            WHERE q.sender = ? AND q.handled_at IS NULL AND q.canceled_at IS NULL
              AND q.links <> '[]' AND q.intent = 'ask'
            UNION ALL
            SELECT 'decision_evidence', e.id, e.task_id, e.links, e.at, {tasks_storage.json_value('e.context', policy.PROJECT_FIELD)}
            FROM events e JOIN live ON live.event_id = e.id
            WHERE e.actor = ? AND live.state = 'human_review' AND e.links <> '[]'
              AND e.action IN ('assign-human', 'redirect-decision') AND {deletions.visible_sql(board.db, "e.id")}
              AND {projects.cue_event_sql('live.project_prefix', 'e.id')}
        """, (*args, prefix, requester, requester)).fetchall()
        for row in rows:
            key = row["kind"], row["request_id"]
            if exact and exact[:2] != key:
                continue
            decision = row["kind"] == "decision_evidence"
            if policy.project_at(board.db, row["task_id"], prefix, row["original_project"], at=row["at"],
                                 event_id=row["request_id"] if decision else None) != prefix:
                continue
            start, end = datetime.fromisoformat(row["at"]), datetime.fromisoformat(now)
            latest = max((event for _, url in json.loads(row["links"]) for connector in connectors
                          if (event := connector.observe(requester, url)) and start < event[0] <= end), default=None)
            if latest:
                at, message = latest
                yield (*key, row["task_id"], message, at.isoformat().replace("+00:00", "Z"))
