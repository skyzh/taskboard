"""Board-bound claims and bearer sessions for the opt-in external agent pilot."""

from datetime import datetime, timedelta
from hashlib import sha256
import re
from secrets import token_urlsafe
from uuid import NAMESPACE_URL, uuid4, uuid5

from taskboard_server import board_watcher_config, github_wait_watcher, wake_reports, watcher_config

CLAIM_PREFIX = "tbea_claim_"
BEARER_PREFIX = "tbea_"
SUFFIX = re.compile(r"[A-Za-z0-9_-]{43}")
CLAIM_TTL = timedelta(minutes=5)
SESSION_TTL = timedelta(hours=1)
REPORT_EXTENSION_HEALTH = "report-extension-health"
EXTENSION_HEALTH_FIELDS = {"sequence": "Positive report sequence.", "events_reported": "Cumulative event count."}
REVIEW_ACTION = "worker-handoff"
TEAM_ACTIONS = frozenset({"context", "my-next", "my-queue", "task", "advance-task", REVIEW_ACTION})
TEAM_ACTIONS_VALUE = ",".join(sorted(TEAM_ACTIONS))
# Keep the enrollment marker stable. Only a verified Team DRI using its
# existing Raft identity can use the ordinary project work contract.
TEAM_PROJECT_ACTIONS = frozenset({
    "create-task", "field-guidance", "set-ticket-field", "record-activity", "record-decision", "record-checkpoint",
    "ticket-recurrence", "set-goal-review-time", "save-goal-schedule", "save-goal-work-setup",
    "goal-outcome", "my-goal-occurrences", "my-goals", "advance-task",
})
ACTION_FIELDS = {
    "context": frozenset({"cli_version"}),
    "my-next": frozenset({"project"}),
    "my-queue": frozenset({"project", "state", "before", "limit"}),
    "task": frozenset({"id"}),
    "advance-task": frozenset({"id", "transition", "note", "details", "force_text", "force_text_reason"}),
    REVIEW_ACTION: frozenset({"run", "transition", "note", "handle", "result", "model", "runtime",
                              "session_id", "session_url", "force_text", "force_text_reason", "url", "label"}),
    wake_reports.ACTION: frozenset(wake_reports.REQUIRED | wake_reports.OPTIONAL),
    watcher_config.READ_ACTION: frozenset(),
    watcher_config.REPORT_ACTION: frozenset({"revision"}),
    board_watcher_config.DECLARE: frozenset({"fields", "expected_revision"}),
    board_watcher_config.READ: frozenset(),
    board_watcher_config.REPORT: frozenset({"revision"}),
    "watcher-create": frozenset({"title", "step", "dri"}),
    "watcher-annotate": frozenset({"id", "expected_event", "expected_owner", "note"}),
    "watcher-reassign": frozenset({"id", "expected_event", "expected_owner", "dri"}),
    "watcher-wake": frozenset({"id", "expected_event", "expected_owner"}),
    REPORT_EXTENSION_HEALTH: frozenset(EXTENSION_HEALTH_FIELDS),
    **{name: frozenset(fields) for name, (_, fields) in github_wait_watcher.ACTIONS.items()},
}
SCHEMA = """
    CREATE TABLE IF NOT EXISTS external_agent_enrollments (
        id TEXT PRIMARY KEY,
        principal TEXT NOT NULL UNIQUE REFERENCES board_principals (ledger_key),
        project TEXT NOT NULL REFERENCES projects (prefix),
        actions TEXT NOT NULL,
        claim_digest TEXT UNIQUE,
        claim_expires_at TEXT,
        bearer_digest TEXT UNIQUE,
        bearer_expires_at TEXT
    )
"""
TICKET_FIELDS = ("id", "key", "project", "title", "state", "dri", "note", "next_step", "event_id")


def valid_secret(value, prefix):
    return isinstance(value, str) and value.startswith(prefix) and SUFFIX.fullmatch(value[len(prefix):]) is not None


def digest(board, secret):
    return sha256(f"{board}\n{secret}".encode()).hexdigest()


