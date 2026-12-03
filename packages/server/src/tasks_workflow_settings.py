"""Versioned project limits for agent and manager workflows."""

import json

from taskboard_client.work import TEXT_RECOMMENDATION


DEFAULTS = {
    "ask_warning_count": 3,
    "ask_warning_days": None,
    "recipient_ask_limit": None,
    "recipient_ask_days": 7,
    "writing_recommendation": TEXT_RECOMMENDATION,
    "max_park_days": None,
}
NULLABLE = {"ask_warning_days", "recipient_ask_limit", "max_park_days"}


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


def save(db, project, revision, settings):
    """Compare and replace under the shared ledger writer transaction."""
    if type(revision) is not int or not 0 <= revision < 2**53 - 1:
        raise ValueError("Provide a nonnegative integer settings revision.")
    if not isinstance(settings, dict) or settings.keys() != DEFAULTS.keys():
        raise ValueError("Provide all six Advanced settings.")
    for field, value in settings.items():
        if value is None and field in NULLABLE:
            continue
        if type(value) is not int or not 1 <= value <= 2**53 - 1:
            raise ValueError(f"Use a positive integer for {field}.")
    current = read(db, project)
    if current["revision"] != revision:
        raise StaleRevision("Advanced settings changed. Reload the current revision before saving.")
    if settings == current["settings"]:
        return current, False
    updated = {"revision": revision + 1, "settings": settings}
    db.execute(
        """INSERT INTO board_settings (key, value) VALUES (?, ?)
           ON CONFLICT (key) DO UPDATE SET value = excluded.value""",
        (_key(project), json.dumps(updated, separators=(",", ":"), sort_keys=True)),
    )
    return updated, True
