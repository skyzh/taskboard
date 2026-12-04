"""Versioned project limits for agent and manager workflows."""

import json

from tasks_storage import has_table
from taskboard_client.work import TEXT_RECOMMENDATION


DEFAULTS = {
    "ask_warning_count": 3,
    "ask_warning_days": None,
    "recipient_ask_limit": None,
    "recipient_ask_days": 7,
    "writing_recommendation": TEXT_RECOMMENDATION,
    "max_park_days": None,
    "park_advisory_hours": None,
    "waiting_review_hours": None,
    "ready_pickup_grace_minutes": 20,
    "park_overdue_grace_minutes": 60,
    "ready_backlog_enabled": True,
    "ready_backlog_threshold": 3,
}
REVISIT_SETTINGS = {"park_advisory_hours", "waiting_review_hours"}
NULLABLE = {"ask_warning_days", "recipient_ask_limit", "max_park_days"} | REVISIT_SETTINGS


class StaleRevision(ValueError):
    pass


def _key(project):
    return f"project:{project}:advanced_settings"


def read(db, project):
    row = db.execute("SELECT value FROM board_settings WHERE key = ?", (_key(project),)).fetchone()
    if row is None:
        return {"revision": 0, "settings": DEFAULTS.copy()}
    document = json.loads(row["value"])
    return {"revision": document["revision"], "settings": {**DEFAULTS, **document["settings"]}}


def effective(db, project):
    return read(db, project)["settings"]


def writing_recommendation(db, project):
    # Offline ledgers can edit work before the shared board settings exist.
    if not has_table(db, "board_settings"):
        return TEXT_RECOMMENDATION
    return effective(db, project)["writing_recommendation"]


def save(db, project, revision, settings):
    """Compare and replace under the shared ledger writer transaction."""
    if type(revision) is not int or not 0 <= revision < 2**53 - 1:
        raise ValueError("Provide a nonnegative integer settings revision.")
    if not isinstance(settings, dict) or settings.keys() not in (DEFAULTS.keys(), DEFAULTS.keys() - REVISIT_SETTINGS):
        raise ValueError("Provide the complete Advanced settings document.")
    for field, value in settings.items():
        if field == "ready_backlog_enabled":
            if type(value) is not bool:
                raise ValueError(f"Use true or false for {field}.")
            continue
        if value is None and field in NULLABLE:
            continue
        if type(value) is not int or not 1 <= value <= 2**53 - 1:
            raise ValueError(f"Use a positive integer for {field}.")
    current = read(db, project)
    if current["revision"] != revision:
        raise StaleRevision("Advanced settings changed. Reload the current revision before saving.")
    # Already-loaded settings editors can submit the previous complete shape.
    settings = {**{field: current["settings"][field] for field in REVISIT_SETTINGS}, **settings}
    if settings == current["settings"]:
        return current, False
    updated = {"revision": revision + 1, "settings": settings}
    db.execute(
        """INSERT INTO board_settings (key, value) VALUES (?, ?)
           ON CONFLICT (key) DO UPDATE SET value = excluded.value""",
        (_key(project), json.dumps(updated, separators=(",", ":"), sort_keys=True)),
    )
    return updated, True
