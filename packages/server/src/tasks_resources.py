"""Project-scoped resource definitions, fenced timed claims, and immutable history."""

from datetime import datetime, timedelta
import json
import os
from uuid import uuid4

import tasks_core as ledger
from tasks_decision_edits import effective_handoff
import tasks_profiles as profiles
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage


RELEASE_POLICIES = ("explicit_or_expiry", "expiry_only")


SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS project_resources (
        project TEXT NOT NULL REFERENCES projects (prefix),
        resource_key TEXT NOT NULL,
        title TEXT NOT NULL,
        conditions TEXT NOT NULL,
        max_minutes INTEGER NOT NULL CHECK (max_minutes > 0),
        last_event INTEGER NOT NULL DEFAULT 0,
        holder TEXT,
        capacity INTEGER CHECK (capacity > 0),
        per_dri_cap INTEGER CHECK (per_dri_cap > 0),
        release_policy TEXT CHECK (release_policy IN ('explicit_or_expiry', 'expiry_only')),
        PRIMARY KEY (project, resource_key)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS project_resource_events (
        project TEXT NOT NULL,
        resource_key TEXT NOT NULL,
        event_id INTEGER NOT NULL,
        action TEXT NOT NULL CHECK (action IN ('claim', 'renew', 'release', 'expire')),
        at TEXT NOT NULL,
        actor TEXT,
        request_key TEXT,
        request_body TEXT,
        holder TEXT NOT NULL,
        PRIMARY KEY (project, resource_key, event_id),
        UNIQUE (project, resource_key, actor, request_key),
        FOREIGN KEY (project, resource_key) REFERENCES project_resources (project, resource_key)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS project_resource_queue (
        id INTEGER PRIMARY KEY,
        project TEXT NOT NULL,
        resource_key TEXT NOT NULL,
        owner TEXT NOT NULL,
        ticket_id BIGINT NOT NULL REFERENCES tasks (id),
        request_key TEXT NOT NULL,
        minutes INTEGER NOT NULL CHECK (minutes > 0),
        units INTEGER CHECK (units > 0),
        enqueued_at TEXT NOT NULL,
        prior_event_id BIGINT NOT NULL REFERENCES events (id),
        wait_event_id BIGINT NOT NULL UNIQUE REFERENCES events (id),
        state TEXT NOT NULL CHECK (state IN ('waiting', 'granted', 'canceled', 'skipped')),
        requires_roster INTEGER NOT NULL,
        grant_event_id BIGINT,
        ready_event_id BIGINT REFERENCES events (id),
        UNIQUE (project, resource_key, owner, request_key),
        FOREIGN KEY (project, resource_key) REFERENCES project_resources (project, resource_key)
    )
    """,
    """CREATE INDEX IF NOT EXISTS project_resource_queue_fifo
       ON project_resource_queue (project, resource_key, state, id)""",
    """
    CREATE TABLE IF NOT EXISTS project_resource_reservations (
        project TEXT NOT NULL,
        resource_key TEXT NOT NULL,
        claim_id TEXT NOT NULL,
        holder TEXT NOT NULL,
        PRIMARY KEY (project, resource_key, claim_id),
        FOREIGN KEY (project, resource_key) REFERENCES project_resources (project, resource_key)
    )
    """,
)


CLAIM_HOLDERS = """
    SELECT project, resource_key, holder FROM project_resources WHERE holder IS NOT NULL AND capacity IS NULL
    UNION ALL
    SELECT project, resource_key, holder FROM project_resource_reservations
"""


def weighted_legacy_holder(now):
    # The single-slot scheduler skips a held resource. A predecessor must
    # leave weighted queues untouched and continue processing other resources.
    return json.dumps({
        "claim_id": "00000000-0000-0000-0000-000000000000",
        "holder": {"id": "", "name": "Weighted reservations require a newer server"},
        "claimed_at": now, "expires_at": "9999-12-31T23:59:59Z",
        "revision": 1, "ticket": None, "pr_url": None, "ticket_id": None,
        "weighted_compatibility": True,
    })


def ensure_weighted_write_guards(db):
    # An older server writes no units and ignores the reservation table. Fence
    # new mutations at the ledger, including when the older slot is still warm.
    # Imported history can contain earlier single-slot events and queue rows.
    guards = (
        ("project_resource_events", "json_extract(NEW.holder, '$.units') IS NULL",
         "NEW.event_id > resource.last_event"),
        ("project_resource_queue", "NEW.units IS NULL", "NEW.state = 'waiting'"),
    )
    for table, missing_units, current_write in guards:
        name = f"{table}_require_weighted_units"
        blocked = f"""{missing_units} AND EXISTS (
            SELECT 1 FROM project_resources AS resource WHERE resource.project = NEW.project
              AND resource.resource_key = NEW.resource_key AND resource.capacity IS NOT NULL AND {current_write}
        )"""
        message = "Weighted resources require a compatible Taskboard server."
        if isinstance(db, tasks_storage.Postgres):
            db.execute(f"""
                CREATE OR REPLACE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF {blocked} THEN
                        RAISE EXCEPTION '{message}' USING ERRCODE = '23514';
                    END IF;
                    RETURN NEW;
                END;
                $$
            """)
            db.execute(f"""
                CREATE OR REPLACE TRIGGER {name} BEFORE INSERT ON {table}
                FOR EACH ROW EXECUTE FUNCTION {name}()
            """)
        else:
            db.execute(f"""
                CREATE TRIGGER IF NOT EXISTS {name} BEFORE INSERT ON {table}
                WHEN {blocked}
                BEGIN
                    SELECT RAISE(ABORT, '{message}');
                END
            """)


def ensure_schema(db):
    for statement in SCHEMA:
        db.execute(statement)
    columns = tasks_storage.table_columns(db, "project_resources")
    for name, declaration in (
        ("capacity", "INTEGER CHECK (capacity > 0)"),
        ("per_dri_cap", "INTEGER CHECK (per_dri_cap > 0)"),
        ("release_policy", "TEXT CHECK (release_policy IN ('explicit_or_expiry', 'expiry_only'))"),
    ):
        if name not in columns:
            db.execute(f"ALTER TABLE project_resources ADD COLUMN {name} {declaration}")
    if "units" not in tasks_storage.table_columns(db, "project_resource_queue"):
        db.execute("ALTER TABLE project_resource_queue ADD COLUMN units INTEGER CHECK (units > 0)")
    ensure_weighted_write_guards(db)
    missing = db.execute("""
        SELECT 1 FROM project_resources WHERE capacity IS NOT NULL AND holder IS NULL LIMIT 1
    """).fetchone()
    if missing is not None:
        db.execute("""
            UPDATE project_resources SET holder = ?
            WHERE capacity IS NOT NULL AND holder IS NULL
        """, (weighted_legacy_holder(ledger.timestamp()),))


def _prepare_queue_write(db):
    # Operator and ticket writes can reach a single-slot ledger before web startup.
    columns = tasks_storage.table_columns(db, "project_resource_queue")
    if not columns:
        return False
    if "units" not in columns:
        ensure_schema(db)
    return True


def resource(db, project, key):
    row = db.execute(
        "SELECT * FROM project_resources WHERE project = ? AND resource_key = ?", (project, key),
    ).fetchone()
    if row is None:
        raise LookupError("This project resource does not exist.")
    return dict(row)


def listing(db, project):
    return db.execute("SELECT * FROM project_resources WHERE project = ? ORDER BY resource_key", (project,))


def define(db, project, key, title, conditions, max_minutes, *, weighted=None, now=None, roster=None):
    existing = db.execute("SELECT * FROM project_resources WHERE project = ? AND resource_key = ?",
                          (project, key)).fetchone()
    configuration = {field: existing[field] if existing is not None else None
                     for field in ("capacity", "per_dri_cap", "release_policy")}
    if weighted:
        configuration.update(weighted)
        capacity = configuration["capacity"]
        cap = configuration["per_dri_cap"]
        if capacity is None or (cap is not None and cap > capacity):
            raise ValueError("Choose a capacity and a per-DRI cap no greater than capacity.")
        configuration["release_policy"] = configuration["release_policy"] or RELEASE_POLICIES[0]
    if existing is not None and configuration["capacity"] is not None:
        waiting = list(waiting_entries(db, project, key))
        if existing["capacity"] is None:
            if current_claim(existing, now) is not None or waiting:
                raise ValueError("Let the current claim and waiting queue settle before enabling weighted reservations.")
            if elapsed := expiry(existing, now):
                append(db, dict(existing), "expire", elapsed["at"], json.loads(elapsed["holder"]))
        else:
            active = current_reservations(db, existing, now)
            if active and configuration["release_policy"] != existing["release_policy"]:
                raise ValueError("Let current reservations settle before changing the release policy.")
            used, _ = capacity_usage(configuration, active)
            if used > configuration["capacity"] or any(
                capacity_usage(configuration, active, owner=claim["holder"]["id"])[1] < 0 for claim in active
            ):
                raise ValueError("The new limits cannot exclude an active reservation.")
            if any((entry["units"] or 1) > min(configuration["capacity"],
                                                configuration["per_dri_cap"] or configuration["capacity"])
                   or entry["minutes"] > max_minutes for entry in waiting):
                raise ValueError("The new limits cannot exclude a waiting reservation.")
    changed = db.execute("""
        INSERT INTO project_resources (project, resource_key, title, conditions, max_minutes,
                                       capacity, per_dri_cap, release_policy, holder)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (project, resource_key) DO UPDATE SET
            title = excluded.title, conditions = excluded.conditions, max_minutes = excluded.max_minutes,
            capacity = excluded.capacity, per_dri_cap = excluded.per_dri_cap, release_policy = excluded.release_policy,
            holder = CASE WHEN project_resources.capacity IS NULL AND excluded.capacity IS NOT NULL
                          THEN excluded.holder ELSE project_resources.holder END
        WHERE project_resources.title <> excluded.title OR project_resources.conditions <> excluded.conditions
           OR project_resources.max_minutes <> excluded.max_minutes
           OR COALESCE(project_resources.capacity, 0) <> COALESCE(excluded.capacity, 0)
           OR COALESCE(project_resources.per_dri_cap, 0) <> COALESCE(excluded.per_dri_cap, 0)
           OR COALESCE(project_resources.release_policy, '') <> COALESCE(excluded.release_policy, '')
    """, (project, key, title, conditions, max_minutes, *configuration.values(),
          weighted_legacy_holder(now) if configuration["capacity"] is not None else None)).rowcount
    stored = resource(db, project, key)
    if changed:
        if stored["capacity"] is not None:
            _advance_queue(db, stored, now, roster)
        ledger.bump_revision(db, project)
    return stored


def legacy_claim(row):
    if row["holder"] is not None:
        claim = json.loads(row["holder"])
        if not claim.get("weighted_compatibility"):
            return claim
    return None


def current_claim(row, now):
    claim = legacy_claim(row)
    return claim if claim is not None and claim["expires_at"] > now else None


def expiry(row, now):
    claim = legacy_claim(row)
    if claim is not None and claim["expires_at"] <= now:
        return {"event_id": row["last_event"] + 1, "action": "expire", "at": claim["expires_at"],
                "actor": None, "holder": row["holder"]}
    return None


def current_reservations(db, row, now, *, elapsed=False):
    comparison = "<=" if elapsed else ">"
    return [json.loads(record["holder"]) for record in db.execute(f"""
        SELECT holder FROM project_resource_reservations WHERE project = ? AND resource_key = ?
          AND json_extract(holder, '$.expires_at') {comparison} ?
        ORDER BY json_extract(holder, '$.expires_at'), claim_id
    """, (row["project"], row["resource_key"], now))]


def capacity_usage(row, active, *, owner=None):
    """Return total units and remaining capacity for this principal."""
    used = sum(claim["units"] for claim in active)
    available = row["capacity"] - used
    if owner is not None and row["per_dri_cap"] is not None:
        owned = sum(claim["units"] for claim in active if claim["holder"]["id"] == owner)
        available = min(available, row["per_dri_cap"] - owned)
    return used, available


def require_request_size(row, units):
    if units > min(row["capacity"], row["per_dri_cap"] or row["capacity"]):
        raise ValueError("The requested units exceed this resource's limits.")


def history(db, row, now, *, before, limit):
    # Expose an elapsed lease immediately. The next acquisition persists this same event ID.
    if row["capacity"] is not None:
        elapsed = [{"event_id": row["last_event"] + offset, "action": "expire", "at": claim["expires_at"],
                    "actor": None, "holder": json.dumps(claim)}
                   for offset, claim in enumerate(current_reservations(db, row, now, elapsed=True), 1)]
    else:
        elapsed = [event] if (event := expiry(row, now)) else []
    events = [event for event in reversed(elapsed) if before is None or event["event_id"] < before]
    events.extend(db.execute("""
        SELECT event_id, action, at, actor, holder FROM project_resource_events
        WHERE project = ? AND resource_key = ? AND (? IS NULL OR event_id < ?)
        ORDER BY event_id DESC LIMIT ?
    """, (row["project"], row["resource_key"], before, before, limit + 1)))
    return events[:limit], events[limit - 1]["event_id"] if len(events) > limit else None


def append(db, row, action, at, holder, *, actor=None, request_key=None, request_body=None):
    number = row["last_event"] + 1
    encoded = json.dumps(holder)
    db.execute("""
        INSERT INTO project_resource_events
        (project, resource_key, event_id, action, at, actor, request_key, request_body, holder)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (row["project"], row["resource_key"], number, action, at, actor, request_key, request_body, encoded))
    row["last_event"] = number
    active = action in ("claim", "renew")
    if row["capacity"] is None:
        row["holder"] = encoded if active else None
    elif active:
        db.execute("""
            INSERT INTO project_resource_reservations (project, resource_key, claim_id, holder)
            VALUES (?, ?, ?, ?) ON CONFLICT (project, resource_key, claim_id) DO UPDATE SET holder = excluded.holder
        """, (row["project"], row["resource_key"], holder["claim_id"], encoded))
    else:
        db.execute("DELETE FROM project_resource_reservations WHERE project = ? AND resource_key = ? AND claim_id = ?",
                   (row["project"], row["resource_key"], holder["claim_id"]))
    db.execute("""
        UPDATE project_resources SET last_event = ?, holder = ? WHERE project = ? AND resource_key = ?
    """, (number, row["holder"], row["project"], row["resource_key"]))
    return {"event_id": number, "action": action, "at": at, "actor": actor, "holder": encoded}


def _new_holder(actor, inputs, now):
    return {
        "claim_id": str(uuid4()), "holder": actor, "claimed_at": now, "revision": 1,
        "ticket": inputs["ticket"], "pr_url": inputs["pr_url"], "ticket_id": inputs["ticket_id"],
    }


def _expiry_time(now, minutes):
    expires = datetime.fromisoformat(now) + timedelta(minutes=minutes)
    return expires.isoformat(timespec="seconds").replace("+00:00", "Z")


def require_live_grant(db, task, grant, owner, now):
    row = None
    if _prepare_queue_write(db):
        row = db.execute(f"""
            SELECT holder FROM ({CLAIM_HOLDERS}) AS active WHERE project = ? AND resource_key = ?
              AND json_extract(holder, '$.claim_id') = ?
        """, (grant["project"], grant["key"], grant["claim_id"])).fetchone()
    claim = current_claim(row, now) if row is not None else None
    if (claim is None or claim["claim_id"] != grant["claim_id"] or claim.get("queue_id") != grant["queue_id"]
            or claim["ticket_id"] != task["id"] or claim["holder"]["id"] != owner or task["dri"] != owner):
        raise ValueError("The ticket's resource claim has ended. Queue the ticket again before starting.")


def change(db, row, actor, action, request_key, inputs, now, *, roster=None):
    owner = actor["id"]
    body = json.dumps({"action": action, **inputs}, sort_keys=True)
    previous = db.execute("""
        SELECT event_id, action, at, actor, holder, request_body FROM project_resource_events
        WHERE project = ? AND resource_key = ? AND actor = ? AND request_key = ?
    """, (row["project"], row["resource_key"], owner, request_key)).fetchone()
    if previous is not None:
        legacy_replay = inputs.get("units") == 1 and previous["request_body"] == json.dumps(
            {"action": action, **{key: value for key, value in inputs.items() if key != "units"}}, sort_keys=True,
        )
        if previous["request_body"] != body and not legacy_replay:
            raise ValueError("This request key was already used with different inputs.")
        return previous

    if action in ("claim", "renew") and inputs["minutes"] > row["max_minutes"]:
        raise ValueError("Choose a duration within this resource's maximum.")
    if row["capacity"] is not None:
        return change_weighted(db, row, actor, action, request_key, body, inputs, now, roster=roster)
    active = current_claim(row, now)
    if action == "claim":
        if active is not None:
            raise ValueError("This resource is already claimed.")
        if next(waiting_entries(db, row["project"], row["resource_key"]), None) is not None:
            raise ValueError("This resource has a waiting queue. Enqueue the owned ticket.")
        if elapsed := expiry(row, now):
            append(db, row, "expire", elapsed["at"], json.loads(elapsed["holder"]))
        holder = _new_holder(actor, inputs, now)
    else:
        if active is None or active["claim_id"] != inputs["claim_id"] or active["revision"] != inputs["revision"]:
            raise ValueError("This claim expired or changed. Refresh the current holder before continuing.")
        if active["holder"]["id"] != owner:
            raise PermissionError("Only the current holder can change this claim.")
        holder = active
        if action == "renew":
            if holder.get("queue_id") is not None:
                raise ValueError("A ticket-linked claim keeps the maximum duration set when it was queued.")
            holder["revision"] += 1
    if action != "release":
        holder["expires_at"] = _expiry_time(now, inputs["minutes"])
    result = append(db, row, action, now, holder, actor=owner, request_key=request_key, request_body=body)
    if action == "release":
        _advance_queue(db, row, now, roster)
    ledger.bump_revision(db, row["project"])
    return result


def settle_weighted_expiry(db, row, now):
    for claim in current_reservations(db, row, now, elapsed=True):
        append(db, row, "expire", claim["expires_at"], claim)


def grant_weighted(row, actor, inputs, now):
    return {**_new_holder(actor, inputs, now), "units": inputs["units"],
            "max_expires_at": _expiry_time(now, row["max_minutes"])}


def can_renew(row, claim, now):
    latest = min(claim["max_expires_at"], _expiry_time(now, row["max_minutes"]))
    return (claim.get("queue_id") is None and _expiry_time(now, 1) <= latest
            and (row["release_policy"] != "expiry_only" or claim["expires_at"] < latest))


def change_weighted(db, row, actor, action, request_key, body, inputs, now, *, roster):
    owner = actor["id"]
    active = current_reservations(db, row, now)
    if action == "claim":
        units = inputs["units"]
        require_request_size(row, units)
        if next(waiting_entries(db, row["project"], row["resource_key"]), None) is not None:
            raise ValueError("This resource has a waiting queue. Enqueue the owned ticket.")
        used, available = capacity_usage(row, active, owner=owner)
        if row["capacity"] - used < units:
            raise ValueError("This resource does not have enough available units.")
        if available < units:
            raise ValueError("This reservation would exceed your per-DRI limit.")
        holder = grant_weighted(row, actor, inputs, now)
        holder["expires_at"] = _expiry_time(now, inputs["minutes"])
    else:
        holder = next((claim for claim in active if claim["claim_id"] == inputs["claim_id"]), None)
        if holder is None or holder["revision"] != inputs["revision"]:
            raise ValueError("This claim expired or changed. Refresh the current holder before continuing.")
        if holder["holder"]["id"] != owner:
            raise PermissionError("Only the current holder can change this claim.")
        if action == "release" and row["release_policy"] == "expiry_only":
            raise ValueError("This reservation stays charged until expiry.")
        if action == "renew":
            if holder.get("queue_id") is not None:
                raise ValueError("A ticket-linked claim keeps the maximum duration set when it was queued.")
            expires = _expiry_time(now, inputs["minutes"])
            if expires > holder["max_expires_at"]:
                raise ValueError("A renewal cannot exceed the original grant's maximum duration.")
            if row["release_policy"] == "expiry_only" and expires < holder["expires_at"]:
                raise ValueError("An expiry-only renewal cannot shorten the current duration.")
            holder.update(expires_at=expires, revision=holder["revision"] + 1)
    settle_weighted_expiry(db, row, now)
    result = append(db, row, action, now, holder, actor=owner, request_key=request_key, request_body=body)
    if action == "release":
        _advance_queue(db, row, now, roster)
    ledger.bump_revision(db, row["project"])
    return result


def waiting_entries(db, project, key):
    return iter(db.execute("""
        SELECT * FROM project_resource_queue
        WHERE project = ? AND resource_key = ? AND state = 'waiting' ORDER BY id
    """, (project, key)))


def wait_active(db, event_id):
    return db.execute(
        "SELECT 1 FROM project_resource_queue WHERE wait_event_id = ? AND state = 'waiting'", (event_id,),
    ).fetchone() is not None


def queue_entry(db, row, queue_id):
    entry = db.execute("""
        SELECT queue.*, claim_event.holder AS claim
        FROM project_resource_queue AS queue
        LEFT JOIN project_resource_events AS claim_event ON claim_event.project = queue.project
            AND claim_event.resource_key = queue.resource_key AND claim_event.event_id = queue.grant_event_id
        WHERE queue.project = ? AND queue.resource_key = ? AND queue.id = ?
    """, (row["project"], row["resource_key"], queue_id)).fetchone()
    if entry is None:
        raise LookupError("This resource queue entry does not exist.")
    return entry


def enqueue(db, row, owner, task, minutes, request_key, now, *, units=None, roster=None):
    previous = db.execute("""
        SELECT id, ticket_id, minutes, units FROM project_resource_queue
        WHERE project = ? AND resource_key = ? AND owner = ? AND request_key = ?
    """, (row["project"], row["resource_key"], owner, request_key)).fetchone()
    if previous is not None:
        if (previous["ticket_id"], previous["minutes"], previous["units"] or 1) != (task["id"], minutes, units or 1):
            raise ValueError("This request key was already used with different queue inputs.")
        return queue_entry(db, row, previous["id"])
    if minutes > row["max_minutes"]:
        raise ValueError("Choose a duration within this resource's maximum.")
    if row["capacity"] is not None:
        require_request_size(row, units)
    if task["state"] not in ("ready", "in_progress"):
        raise ValueError("Choose an owned Ready or In progress work ticket.")
    grants = db.execute(f"""
        SELECT resource.holder, queue.id FROM project_resource_queue AS queue
        JOIN ({CLAIM_HOLDERS}) AS resource ON resource.project = queue.project
            AND resource.resource_key = queue.resource_key
            AND CAST(json_extract(resource.holder, '$.queue_id') AS TEXT) = CAST(queue.id AS TEXT)
        WHERE queue.ticket_id = ? AND queue.state = 'granted'
    """, (task["id"],))
    for grant in grants:
        if (claim := current_claim(grant, now)) and claim.get("queue_id") == grant["id"]:
            raise ValueError("This ticket already holds a queued resource claim.")
    if (claim := current_claim(row, now)) and claim["holder"]["id"] == owner:
        raise ValueError("You already hold this resource.")
    event = ledger.record(
        db, task["id"], "wait", owner, "waiting", f"Waiting for resource {row['resource_key']}.",
        row["resource_key"], [], {"wait_kind": "resource",
                                   "resource_wait": {"project": row["project"], "key": row["resource_key"]}},
        at=now,
    )
    identifier = tasks_storage.insert_id(db, """
        INSERT INTO project_resource_queue
          (project, resource_key, owner, ticket_id, request_key, minutes, units, enqueued_at, prior_event_id,
           wait_event_id, state, requires_roster)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'waiting', ?)
    """, (row["project"], row["resource_key"], owner, task["id"], request_key, minutes, units, now,
          task["event_id"], event, int(row["project"] == projects.DEFAULT and roster is not None)))
    _advance_queue(db, row, now, roster)
    ledger.bump_revision(db, row["project"])
    return queue_entry(db, row, identifier)


def _current_queued_ticket(db, entry):
    task = ledger.find_task(db, entry["ticket_id"])
    if (task is not None and task["event_id"] == entry["wait_event_id"] and task["state"] == "waiting"
            and task["dri"] == entry["owner"] and projects.row_project(task) == entry["project"]):
        return task
    return None


def _prior_event(db, entry):
    prior = db.execute("""
        SELECT id AS event_id, action AS current_action, state, note, links, context FROM events WHERE id = ?
        """, (entry["prior_event_id"],)).fetchone()
    return effective_handoff(db, prior)


def cancel_queue(db, row, owner, identifier, now, *, roster=None):
    entry = queue_entry(db, row, identifier)
    task = ledger.find_task(db, entry["ticket_id"])
    if (entry["owner"] != owner or task is None or task["dri"] != owner
            or projects.row_project(task) != row["project"]):
        raise PermissionError("Only the owner of the queued ticket can cancel this queue entry.")
    if entry["state"] == "canceled":
        return entry
    if entry["state"] != "waiting":
        if row["capacity"] is not None:
            raise ValueError("This resource queue entry is no longer waiting. A grant follows the release policy.")
        raise ValueError("This resource queue entry is no longer waiting. Release a granted claim explicitly.")
    db.execute("UPDATE project_resource_queue SET state = 'canceled' WHERE id = ?", (identifier,))
    if _current_queued_ticket(db, entry) is not None:
        prior = _prior_event(db, entry)
        ledger.record(db, task["id"], "resume", owner, prior["state"], prior["note"], None,
                      json.loads(prior["links"]), ledger.event_context(prior), at=now)
    _advance_queue(db, row, now, roster)
    ledger.bump_revision(db, row["project"])
    return queue_entry(db, row, identifier)


def _eligible_owner(db, entry, roster):
    project, owner = entry["project"], entry["owner"]
    actor = profiles.get(db, owner)
    if actor is None or not ring1.visible(db, project, owner):
        return False
    if actor["kind"] == "human" or projects.manages(db, project, owner):
        return True
    if actor["kind"] != "agent":
        return False
    if project != projects.DEFAULT:
        return True
    if roster is None:
        return None if entry["requires_roster"] else True
    return actor["subject"] in projects.writer_roster(db, roster)


def _grant_queue_entry(db, row, entry, task, now):
    person = profiles.get(db, entry["owner"])
    actor = {"id": entry["owner"], "name": person["name"] or person["username"] or entry["owner"]}
    inputs = {"ticket": projects.row_reference(task), "ticket_id": task["id"], "pr_url": None, "units": entry["units"]}
    holder = (_new_holder(actor, inputs, now) if row["capacity"] is None else grant_weighted(row, actor, inputs, now))
    holder.update(queue_id=entry["id"], expires_at=_expiry_time(now, entry["minutes"]))
    grant = append(db, row, "claim", now, holder, actor=entry["owner"])
    prior = _prior_event(db, entry)
    context = {"resource_claim": {
        "project": row["project"], "key": row["resource_key"], "queue_id": entry["id"],
        **{field: holder[field] for field in ("claim_id", "revision", "expires_at")},
    }}
    event = ledger.record(db, task["id"], "unpark", "Taskboard", "ready", prior["note"], None,
                          json.loads(prior["links"]), context, at=now)
    db.execute("""
        UPDATE project_resource_queue SET state = 'granted', grant_event_id = ?, ready_event_id = ? WHERE id = ?
    """, (grant["event_id"], event, entry["id"]))
    return holder, {"project": row["project"], "key": row["resource_key"], "queue_id": entry["id"],
                    "ready_event_id": event}


def _advance_queue(db, row, now, roster):
    weighted = row["capacity"] is not None
    if not weighted and current_claim(row, now) is not None:
        return []
    if weighted:
        settle_weighted_expiry(db, row, now)
        active = current_reservations(db, row, now)
    if projects.archived_at(db, row["project"]) is not None:
        return []
    granted = []
    for entry in list(waiting_entries(db, row["project"], row["resource_key"])):
        task = _current_queued_ticket(db, entry)
        allowed = _eligible_owner(db, entry, roster) if task is not None and entry["minutes"] <= row["max_minutes"] else False
        if allowed is None:
            # The current writer policy is unavailable. Keep FIFO intact.
            break
        if not allowed:
            db.execute("UPDATE project_resource_queue SET state = 'skipped' WHERE id = ?", (entry["id"],))
            continue
        if weighted and capacity_usage(row, active, owner=entry["owner"])[1] < entry["units"]:
            break
        if elapsed := expiry(row, now):
            append(db, row, "expire", elapsed["at"], json.loads(elapsed["holder"]))
        holder, receipt = _grant_queue_entry(db, row, entry, task, now)
        granted.append(receipt)
        if not weighted:
            break
        active.append(holder)
    return granted


def release_ticket_claims(db, ticket_id, now, *, roster=None):
    if not _prepare_queue_write(db):
        return
    rows = db.execute("""
        SELECT * FROM project_resources WHERE holder IS NOT NULL
          AND CAST(json_extract(holder, '$.ticket_id') AS TEXT) = ?
          AND json_extract(holder, '$.queue_id') IS NOT NULL
        ORDER BY project, resource_key
    """, (str(ticket_id),)).fetchall()
    if rows and roster is None:
        roster = projects.parse_roster(os.environ.get("TASKS_PROJECT_ROSTER"))
    for stored in rows:
        row = dict(stored)
        if active := current_claim(row, now):
            append(db, row, "release", now, active)
        _advance_queue(db, row, now, roster)


def advance_due(db, now, project=None, *, roster=None):
    if not _prepare_queue_write(db):
        return []
    rows = db.execute("""
        SELECT resource.* FROM project_resources AS resource
        WHERE (? IS NULL OR resource.project = ?) AND (EXISTS (
            SELECT 1 FROM project_resource_queue AS queue WHERE queue.project = resource.project
              AND queue.resource_key = resource.resource_key AND queue.state = 'waiting'
        ) OR EXISTS (
            SELECT 1 FROM project_resource_reservations AS reservation WHERE reservation.project = resource.project
              AND reservation.resource_key = resource.resource_key AND json_extract(reservation.holder, '$.expires_at') <= ?
        )) ORDER BY resource.project, resource.resource_key
    """, (project, project, now)).fetchall()
    if rows and roster is None:
        roster = projects.parse_roster(os.environ.get("TASKS_PROJECT_ROSTER"))
    granted = []
    for stored in rows:
        before = db.total_changes
        granted.extend(_advance_queue(db, dict(stored), now, roster))
        if db.total_changes != before:
            ledger.bump_revision(db, stored["project"])
    return granted