def issue_claim(db, board, identifier, now):
    claim = CLAIM_PREFIX + token_urlsafe(32)
    expires = (now + CLAIM_TTL).isoformat()
    if not db.execute(
        "UPDATE external_agent_enrollments SET claim_digest = ?, claim_expires_at = ? WHERE id = ?",
        (digest(board, claim), expires, identifier),
    ).rowcount:
        return None
    return {"id": identifier, "claim": claim, "expires_at": expires}


def enroll(db, board, project, name, actions, now, *, principal=None):
    identifier = str(uuid4())
    if principal is None:
        principal = f"external-agent:{identifier}"
        db.execute(
            """INSERT INTO board_principals (server_id, kind, subject, ledger_key, name)
               VALUES (?, 'agent', ?, ?, ?)""",
            (str(uuid5(NAMESPACE_URL, board + "external-agents")), identifier, principal, name),
        )
    if not db.execute(
        """INSERT INTO external_agent_enrollments (id, principal, project, actions) VALUES (?, ?, ?, ?)
           ON CONFLICT (principal) DO NOTHING""",
        (identifier, principal, project, ",".join(sorted(actions))),
    ).rowcount:
        return None
    return {"principal": principal, "project": project, "actions": sorted(actions),
            **issue_claim(db, board, identifier, now)}


def exchange(db, board, claim, now, *, enrollment_id=None, eligible):
    if not valid_secret(claim, CLAIM_PREFIX):
        return None
    subject = (digest(board, claim), now.isoformat(), enrollment_id)
    pending = db.execute(
        """SELECT principal, project, actions FROM external_agent_enrollments
           WHERE claim_digest = ? AND claim_expires_at > ? AND id = COALESCE(?, id)""", subject,
    ).fetchone()
    if pending is None or not eligible(db, pending["project"], pending["principal"], pending["actions"]):
        return None
    bearer = BEARER_PREFIX + token_urlsafe(32)
    expires = (now + SESSION_TTL).isoformat()
    row = db.execute(
        """UPDATE external_agent_enrollments
           SET claim_digest = NULL, claim_expires_at = NULL, bearer_digest = ?, bearer_expires_at = ?
           WHERE claim_digest = ? AND claim_expires_at > ? AND id = COALESCE(?, id)
           RETURNING principal, project""",
        (digest(board, bearer), expires, *subject),
    ).fetchone()
    if row is None:
        return None
    result = {"token": bearer, "expires_at": expires, **dict(row)}
    if enrollment_id is not None:
        result["id"] = enrollment_id
    return result


def team_enrollments(db, project):
    return db.execute(
        """SELECT enrollment.id, enrollment.principal, enrollment.project, principal.name
           FROM external_agent_enrollments AS enrollment
           JOIN board_principals AS principal ON principal.ledger_key = enrollment.principal
           WHERE enrollment.project = ? AND enrollment.actions = ?
           ORDER BY LOWER(principal.name), enrollment.id""", (project, TEAM_ACTIONS_VALUE),
    ).fetchall()


def authorize(db, board, bearer, now: datetime):
    if not valid_secret(bearer, BEARER_PREFIX):
        return None
    return db.execute(
        """SELECT principal, project, actions FROM external_agent_enrollments
           WHERE bearer_digest = ? AND bearer_expires_at > ?""",
        (digest(board, bearer), now.isoformat()),
    ).fetchone()


def enrollment_identity(db, identifier):
    return db.execute(
        "SELECT principal, project, actions FROM external_agent_enrollments WHERE id = ?", (identifier,),
    ).fetchone()


def principal_enrollment(db, principal):
    return db.execute(
        "SELECT project, actions FROM external_agent_enrollments WHERE principal = ?", (principal,),
    ).fetchone()


def revoke(db, identifier):
    return db.execute(
        """UPDATE external_agent_enrollments SET claim_digest = NULL, claim_expires_at = NULL,
           bearer_digest = NULL, bearer_expires_at = NULL WHERE id = ?""",
        (identifier,),
    ).rowcount > 0


def ticket_summary(task):
    return {key: task[key] for key in TICKET_FIELDS if key in task}


def action_result(name, result):
    if name == "my-queue":
        return {**result, "items": [ticket_summary(task) for task in result["items"]]}
    if name == "task":
        return {"task": ticket_summary(result["task"]), "brief": result["brief"],
                "checklist": result["checklist"],
                **({"review": result["external_review"]} if "external_review" in result else {})}
    return result
