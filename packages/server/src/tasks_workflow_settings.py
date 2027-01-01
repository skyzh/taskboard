"""Versioned project limits for agent and manager workflows."""

import tasks_storage
from datetime import datetime, timedelta, timezone
import json

from tasks_storage import has_table
from taskboard_client.work import TEXT_RECOMMENDATION


ROUTINE_EXPLORE_PAUSED = "routine_explore_paused"
KNOWLEDGE_WRITING_RECOMMENDATION = "knowledge_writing_recommendation"
MAX_SAFE_INTEGER = 2**53 - 1
DEFAULTS = {
    "ask_warning_count": 3,
    "ask_warning_days": 7,
    "recipient_ask_limit": None,
    "recipient_ask_days": 7,
    "writing_recommendation": TEXT_RECOMMENDATION,
    KNOWLEDGE_WRITING_RECOMMENDATION: 12_000,
    "max_park_hours": 24,
    "park_advisory_hours": None,
    "waiting_review_hours": None,
    "ready_pickup_grace_minutes": 20,
    "park_overdue_grace_minutes": 60,
    "ready_backlog_enabled": True,
    "ready_backlog_threshold": 3,
    ROUTINE_EXPLORE_PAUSED: False,
    "manager_ask_pause_hours": None,
    "done_evidence_advisory": False,
    "wait_evidence_required": False,
}
REVISIT_SETTINGS = {"park_advisory_hours", "waiting_review_hours"}
NULLABLE = {"manager_ask_pause_hours", "ask_warning_days", "recipient_ask_limit", "max_park_hours", "max_park_days"} | REVISIT_SETTINGS
OPTIONAL_LEGACY_FIELDS = REVISIT_SETTINGS | {ROUTINE_EXPLORE_PAUSED}
LEGACY_FIELDS = (DEFAULTS.keys() - {"max_park_hours", KNOWLEDGE_WRITING_RECOMMENDATION}) | {"max_park_days"}


class StaleRevision(ValueError):
    pass


def _key(project):
    return f"project:{project}:advanced_settings"


def read(db, project):
    row = db.execute("SELECT value FROM board_settings WHERE key = ?", (_key(project),)).fetchone()
    if row is None:
        return {"revision": 0, "settings": DEFAULTS.copy()}
    document = json.loads(row["value"])
    saved = document["settings"].copy()
    if "max_park_days" in saved:
        days = saved.pop("max_park_days")
        saved.setdefault("max_park_hours", None if days is None else days * 24)
    return {"revision": document["revision"], "settings": {**DEFAULTS, **saved}}


def _legacy_park_days(hours):
    return None if hours is None else (hours + 23) // 24


def with_legacy_fields(document):
    """Keep previous complete-document readers usable while the server enforces hours."""
    settings = document["settings"].copy()
    hours = settings["max_park_hours"]
    settings["max_park_days"] = _legacy_park_days(hours)
    if hours is not None and hours > MAX_SAFE_INTEGER:
        settings["max_park_hours"] = str(hours)
    return {**document, "settings": settings}


def effective(db, project):
    return read(db, project)["settings"]


def routine_explore_paused(db, project):
    return effective(db, project)[ROUTINE_EXPLORE_PAUSED]


def manager_explore_paused(db, project, owner, now):
    """Hold optional passes only for unanswered Asks in this project."""
    hours = effective(db, project)["manager_ask_pause_hours"]
    if hours is None:
        return False
    from taskboard_server import reporting
    manager = reporting.read_state(db)[0].get(owner)
    if not manager:
        return False
    when = datetime.fromisoformat(now) if isinstance(now, str) else now
    try:
        cutoff = when.astimezone(timezone.utc) - timedelta(hours=hours)
    except OverflowError:
        return False
    return db.execute(
        """SELECT 1 FROM attention_requests AS ask JOIN tasks AS source ON source.id = ask.task_id
           WHERE source.project_prefix = ? AND ask.recipient = ? AND ask.intent = 'ask'
             AND ask.handled_at IS NULL AND ask.answer IS NULL AND ask.canceled_at IS NULL
             AND ask.raised_at <= ? LIMIT 1""",
        (project, manager, cutoff.isoformat(timespec="seconds").replace("+00:00", "Z")),
    ).fetchone() is not None


