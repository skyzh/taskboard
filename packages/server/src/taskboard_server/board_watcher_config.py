"""Persist the declaration and saved values of the board's configured watcher."""

import json
import re

from taskboard_server.watcher_config import StaleRevision, revision


DECLARE = "declare-board-watcher-config"
READ = "board-watcher-config"
REPORT = "report-board-watcher-config"
ACTIONS = frozenset({DECLARE, READ, REPORT})
WORK_ACTIONS = frozenset({"watcher-create", "watcher-annotate", "watcher-reassign", "watcher-wake"})
KEY = "board:watcher_config"
FIELD_KEY = re.compile(r"[a-z][a-z0-9_]{0,47}")
MIN_INTEGER, MAX_INTEGER = -(2**53 - 1), 2**53 - 1


def read(db):
    row = db.execute("SELECT value FROM board_settings WHERE key = ?", (KEY,)).fetchone()
    if row is not None:
        return json.loads(row["value"])
    return {"owner": None, "name": None, "revision": 0, "fields": [], "settings": {}, "applied_revision": None}


def store(db, config):
    db.execute(
        """INSERT INTO board_settings (key, value) VALUES (?, ?)
           ON CONFLICT (key) DO UPDATE SET value = excluded.value""",
        (KEY, json.dumps(config, separators=(",", ":"))),
    )
    return config


def bind(db, owner, name, *, work=None):
    current = read(db)
    if current["owner"] is not None:
        raise ValueError("This board already has a configured watcher. Revoke its enrollment before replacing it.")
    return store(db, {
        **({"work": work} if work else {}),
        "owner": owner, "name": name, "revision": current["revision"] + 1,
        "fields": [], "settings": {}, "applied_revision": None,
    })


def unbind(db, owner):
    current = read(db)
    if current["owner"] != owner:
        return False
    current.pop("work", None)
    store(db, {**current, "owner": None, "revision": current["revision"] + 1})
    return True


def document(config, *, editable=False):
    enabled = config["owner"] is not None
    return {
        "watcher": config["name"] if enabled else None, "revision": config["revision"],
        "fields": config["fields"] if enabled else [], "settings": config["settings"] if enabled else {},
        "applied_revision": config["applied_revision"] if enabled else None, "editable": editable and enabled,
    }


def label(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= 120 and value.isprintable()


def valid_value(field, value):
    kind = field["type"]
    if kind == "boolean":
        return type(value) is bool
    if kind == "integer":
        return type(value) is int and field["min"] <= value <= field["max"]
    if kind == "choice":
        return isinstance(value, str) and any(value == option["value"] for option in field["choices"])
    return isinstance(value, str) and len(value) <= 2048 and (not value or value.isprintable())


def normalize_fields(fields):
    if not isinstance(fields, list) or not 1 <= len(fields) <= 32:
        raise ValueError("Declare between 1 and 32 watcher fields.")
    keys, normalized = set(), []
    for field in fields:
        if not isinstance(field, dict):
            raise ValueError("Each watcher field must be an object.")
        key, kind = field.get("key"), field.get("type")
        if not isinstance(key, str) or FIELD_KEY.fullmatch(key) is None or key in keys:
            raise ValueError("Use distinct lowercase watcher field keys.")
        common = {"key", "label", "type", "default"}
        options = {"min", "max"} if kind == "integer" else {"choices"} if kind == "choice" else set()
        if (kind not in ("boolean", "integer", "text", "choice") or not label(field.get("label"))
                or not common <= field.keys() or field.keys() - common - options):
            raise ValueError("Provide a field key, label, supported type and default.")
        field = dict(field)
        if kind == "integer":
            low, high = field.get("min", MIN_INTEGER), field.get("max", MAX_INTEGER)
            if type(low) is not int or type(high) is not int or not MIN_INTEGER <= low <= high <= MAX_INTEGER:
                raise ValueError("Use ordered integer field bounds.")
            field.update(min=low, max=high)
        if kind == "choice":
            choices = field.get("choices")
            if not isinstance(choices, list) or not 1 <= len(choices) <= 40 or any(
                not isinstance(option, dict) or option.keys() != {"value", "label"}
                or not label(option["value"]) or not label(option["label"]) for option in choices
            ) or len({option["value"] for option in choices}) != len(choices):
                raise ValueError("Use distinct, labeled text choices.")
        if not valid_value(field, field["default"]):
            raise ValueError(f"The default for {key} does not match the declared field.")
        keys.add(key)
        normalized.append(field)
    return normalized


def declare(db, current, fields, expected):
    fields = normalize_fields(fields)
    expected = revision(expected)
    if fields == current["fields"]:
        return current, False
    if expected != current["revision"]:
        raise StaleRevision("Watcher settings changed. Read the current revision before declaring fields.")
    settings = {}
    for field in fields:
        key = field["key"]
        old = current["settings"].get(key)
        settings[key] = old if valid_value(field, old) else field["default"]
    return store(db, {**current, "revision": expected + 1, "fields": fields, "settings": settings}), True


def save(db, current, settings, expected):
    if revision(expected) != current["revision"]:
        raise StaleRevision("Watcher settings changed. Reload the current revision before saving.")
    if not current["fields"] or not isinstance(settings, dict) or settings.keys() != current["settings"].keys():
        raise ValueError("Provide the saved watcher's declared settings.")
    for field in current["fields"]:
        if not valid_value(field, settings[field["key"]]):
            raise ValueError(f"The value for {field['key']} does not match the declared field.")
    if settings == current["settings"]:
        return current, False
    return store(db, {**current, "revision": expected + 1, "settings": settings}), True


def report(db, current, applied):
    if revision(applied) != current["revision"] or not current["fields"]:
        raise StaleRevision("Read the current watcher settings before reporting an applied revision.")
    if applied == current["applied_revision"]:
        return False
    store(db, {**current, "applied_revision": applied})
    return True
