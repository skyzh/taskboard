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
)


def resource(db, project, key):
    row = db.execute(
        "SELECT * FROM project_resources WHERE project = ? AND resource_key = ?", (project, key),
    ).fetchone()
    if row is None:
        raise LookupError("This project resource does not exist.")
    return dict(row)


def listing(db, project):
    return db.execute("SELECT * FROM project_resources WHERE project = ? ORDER BY resource_key", (project,))


def define(db, project, key, title, conditions, max_minutes):
    changed = db.execute("""
        INSERT INTO project_resources (project, resource_key, title, conditions, max_minutes)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (project, resource_key) DO UPDATE SET
            title = excluded.title, conditions = excluded.conditions, max_minutes = excluded.max_minutes
        WHERE project_resources.title <> excluded.title OR project_resources.conditions <> excluded.conditions
           OR project_resources.max_minutes <> excluded.max_minutes
    """, (project, key, title, conditions, max_minutes)).rowcount
    if changed:
        ledger.bump_revision(db, project)
    return resource(db, project, key)


def current_claim(row, now):
    if row["holder"] is not None:
        claim = json.loads(row["holder"])
        if claim["expires_at"] > now:
            return claim
    return None


def expiry(row, now):
    if row["holder"] is not None and current_claim(row, now) is None:
        claim = json.loads(row["holder"])
        return {"event_id": row["last_event"] + 1, "action": "expire", "at": claim["expires_at"],
                "actor": None, "holder": row["holder"]}
    return None


def history(db, row, now, *, before, limit):
    # Expose an elapsed lease immediately. The next acquisition persists this same event ID.
    elapsed = expiry(row, now)
    events = [elapsed] if elapsed and (before is None or elapsed["event_id"] < before) else []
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
    row["holder"] = encoded if action in ("claim", "renew") else None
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
    row = db.execute(
        "SELECT holder FROM project_resources WHERE project = ? AND resource_key = ?",
        (grant["project"], grant["key"]),
    ).fetchone()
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
        if previous["request_body"] != body:
            raise ValueError("This request key was already used with different inputs.")
        return previous

    if action in ("claim", "renew") and inputs["minutes"] > row["max_minutes"]:
        raise ValueError("Choose a duration within this resource's maximum.")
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


def enqueue(db, row, owner, task, minutes, request_key, now, *, roster=None):
    previous = db.execute("""
        SELECT id, ticket_id, minutes FROM project_resource_queue
        WHERE project = ? AND resource_key = ? AND owner = ? AND request_key = ?
    """, (row["project"], row["resource_key"], owner, request_key)).fetchone()
    if previous is not None:
        if (previous["ticket_id"], previous["minutes"]) != (task["id"], minutes):
            raise ValueError("This request key was already used with different queue inputs.")
        return queue_entry(db, row, previous["id"])
    if minutes > row["max_minutes"]:
        raise ValueError("Choose a duration within this resource's maximum.")
    if task["state"] not in ("ready", "in_progress"):
        raise ValueError("Choose an owned Ready or In progress work ticket.")
    grants = db.execute("""
        SELECT resource.holder, queue.id FROM project_resource_queue AS queue
        JOIN project_resources AS resource ON resource.project = queue.project
            AND resource.resource_key = queue.resource_key
        WHERE queue.ticket_id = ? AND queue.state = 'granted' AND resource.holder IS NOT NULL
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
          (project, resource_key, owner, ticket_id, request_key, minutes, enqueued_at, prior_event_id,
           wait_event_id, state, requires_roster)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'waiting', ?)
    """, (row["project"], row["resource_key"], owner, task["id"], request_key, minutes, now,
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


def _advance_queue(db, row, now, roster):
    if current_claim(row, now) is not None:
        return None
    for entry in waiting_entries(db, row["project"], row["resource_key"]):
        task = _current_queued_ticket(db, entry)
        allowed = _eligible_owner(db, entry, roster) if task is not None and entry["minutes"] <= row["max_minutes"] else False
        if allowed is None:
            # The current writer policy is unavailable. Keep FIFO intact.
            return None
        if not allowed:
            db.execute("UPDATE project_resource_queue SET state = 'skipped' WHERE id = ?", (entry["id"],))
            continue
        if elapsed := expiry(row, now):
            append(db, row, "expire", elapsed["at"], json.loads(elapsed["holder"]))
        person = profiles.get(db, entry["owner"])
        actor = {"id": entry["owner"], "name": person["name"] or person["username"] or entry["owner"]}
        inputs = {"ticket": projects.row_reference(task), "ticket_id": task["id"], "pr_url": None}
        holder = _new_holder(actor, inputs, now)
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
        return {"project": row["project"], "key": row["resource_key"], "queue_id": entry["id"],
                "ready_event_id": event}
    return None


def release_ticket_claims(db, ticket_id, now, *, roster=None):
    if not tasks_storage.has_table(db, "project_resource_queue"):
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
    if not tasks_storage.has_table(db, "project_resource_queue"):
        return []
    rows = db.execute("""
        SELECT resource.* FROM project_resources AS resource
        WHERE (? IS NULL OR resource.project = ?) AND EXISTS (
            SELECT 1 FROM project_resource_queue AS queue WHERE queue.project = resource.project
              AND queue.resource_key = resource.resource_key AND queue.state = 'waiting'
        ) ORDER BY resource.project, resource.resource_key
    """, (project, project)).fetchall()
    if rows and roster is None:
        roster = projects.parse_roster(os.environ.get("TASKS_PROJECT_ROSTER"))
    granted = []
    for stored in rows:
        before = db.total_changes
        if result := _advance_queue(db, dict(stored), now, roster):
            granted.append(result)
        if db.total_changes != before:
            ledger.bump_revision(db, stored["project"])
    return granted
