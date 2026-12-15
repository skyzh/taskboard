"""Project-defined ticket fields and their evidence-backed Activity history."""

from collections import defaultdict
from datetime import datetime
import json
import re

import tasks_activity_deletions as activity_deletions
from tasks_agent_usage import AMOUNT, CURRENCY


KEY = re.compile(r"[a-z][a-z0-9_]{0,31}")
KINDS = {"duration", "money", "decimal", "text", "choice"}
COVERAGE = {"complete", "partial"}
ACTION = "set-ticket-field"
DONE_METERING_KINDS = {"agent_hours": "duration", "agent_cost": "money"}
SCHEMA = """
    CREATE TABLE IF NOT EXISTS ticket_field_receipts (
        event_id INTEGER PRIMARY KEY REFERENCES events (id),
        project_prefix TEXT NOT NULL REFERENCES projects (prefix),
        value TEXT NOT NULL,
        links TEXT NOT NULL
    )
"""


def line(value, maximum, field):
    if not isinstance(value, str) or not value.isprintable() or not 0 < len(value.strip()) <= maximum:
        raise ValueError(f"Provide {field} in one line of at most {maximum} characters.")
    return value.strip()


def validate_definitions(fields):
    if not isinstance(fields, list) or len(fields) > 12:
        raise ValueError("Provide up to 12 project ticket fields.")
    definitions = {}
    for field in fields:
        if (not isinstance(field, dict) or not {"key", "label", "kind", "prompt"} <= field.keys()
                or field.keys() - {"key", "label", "kind", "prompt", "source", "choices"}):
            raise ValueError("Each field needs a key, label, kind, and collection prompt.")
        key = line(field["key"], 32, "a field key")
        kind = line(field["kind"], 16, "a field kind")
        if not KEY.fullmatch(key) or key in definitions:
            raise ValueError("Use unique lowercase field keys beginning with a letter.")
        if kind not in KINDS:
            raise ValueError("Choose duration, money, decimal, text, or choice.")
        item = {"key": key, "kind": kind, "label": line(field["label"], 64, "a label"),
                "prompt": line(field["prompt"], 500, "a collection prompt")}
        if kind == "choice":
            choices = field.get("choices")
            if not isinstance(choices, list) or not 1 <= len(choices) <= 12:
                raise ValueError("Provide one to 12 choices.")
            item["choices"] = [line(choice, 64, "a choice") for choice in choices]
            if len(set(item["choices"])) != len(choices):
                raise ValueError("Provide distinct choices.")
        elif "choices" in field:
            raise ValueError("Only a choice field accepts choices.")
        if "source" in field:
            if field["source"] != "recorded_workers" or kind != "duration":
                raise ValueError("Recorded workers can supply a duration field.")
            item["source"] = "recorded_workers"
        definitions[key] = item
    return list(definitions.values())


def definitions(db, project):
    row = db.execute("SELECT value FROM board_settings WHERE key = ?", (f"ticket-fields:{project}",)).fetchone()
    return json.loads(row["value"]) if row is not None else []


def save_definitions(db, project, fields):
    fields = validate_definitions(fields)
    if definitions(db, project) == fields:
        return False
    db.execute(
        "INSERT INTO board_settings (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (f"ticket-fields:{project}", json.dumps(fields)),
    )
    return True


