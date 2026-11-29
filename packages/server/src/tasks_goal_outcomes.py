"""Goal outcomes, linked work, and schedule configuration."""

from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from uuid import uuid4
from zoneinfo import ZoneInfo

import tasks_core as ledger
import tasks_goal_intervals as intervals
from tasks_goal_outcome_inventory import inventory
import tasks_goals as goals
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage
from tasks_recurring import utc, utc_text


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS goal_outcomes (
        goal_id TEXT PRIMARY KEY,
        legacy_task_id BIGINT UNIQUE REFERENCES tasks (id),
        project TEXT NOT NULL REFERENCES projects (prefix),
        owner TEXT NOT NULL,
        author TEXT NOT NULL,
        creation_event_id BIGINT REFERENCES events (id),
        title TEXT NOT NULL,
        completion_check TEXT,
        state TEXT NOT NULL CHECK (state IN ('open', 'completed', 'stopped')),
        deadline TEXT,
        idle_criterion TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS goal_outcome_work (
        goal_id TEXT NOT NULL REFERENCES goal_outcomes (goal_id),
        task_id BIGINT NOT NULL REFERENCES tasks (id),
        PRIMARY KEY (goal_id, task_id)
    )""",
    """CREATE TABLE IF NOT EXISTS goal_outcome_schedules (
        schedule_id TEXT PRIMARY KEY,
        goal_id TEXT NOT NULL REFERENCES goal_outcomes (goal_id),
        action TEXT NOT NULL CHECK (action IN ('advance', 'review')),
        state TEXT NOT NULL CHECK (state IN ('active', 'paused', 'canceled')),
        cadence TEXT NOT NULL CHECK (cadence IN ('daily', 'interval')),
        time_zone TEXT NOT NULL,
        local_time TEXT,
        cadence_hours INTEGER,
        anchor_at TEXT,
        resumed_at TEXT,
        stop_after TEXT,
        prompt TEXT,
        legacy INTEGER NOT NULL DEFAULT 0,
        CHECK ((cadence = 'daily' AND local_time IS NOT NULL AND cadence_hours IS NULL AND anchor_at IS NULL)
            OR (cadence = 'interval' AND local_time IS NULL AND cadence_hours > 0 AND anchor_at IS NOT NULL))
    )""",
    "CREATE INDEX IF NOT EXISTS goal_outcomes_project ON goal_outcomes (project, goal_id)",
    """CREATE TABLE IF NOT EXISTS goal_outcome_runs (
        goal_id TEXT NOT NULL REFERENCES goal_outcomes (goal_id),
        key TEXT NOT NULL,
        schedule_id TEXT REFERENCES goal_outcome_schedules (schedule_id),
        action TEXT NOT NULL CHECK (action IN ('advance', 'review')),
        due_at TEXT,
        delivered_at TEXT,
        delivered_event_id BIGINT REFERENCES events (id),
        started_at TEXT,
        started_event_id BIGINT REFERENCES events (id),
        completed_at TEXT,
        completed_event_id BIGINT REFERENCES events (id),
        missed_at TEXT,
        missed_event_id BIGINT REFERENCES events (id),
        decision_task_id BIGINT REFERENCES tasks (id),
        decision_requested_event_id BIGINT REFERENCES events (id),
        decision_answered_event_id BIGINT REFERENCES events (id),
        PRIMARY KEY (goal_id, key)
    )""",
)


def ensure_schema(db):
    for statement in SCHEMA:
        db.execute(statement)


def migration_plan(db, project):
    plan = inventory(db, project)
    payload = json.dumps(plan, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return {**plan, "digest": sha256(payload).hexdigest()}


def migrate(db, project, expected_digest):
    """Apply the reviewed legacy inventory inside the caller's write transaction."""
    plan = migration_plan(db, project)
    if plan["digest"] != expected_digest:
        raise ValueError("The goal inventory changed. Review the current dry run before migrating.")
    permitted = {"completion_check_unspecified", "linked_ticket_outside_project", "duplicate_linked_ticket"}
    if any(item["code"] not in permitted for item in plan["exceptions"]):
        raise ValueError("Resolve the blocking exceptions in the goal inventory before migrating.")
    for item in plan["items"]:
        fields = ("goal_id", "legacy_task_id", "project", "owner", "author", "creation_event_id", "title",
                  "completion_check", "state", "deadline")
        db.execute("""
            INSERT INTO goal_outcomes (goal_id, legacy_task_id, project, owner, author, creation_event_id,
                                       title, completion_check, state, deadline, idle_criterion)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (goal_id) DO NOTHING
        """, (*[item[field] for field in fields], item["idle_advance"]["criterion"]))
        for link in item["linked_work"]:
            db.execute("""
                INSERT INTO goal_outcome_work (goal_id, task_id) VALUES (?, ?) ON CONFLICT DO NOTHING
            """, (item["goal_id"], link["task_id"]))
        schedule_id = migrate_schedule(db, item["goal_id"], item["review_schedule"])
        for occurrence in item["history"]["occurrences"]:
            action = "advance" if occurrence["key"].startswith("explore:") else "review"
            db.execute("""
                INSERT INTO goal_outcome_runs (goal_id, key, schedule_id, action, completed_at, completed_event_id)
                VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING
            """, (item["goal_id"], occurrence["key"], schedule_id if action == "review" else None, action,
                  occurrence["at"], occurrence["event_id"]))
    return plan


def migrate_schedule(db, goal_id, review):
    if review is None or review["state"] == "canceled":
        return None
    schedule_id = f"{goal_id}-review"
    db.execute("""
        INSERT INTO goal_outcome_schedules (schedule_id, goal_id, action, state, cadence, time_zone,
                                           local_time, cadence_hours, anchor_at, resumed_at, legacy)
        VALUES (?, ?, 'review', ?, ?, ?, ?, ?, ?, ?, 1) ON CONFLICT DO NOTHING
    """, (schedule_id, goal_id, review["state"], review["cadence"], review["time_zone"], review.get("review_time"),
          review.get("cadence_hours"), review.get("anchor_at"), review.get("resumed_at")))
    return schedule_id


def read(db, goal_id, principal):
    goal = db.execute("SELECT * FROM goal_outcomes WHERE goal_id = ?", (goal_id,)).fetchone()
    if goal is not None and ring1.visible(db, goal["project"], principal):
        return goal
    return None


def listing(db, project, principal):
    scope, bindings = ring1.visibility(db, "goal_outcomes.project", principal)
    if project is not None:
        scope += " AND project = ?"
        bindings += (project,)
    return db.execute(f"SELECT * FROM goal_outcomes WHERE {scope} ORDER BY project, goal_id", bindings).fetchall()


def can_edit(db, goal, principal):
    return principal == goal["owner"] or projects.manages(db, goal["project"], principal)


def linked_work(db, goal_id, principal):
    rows = db.execute(f"""
        WITH current AS ({ledger.current_tasks_sql(db)})
        SELECT current.* FROM current JOIN goal_outcome_work AS link ON link.task_id = current.id
        WHERE link.goal_id = ? ORDER BY current.project_prefix, current.project_number
    """, (goal_id,))
    return [{"ticket": projects.row_reference(row), "title": row["title"], "owner": row["dri"],
             "state": row["display_state"]}
            for row in rows if ring1.visible(db, row["project_prefix"], principal)]


def change_link(db, goal_id, task_id, change):
    if change == "link":
        result = db.execute("""
            INSERT INTO goal_outcome_work (goal_id, task_id) VALUES (?, ?)
            ON CONFLICT (goal_id, task_id) DO NOTHING
        """, (goal_id, task_id))
    else:
        result = db.execute(
            "DELETE FROM goal_outcome_work WHERE goal_id = ? AND task_id = ?", (goal_id, task_id),
        )
    return bool(result.rowcount)


def next_at(schedule, now):
    if schedule["state"] != "active":
        return None
    if schedule["cadence"] == "daily":
        zone = ZoneInfo(schedule["time_zone"])
        day = now.astimezone(zone).date()
        slot = goals.review_slot(day, schedule["local_time"], time_zone=zone)
        if slot <= now:
            slot = goals.review_slot(day + timedelta(days=1), schedule["local_time"], time_zone=zone)
    else:
        slot = intervals.next_after(schedule, now)
    if schedule["stop_after"] and slot > datetime.fromisoformat(schedule["stop_after"]):
        return None
    return utc_text(slot)


def save_schedule(db, goal_id, schedule_id, config, now):
    fields = ("action", "state", "cadence", "time_zone", "local_time", "cadence_hours", "anchor_at", "stop_after", "prompt")
    values = tuple(config[field] for field in fields)
    if schedule_id is None:
        schedule_id = "S-" + uuid4().hex
        db.execute("""
            INSERT INTO goal_outcome_schedules (schedule_id, goal_id, action, state, cadence, time_zone,
                                               local_time, cadence_hours, anchor_at, stop_after, prompt, resumed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (schedule_id, goal_id, *values, utc_text(now)))
        return schedule_id, True
    previous = db.execute("SELECT * FROM goal_outcome_schedules WHERE goal_id = ? AND schedule_id = ?",
                          (goal_id, schedule_id)).fetchone()
    if previous is None:
        raise LookupError(schedule_id)
    if tuple(previous[field] for field in fields) == values:
        return schedule_id, False
    if previous["legacy"]:
        raise ValueError("The saved review still runs on the legacy schedule. Its cutover must be verified before editing here.")
    resumed_at = previous["resumed_at"]
    schedule_timing = ("action", "cadence", "time_zone", "local_time", "cadence_hours", "anchor_at")
    if config["state"] == "active" and (previous["state"] != "active" or any(
        config[field] != previous[field] for field in schedule_timing
    )):
        resumed_at = utc_text(now)
    db.execute("""
        UPDATE goal_outcome_schedules SET action = ?, state = ?, cadence = ?, time_zone = ?, local_time = ?,
            cadence_hours = ?, anchor_at = ?, stop_after = ?, prompt = ?, resumed_at = ?
        WHERE goal_id = ? AND schedule_id = ?
    """, (*values, resumed_at, goal_id, schedule_id))
    return schedule_id, True


def record_due(db, as_of, *, recorded_at, project=None):
    """Materialize typed goal runs under the existing recurrence writer."""
    if not tasks_storage.has_table(db, "goal_outcome_schedules"):
        return []
    as_of = utc(as_of)
    scope, args = ("AND goal.project = ?", (project,)) if project is not None else ("", ())
    schedules = db.execute(f"""
        SELECT schedule.*, goal.project, (
            SELECT MAX(run.due_at) FROM goal_outcome_runs AS run WHERE run.schedule_id = schedule.schedule_id
        ) AS last_due_at
        FROM goal_outcome_schedules AS schedule JOIN goal_outcomes AS goal ON goal.goal_id = schedule.goal_id
        WHERE goal.state = 'open' AND schedule.state = 'active' AND schedule.legacy = 0 {scope}
        ORDER BY schedule.schedule_id
    """, args).fetchall()
    issued = []
    for schedule in schedules:
        schedule_id = schedule["schedule_id"]
        goal_id = schedule["goal_id"]
        start = max(utc(value) for value in (schedule["resumed_at"], schedule["last_due_at"]) if value is not None)
        stop_after = utc(schedule["stop_after"]) if schedule["stop_after"] is not None else None
        due = next_at(schedule, start)
        while due is not None and utc(due) <= as_of and (stop_after is None or utc(due) < stop_after):
            action = schedule["action"]
            key = f"{action}:{goal_id}:{schedule_id}:{due}"
            issue_run(db, schedule, key, action, due, recorded_at)
            issued.append({"project": schedule["project"], "goal_id": goal_id, "key": key})
            due = next_at(schedule, utc(due))
        if stop_after is not None and stop_after <= as_of:
            due = utc_text(stop_after)
            key = f"final-review:{goal_id}:{schedule_id}:{due}"
            issue_run(db, schedule, key, "review", due, recorded_at)
            issued.append({"project": schedule["project"], "goal_id": goal_id, "key": key})
            db.execute("UPDATE goal_outcome_schedules SET state = 'canceled' WHERE schedule_id = ?", (schedule_id,))
    return issued


def issue_run(db, schedule, key, action, due, recorded_at):
    db.execute("""
        UPDATE goal_outcome_runs SET missed_at = ?
        WHERE schedule_id = ? AND due_at < ? AND completed_at IS NULL AND missed_at IS NULL
    """, (recorded_at, schedule["schedule_id"], due))
    db.execute("""
        INSERT INTO goal_outcome_runs (goal_id, key, schedule_id, action, due_at)
        VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING
    """, (schedule["goal_id"], key, schedule["schedule_id"], action, due))


def record_run_transition(db, goal, key, stage, at, note, details, links):
    """Append signed evidence for one typed run within the caller's write transaction."""
    run = db.execute("""
        SELECT run.* FROM goal_outcome_runs AS run
        JOIN goal_outcome_schedules AS schedule
          ON schedule.goal_id = run.goal_id AND schedule.schedule_id = run.schedule_id
        WHERE run.goal_id = ? AND run.key = ? AND schedule.legacy = 0 AND run.due_at IS NOT NULL
    """, (goal["goal_id"], key)).fetchone()
    if run is None:
        raise LookupError(key)
    time_column, event_column = {
        "start": ("started_at", "started_event_id"), "complete": ("completed_at", "completed_event_id"),
    }[stage]
    if run[time_column] is not None:
        return {"key": key, "event_id": run[event_column], time_column: run[time_column]}, False
    if (goal["state"] != "open" or run["missed_at"] is not None or run["completed_at"] is not None
            or run["due_at"] > at):
        raise ValueError("This goal run is no longer actionable.")
    if stage == "complete" and run["started_at"] is None:
        raise ValueError("Start this exact goal run before recording its outcome.")
    anchor = ledger.find_task(db, goal["legacy_task_id"])
    if anchor is None or projects.row_project(anchor) != goal["project"]:
        raise ValueError("This goal needs an Activity anchor in its project to record signed evidence.")
    context = {"goal_run": {"goal_id": goal["goal_id"], "key": key, "action": run["action"], "stage": stage}}
    if details is not None:
        context["activity_details"] = details
    event = ledger.record(
        db, anchor["id"], "log", goal["owner"], anchor["state"], note or f"Started goal {run['action']} run.",
        anchor["waiting_on"], links, context, at=at,
    )
    db.execute(f"""
        UPDATE goal_outcome_runs SET {time_column} = ?, {event_column} = ?
        WHERE goal_id = ? AND key = ?
    """, (at, event, goal["goal_id"], key))
    return {"key": key, "event_id": event, time_column: at}, True


def actionable_runs(db, owner, *, project, principal, at, delivery=False):
    """Select exact typed runs supported by the current ticket-based evidence path."""
    if not tasks_storage.has_table(db, "goal_outcome_runs"):
        return []
    owner_visible, owner_args = ring1.visibility(db, "goal.project", owner)
    viewer_visible, viewer_args = ring1.visibility(db, "goal.project", principal)
    filters = [owner_visible, viewer_visible]
    bindings = [*owner_args, *viewer_args]
    if project is not None:
        filters.append("goal.project = ?")
        bindings.append(project)
    if delivery:
        # The current mixed sender validates ownership and records acceptance against the anchor.
        filters.append("anchor.dri = goal.owner AND run.started_at IS NULL")
    rows = db.execute(f"""
        SELECT run.key, run.goal_id, run.action, run.due_at, run.started_at, goal.title,
               anchor.id, anchor.project_prefix, anchor.project_number
        FROM goal_outcome_runs AS run
        JOIN goal_outcome_schedules AS schedule
            ON schedule.goal_id = run.goal_id AND schedule.schedule_id = run.schedule_id
        JOIN goal_outcomes AS goal ON goal.goal_id = run.goal_id
        JOIN tasks AS anchor ON anchor.id = goal.legacy_task_id AND anchor.project_prefix = goal.project
        WHERE goal.owner = ? AND goal.state = 'open' AND schedule.legacy = 0
          AND run.due_at <= ? AND run.completed_at IS NULL AND run.missed_at IS NULL
          AND (schedule.state = 'active' OR run.key LIKE 'final-review:%')
          AND {" AND ".join(filters)}
        ORDER BY run.action <> 'review', run.due_at, run.key
    """, (owner, at, *bindings))
    return [{
        "id": row["id"], "ticket": projects.row_reference(row),
        **{field: row[field] for field in ("goal_id", "key", "action", "title", "due_at", "started_at")},
    } for row in rows]


def presented_runs(db, goal_id, principal):
    items = []
    for row in db.execute("""
        SELECT * FROM goal_outcome_runs WHERE goal_id = ?
        ORDER BY due_at IS NULL, COALESCE(due_at, completed_at) DESC, key DESC
    """, (goal_id,)):
        run = dict(row)
        task_id = run.pop("decision_task_id")
        requested = run.pop("decision_requested_event_id")
        answered = run.pop("decision_answered_event_id")
        run["final_report_decision"] = None
        if task_id is not None:
            ticket = projects.for_task(db, task_id)
            if ring1.visible(db, projects.identifier(ticket)[0], principal):
                run["final_report_decision"] = {"ticket": ticket, "requested_event_id": requested,
                                                "answered_event_id": answered, "state": "answered" if answered else "open"}
        items.append(run)
    return items


def presented(db, goal, principal, now, *, detail=False):
    legacy_ticket = projects.for_task(db, goal["legacy_task_id"]) if goal["legacy_task_id"] is not None else None
    deadline = goal["deadline"]
    schedules = [dict(row) for row in db.execute(
        "SELECT * FROM goal_outcome_schedules WHERE goal_id = ? ORDER BY action, schedule_id", (goal["goal_id"],),
    )]
    for schedule in schedules:
        schedule["next_at"] = next_at(schedule, now) if goal["state"] == "open" else None
        del schedule["goal_id"], schedule["legacy"]
    return {
        "goal_id": goal["goal_id"], "project": goal["project"], "legacy_ticket": legacy_ticket,
        "title": goal["title"], "owner": goal["owner"], "completion_check": goal["completion_check"],
        "state": goal["state"], "deadline": deadline,
        "deadline_missed": goal["state"] == "open" and deadline is not None
        and date.fromisoformat(deadline) < now.astimezone(goals.PACIFIC).date(),
        "linked_work": linked_work(db, goal["goal_id"], principal), "schedules": schedules,
        "idle_advance": {"enabled": goal["idle_criterion"] is not None, "criterion": goal["idle_criterion"]},
        "can_edit": can_edit(db, goal, principal),
        **({"runs": presented_runs(db, goal["goal_id"], principal)} if detail else {}),
    }


def outcome_timestamp():
    return datetime.fromisoformat(ledger.timestamp()).astimezone(timezone.utc)
