"""Adopt event-bound field receipts without reinterpreting old project definitions."""

from itertools import zip_longest
import json
import re
from urllib.parse import urlsplit

from sqlalchemy import inspect
from sqlalchemy.exc import DBAPIError

import tasks_ticket_fields as fields
from tasks_storage import SCHEMA_REVISION_TABLE, postgres_ddl
from . import source_storage


TABLE = "ticket_field_receipts"
INVALID = "Invalid ticket_field_receipts. Stop for operator review."
MISSING = "Missing ticket_field_receipts. Preserve field history and verify ledger custody."
ROWS = "SELECT event_id, project_prefix, value, links FROM ticket_field_receipts ORDER BY event_id"


def install(connection):
    ddl = fields.SCHEMA.replace("IF NOT EXISTS ", "")
    connection.exec_driver_sql(ddl if connection.dialect.name == "sqlite" else postgres_ddl(ddl))


def sqlite_layout(run):
    if run("SELECT 1 FROM temp.sqlite_schema WHERE name=? COLLATE NOCASE", (TABLE,)).first():
        raise ValueError(INVALID)
    row = run("SELECT type, sql FROM main.sqlite_schema WHERE name=? COLLATE NOCASE", (TABLE,)).first()
    if row is None:
        return False
    if row[0] != "table" or not row[1]:
        raise ValueError(INVALID)
    definition = row[1]
    for name in (TABLE, "projects", "events"):
        definition = definition.replace(f'"{name}"', name)
    expected = fields.SCHEMA.replace("IF NOT EXISTS ", "")
    if re.findall(r"\w+|[^\s]", definition.lower()) != re.findall(r"\w+|[^\s]", expected.lower()):
        raise ValueError(INVALID)
    if any(index[2] for index in run("PRAGMA main.index_list(ticket_field_receipts)")):
        raise ValueError(INVALID)
    return True


def postgres_layout(connection):
    run = connection.exec_driver_sql
    valid = run("""
        SELECT relnamespace = current_schema()::regnamespace AND relkind = 'r' AND relpersistence = 'p'
        FROM pg_class WHERE oid = to_regclass('ticket_field_receipts')
    """).scalar()
    if valid is None:
        return False
    keys = {"PRIMARY KEY (event_id)", "FOREIGN KEY (event_id) REFERENCES events(id)",
            "FOREIGN KEY (project_prefix) REFERENCES projects(prefix)"}
    if not valid or not source_storage.postgres_valid(
        connection, TABLE, ("event_id", "project_prefix", "value", "links"), keys
    ):
        raise ValueError(INVALID)
    return True


class MissingHistory(ValueError):
    """Distinguish absent history from undecodable evidence."""


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError(INVALID)
    return result


def decode(raw, kind):
    if not isinstance(raw, str) or "\0" in raw:
        raise ValueError(INVALID)
    value = json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject_constant)
    if not isinstance(value, kind):
        raise ValueError(INVALID)
    return value


def reject_constant(_):
    raise ValueError(INVALID)


def audit_action(context):
    audit = decode(context, dict).get("audit", {})
    if not isinstance(audit, dict):
        raise ValueError(INVALID)
    return audit


def check_seed(connection):
    # Only before first installation. Absence of evidence cannot certify provenance.
    run = connection.exec_driver_sql
    tables = set(inspect(connection).get_table_names())
    if tables.intersection({SCHEMA_REVISION_TABLE, "task_goals", "intake_errors", "github_release_watches"}):
        raise MissingHistory(MISSING)
    if "board_settings" in tables and run(
        "SELECT 1 FROM board_settings WHERE substr(key, 1, 14) = 'ticket-fields:' LIMIT 1"
    ).first():
        raise MissingHistory(MISSING)
    if "events" not in tables:
        return
    if not any(c["name"] == "context" for c in inspect(connection).get_columns("events")):
        if run("SELECT 1 FROM events WHERE action='log' LIMIT 1").first():
            raise MissingHistory(MISSING)
        return
    for context, in run("SELECT context FROM events WHERE action='log'"):
        if audit_action(context).get("action") == fields.ACTION:
            raise MissingHistory(MISSING)


def check_value(raw, evidence, action):
    value = decode(raw, dict)
    key, kind = value["key"], value["kind"]
    if not fields.KEY.fullmatch(key) or kind not in fields.KINDS:
        raise ValueError(INVALID)
    # Validate a historical choice against its stored spelling, never today's list.
    definition = {"key": key, "kind": kind, "choices": [value["value"]]}
    if fields.validate_value(definition, value["value"], value["method"], value["coverage"],
                             value["currency"], value["basis"]) != value:
        raise ValueError(INVALID)
    links = decode(evidence, list)
    if len(links) > 1 or (value["method"] in ("estimated", "measured") and not links):
        raise ValueError(INVALID)
    for pair in links:
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError(INVALID)
        label, url = pair
        if not isinstance(label, str) or not label.strip() or len(label) > 160:
            raise ValueError(INVALID)
        if not isinstance(url, str) or not url.strip() or len(url) > 2000:
            raise ValueError(INVALID)
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
            raise ValueError(INVALID)
    if action == "add" and (key, kind, value["method"]) != ("origin", "choice", "declared"):
        raise ValueError(INVALID)
    return key, kind


def history(run):
    if run("""
        SELECT 1 FROM ticket_field_receipts r
        LEFT JOIN events e ON r.event_id=e.id LEFT JOIN projects p ON r.project_prefix=p.prefix
        LEFT JOIN tasks t ON t.id=e.task_id
        WHERE e.id IS NULL OR p.prefix IS NULL OR t.id IS NULL LIMIT 1
    """).first():
        raise ValueError(INVALID)
    latest = {}
    for event, task, action, context, receipt, project, raw, links in run("""
        SELECT e.id, e.task_id, e.action, e.context, r.event_id, r.project_prefix, r.value, r.links
        FROM events e LEFT JOIN ticket_field_receipts r ON r.event_id=e.id
        WHERE e.action='log' OR r.event_id IS NOT NULL ORDER BY e.id
    """):
        audit = audit_action(context)
        update = action == "log" and audit.get("action") == fields.ACTION
        if receipt is None:
            if update:
                raise MissingHistory("Missing required ticket_field_receipts row.")
            continue
        if not update and action != "add":
            raise ValueError(INVALID)
        if not isinstance(project, str) or not project or "\0" in project:
            raise ValueError(INVALID)
        key, kind = check_value(raw, links, action)
        group = (task, project, key, kind)
        if group in latest:
            if not update or type(audit.get("supersedes")) is not int or audit["supersedes"] != latest[group]:
                raise ValueError(INVALID)
        elif "supersedes" in audit:
            raise ValueError(INVALID)
        latest[group] = event


def missing(connection, *, seed=False, exhaustive=False):
    run = connection.exec_driver_sql
    sqlite = connection.dialect.name == "sqlite"
    present = sqlite_layout(run) if sqlite else postgres_layout(connection)
    if not present and not seed:
        raise MissingHistory(MISSING)
    try:
        if not present:
            check_seed(connection)
        elif exhaustive:
            history(run)
    except MissingHistory:
        raise
    except (DBAPIError, ValueError, KeyError, TypeError, RecursionError):
        raise ValueError(INVALID) from None
    return not present


def verify_copy(source, destination):
    if any(a is None or b is None or tuple(a) != tuple(b)
           for a, b in zip_longest(source.execute(ROWS), destination.execute(ROWS))):
        raise ValueError("Copied ticket_field_receipts differ from source.")