def validate_value(field, value, method, coverage, currency, basis):
    kind = field["kind"]
    basis = line(basis, 240, "a source or estimation basis")
    if method == "unknown":
        if value is not None or coverage is not None or currency is not None:
            raise ValueError("An unknown field takes a basis only.")
    elif kind == "choice":
        if method != "declared" or currency is not None or coverage not in (None, "complete"):
            raise ValueError("Use declared for a choice and omit currency and coverage.")
        value = line(value, 64, "a choice")
        if value not in field["choices"]:
            raise ValueError("Choose one of the configured values for " + field["label"] + ".")
        coverage = "complete"
    else:
        if method not in ("measured", "estimated"):
            raise ValueError("Choose measured, estimated, or unknown.")
        if coverage not in COVERAGE:
            raise ValueError("Choose complete or partial coverage.")
        value = line(value, 500 if kind == "text" else 22, "a field value")
        if kind == "duration" and not re.fullmatch(r"[0-9]{1,12}", value):
            raise ValueError("Record duration in whole seconds.")
        if kind in {"money", "decimal"} and not AMOUNT.fullmatch(value):
            raise ValueError("Record a nonnegative decimal amount with up to eight decimal places.")
        if kind == "money" and (currency is None or not CURRENCY.fullmatch(currency)):
            raise ValueError("Record a three-letter uppercase currency code.")
        if kind != "money" and currency is not None:
            raise ValueError("Supply currency only for money fields.")
    return {"key": field["key"], "kind": kind, "value": value, "method": method,
            "coverage": coverage, "currency": currency, "basis": basis}


def saved_values(db, number, *, project=None, event_id=None):
    rows = db.execute(
        """
        SELECT events.id, events.actor, events.at, receipt.project_prefix, receipt.value, receipt.links
        FROM events JOIN ticket_field_receipts AS receipt ON receipt.event_id = events.id
        WHERE events.task_id = ? AND (CAST(? AS TEXT) IS NULL OR receipt.project_prefix = ?)
            AND (CAST(? AS BIGINT) IS NULL OR events.id = ?) ORDER BY events.id DESC
        """, (number, project, project, event_id, event_id),
    )
    values = {}
    for row in rows:
        value = json.loads(row["value"])
        values.setdefault((value["key"], value["kind"]), {
            **value, "event_id": row["id"], "project": row["project_prefix"],
            "actor": row["actor"], "at": row["at"], "links": json.loads(row["links"]),
        })
    return values


def save_receipt(db, event, project, value, links):
    db.execute(
        "INSERT INTO ticket_field_receipts (event_id, project_prefix, value, links) VALUES (?, ?, ?, ?)",
        (event, project, json.dumps(value), json.dumps(links)),
    )


def worker_duration(runs):
    sessions = defaultdict(list)
    for run in runs:
        ending = run["reported_at"] or (run["finalized_at"] if run["status"] == "stopped" else None)
        if not (run["started_at"] and run["handle"] and ending):
            continue
        try:
            start = datetime.fromisoformat(run["started_at"])
            end = datetime.fromisoformat(ending)
        except ValueError:
            continue
        if start.tzinfo is not None and end.tzinfo is not None and end >= start:
            sessions[run["worker"], run["handle"]].append((start, end))
    if not sessions:
        return None
    seconds = 0
    for windows in sessions.values():
        covered_until = None
        for start, end in sorted(windows):
            if covered_until is None or end > covered_until:
                uncovered_start = max(start, covered_until) if covered_until is not None else start
                seconds += (end - uncovered_start).total_seconds()
                covered_until = end
    return {"value": str(int(seconds)), "method": "measured", "coverage": "partial", "currency": None,
            "basis": "Recorded elapsed worker time. Overlapping entries for one worker and runtime session count once. "
                     "Direct agent work is unavailable."}


def visible_values(db, values):
    deleted = activity_deletions.deleted_ids(db, (value["event_id"] for value in values.values()))
    return {key: ({**value, "basis": "", "links": []} if value["event_id"] in deleted else value)
            for key, value in values.items()}


def detail(db, number, project, fields, runs, *, editable):
    values = visible_values(db, saved_values(db, number, project=project))
    result = []
    for definition in fields:
        value = values.get((definition["key"], definition["kind"]))
        if value is None and definition.get("source") == "recorded_workers":
            value = worker_duration(runs)
        result.append({**definition, **(value or {"value": None, "method": "unknown", "coverage": None, "currency": None})})
    return {"editable": editable, "fields": result}
