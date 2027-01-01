"""Advisory workload for named recipients. Derive charges from open work inside the board transaction."""
import tasks_storage
from datetime import date, datetime
import json
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from taskboard_client.work import ASK_PRIORITIES as PRIORITIES
from taskboard_server.request_fields import RequestError
import tasks_activity_deletions as activity_deletions
import tasks_ask_policy as asks
import tasks_core as ledger
import tasks_projects as projects
import tasks_ring1 as ring1

POLICY = "ask_capacity_policy"
DEFAULT = {"limit": 6, "weights": {"S": 1, "M": 2, "L": 3},
           "labels": {"high": "Urgent", "normal": "Normal", "low": "Low"}}
FIELDS = ("effort", "needed_by", "time_zone")
URGENCY_FIELDS = ("urgency_level", "urgency_scale", "urgency_label")
PUBLIC = (*URGENCY_FIELDS, "effort", "needed_by", "time_zone", "priority", "points", "overdue", "revision")


def read(db, key, default):
    row = db.execute("SELECT value FROM board_settings WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def store(db, key, value):
    db.execute("INSERT INTO board_settings (key, value) VALUES (?, ?) "
               "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, json.dumps(value)))


def policy(db):
    return read(db, POLICY, DEFAULT)


def save_policy(db, data):
    def mapping(key):
        value = data.get(key)
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                value = None
        if not isinstance(value, dict) or value.keys() != DEFAULT[key].keys():
            raise RequestError(f"Provide {key} for {', '.join(DEFAULT[key])}.")
        return value

    weights, labels = mapping("weights"), mapping("labels")
    limit = data.get("limit")
    if isinstance(limit, str) and limit.isascii() and limit.isdecimal() and len(limit) <= 9:
        limit = int(limit)
    if type(limit) is not int or limit < 0:
        raise RequestError("Provide a nonnegative whole point limit.")
    if any(type(n) is not int or n <= 0 for n in weights.values()) or not weights["S"] < weights["M"] < weights["L"]:
        raise RequestError("Use increasing positive whole point weights for S, M and L.")
    if any(not isinstance(s, str) or not s.strip() or len(s) > 80 for s in labels.values()):
        raise RequestError("Provide a short label for each urgency.")
    value = {"limit": limit, "weights": weights, "labels": labels}
    store(db, POLICY, value)
    return value


def urgency_levels(db, project, *, labels=None):
    saved = read(db, f"project:{project}:ask_urgency", None)
    if saved is not None:
        return saved
    if labels is None:
        labels = policy(db)["labels"]
    return [{"priority": key, "label": labels.get(key, key.capitalize()), "enabled": True}
            for key in PRIORITIES]


def save_urgency(db, project, levels):
    if isinstance(levels, str):
        try:
            levels = json.loads(levels)
        except ValueError:
            levels = None
    if not isinstance(levels, list) or len(levels) != len(PRIORITIES):
        raise RequestError("Provide all six urgency levels, including disabled levels.")
    for row, key in zip(levels, PRIORITIES):
        if (not isinstance(row, dict) or row.keys() != {"priority", "label", "enabled"}
                or row["priority"] != key or type(row["enabled"]) is not bool):
            raise RequestError("Provide priority, label and enabled in ascending urgency order.")
        if key in ledger.PRIORITIES and not row["enabled"]:
            raise RequestError("Keep low, normal and high enabled.")
        label = row["label"]
        if not isinstance(label, str) or not label.strip() or len(label) > 80:
            raise RequestError("Provide a nonblank urgency label of at most 80 characters.")
    store(db, f"project:{project}:ask_urgency", levels)
    return levels


def require_enabled(db, project, priority):
    if priority is None or priority in ledger.PRIORITIES:
        return
    if not any(row["priority"] == priority and row["enabled"] for row in urgency_levels(db, project)):
        raise RequestError("Choose an enabled Ask urgency for this project.")


def urgency(db, project, priority, *, cache=None, labels=None):
    if cache is not None and project in cache:
        levels = cache[project]
    else:
        levels = urgency_levels(db, project, labels=labels)
        if cache is not None:
            cache[project] = levels
    # Keep disabled historical keys in their original sort position. Only enabled
    # levels contribute bars, including when an old Ask falls between two levels.
    index = PRIORITIES.index(priority)
    return {"urgency_level": sum(row["enabled"] for row in levels[:index + 1]),
            "urgency_scale": sum(row["enabled"] for row in levels),
            "urgency_label": levels[index]["label"]}


def historical_priority(kind, source, payload):
    """Apply the last adjustment before ranking answered Asks, which have left the open snapshot."""
    return f"""COALESCE((SELECT {tasks_storage.json_value('value', 'priority')} FROM board_settings
                         WHERE key = 'ask_adjustment:{kind}:' || CAST({source}.id AS TEXT)),
                        {tasks_storage.json_value(f'{source}.{payload}', ledger.ASK_PRIORITY_FIELD)})"""


def effort(value):
    if value not in ("S", "M", "L"):
        raise RequestError("Choose S, M or L for recipient effort.")
    return value


def metadata(data):
    if not any(k in data for k in FIELDS):
        return {}  # Existing signed clients predate scheduling fields.
    if not data.get("priority") or not data.get("request_key"):
        raise RequestError("Supply priority and a stable request key with effort and needed-by date.")
    try:
        day = date.fromisoformat(data["needed_by"])
        if day.isoformat() != data["needed_by"] or not isinstance(data["time_zone"], str):
            raise ValueError
        ZoneInfo(data["time_zone"])
    except (KeyError, ValueError, TypeError, ZoneInfoNotFoundError):
        raise RequestError("Supply needed_by as YYYY-MM-DD and an IANA time_zone.") from None
    return {"effort": effort(data.get("effort")), "needed_by": day.isoformat(), "time_zone": data["time_zone"]}


def fields(payload, ticket_priority, adjustment, config, now):
    original = payload.get("ask_schedule", {})
    size = adjustment.get("effort", original.get("effort", "S"))
    zone, due = original.get("time_zone", "UTC"), original.get("needed_by")
    return dict(revision=adjustment.get("revision", 0),
                priority=adjustment.get("priority", payload.get(ledger.ASK_PRIORITY_FIELD) or ticket_priority),
                effort=size, points=config["weights"][size], needed_by=due, time_zone=zone,
                overdue=bool(due and due < now.astimezone(ZoneInfo(zone)).date().isoformat()))


def snapshot(db, recipient):
    config = policy(db)
    now = datetime.fromisoformat(ledger.timestamp())
    rows = {}
    levels = {}

    def add(kind, identifier, task, reason, at, payload):
        edit = json.loads(task["adjustment"] or "{}")
        values = fields(payload, task["priority"], edit, config, now)
        rows[f"{kind}:{identifier}"] = dict(
            kind=kind, id=identifier, ticket=projects.row_reference(task), project=task["project_prefix"],
            task_id=task["id"], sender=task["sender"], reason=edit.get("prompt", reason), asked_at=at,
            edited="prompt" in edit,
            **values, **urgency(db, task["project_prefix"], values["priority"], cache=levels, labels=config["labels"]),
        )

    for row in db.execute(f"""SELECT tasks.id, tasks.project_prefix, tasks.project_number, tasks.priority,
            request.id AS request_id, request.sender, request.reason, request.raised_at, request.question,
            settings.value AS adjustment
            FROM attention_requests AS request JOIN tasks ON tasks.id = request.task_id
            LEFT JOIN board_settings AS settings ON settings.key = 'ask_adjustment:request:' || CAST(request.id AS TEXT)
            WHERE request.recipient = ? AND request.handled_at IS NULL AND request.canceled_at IS NULL
            AND {asks.ASK_REQUEST}""", (recipient,)):
        add("request", row["request_id"], row, row["reason"], row["raised_at"], json.loads(row["question"] or "{}"))
    for row in db.execute(f"""SELECT current.*, original.actor AS sender, settings.value AS adjustment
            FROM ({ledger.current_tasks_sql(db)}) AS current JOIN events AS original ON original.id = current.event_id
            LEFT JOIN board_settings AS settings ON settings.key = 'ask_adjustment:decision:' || CAST(current.event_id AS TEXT)
            WHERE current.state = 'human_review' AND current.waiting_on = ?""", (recipient,)):
        context = ledger.event_context(row)
        if not context.get("human_wait"):
            add("decision", row["event_id"], row, row["note"], row["at"], context)
    # A deleted Decision still consumes capacity and retains its answer options.
    for event_id in activity_deletions.deleted_ids(db, (r["id"] for r in rows.values() if r["kind"] == "decision")):
        rows[f"decision:{event_id}"].update(reason="", edited=False)
    return {"rows": rows, "capacity": {**config, "used": sum(r["points"] for r in rows.values())}}


def preview(db, state, sender, principal, external, size=None):
    totals = state["capacity"]
    projected = totals["used"] + (totals["weights"][effort(size)] if size is not None else 0)
    candidates = [r for r in state["rows"].values() if r["sender"] == sender
                  and (external is None or r["project"] == external["project"])]
    own = []
    if candidates:
        scope, args = ring1.visibility(db, "tasks.project_prefix", principal)
        marks = ", ".join("?" for _ in candidates)
        visible = {r["id"] for r in db.execute(ledger.current_tasks_sql(db) + f"""
            WHERE tasks.id IN ({marks}) AND tasks.dri = ? AND events.state <> 'done'
              AND {projects.active_sql("tasks.project_prefix")} AND {scope}
        """, (*(r["task_id"] for r in candidates), sender, *args))}
        own = [{k: row[k] for k in (*PUBLIC, "id", "kind", "ticket", "reason")}
               for row in candidates if row["task_id"] in visible]
    own.sort(key=lambda r: r["needed_by"] or "9999-12-31", reverse=True)
    own.sort(key=lambda r: PRIORITIES.index(r["priority"]))
    return {"capacity": {**totals, "projected": projected}, "editable": own}


def enrich_sent(db, items):
    recipients = {}
    levels = {}
    now = datetime.fromisoformat(ledger.timestamp())
    for item in items:
        if item["intent"] != "ask":
            continue
        key = item["recipient"]
        if key not in recipients:
            recipients[key] = snapshot(db, key)
        state = recipients[key]
        item["capacity"] = state["capacity"]
        if row := state["rows"].get(f"request:{item['id']}"):
            item.update({k: row[k] for k in PUBLIC})
        elif item.get("handled_at"):
            saved = db.execute("""SELECT question, tasks.priority, tasks.project_prefix, settings.value AS adjustment
                FROM attention_requests AS r JOIN tasks ON tasks.id = r.task_id
                LEFT JOIN board_settings AS settings ON settings.key = 'ask_adjustment:request:' || CAST(r.id AS TEXT)
                WHERE r.id = ?""", (item["id"],)).fetchone()
            item.update(fields(json.loads(saved["question"] or "{}"), saved["priority"],
                               json.loads(saved["adjustment"] or "{}"), item["capacity"], now))
            item.update(urgency(db, saved["project_prefix"], item["priority"], cache=levels))


def correct_prompts(db, kind, items, identifier, field, *, include_priority=False):
    """Apply prompt corrections and return the matching edits for authorized rows."""
    targets = {f"ask_adjustment:{kind}:{item[identifier]}": item for item in items if item.get(field)}
    if not targets:
        return {}
    edits = {}
    marks = ", ".join("?" for _ in targets)
    for row in db.execute(f"SELECT key, value FROM board_settings WHERE key IN ({marks})", tuple(targets)):
        edit = json.loads(row["value"])
        edits[targets[row["key"]][identifier]] = edit
        if include_priority and "priority" in edit:
            targets[row["key"]]["priority"] = edit["priority"]
        if prompt := edit.get("prompt"):
            targets[row["key"]].update({field: prompt, "edited": True})

    return edits


def ticket_schedule(payload, ticket_priority, edit, config):
    """Use the Inbox calculation for one open question without loading the recipient's other work."""
    values = fields(payload, ticket_priority, edit, config, datetime.fromisoformat(ledger.timestamp()))
    return {key: values[key] for key in ("priority", "effort", "points", "needed_by", "time_zone", "overdue")}


def correct_history(db, items):
    for source, kind in (("attention", "request"), ("decision", "decision"),
                         ("question_review", "request"), ("decision_review", "decision")):
        correct_prompts(db, kind, (row for row in items if row["kind"] == source), "request_id", "question")


def adjust(db, row, revision, priority, size, prompt=None):
    if revision != row["revision"]:
        raise RequestError("Refresh the Ask before changing it.", 409)
    if size is None and priority is None and prompt is None:
        raise RequestError("Correct the prompt, choose a new urgency or narrow the effort.")
    if size is not None and "SML".index(effort(size)) > "SML".index(row["effort"]):
        raise RequestError("Only narrow an existing Ask.")
    require_enabled(db, row["project"], priority)
    key = f"ask_adjustment:{row['kind']}:{row['id']}"
    edit = read(db, key, {})
    edit["revision"] = revision + 1
    if size is not None or priority is not None:
        edit.update(priority=priority or row["priority"], effort=size or row["effort"])
    if prompt is not None:
        if not row["reason"]:
            raise RequestError("This request is no longer visible.", 409)
        edit["prompt"] = prompt
    store(db, key, edit)
    return {"revision": edit["revision"], "priority": priority or row["priority"], "effort": size or row["effort"]}
