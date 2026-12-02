"""Versioned project settings shared by the browser and enrolled watchers."""

import json


READ_ACTION = "watcher-config"
REPORT_ACTION = "report-watcher-config"
FIRST_MANAGED_REVISION = 2
DEFAULTS = {
    "report_conflicts": False,
    "batch_window_seconds": 0,
    "ci_mode": "individual",
    "pending_threshold_seconds": 3600,
}


class StaleRevision(ValueError):
    pass


def _key(project):
    return f"project:{project}:watcher_config"


def read(db, project, *, report_conflicts=False):
    row = db.execute("SELECT value FROM board_settings WHERE key = ?", (_key(project),)).fetchone()
    if row is None:
        # Reserve 0 and 1 for the two inherited documents, including after an operator restart.
        return {"revision": int(report_conflicts), "settings": {**DEFAULTS, "report_conflicts": report_conflicts}}
    return json.loads(row["value"])


def revision(value):
    if type(value) is not int or not 0 <= value <= 2**53 - 1:
        raise ValueError("Provide a nonnegative integer config revision.")
    return value


def validate(settings):
    if not isinstance(settings, dict) or settings.keys() != DEFAULTS.keys():
        raise ValueError("Provide the four documented watcher settings.")
    if type(settings["report_conflicts"]) is not bool:
        raise ValueError("Use true or false for report_conflicts.")
    if settings["ci_mode"] not in ("individual", "summary"):
        raise ValueError("Use individual or summary for ci_mode.")
    for field, low, high in (("batch_window_seconds", 0, 3600), ("pending_threshold_seconds", 60, 604800)):
        value = settings[field]
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"Use an integer from {low} to {high} for {field}.")
    return settings


def save(db, project, data, *, report_conflicts=False):
    """Compare and replace while holding the normal ledger writer transaction."""
    expected = revision(data.get("expected_revision"))
    settings = validate(data.get("settings"))
    current = read(db, project, report_conflicts=report_conflicts)
    if current["revision"] != expected:
        raise StaleRevision("Watcher settings changed. Reload the current revision before saving.")
    if settings == current["settings"]:
        return current, False
    updated = {"revision": max(expected + 1, FIRST_MANAGED_REVISION), "settings": settings}
    db.execute(
        """INSERT INTO board_settings (key, value) VALUES (?, ?)
           ON CONFLICT (key) DO UPDATE SET value = excluded.value""",
        (_key(project), json.dumps(updated, separators=(",", ":"), sort_keys=True)),
    )
    return updated, True
