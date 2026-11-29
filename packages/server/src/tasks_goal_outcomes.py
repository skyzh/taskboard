"""Goal outcomes, linked work, and schedule configuration."""

from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from uuid import uuid4
from zoneinfo import ZoneInfo

import tasks_core as ledger
import tasks_goal_cadence as cadence
import tasks_goal_intervals as intervals
from tasks_goal_outcome_inventory import inventory
import tasks_goals as goals
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage
from tasks_recurring import utc, utc_text


FINAL_DECISION_CHOICES = ("Continue", "Stop")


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
    "CREATE INDEX IF NOT EXISTS goal_outcome_work_ticket ON goal_outcome_work (task_id, goal_id)",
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
        goal_id = item["goal_id"]
        fields = ("goal_id", "legacy_task_id", "project", "owner", "author", "creation_event_id", "title",
                  "completion_check", "state", "deadline", "idle_criterion")
        values = (*[item[field] for field in fields[:-1]], item["idle_advance"]["criterion"])
        inserted = db.execute("""
            INSERT INTO goal_outcomes (goal_id, legacy_task_id, project, owner, author, creation_event_id,
                                       title, completion_check, state, deadline, idle_criterion)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (goal_id) DO NOTHING
        """, values)
        work_ids = {link["task_id"] for link in item["linked_work"]}
        if inserted.rowcount:
            for task_id in sorted(work_ids):
                db.execute("INSERT INTO goal_outcome_work (goal_id, task_id) VALUES (?, ?)", (goal_id, task_id))
        else:
            saved = db.execute("SELECT * FROM goal_outcomes WHERE goal_id = ?", (goal_id,)).fetchone()
            require_migration_match(goal_id, "details", tuple(saved[field] for field in fields), values)
            saved_work = db.execute("SELECT task_id FROM goal_outcome_work WHERE goal_id = ?", (goal_id,))
            require_migration_match(goal_id, "contributing work", {row["task_id"] for row in saved_work}, work_ids)
        schedule_id = migrate_schedule(db, goal_id, item["review_schedule"])
        for occurrence in item["history"]["occurrences"]:
            action = "advance" if occurrence["key"].startswith("explore:") else "review"
            key = occurrence["key"]
            values = (schedule_id if action == "review" else None, action, occurrence["at"], occurrence["event_id"])
            inserted = db.execute("""
                INSERT INTO goal_outcome_runs (goal_id, key, schedule_id, action, completed_at, completed_event_id)
                VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING
            """, (goal_id, key, *values))
            if not inserted.rowcount:
                saved = db.execute("""
                    SELECT schedule_id, action, completed_at, completed_event_id FROM goal_outcome_runs
                    WHERE goal_id = ? AND key = ?
                """, (goal_id, key)).fetchone()
                require_migration_match(goal_id, "completed occurrence", tuple(saved), values)
    return plan


def require_migration_match(goal_id, part, saved, expected):
    if saved != expected:
        raise ValueError(f"Migration conflict for {goal_id}. Its saved {part} differs from the legacy inventory.")


def migration_receipt(db, project, expected_digest=None):
    """Use one read snapshot for planning or one writer transaction for the exact apply."""
    applying = expected_digest is not None
    transaction = tasks_storage.write if applying else tasks_storage.read
    with transaction(db):
        if not tasks_storage.has_table(db, "goal_outcomes"):
            raise ValueError("Initialize the ledger with the checked Goals release before running the migration.")
        before = db.total_changes
        plan = migrate(db, project, expected_digest) if applying else migration_plan(db, project)
        changed = db.total_changes != before
        if changed:
            ledger.bump_revision(db, plan["project"])
        return {field: plan[field] for field in ("project", "digest", "counts", "exceptions")} | {
            "mode": "apply" if applying else "dry-run", "changed": changed,
            "mappings": [{"legacy_ticket": item["legacy_ticket"], "goal_id": item["goal_id"]} for item in plan["items"]],
        }