def manager_paused_projects(db, owner, now):
    """Stalled and recovery cue queries can span multiple projects."""
    rows = db.execute("SELECT key, value FROM board_settings WHERE key LIKE 'project:%:advanced_settings'")
    return [row["key"].split(":")[1] for row in rows
            if json.loads(row["value"])["settings"].get("manager_ask_pause_hours")
            and manager_explore_paused(db, row["key"].split(":")[1], owner, now)]


def routine_explore_paused_sql(project):
    # Keep the key lookup indexable. PostgreSQL can reorder WHERE predicates,
    # so guard extraction separately from plain text settings like default_project.
    matches = f"settings.key = 'project:' || {project} || ':advanced_settings'"
    return f"""EXISTS (
        SELECT 1 FROM board_settings AS settings
        WHERE {matches}
          AND CASE WHEN {matches}
                   THEN CAST({tasks_storage.json_value('settings.value', f'settings.{ROUTINE_EXPLORE_PAUSED}')} AS TEXT) IN ('1', 'true')
                   ELSE FALSE END
    )"""


def writing_recommendation(db, project, *, knowledge=False):
    field = KNOWLEDGE_WRITING_RECOMMENDATION if knowledge else "writing_recommendation"
    # Historical ledgers may predate board settings.
    if not has_table(db, "board_settings"):
        return DEFAULTS[field]
    return effective(db, project)[field]


def save(db, project, revision, settings):
    """Compare and replace under the shared ledger writer transaction."""
    if type(revision) is not int or not 0 <= revision < MAX_SAFE_INTEGER:
        raise ValueError("Provide a nonnegative integer settings revision.")
    if not isinstance(settings, dict):
        raise ValueError("Provide the complete Advanced settings document.")
    # Older complete documents omit evidence settings. Merge omitted fields from the current revision.
    fields = settings.keys() | {"manager_ask_pause_hours", "done_evidence_advisory", "wait_evidence_required"}
    modern = fields - {"max_park_days"} == DEFAULTS.keys()
    legacy = "max_park_hours" not in settings and (
        fields == LEGACY_FIELDS or
        fields - {ROUTINE_EXPLORE_PAUSED} in (
            LEGACY_FIELDS - {ROUTINE_EXPLORE_PAUSED}, LEGACY_FIELDS - OPTIONAL_LEGACY_FIELDS,
        )
    )
    if not (modern or legacy):
        raise ValueError("Provide the complete Advanced settings document.")
    current = read(db, project)
    if current["revision"] != revision:
        raise StaleRevision("Advanced settings changed. Reload the current revision before saving.")
    existing = current["settings"]
    hours = existing["max_park_hours"]
    settings = settings.copy()
    if hours is not None and hours > MAX_SAFE_INTEGER and settings.get("max_park_hours") == str(hours):
        settings["max_park_hours"] = hours
    for field, value in settings.items():
        if field in {"ready_backlog_enabled", ROUTINE_EXPLORE_PAUSED, "done_evidence_advisory", "wait_evidence_required"}:
            if type(value) is not bool:
                raise ValueError(f"Use true or false for {field}.")
            continue
        if value is None and field in NULLABLE:
            continue
        if field == "max_park_hours" and type(value) is int and MAX_SAFE_INTEGER < value == hours:
            continue
        if type(value) is not int or not 1 <= value <= MAX_SAFE_INTEGER:
            raise ValueError(f"Use a positive integer for {field}.")
    if "max_park_days" in settings:
        days = settings.pop("max_park_days")
        # Echoing the rounded legacy read during an unrelated save preserves the exact cap.
        if "max_park_hours" not in settings:
            if days is not None and days * 24 > MAX_SAFE_INTEGER and days != _legacy_park_days(hours):
                raise ValueError("Choose a Park limit that fits within the supported number of hours.")
            settings["max_park_hours"] = hours if days == _legacy_park_days(hours) else None if days is None else days * 24
    settings = {**existing, **settings}
    if settings == current["settings"]:
        return current, False
    updated = {"revision": revision + 1, "settings": settings}
    saved = {**updated, "settings": {**settings, "max_park_days": _legacy_park_days(settings["max_park_hours"])}}
    db.execute(
        """INSERT INTO board_settings (key, value) VALUES (?, ?)
           ON CONFLICT (key) DO UPDATE SET value = excluded.value""",
        (_key(project), json.dumps(saved, separators=(",", ":"), sort_keys=True)),
    )
    return updated, True