def migrate_schedule(db, goal_id, review):
    schedule_id = f"{goal_id}-review"
    saved = db.execute("""
        SELECT goal_id, action, state, cadence, time_zone, local_time, cadence_hours,
               anchor_at, resumed_at, legacy, stop_after, prompt
        FROM goal_outcome_schedules WHERE schedule_id = ?
    """, (schedule_id,)).fetchone()
    if review is None or review["state"] == "canceled":
        require_migration_match(goal_id, "Review schedule", saved, None)
        return None
    values = (goal_id, "review", review["state"], review["cadence"], review["time_zone"], review.get("review_time"),
              review.get("cadence_hours"), review.get("anchor_at"), review.get("resumed_at"), 1)
    if saved is not None:
        require_migration_match(goal_id, "Review schedule", tuple(saved), (*values, None, None))
        return schedule_id
    db.execute("""
        INSERT INTO goal_outcome_schedules (schedule_id, goal_id, action, state, cadence, time_zone,
                                           local_time, cadence_hours, anchor_at, resumed_at, legacy)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (schedule_id, *values))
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
    return principal is not None and (principal == goal["owner"] or projects.manages(db, goal["project"], principal))


def linked_work(db, goal_id, principal):
    rows = db.execute(f"""
        WITH current AS ({ledger.current_tasks_sql(db)})
        SELECT current.* FROM current JOIN goal_outcome_work AS link ON link.task_id = current.id
        WHERE link.goal_id = ? ORDER BY current.project_prefix, current.project_number
    """, (goal_id,))
    return [{"ticket": projects.row_reference(row), "title": row["title"], "owner": row["dri"],
             "state": row["display_state"]}
            for row in rows if ring1.visible(db, row["project_prefix"], principal)]


def linked_goals(db, task_id, principal):
    scope, bindings = ring1.visibility(db, "goal.project", principal)
    return [dict(row) for row in db.execute(f"""
        SELECT goal.goal_id, goal.project, goal.title
        FROM goal_outcome_work AS link JOIN goal_outcomes AS goal ON goal.goal_id = link.goal_id
        WHERE link.task_id = ? AND {scope}
        ORDER BY goal.project, goal.goal_id
    """, (task_id, *bindings))]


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


def _typed_run(db, goal_id, key):
    run = db.execute("""
        SELECT run.*, schedule.state AS schedule_state FROM goal_outcome_runs AS run
        JOIN goal_outcome_schedules AS schedule
          ON schedule.goal_id = run.goal_id AND schedule.schedule_id = run.schedule_id
        WHERE run.goal_id = ? AND run.key = ? AND schedule.legacy = 0 AND run.due_at IS NOT NULL
    """, (goal_id, key)).fetchone()
    if run is None:
        raise LookupError(key)
    return run


def _activity_anchor(db, goal):
    anchor = ledger.find_task(db, goal["legacy_task_id"])
    if anchor is None or projects.row_project(anchor) != goal["project"]:
        raise ValueError("This goal needs an Activity anchor in its project to record signed evidence.")
    return anchor


def record_run_transition(db, goal, key, stage, at, note, details, links):
    """Append signed evidence for one typed run within the caller's write transaction."""
    run = _typed_run(db, goal["goal_id"], key)
    time_column, event_column = {
        "start": ("started_at", "started_event_id"), "complete": ("completed_at", "completed_event_id"),
    }[stage]
    if run[time_column] is not None:
        return {"key": key, "event_id": run[event_column], time_column: run[time_column]}, False
    if (goal["state"] != "open" or run["missed_at"] is not None or run["completed_at"] is not None
            or run["due_at"] > at):
        raise ValueError("This goal run is no longer actionable.")
    if stage == "start" and run["schedule_state"] != "active" and not key.startswith("final-review:"):
        raise ValueError("The schedule no longer offers this goal run.")
    if stage == "complete" and run["started_at"] is None:
        raise ValueError("Start this exact goal run before recording its outcome.")
    anchor = _activity_anchor(db, goal)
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


def _final_report_run(db, goal, key):
    run = _typed_run(db, goal["goal_id"], key)
    if run["action"] != "review" or not key.startswith("final-review:"):
        raise LookupError(key)
    if run["completed_event_id"] is None or run["missed_at"] is not None:
        raise ValueError("Record the exact final Review before requesting a decision.")
    return run


def _final_report_binding(run):
    return {"goal_id": run["goal_id"], "key": run["key"], "report_event_id": run["completed_event_id"]}


def _final_report_event(db, run, field):
    return db.execute(
        "SELECT * FROM events WHERE id = ? AND task_id = ? AND action = 'log'",
        (run[field], run["decision_task_id"]),
    ).fetchone()


def request_final_decision(db, goal, key, completed_event_id, recipient, at):
    """Bind a completed final Review to one exact human question without changing a ticket's state."""
    run = _final_report_run(db, goal, key)
    if run["completed_event_id"] != completed_event_id:
        raise ValueError("This final report has changed. Open the exact final Review.")
    if run["decision_requested_event_id"] is not None:
        request = _final_report_event(db, run, "decision_requested_event_id")
        if (request is None or request["waiting_on"] != recipient
                or ledger.event_context(request).get("goal_final_report_request") != _final_report_binding(run)):
            raise ValueError("This final report already has a different decision request.")
        return False
    if goal["state"] != "open":
        raise ValueError("Only an open goal can request a final report decision.")
    anchor = _activity_anchor(db, goal)
    event = ledger.record(
        db, anchor["id"], "log", goal["owner"], anchor["state"],
        "Final goal report ready for a Continue or Stop decision.", recipient, [],
        {"goal_final_report_request": _final_report_binding(run)}, at=at,
    )
    db.execute("""
        UPDATE goal_outcome_runs SET decision_task_id = ?, decision_requested_event_id = ?
        WHERE goal_id = ? AND key = ?
    """, (anchor["id"], event, run["goal_id"], key))
    return True


def answer_final_decision(db, goal, key, request_id, human, choice, at):
    """Apply the exact selected human's verdict and preserve the terminal answer for retries."""
    run = _final_report_run(db, goal, key)
    request = _final_report_event(db, run, "decision_requested_event_id")
    if (request is None or request["id"] != request_id
            or ledger.event_context(request).get("goal_final_report_request") != _final_report_binding(run)):
        raise ValueError("Choose the exact final report decision request.")
    if request["waiting_on"] != human:
        raise PermissionError("Only the selected human can answer this final report.")
    answer_context = {**_final_report_binding(run), "request_event_id": request_id, "choice": choice}
    if run["decision_answered_event_id"] is not None:
        answer = _final_report_event(db, run, "decision_answered_event_id")
        if (answer is None or answer["actor"] != human
                or ledger.event_context(answer).get("goal_final_report_answer") != answer_context):
            raise ValueError("This final report already has a different answer.")
        return False
    if goal["state"] != "open":
        raise ValueError("This final report decision is no longer open.")
    anchor = _activity_anchor(db, goal)
    if anchor["id"] != run["decision_task_id"]:
        raise ValueError("This final report no longer has its original Activity anchor.")
    event = ledger.record(
        db, anchor["id"], "log", human, anchor["state"], f"Final goal decision: {choice}.", None, [],
        {"goal_final_report_answer": answer_context}, at=at,
    )
    db.execute("""
        UPDATE goal_outcome_runs SET decision_answered_event_id = ? WHERE goal_id = ? AND key = ?
    """, (event, run["goal_id"], key))
    if choice == "Stop":
        db.execute("UPDATE goal_outcomes SET state = 'stopped' WHERE goal_id = ?", (run["goal_id"],))
    return True


def _present_final_decision(db, run, goal_state, principal):
    task_id = run["decision_task_id"]
    if task_id is None:
        return None
    ticket = projects.for_task(db, task_id)
    if not ring1.visible(db, projects.identifier(ticket)[0], principal):
        return None
    request = _final_report_event(db, run, "decision_requested_event_id")
    if request is None:
        return None
    answer = _final_report_event(db, run, "decision_answered_event_id")
    choice = ledger.event_context(answer).get("goal_final_report_answer", {}).get("choice") if answer else None
    state = "answered" if answer else "open" if goal_state == "open" else "closed"
    return {
        "ticket": ticket, "report_event_id": run["completed_event_id"], "requested_event_id": request["id"],
        "answered_event_id": answer["id"] if answer else None, "state": state, "choice": choice,
        "choices": list(FINAL_DECISION_CHOICES), "can_answer": state == "open" and request["waiting_on"] == principal,
    }


def final_decision(db, goal, key, principal):
    run = _final_report_run(db, goal, key)
    return _present_final_decision(db, run, goal["state"], principal)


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


def presented_runs(db, goal, principal, *, legacy_ticket=None):
    goal_id = goal["goal_id"]
    history = """
        SELECT goal_id, key, schedule_id, action, due_at, delivered_at, delivered_event_id,
               started_at, started_event_id, completed_at, completed_event_id, missed_at,
               missed_event_id, decision_task_id, decision_requested_event_id, decision_answered_event_id
        FROM goal_outcome_runs WHERE goal_id = ?
    """
    parameters = (goal_id,)
    if legacy_ticket is not None:
        # The legacy completion endpoint already records a durable, retry-safe receipt.
        # Use that receipt for gaps after migration and keep any stored run for its key.
        history += """
            UNION ALL
            SELECT ? AS goal_id, receipt.key, schedule.schedule_id,
                   CASE WHEN receipt.key LIKE 'review:%' THEN 'review' ELSE 'advance' END AS action,
                   NULL AS due_at, NULL AS delivered_at, NULL AS delivered_event_id,
                   NULL AS started_at, NULL AS started_event_id,
                   events.at AS completed_at, events.id AS completed_event_id,
                   NULL AS missed_at, NULL AS missed_event_id, NULL AS decision_task_id,
                   NULL AS decision_requested_event_id, NULL AS decision_answered_event_id
            FROM (
                SELECT MIN(legacy.id) AS id, legacy.key
                FROM (
                    SELECT events.id, json_extract(events.context, '$.goal_occurrence') AS key
                    FROM events JOIN tasks AS anchor ON anchor.id = events.task_id
                    WHERE anchor.id = ? AND anchor.project_prefix = ?
                      AND events.action = 'log' AND events.actor = ?
                ) AS legacy
                WHERE legacy.key LIKE ? OR legacy.key LIKE ?
                GROUP BY legacy.key
            ) AS receipt
            JOIN events ON events.id = receipt.id
            LEFT JOIN goal_outcome_schedules AS schedule
              ON schedule.schedule_id = ? AND schedule.legacy = 1 AND receipt.key LIKE 'review:%'
            WHERE NOT EXISTS (
                SELECT 1 FROM goal_outcome_runs
                WHERE goal_id = ? AND key = receipt.key
            )
        """
        parameters += (goal_id, goal["legacy_task_id"], goal["project"], goal["owner"], f"explore:{legacy_ticket}:_%",
                       f"review:{legacy_ticket}:_%", f"{goal_id}-review", goal_id)
    items = []
    for row in db.execute(f"""
        SELECT * FROM ({history}) AS history
        ORDER BY due_at IS NULL, COALESCE(due_at, completed_at) DESC, key DESC
    """, parameters):
        run = dict(row)
        run["final_report_decision"] = (
            _present_final_decision(db, row, goal["state"], principal) if principal is not None else None
        )
        del run["decision_task_id"], run["decision_requested_event_id"], run["decision_answered_event_id"]
        items.append(run)
    return items


def legacy_review_config(db, task_id):
    review_time, paused_time = cadence.schedule_times(db, task_id)
    interval = intervals.read(db, task_id)
    if interval is not None:
        return {
            "state": "paused" if interval["paused"] else "active", "cadence": "interval",
            "time_zone": "UTC", "local_time": None, "cadence_hours": interval["cadence_hours"],
            "anchor_at": interval["anchor_at"], "resumed_at": interval.get("resumed_at"),
        }
    if review_time or paused_time:
        return {
            "state": "active" if review_time else "paused", "cadence": "daily",
            "time_zone": goals.PACIFIC.key, "local_time": review_time or paused_time,
            "cadence_hours": None, "anchor_at": None, "resumed_at": None,
        }
    return None


def presented_schedules(db, goal, now, *, legacy_ticket):
    schedules = [dict(row) for row in db.execute(
        "SELECT * FROM goal_outcome_schedules WHERE goal_id = ?", (goal["goal_id"],),
    )]
    if goal["legacy_task_id"] is not None:
        config = legacy_review_config(db, goal["legacy_task_id"])
        legacy = next((schedule for schedule in schedules if schedule["legacy"]), None)
        # The imported row anchors retained history. The legacy controls still own delivery.
        if legacy is not None:
            legacy.update(config if config is not None else {"state": "canceled"})
        elif config is not None:
            schedules.append({
                "schedule_id": f"{goal['goal_id']}-review", "goal_id": goal["goal_id"], "action": "review",
                "stop_after": None, "prompt": None, "legacy": 1, **config,
            })
    schedules.sort(key=lambda schedule: (schedule["action"], schedule["schedule_id"]))
    for schedule in schedules:
        schedule["next_at"] = next_at(schedule, now) if goal["state"] == "open" else None
        if schedule.pop("legacy"):
            schedule["legacy_ticket"] = legacy_ticket
        del schedule["goal_id"]
    return schedules


def presented(db, goal, principal, now, *, detail=False):
    legacy_task_id = goal["legacy_task_id"]
    legacy_ticket = projects.for_task(db, legacy_task_id) if legacy_task_id is not None else None
    criterion = goals.exploration_criterion(db, legacy_task_id) if legacy_task_id is not None else goal["idle_criterion"]
    deadline = goal["deadline"]
    schedules = presented_schedules(db, goal, now, legacy_ticket=legacy_ticket)
    if principal is None:
        for schedule in schedules:
            schedule.pop("prompt", None)
    return {
        "goal_id": goal["goal_id"], "project": goal["project"], "legacy_ticket": legacy_ticket,
        "title": goal["title"], "owner": goal["owner"], "completion_check": goal["completion_check"],
        "state": goal["state"], "deadline": deadline,
        "deadline_missed": goal["state"] == "open" and deadline is not None
        and date.fromisoformat(deadline) < now.astimezone(goals.PACIFIC).date(),
        "linked_work": linked_work(db, goal["goal_id"], principal),
        "schedules": schedules,
        "idle_advance": {"enabled": criterion is not None, "criterion": criterion},
        "can_edit": can_edit(db, goal, principal),
        **({"runs": presented_runs(db, goal, principal, legacy_ticket=legacy_ticket)} if detail else {}),
    }


def outcome_timestamp():
    return datetime.fromisoformat(ledger.timestamp()).astimezone(timezone.utc)
