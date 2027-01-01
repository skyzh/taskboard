"""Goal outcomes, linked work, and schedule configuration."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import cache
from hashlib import sha256
import json
from uuid import uuid4
from zoneinfo import ZoneInfo

import tasks_activity_deletions as activity_deletions
from taskboard_server import goal_work, owner_progress
import tasks_core as ledger
import tasks_cue_pauses as cue_pauses
import tasks_goal_cadence as cadence
import tasks_goal_intervals as intervals
import tasks_goal_review_import as review_import
from tasks_goal_outcome_inventory import created_item, inventory, legacy_context, legacy_goal_state, legacy_work_ids
import tasks_goals as goals
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_rollouts as rollouts
import tasks_storage
import workers
from tasks_recurring import clear_move, moved_slot, moved_slots, save_move, utc, utc_text


FINAL_DECISION_CHOICES = ("Continue", "Stop")
REVIEW_PAGE_SIZE = 20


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
        idle_criterion TEXT,
        legacy_disposition_event_id BIGINT REFERENCES events (id),
        work_conversion_event_id BIGINT REFERENCES events (id)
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
    """CREATE TABLE IF NOT EXISTS goal_outcome_runs (
        goal_id TEXT NOT NULL REFERENCES goal_outcomes (goal_id),
        key TEXT NOT NULL,
        schedule_id TEXT REFERENCES goal_outcome_schedules (schedule_id),
        action TEXT NOT NULL CHECK (action IN ('advance', 'review')),
        due_at TEXT,
        start_before TEXT,
        includes_advance INTEGER NOT NULL DEFAULT 0 CHECK (includes_advance IN (0, 1)),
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


def ensure_schema(db, *, versioned=False):
    for statement in SCHEMA:
        db.execute(statement)
    if not goal_work.uses_relationships(db):
        table, lookup = goal_work.LEGACY_SCHEMA
        db.execute(table)
        if not versioned:
            db.execute(lookup)
    columns = tasks_storage.table_columns(db, "goal_outcomes")
    for name in ("legacy_disposition_event_id", "work_conversion_event_id"):
        if name not in columns:
            db.execute(f"ALTER TABLE goal_outcomes ADD COLUMN {name} BIGINT REFERENCES events (id)")
    ensure_run_columns(db)
    reconcile_legacy_milestones(db)


def ensure_run_columns(db):
    columns = tasks_storage.table_columns(db, "goal_outcome_runs")
    for name, definition in (
        ("start_before", "TEXT"),
        ("includes_advance", "INTEGER NOT NULL DEFAULT 0 CHECK (includes_advance IN (0, 1))"),
    ):
        if name not in columns:
            tasks_storage.add_column(db, "goal_outcome_runs", name, definition)


def reconcile_legacy_milestones(db):
    """Bind open migrated milestones to their exact current terminal Activity."""
    return db.execute(f"""
        UPDATE goal_outcomes SET state = terminal.disposition, legacy_disposition_event_id = terminal.id
        FROM (
            SELECT goal.goal_id, event.id,
                   CASE WHEN event.state = 'closed' OR {tasks_storage.json_kind('event.context', 'closure')} = 'object'
                        THEN 'stopped' ELSE 'completed' END AS disposition
            FROM goal_outcomes AS goal
            JOIN tasks ON tasks.id = goal.legacy_task_id AND tasks.project_prefix = goal.project
                       AND tasks.dri = goal.owner
            JOIN task_goals AS legacy ON legacy.task_id = tasks.id AND legacy.kind = 'milestone' AND legacy.retired = 0
            JOIN events AS event ON event.id = (
                SELECT MAX(id) FROM events WHERE task_id = tasks.id AND action NOT IN ('source-event', 'log')
            )
            WHERE goal.state = 'open' AND goal.legacy_disposition_event_id IS NULL
              AND (event.state = 'closed' OR (event.state = 'done' AND
                   (event.action = 'done' OR {tasks_storage.json_kind('event.context', 'closure')} = 'object')))
        ) AS terminal WHERE goal_outcomes.goal_id = terminal.goal_id
    """).rowcount


def record_legacy_goal_disposition(db, number, event, state):
    if tasks_storage.has_table(db, "goal_outcomes"):
        goal = bound_to_ticket(db, number)
        if goal is None or goal["state"] == "open":
            at = db.execute("SELECT at FROM events WHERE id = ?", (event,)).fetchone()["at"]
            cadence.end_interval_review(db, number, utc(at))
        db.execute("""
            UPDATE goal_outcomes SET state = ?, legacy_disposition_event_id = ?
            WHERE legacy_task_id = ? AND state = 'open' AND legacy_disposition_event_id IS NULL
              AND EXISTS (
                  SELECT 1 FROM tasks WHERE tasks.id = goal_outcomes.legacy_task_id
                    AND tasks.project_prefix = goal_outcomes.project AND tasks.dri = goal_outcomes.owner
              )
        """, (state, event, number))


def migration_plan(db, project, *, ticket=None):
    plan = inventory(db, project, ticket=ticket)
    payload = json.dumps(plan, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return {**plan, "digest": sha256(payload).hexdigest()}


def migrate(db, project, expected_digest, *, ticket=None):
    """Apply the reviewed legacy inventory inside the caller's write transaction."""
    plan = migration_plan(db, project, ticket=ticket)
    if plan["digest"] != expected_digest:
        raise ValueError("The goal inventory changed. Review the current dry run before migrating.")
    permitted = {"completion_check_unspecified", "linked_ticket_outside_project", "duplicate_linked_ticket"}
    if any(item["code"] not in permitted for item in plan["exceptions"]):
        raise ValueError("Resolve the blocking exceptions in the goal inventory before migrating.")
    for item in plan["items"]:
        if ticket is not None:
            saved = db.execute("""
                SELECT goal_id, project, owner FROM goal_outcomes WHERE legacy_task_id = ?
            """, (item["legacy_task_id"],)).fetchone()
            if saved is not None:
                require_migration_match(item["goal_id"], "source identity", tuple(saved),
                                        (item["goal_id"], item["project"], item["owner"]))
                continue
        _migrate_item(db, item)
    return plan


def materialize_created_goal(db, project, task_id):
    _migrate_item(db, created_item(db, project, task_id))


def _migrate_item(db, item):
    goal_id = item["goal_id"]
    fields = ("goal_id", "legacy_task_id", "project", "owner", "author", "creation_event_id", "title",
              "completion_check", "state", "deadline", "idle_criterion")
    values = (*[item[field] for field in fields[:-1]], item["idle_advance"]["criterion"])
    # This pointer comes from the same source snapshot as the saved state.
    # A retired but open legacy ticket can stop a goal without terminal Activity.
    disposition_event = item["history"]["latest_event_id"] if item["legacy_state"] in ("done", "closed") else None
    inserted = db.execute("""
        INSERT INTO goal_outcomes (goal_id, legacy_task_id, project, owner, author, creation_event_id,
                                   title, completion_check, state, deadline, idle_criterion,
                                   legacy_disposition_event_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (goal_id) DO NOTHING
    """, (*values, disposition_event))
    work_ids = {link["task_id"] for link in item["linked_work"]}
    if inserted.rowcount:
        for task_id in sorted(work_ids):
            goal_work.change(db, goal_id, task_id, "link")
    else:
        saved = db.execute("SELECT * FROM goal_outcomes WHERE goal_id = ?", (goal_id,)).fetchone()
        require_migration_match(goal_id, "details", tuple(saved[field] for field in fields), values)
        # Keep an unbound historical disposition empty on every retry.
        if saved["legacy_disposition_event_id"] is not None:
            require_migration_match(goal_id, "legacy disposition", saved["legacy_disposition_event_id"],
                                    disposition_event)
        saved_work = db.execute(goal_work.selection(db), (goal_id,))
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


def require_migration_match(goal_id, part, saved, expected):
    if saved != expected:
        raise ValueError(f"Migration conflict for {goal_id}. Its saved {part} differs from the legacy inventory.")


def migration_receipt(db, project, expected_digest=None, *, ticket=None, recurring_review=None, goal=None):
    """Use one read snapshot for planning or one writer transaction for the exact apply."""
    applying = expected_digest is not None
    transaction = tasks_storage.write if applying else tasks_storage.read
    with transaction(db):
        if not tasks_storage.has_table(db, "goal_outcomes"):
            raise ValueError("Initialize the ledger with the checked Goals release before running the migration.")
        if recurring_review is not None:
            if not tasks_storage.has_table(db, "goal_recurring_review_imports"):
                raise ValueError("Initialize the ledger with the checked Review import release.")
            plan = review_import.plan(db, project, recurring_review, goal)
            if applying and plan["digest"] != expected_digest:
                raise ValueError("The recurring Review inventory changed. Review the current dry run before migrating.")
            changed = applying and review_import.apply(db, plan, recurring_review)
            if changed:
                ledger.bump_revision(db, plan["project"])
            return {**plan, "mode": "apply" if applying else "dry-run", "changed": changed}
        if applying and ticket is None:
            ensure_schema(db)
        before = db.total_changes
        plan = (migrate(db, project, expected_digest, ticket=ticket) if applying
                else migration_plan(db, project, ticket=ticket))
        changed = db.total_changes != before
        if changed:
            ledger.bump_revision(db, plan["project"])
        return {field: plan[field] for field in ("project", "ticket", "digest", "counts", "exceptions") if field in plan} | {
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


def read_for_ticket(db, task_id, principal):
    """Read a Goal from its visible source ticket without materializing it."""
    task = ledger.find_task(db, task_id)
    if task is None or ledger.is_knowledge(task) or not ring1.visible(db, task["project_prefix"], principal):
        return None
    goal = bound_to_ticket(db, task_id)
    if goal is not None:
        if goal["project"] != task["project_prefix"]:
            return None
        return None if returned_to_work(db, goal) else goal
    if db.execute("SELECT 1 FROM task_goals WHERE task_id = ?", (task_id,)).fetchone() is None:
        return None
    return ticket_only_goal(db, task)


def ticket_only_goal(db, task):
    task_id = task["id"]
    item = created_item(db, task["project_prefix"], task_id)
    return {
        **{field: item[field] for field in ("legacy_task_id", "project", "owner", "author", "creation_event_id",
                                            "created_at", "title", "completion_check", "state", "deadline")},
        "goal_id": projects.row_reference(task),
        "idle_criterion": item["idle_advance"]["criterion"],
        "legacy_disposition_event_id": item["history"]["latest_event_id"]
        if item["legacy_state"] in ("done", "closed") else None,
        "legacy_work_ids": [link["task_id"] for link in item["linked_work"] if link["ticket"] is not None],
        "last_activity_at": db.execute(f"""
            SELECT MAX({ledger.event_time_sql('at')}) || 'Z' FROM events WHERE task_id = ? AND NOT backfill
        """, (task_id,)).fetchone()[0],
    }


def ticket_only_listing(db, project, principal):
    """Project visible Goal tickets that have no saved outcome row."""
    scope, args = ring1.visibility(db, "anchor.project_prefix", principal)
    if project is not None:
        scope += " AND anchor.project_prefix = ?"
        args += (project,)
    rows = db.execute(f"""
        SELECT anchor.id, anchor.project_prefix, anchor.project_number, anchor.title, anchor.dri,
               anchor.priority, anchor.record_kind, original.deadline, original.ticket_ids,
               creation.id AS creation_event_id, creation.at AS created_at, creation.actor AS author,
               lifecycle.id AS latest_id, lifecycle.state, lifecycle.context,
               (SELECT MAX({ledger.event_time_sql("at")}) || 'Z' FROM events
                WHERE task_id = anchor.id AND NOT backfill) AS last_activity_at,
               assessment.id AS assessment_event_id, assessment.at AS assessment_at,
               assessment.context AS assessment_context, exploration.value AS criterion,
               setup.value AS work_setup
        FROM task_goals AS original
        JOIN tasks AS anchor ON anchor.id = original.task_id
        LEFT JOIN events AS creation ON creation.id = (
            SELECT MIN(id) FROM events WHERE task_id = anchor.id AND action = 'add'
        )
        LEFT JOIN events AS lifecycle ON lifecycle.id = (
            SELECT MAX(id) FROM events WHERE task_id = anchor.id AND action NOT IN ('source-event', 'log')
        )
        LEFT JOIN board_settings AS exploration ON exploration.key = ? || CAST(anchor.id AS TEXT)
        LEFT JOIN board_settings AS setup ON setup.key = 'goal:' || anchor.project_prefix || '-' ||
            CAST(COALESCE(NULLIF(anchor.project_number, 0), anchor.id) AS TEXT) || ':work_setup'
        {goals.assessment_join(db, "anchor")}
        WHERE original.retired = 0 AND anchor.record_kind = 'work' AND {scope}
          AND NOT EXISTS (SELECT 1 FROM goal_outcomes WHERE legacy_task_id = anchor.id)
        ORDER BY anchor.project_prefix, anchor.project_number
    """, (goals.EXPLORATION_SETTING, *args)).fetchall()
    items = []
    for row in rows:
        state = legacy_goal_state(row["state"], legacy_context(row), has_event=row["latest_id"] is not None)
        items.append({
            **dict(row), "goal_id": projects.row_reference(row), "legacy_task_id": row["id"],
            "project": row["project_prefix"], "owner": row["dri"], "state": state, "completion_check": None,
            "idle_criterion": row["criterion"], "legacy_work_ids": legacy_work_ids(row["ticket_ids"]) or [],
            "legacy_disposition_event_id": row["latest_id"] if row["state"] in ("done", "closed") else None,
        })
    return items


def bound_to_ticket(db, task_id):
    return db.execute("SELECT * FROM goal_outcomes WHERE legacy_task_id = ?", (task_id,)).fetchone()


def returned_to_work(db, goal):
    return ("work_conversion_event_id" in goal.keys() and goal["work_conversion_event_id"] is not None
            and ledger.task_goal_kind(db, goal["legacy_task_id"]) is None)


def retain_legacy_runs(db, goal):
    history, bindings = _run_history(db, goal, None, _legacy_ticket(db, goal, goal["owner"]))
    db.execute(f"""
        INSERT INTO goal_outcome_runs (goal_id, key, schedule_id, action, completed_at, completed_event_id)
        SELECT goal_id, key, schedule_id, action, completed_at, completed_event_id FROM ({history}) AS history
        WHERE due_at IS NULL AND completed_event_id IS NOT NULL ON CONFLICT (goal_id, key) DO NOTHING
    """, bindings)


def listing(db, project, principal, *, owner=None, owners=None, open_only=False):
    scope, bindings = ring1.visibility(db, "goal_outcomes.project", principal)
    anchor_scope, anchor_bindings = ring1.visibility(db, "anchor.project_prefix", principal)
    import_scope, import_bindings = review_import.visible_history(db, principal, "goal_outcomes.project")
    if project is not None:
        scope += " AND goal_outcomes.project = ?"
        bindings += (project,)
    if owner is not None:
        scope += " AND goal_outcomes.owner = ?"
        bindings += (owner,)
    if owners is not None:
        if not owners:
            return []
        scope += f" AND goal_outcomes.owner IN ({', '.join('?' for _ in owners)})"
        bindings += tuple(owners)
    if open_only:
        scope += " AND goal_outcomes.state = 'open'"
    # Goal tickets carry legacy activity and decisions. Native runs also have
    # recorded transitions that need no Activity event, such as a missed run.
    return db.execute(f"""
        SELECT goal_outcomes.*, (
            SELECT creation.at FROM events AS creation JOIN tasks AS anchor ON anchor.id = creation.task_id
            WHERE creation.id = goal_outcomes.creation_event_id AND {anchor_scope}
        ) AS created_at, (
            SELECT MAX({ledger.event_time_sql("activity.at")}) || 'Z'
            FROM (
                SELECT events.at FROM tasks AS anchor JOIN events ON events.task_id = anchor.id
                WHERE anchor.id = goal_outcomes.legacy_task_id AND {anchor_scope} AND NOT events.backfill
                UNION ALL
                SELECT events.at FROM events JOIN tasks AS anchor ON anchor.id = events.task_id
                WHERE events.id = goal_outcomes.creation_event_id AND {anchor_scope}
                UNION ALL
                SELECT delivered_at FROM goal_outcome_runs AS native
                WHERE native.goal_id = goal_outcomes.goal_id AND {review_import.NATIVE}
                UNION ALL
                SELECT started_at FROM goal_outcome_runs AS native
                WHERE native.goal_id = goal_outcomes.goal_id AND {review_import.NATIVE}
                UNION ALL
                SELECT completed_at FROM goal_outcome_runs AS native
                WHERE native.goal_id = goal_outcomes.goal_id AND {import_scope}
                UNION ALL
                SELECT missed_at FROM goal_outcome_runs AS native
                WHERE native.goal_id = goal_outcomes.goal_id AND {review_import.NATIVE}
            ) AS activity
        ) AS last_activity_at, health_source.project_number AS source_ticket_number,
          assessment.id AS assessment_event_id, assessment.at AS assessment_at,
          assessment.context AS assessment_context
        FROM goal_outcomes
        LEFT JOIN tasks AS health_source ON health_source.id = goal_outcomes.legacy_task_id
            AND health_source.project_prefix = goal_outcomes.project
        {goals.assessment_join(db, "health_source")}
        WHERE {scope} ORDER BY goal_outcomes.project, goal_id
    """, (*anchor_bindings, *anchor_bindings, *anchor_bindings, *import_bindings, *bindings)).fetchall()


def can_edit(db, goal, principal):
    return principal is not None and (principal == goal["owner"] or projects.manages(db, goal["project"], principal))


def owner_transfer_advisory(goal, actor):
    if goal["owner"] != actor:
        return "This Goal belongs to someone else. Transferring it changes its owner."
    return None


def _goal_evidence_anchor(db, goal):
    if goal["legacy_task_id"] is not None:
        return _activity_anchor(db, goal)
    creation = db.execute("SELECT task_id FROM events WHERE id = ?", (goal["creation_event_id"],)).fetchone()
    anchor = ledger.find_task(db, creation["task_id"]) if creation else None
    if anchor is None or projects.row_project(anchor) != goal["project"] or ledger.is_knowledge(anchor):
        raise ValueError("This Goal needs an Activity anchor in its project to record signed evidence.")
    return anchor


def _check_transfer_destination(db, anchor, kind, recipient):
    if kind is None:
        raise ValueError("Choose an active Goal with a current source ticket.")
    for row in goals.goal_rows(db, [recipient], projects.row_project(anchor), kind):
        if kind != "milestone" or row["summary"] == anchor["title"]:
            raise ValueError("The recipient already has a Goal in this project of the same kind and name."
                             if kind == "milestone" else f"The recipient already has a {kind} Goal in this project.")


def transfer_owner(db, goal, actor, recipient, *, expected_owner, note, at):
    """Change live Goal responsibility within the caller's signed write transaction."""
    goal_id = goal["goal_id"]
    if goal["state"] != "open" or returned_to_work(db, goal):
        raise ValueError("Choose an open Goal to transfer.")
    if recipient == expected_owner:
        raise ValueError("Choose a different Goal owner.")
    anchor = _goal_evidence_anchor(db, goal)
    transfer = {"goal_id": goal_id, "previous_owner": expected_owner, "owner": recipient}
    advisory = owner_transfer_advisory({"owner": expected_owner}, actor)
    if goal["owner"] != expected_owner:
        event = db.execute(f"""
            SELECT id, actor, context FROM events WHERE task_id = ? AND action = 'log'
              AND {tasks_storage.json_value('context', 'goal_owner_transfer.goal_id')} = ?
            ORDER BY id DESC LIMIT 1
        """, (anchor["id"], goal_id)).fetchone()
        if (goal["owner"] == recipient and event is not None and event["actor"] == actor
                and ledger.event_context(event).get("goal_owner_transfer") == transfer
                and ledger.event_context(event).get("activity_details") == note):
            return {**transfer, "event_id": event["id"], "advisory": advisory, "changed": False}
        raise ValueError("This Goal's owner changed. Refresh the Goal before transferring it.")
    if goal["legacy_task_id"] is not None:
        number = anchor["id"]
        if anchor["dri"] != expected_owner or anchor["state"] in ("done", "closed"):
            raise ValueError("The Goal and its source ticket must have the same owner and be open.")
        _check_transfer_destination(db, anchor, ledger.task_goal_kind(db, number), recipient)
        if "legacy_work_ids" in goal.keys():
            materialize_created_goal(db, goal["project"], number)
            goal = bound_to_ticket(db, number)
            goal_id = goal["goal_id"]
            transfer["goal_id"] = goal_id
        # Keep the original signed receipts when the legacy reader begins sourcing new receipts
        # from the new owner. Preserve elapsed interval history without retiring its current slot.
        retain_legacy_runs(db, goal)
        if not (goals.read_work_setup(db, goal_id) or {}).get("review_schedule_id"):
            schedule = intervals.read(db, number)
            intervals.preserve_history(db, expected_owner, number, projects.row_reference(anchor),
                                       schedule, schedule, utc(at))
        db.execute("UPDATE tasks SET dri = ? WHERE id = ?", (recipient, number))
    db.execute("UPDATE goal_outcomes SET owner = ? WHERE goal_id = ?", (recipient, goal_id))
    event_id = ledger.record(
        db, anchor["id"], "log", actor, anchor["state"], "Goal ownership transferred.",
        anchor["waiting_on"], [], {
            "goal_owner_transfer": transfer, "previous_dri": expected_owner, "next_dri": recipient,
            "activity_details": note,
        }, at=at,
    )
    return {**transfer, "event_id": event_id, "advisory": advisory, "changed": True}


def linked_work(db, goal_id, principal, *, event_evidence=None, legacy_work_ids=None, progress_targets=None):
    if legacy_work_ids is None:
        selection, parameters = goal_work.selection(db), (goal_id,)
    elif legacy_work_ids:
        selection = ", ".join("?" for _ in legacy_work_ids)
        parameters = tuple(legacy_work_ids)
    else:
        return []
    scope, bindings = ring1.visibility(db, "current.project_prefix", principal)
    plans = principal is not None and event_evidence is not None and tasks_storage.has_table(db, "ticket_rollouts")
    plan_join = """
        LEFT JOIN ticket_rollouts AS rollout ON rollout.task_id = current.id
        LEFT JOIN events AS plan ON plan.id = rollout.event_id AND plan.task_id = current.id
    """ if plans else ""
    rows = db.execute(f"""
        WITH current AS ({ledger.current_tasks_sql(db)})
        SELECT current.*{", plan.context AS rollout_context" if plans else ""} FROM current
        {plan_join}
        WHERE current.id IN ({selection}) AND {scope} ORDER BY current.project_prefix, current.project_number, current.id
    """, (*parameters, *bindings)).fetchall()
    outcomes = {}
    if event_evidence is not None and rows:
        # Use one scoped query for this goal even when its link set exceeds a bind parameter limit.
        scope, bindings = ring1.visibility(db, "tasks.project_prefix", principal)
        events = db.execute(f"""
            SELECT events.* FROM tasks
            JOIN events ON events.id = (
                SELECT MAX(id) FROM events WHERE task_id = tasks.id AND
                    (action IN ('done', 'decide') OR {tasks_storage.json_kind('context', 'closure')} = 'object')
            )
            WHERE tasks.id IN ({selection}) AND {scope}
        """, (*parameters, *bindings)).fetchall()
        evidence = event_evidence(events)
        outcomes = {event["task_id"]: evidence[event["id"]] for event in events}
    items = _work_items(db, rows, principal, progress_targets, outcomes if event_evidence is not None else None)
    if plans:
        for row, item in zip(rows, items, strict=True):
            if stages := rollouts.saved_stages(row["rollout_context"]):
                item["rollout_stages"] = stages
    return items


def _work_items(db, rows, principal, progress_targets, outcomes=None):
    items = [{
        "ticket": projects.row_reference(row), "title": row["title"], "owner": row["dri"],
        "state": row["display_state"],
        **({"brief": row["brief"], "outcome": outcomes.get(row["id"])} if outcomes is not None else {}),
    } for row in rows]
    targets = [(row["id"], item) for row, item in zip(rows, items, strict=True) if item["state"] == "in_progress"]
    if progress_targets is None:
        owner_progress.attach(db, targets, principal)
    else:
        progress_targets.extend(targets)
    return items


def linked_goals(db, task_id, principal):
    scope, bindings = ring1.visibility(db, "goal.project", principal)
    return [{
        "goal_id": row["goal_id"], "project": row["project"], "title": row["title"],
        "ticket": projects.row_reference(row) if row["id"] is not None and row["active_anchor"] else None,
        **({"legacy_ticket": projects.row_reference(row)} if row["id"] is not None and not row["active_anchor"] else {}),
    } for row in db.execute(f"""
        SELECT goal.goal_id, goal.project, goal.title, anchor.id, anchor.project_prefix, anchor.project_number,
               (goal.work_conversion_event_id IS NULL OR EXISTS (
                    SELECT 1 FROM task_goals WHERE task_id = anchor.id AND retired = 0
               )) AS active_anchor
        FROM {goal_work.source(db)} AS link JOIN goal_outcomes AS goal ON goal.goal_id = link.goal_id
        LEFT JOIN tasks AS anchor ON anchor.id = goal.legacy_task_id AND anchor.project_prefix = goal.project
                                AND anchor.record_kind = 'work'
        WHERE link.task_id = ? AND {scope}
        ORDER BY goal.project, goal.goal_id
    """, (task_id, *bindings))]


def change_link(db, goal_id, task_id, change):
    changed = goal_work.change(db, goal_id, task_id, change)
    if change == "unlink" and changed:
        goals.remove_legacy_ticket(db, goal_id, task_id)
    return changed


def sync_legacy_settings(db, task_id, title, *, dated=None):
    """Keep explicit legacy edits on the matching source goal, preserving native-only links."""
    if not tasks_storage.has_table(db, "goal_outcomes"):
        return
    goal = db.execute("""
        SELECT goal.goal_id FROM goal_outcomes AS goal
        JOIN tasks AS anchor ON anchor.id = goal.legacy_task_id
            AND anchor.project_prefix = goal.project AND anchor.dri = goal.owner
        WHERE anchor.id = ?
    """, (task_id,)).fetchone()
    if goal is None:
        return
    goal_id = goal["goal_id"]
    if dated is None:
        db.execute("UPDATE goal_outcomes SET title = ? WHERE goal_id = ?", (title, goal_id))
        return
    deadline, saved_ids, current_ids = dated
    db.execute("UPDATE goal_outcomes SET title = ?, deadline = ? WHERE goal_id = ?", (title, deadline, goal_id))
    try:
        previous_ids = {number for number in json.loads(saved_ids) if type(number) is int}
    except (TypeError, ValueError):
        previous_ids = set()
    current_ids = set(current_ids)
    for removed in previous_ids - current_ids:
        change_link(db, goal_id, removed, "unlink")
    added = sorted(current_ids - previous_ids)
    if added:
        placeholders = ", ".join("?" for _ in added)
        for row in db.execute(f"""
            SELECT id FROM tasks WHERE id IN ({placeholders}) AND id <> ?
                AND (record_kind = 'work' OR record_kind IS NULL)
        """, (*added, task_id)).fetchall():
            change_link(db, goal_id, row["id"], "link")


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


def review_cursor(schedule, instant):
    """Consume the scheduled local slot even if this Review ran earlier in the day."""
    if schedule["action"] != "review" or schedule["cadence"] != "daily":
        return instant
    zone = ZoneInfo(schedule["time_zone"])
    day = instant.astimezone(zone).date()
    return max(instant, goals.review_slot(day, schedule["local_time"], time_zone=zone))


def latest_review_due(db, schedule_id):
    value = db.execute("""
        SELECT MAX(due_at) FROM goal_outcome_runs WHERE schedule_id = ? AND action = 'review'
    """, (schedule_id,)).fetchone()[0]
    return utc(value) if value else None


def move_next(db, goal, principal, schedule_id, target, now):
    schedule = presented_schedule(db, goal, principal, schedule_id, now)
    if not schedule or not schedule["next_at"] or schedule["state"] != "active":
        raise ValueError("Choose an active schedule with a next run.")
    legacy = "legacy_ticket" in schedule
    key = f"legacy:{goal['legacy_task_id']}" if legacy else schedule_id
    move = moved_slot(db, key)
    if legacy and move and utc(move["following"]) <= now:
        move = None
    original = move["original"] if move else schedule["next_at"]
    if utc(target) <= now or utc(schedule["next_at"]) <= now:
        raise ValueError("Move a future run to a future time.")
    if schedule["stop_after"] and max(target, original) >= schedule["stop_after"]:
        raise ValueError("Keep the next run before the final Review.")
    if legacy and schedule["cadence"] == "daily":
        # A completed legacy Review consumes its Pacific date, even before the usual clock time.
        original_day = utc(original).astimezone(goals.PACIFIC).date()
        target_day = utc(target).astimezone(goals.PACIFIC).date()
        if target_day < original_day:
            raise ValueError("The earlier daily Review was already completed. Choose a later day.")
        following = utc_text(goals.review_slot(target_day + timedelta(days=1), schedule["local_time"]))
    else:
        if schedule["action"] == "review" and schedule["cadence"] == "daily":
            last = latest_review_due(db, schedule_id)
            zone = ZoneInfo(schedule["time_zone"])
            if last and utc(target).astimezone(zone).date() <= last.astimezone(zone).date():
                raise ValueError("This daily Review already has a run on that date. Choose a later day.")
        boundary = max(utc(original), review_cursor(schedule, utc(target)))
        following = next_at(schedule, boundary) or schedule["stop_after"]
    save_move(db, key, original, target, following)
    return following


def review_start_boundary(schedule, due):
    successor = next_at(schedule, utc(due))
    stop = schedule["stop_after"]
    bounds = [utc(value) for value in (successor, stop) if value is not None]
    return min(bounds) if bounds else None


def save_schedule(db, goal_id, schedule_id, config, now, *, request_key=None, reuse=False):
    fields = ("action", "state", "cadence", "time_zone", "local_time", "cadence_hours", "anchor_at", "stop_after", "prompt")
    values = tuple(config[field] for field in fields)
    if schedule_id is None:
        # The board writer serializes this lookup and insert on both databases.
        if request_key is not None:
            identity = json.dumps([goal_id, request_key]).encode()
            schedule_id = "S-" + sha256(identity).hexdigest()[:32]
            saved = db.execute("SELECT * FROM goal_outcome_schedules WHERE schedule_id = ?", (schedule_id,)).fetchone()
            if saved is not None:
                if tuple(saved[field] for field in fields) != values:
                    raise ValueError("This schedule request key already identifies a different schedule.")
                return schedule_id, False
        else:
            if reuse:
                for saved in db.execute("""
                    SELECT * FROM goal_outcome_schedules WHERE goal_id = ? AND legacy = 0 ORDER BY schedule_id
                """, (goal_id,)):
                    if tuple(saved[field] for field in fields) == values:
                        return saved["schedule_id"], False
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
    clear_move(db, schedule_id)
    resumed_at = previous["resumed_at"]
    schedule_timing = ("action", "cadence", "time_zone", "local_time", "cadence_hours", "anchor_at")
    if config["state"] == "active" and (previous["state"] != "active" or any(
        config[field] != previous[field] for field in schedule_timing
    )):
        if config["action"] == "review" and config["cadence"] == "daily":
            last = latest_review_due(db, schedule_id)
            if last:
                now = max(now, review_cursor(config, last))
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
    # The standalone operator tick can run before the application migrates the ledger.
    ensure_run_columns(db)
    as_of = utc(as_of)
    scope, args = ("AND goal.project = ?", (project,)) if project is not None else ("", ())
    scope += f" AND {projects.active_sql('goal.project')}"
    schedules = db.execute(f"""
        SELECT schedule.*, goal.project, setup.value AS work_setup, (
            SELECT MAX(run.due_at) FROM goal_outcome_runs AS run WHERE run.schedule_id = schedule.schedule_id
        ) AS last_due_at
        FROM goal_outcome_schedules AS schedule JOIN goal_outcomes AS goal ON goal.goal_id = schedule.goal_id
        LEFT JOIN board_settings AS setup ON setup.key = 'goal:' || goal.goal_id || ':work_setup'
        WHERE goal.state = 'open' AND schedule.state = 'active' AND schedule.legacy = 0 {scope}
        ORDER BY schedule.schedule_id
    """, args).fetchall()
    issued = []
    for schedule in schedules:
        schedule_id = schedule["schedule_id"]
        goal_id = schedule["goal_id"]
        # Completion time can be later than several scheduled slots. Advance by due time.
        start = max(utc(value) for value in (
            schedule["resumed_at"], schedule["last_due_at"],
        ) if value is not None)
        stop_after = utc(schedule["stop_after"]) if schedule["stop_after"] is not None else None
        setup = json.loads(schedule["work_setup"]) if schedule["work_setup"] is not None else {}
        includes_advance = (
            schedule["action"] == "review"
            and setup.get("advance_mode") == "with_review"
        )
        move = moved_slot(db, schedule_id)
        due = move["target"] if move else next_at(schedule, start)
        while due is not None and utc(due) <= as_of and (stop_after is None or utc(due) < stop_after):
            if includes_advance and stop_after is not None and stop_after <= as_of:
                break
            action = schedule["action"]
            key = f"{action}:{goal_id}:{schedule_id}:{due}"
            if move:
                # An earlier replacement consumes the original slot as well, including on later ticks.
                start = max(utc(move["original"]), review_cursor(schedule, utc(due)))
                db.execute("UPDATE goal_outcome_schedules SET resumed_at = ? WHERE schedule_id = ?",
                           (utc_text(start), schedule_id))
                clear_move(db, schedule_id)
                move = None
            else:
                start = utc(due)
            issue_run(db, schedule, key, action, due, recorded_at, includes_advance=includes_advance,
                      replaced_through=start)
            issued.append({"project": schedule["project"], "goal_id": goal_id, "key": key})
            due = next_at(schedule, start)
        if stop_after is not None and stop_after <= as_of:
            due = utc_text(stop_after)
            key = f"final-review:{goal_id}:{schedule_id}:{due}"
            issue_run(db, schedule, key, "review", due, recorded_at)
            issued.append({"project": schedule["project"], "goal_id": goal_id, "key": key})
            db.execute("UPDATE goal_outcome_schedules SET state = 'canceled' WHERE schedule_id = ?", (schedule_id,))
    return issued


def issue_run(db, schedule, key, action, due, recorded_at, *, includes_advance=False, replaced_through=None):
    db.execute("""
        UPDATE goal_outcome_runs SET missed_at = ?
        WHERE schedule_id = ? AND due_at < ? AND completed_at IS NULL AND missed_at IS NULL
          AND (includes_advance = 0 OR ?)
    """, (recorded_at, schedule["schedule_id"], due, key.startswith("final-review:")))
    start_before = None
    if includes_advance:
        start_before = utc_text(utc(schedule["stop_after"])) if schedule["stop_after"] is not None else None
    elif action == "review" and not key.startswith("final-review:"):
        boundary = review_start_boundary(schedule, replaced_through or due)
        start_before = utc_text(boundary) if boundary is not None else None
    db.execute("""
        INSERT INTO goal_outcome_runs (goal_id, key, schedule_id, action, due_at, start_before, includes_advance)
        VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING
    """, (schedule["goal_id"], key, schedule["schedule_id"], action, due, start_before, int(includes_advance)))


# A later slot has its own receipt but cannot overtake unfinished combined work.
EARLIER_COMBINED = """EXISTS (
    SELECT 1 FROM goal_outcome_runs AS prior
    WHERE prior.goal_id = run.goal_id AND prior.schedule_id = run.schedule_id AND prior.due_at < run.due_at
      AND prior.includes_advance = 1 AND prior.completed_at IS NULL AND prior.missed_at IS NULL
)"""


def _typed_run(db, goal_id, key):
    run = db.execute(f"""
        SELECT run.*, schedule.state AS schedule_state, {EARLIER_COMBINED} AS blocked_by_prior
        FROM goal_outcome_runs AS run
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


def record_assessment(db, goal, assessment, links, request_key, at):
    """Record owner evidence on an open Goal independently of its scheduled runs."""
    source = goal["legacy_task_id"]
    if source is not None:
        anchor = _activity_anchor(db, goal)
        if anchor["dri"] != goal["owner"] or anchor["state"] in ("done", "closed"):
            raise ValueError("The Goal and its source ticket must have the same owner and be open.")
        subject = "ticket"
    else:
        anchor = _goal_evidence_anchor(db, goal)
        subject = "goal:" + goal["goal_id"]

    marker = {"subject": subject, "request_key": request_key}
    filters = ""
    bindings = [anchor["id"], goal["owner"], subject]
    if request_key is not None:
        filters = f"AND {tasks_storage.json_value('context', 'goal_assessment_submission.request_key')} = ?"
        bindings.append(request_key)
    saved = db.execute(f"""
        SELECT id, at, context, links FROM events
        WHERE task_id = ? AND actor = ? AND action = 'log'
          AND {tasks_storage.json_kind('context', 'goal_assessment')} = 'object'
          AND {tasks_storage.json_value('context', 'goal_assessment_submission.subject')} = ?
          {filters}
        ORDER BY {ledger.event_time_sql("at")} DESC, id DESC LIMIT 1
    """, bindings).fetchone()
    if saved is not None:
        context = ledger.event_context(saved)
        if context["goal_assessment"] == assessment and json.loads(saved["links"]) == [list(link) for link in links]:
            return goals.present_event_assessment(context, saved["at"], saved["id"]), False
        if request_key is not None:
            raise ValueError("This assessment request key already has a different saved submission.")

    context = {"goal_assessment": assessment, "goal_assessment_submission": marker}
    status = {"on_track": "On track", "at_risk": "At risk"}[assessment["status"]]
    event = ledger.record(
        db, anchor["id"], "log", goal["owner"], anchor["state"], f"Goal health assessed: {status}.",
        anchor["waiting_on"], links, context, at=at,
    )
    return goals.present_event_assessment(context, at, event), True


def park_between_runs(db, anchor, owner, event, at, *, due_at):
    """Keep the exact outcome receipt separate from the ticket transition."""
    if (anchor["state"] != "in_progress" or anchor["current_action"] != "start"
            or anchor["dri"] != owner):
        return
    number, project = anchor["id"], projects.row_project(anchor)
    if not ledger.task_goal_kind(db, number) or goals.active_exploration_criterion(db, number) is not None:
        return
    # A Start before this slot belongs to earlier work unless this same
    # session already settled another run that was due when it started.
    if anchor["at"] < due_at and not db.execute("""
        SELECT 1 FROM goal_outcome_runs AS run JOIN goal_outcomes AS goal ON goal.goal_id = run.goal_id
        WHERE goal.legacy_task_id = ? AND run.due_at <= ? AND run.completed_event_id > ?
    """, (number, anchor["at"], anchor["event_id"])).fetchone():
        return
    # A progress update, active step, delegated work or timed acknowledgment
    # belongs to the owner, not to the schedule.
    if (any(step["started_at"] and not step["checked"] and not step["outcome"]
            for step in ledger.checklist_rows(db, number))
            or any(run["status"] in ("planned", "running", "reported") for run in workers.task_runs(db, number))
            or any(row["id"] == number for row in cue_pauses.active(db, owner, at, "stalled"))):
        return
    scheduled = db.execute("""
        SELECT 1 FROM goal_outcome_schedules AS schedule
        JOIN goal_outcomes AS goal ON goal.goal_id = schedule.goal_id
        WHERE goal.legacy_task_id = ? AND goal.state = 'open' AND goal.owner = ?
          AND schedule.state = 'active' AND schedule.legacy = 0
    """, (number, owner)).fetchone()
    if not scheduled and not goals.criterion_review_schedule(db, number):
        return
    if any(run["id"] == number for run in actionable_runs(db, owner, project=project, principal=owner, at=at)):
        return
    now = utc(at).astimezone(goals.PACIFIC)
    if any(item["ticket"] == projects.row_reference(anchor) for item in cadence.occurrences(db, owner, project, now)):
        return
    # A Park following a Start normally counts as a legacy Review. Only the
    # explicit receipt above should count, even when this was an Advance.
    ledger.record(db, number, "park", owner, "parked", "Scheduled work complete. Resume at the next run.",
                  None, [], {"goal_explore_only": True, "goal_completion_event": event}, at=at)


def record_run_transition(db, goal, key, stage, at, note, details, links, *, assessment=None,
                          force_without_assessment=False):
    """Append signed evidence for one typed run within the caller's write transaction."""
    run = _typed_run(db, goal["goal_id"], key)
    review = stage == "complete" and run["action"] == "review"
    goals.validate_review_completion_input(review, assessment, force_without_assessment)
    time_column, event_column = {
        "start": ("started_at", "started_event_id"), "complete": ("completed_at", "completed_event_id"),
    }[stage]
    if run[time_column] is not None:
        receipt = {"key": key, "event_id": run[event_column], time_column: run[time_column]}
        if review:
            event = db.execute("SELECT context FROM events WHERE id = ?", (run[event_column],)).fetchone()
            context = ledger.event_context(event) if event is not None else {}
            if not goals.missing_review_assessment_fields(assessment) and assessment != context.get("goal_assessment"):
                raise ValueError("This Review already has a saved result.")
            if context.get("force_without_assessment"):
                receipt["force_without_assessment"] = True
        return receipt, False
    if (goal["state"] != "open" or run["missed_at"] is not None or run["completed_at"] is not None
            or run["due_at"] > at):
        raise ValueError("This goal run is no longer actionable.")
    if run["blocked_by_prior"]:
        raise ValueError("Complete the earlier combined Review and Advance on this schedule first.")
    if stage == "start" and run["schedule_state"] != "active" and not key.startswith("final-review:"):
        raise ValueError("The schedule no longer offers this goal run.")
    if stage == "start" and run["action"] == "review" and not key.startswith("final-review:"):
        if run["start_before"] is not None:
            boundary = utc(run["start_before"])
        elif not run["includes_advance"]:
            # Runs issued before the boundary was saved use their existing schedule.
            schedule = db.execute("SELECT * FROM goal_outcome_schedules WHERE schedule_id = ?",
                                  (run["schedule_id"],)).fetchone()
            boundary = review_start_boundary(schedule, run["due_at"])
        else:
            boundary = None
        if boundary is not None and utc(at) >= boundary:
            raise ValueError("This scheduled Review run is outside its Start window.")
    if stage == "complete" and run["started_at"] is None:
        raise ValueError("Start this exact goal run before recording its outcome.")
    anchor = _activity_anchor(db, goal)
    context = {"goal_run": {"goal_id": goal["goal_id"], "key": key, "action": run["action"], "stage": stage}}
    if details is not None:
        context["activity_details"] = details
    if review:
        context.update(goals.review_completion_context(assessment, force_without_assessment))
    event = ledger.record(
        db, anchor["id"], "log", goal["owner"], anchor["state"], note or f"Started goal {run['action']} run.",
        anchor["waiting_on"], links, context, at=at,
    )
    db.execute(f"""
        UPDATE goal_outcome_runs SET {time_column} = ?, {event_column} = ?
        WHERE goal_id = ? AND key = ?
    """, (at, event, goal["goal_id"], key))
    if stage == "complete":
        park_between_runs(db, anchor, goal["owner"], event, at, due_at=run["due_at"])
    receipt = {"key": key, "event_id": event, time_column: at}
    if context.get("force_without_assessment"):
        receipt["force_without_assessment"] = True
    return receipt, True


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
    if goal["state"] != "open" or run["completed_event_id"] <= (goal["work_conversion_event_id"] or 0):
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
    if not final_decision_open(goal, run):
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
        cadence.end_interval_review(db, goal["legacy_task_id"], utc(at))
        db.execute("UPDATE goal_outcomes SET state = 'stopped' WHERE goal_id = ?", (run["goal_id"],))
    return True


def final_decision_open(goal, run):
    return goal["state"] == "open" and run["decision_requested_event_id"] > (goal["work_conversion_event_id"] or 0)


def _present_final_decision(db, run, goal, principal):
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
    state = "answered" if answer else "open" if final_decision_open(goal, run) else "closed"
    return {
        "ticket": ticket, "report_event_id": run["completed_event_id"], "requested_event_id": request["id"],
        "answered_event_id": answer["id"] if answer else None, "state": state, "choice": choice,
        "choices": list(FINAL_DECISION_CHOICES), "can_answer": state == "open" and request["waiting_on"] == principal,
    }


def final_decision(db, goal, key, principal):
    run = _final_report_run(db, goal, key)
    return _present_final_decision(db, run, goal, principal)


def actionable_runs(db, owner, *, project, principal, at, delivery=False):
    """Select exact typed runs supported by the current ticket-based evidence path."""
    if not tasks_storage.has_table(db, "goal_outcome_runs"):
        return []
    owner_visible, owner_args = ring1.visibility(db, "goal.project", owner)
    viewer_visible, viewer_args = ring1.visibility(db, "goal.project", principal)
    filters = [owner_visible, viewer_visible, projects.active_sql("goal.project")]
    bindings = [*owner_args, *viewer_args]
    if project is not None:
        filters.append("goal.project = ?")
        bindings.append(project)
    if delivery:
        # The current mixed sender validates ownership and records acceptance against the anchor.
        filters.append("anchor.dri = goal.owner AND run.started_at IS NULL")
    rows = db.execute(f"""
        SELECT run.key, run.goal_id, run.action, run.due_at, run.started_at, run.includes_advance, goal.title,
               anchor.id, anchor.project_prefix, anchor.project_number
        FROM goal_outcome_runs AS run
        JOIN goal_outcome_schedules AS schedule
            ON schedule.goal_id = run.goal_id AND schedule.schedule_id = run.schedule_id
        JOIN goal_outcomes AS goal ON goal.goal_id = run.goal_id
        JOIN tasks AS anchor ON anchor.id = goal.legacy_task_id AND anchor.project_prefix = goal.project
        WHERE goal.owner = ? AND goal.state = 'open' AND schedule.legacy = 0
          AND run.due_at <= ? AND run.completed_at IS NULL AND run.missed_at IS NULL
          AND NOT {EARLIER_COMBINED}
          AND (schedule.state = 'active' OR run.key LIKE 'final-review:%')
          AND {" AND ".join(filters)}
        ORDER BY run.action <> 'review', run.due_at, run.key
    """, (owner, at, *bindings))
    return [{
        "id": row["id"], "ticket": projects.row_reference(row),
        "includes_advance": bool(row["includes_advance"]),
        **{field: row[field] for field in ("goal_id", "key", "action", "title", "due_at", "started_at")},
    } for row in rows if projects.current_cue(db, row["project_prefix"], row["due_at"])]


def _receipt_before_transfer(goal_id):
    return f"""EXISTS (
        SELECT 1 FROM events AS transfer
        WHERE transfer.task_id = receipt.task_id AND transfer.action = 'log'
          AND {tasks_storage.json_value('transfer.context', 'goal_owner_transfer.goal_id')} = {goal_id}
          AND {tasks_storage.json_value('transfer.context', 'goal_owner_transfer.previous_owner')} = receipt.recipient
          AND {ledger.event_time_sql("receipt.observed_at")} <= {ledger.event_time_sql("transfer.at")}
    )"""


def _run_history(db, goal, principal, legacy_ticket, *, completed_event_id=None):
    goal_id = goal["goal_id"]
    stored_goal_id = None if "legacy_work_ids" in goal.keys() else goal_id
    import_scope, import_bindings = review_import.visible_history(db, principal, "?", (goal["project"],))
    history = f"""
        SELECT goal_id, key, schedule_id, action, due_at, includes_advance, delivered_at, delivered_event_id,
               started_at, started_event_id, completed_at, completed_event_id, missed_at,
               missed_event_id, decision_task_id, decision_requested_event_id, decision_answered_event_id
        FROM goal_outcome_runs AS native WHERE goal_id = ? AND {import_scope}
    """
    parameters = (stored_goal_id, *import_bindings)
    if completed_event_id is not None:
        history += " AND native.completed_event_id = ?"
        parameters += (completed_event_id,)
    if legacy_ticket is not None:
        # The legacy completion endpoint already records a durable, retry-safe receipt.
        # Use that receipt for gaps after migration and keep any stored run for its key.
        legacy_key = f"{tasks_storage.json_value('events.context', 'goal_occurrence')}"
        exact_key = "" if completed_event_id is None else f"""
                       AND {legacy_key} = (
                           SELECT {tasks_storage.json_value('completion.context', 'goal_occurrence')}
                           FROM events AS completion WHERE completion.id = ?
                       )"""
        exact_event = "AND receipt.id = ?" if completed_event_id is not None else ""
        exact_args = (completed_event_id,) if completed_event_id is not None else ()
        history += f"""
            UNION ALL
            SELECT ? AS goal_id, receipt.key, schedule.schedule_id,
                   CASE WHEN receipt.key LIKE 'review:%' THEN 'review' ELSE 'advance' END AS action,
                   NULL AS due_at, 0 AS includes_advance, NULL AS delivered_at, NULL AS delivered_event_id,
                   NULL AS started_at, NULL AS started_event_id,
                   events.at AS completed_at, events.id AS completed_event_id,
                   NULL AS missed_at, NULL AS missed_event_id, NULL AS decision_task_id,
                   NULL AS decision_requested_event_id, NULL AS decision_answered_event_id
            FROM (
                SELECT MIN(legacy.id) AS id, legacy.key
                FROM (
                    SELECT events.id, {legacy_key} AS key
                    FROM events JOIN tasks AS anchor ON anchor.id = events.task_id
                    WHERE anchor.id = ? AND anchor.project_prefix = ?
                      AND events.action = 'log' AND events.actor = ? {exact_key}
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
            ) {exact_event}
        """
        parameters += (goal_id, goal["legacy_task_id"], goal["project"], goal["owner"], *exact_args,
                       f"explore:{legacy_ticket}:_%",
                       f"review:{legacy_ticket}:_%", f"{stored_goal_id}-review" if stored_goal_id is not None else None,
                       stored_goal_id, *exact_args)
    if principal is None or legacy_ticket is None or not tasks_storage.has_table(db, "goal_wake_receipts"):
        return f"SELECT history.*, NULL AS app_accepted_at FROM ({history}) AS history", parameters
    visible, visible_args = ring1.visibility(db, "anchor.project_prefix", principal)
    return f"""
        WITH history AS ({history})
        SELECT history.*, (
            SELECT MIN(receipt.observed_at) FROM goal_wake_receipts AS receipt
            JOIN tasks AS anchor ON anchor.id = receipt.task_id
            WHERE receipt.occurrence_key = history.key AND receipt.task_id = ?
              AND receipt.acceptance = 'accepted' AND receipt.attempts > 0
              AND (receipt.recipient = COALESCE(completion.actor, ?) OR {_receipt_before_transfer("history.goal_id")})
              AND anchor.project_prefix = ? AND {visible}
        ) AS app_accepted_at
        FROM history
        LEFT JOIN events AS completion ON completion.id = history.completed_event_id
    """, (*parameters, goal["legacy_task_id"], goal["owner"], goal["project"], *visible_args)


def _present_run(db, goal, row, principal):
    run = dict(row)
    run["includes_advance"] = bool(run["includes_advance"])
    if run["app_accepted_at"] is None:
        del run["app_accepted_at"]
    run["final_report_decision"] = (
        _present_final_decision(db, row, goal, principal) if principal is not None else None
    )
    del run["decision_task_id"], run["decision_requested_event_id"], run["decision_answered_event_id"]
    return run


def presented_runs(db, goal, principal, *, legacy_ticket=None):
    history, parameters = _run_history(db, goal, principal, legacy_ticket)
    rows = db.execute(f"""
        SELECT * FROM ({history}) AS history
        ORDER BY due_at IS NULL, COALESCE(due_at, completed_at) DESC, key DESC
    """, parameters)
    return [_present_run(db, goal, row, principal) for row in rows]


def _goal_activity(db, goal, principal, event_ids, *, allow_native=False):
    if not event_ids:
        return {}
    anchor = "?"
    anchor_id = goal["legacy_task_id"]
    if anchor_id is None:
        if not allow_native:
            return {}
        anchor = "(SELECT task_id FROM events WHERE id = ?)"
        anchor_id = goal["creation_event_id"]
    scope, bindings = ring1.visibility(db, "tasks.project_prefix", principal)
    marks = ", ".join("?" for _ in event_ids)
    return {row["id"]: row for row in db.execute(f"""
        SELECT events.* FROM events JOIN tasks ON tasks.id = events.task_id
        WHERE tasks.id = {anchor} AND {scope} AND events.id IN ({marks})
    """, (anchor_id, *bindings, *event_ids))}


def _review_result(goal, run, event):
    if not run["completed_at"] or event is None or event["action"] != "log":
        return False
    context = ledger.event_context(event)
    typed = {"goal_id": goal["goal_id"], "key": run["key"], "action": "review", "stage": "complete"}
    return context.get("goal_run") == typed or (
        goal["legacy_task_id"] is not None and run["due_at"] is None and context.get("goal_occurrence") == run["key"]
    )


def _legacy_record(db, goal, principal):
    task = db.execute("SELECT id, project_prefix, project_number, brief, record_kind, priority FROM tasks WHERE id = ?",
                      (goal["legacy_task_id"],)).fetchone() if goal["legacy_task_id"] is not None else None
    if task is not None and ring1.visible(db, task["project_prefix"], principal):
        return task
    return None


def _legacy_ticket(db, goal, principal):
    task = _legacy_record(db, goal, principal)
    return projects.row_reference(task) if task is not None else None


def review_progress(db, goal, principal, due_at):
    """Read visible linked work between the previous completed Review and this one."""
    through = datetime.fromisoformat(due_at)
    start = through - timedelta(days=1)
    setup = goals.read_work_setup(db, goal["goal_id"])
    if goal["legacy_task_id"] is not None and not (setup or {}).get("review_schedule_id"):
        legacy = legacy_review_config(db, goal["legacy_task_id"])
        if legacy and legacy["cadence"] == "interval":
            start = through - timedelta(hours=legacy["cadence_hours"])
    history, bindings = _run_history(db, goal, principal, _legacy_ticket(db, goal, principal))
    completed = ledger.event_time_sql("completed_at")
    through_text = through.astimezone(timezone.utc).isoformat().removesuffix("+00:00")
    previous = db.execute(f"""
        SELECT MAX({completed}) FROM ({history}) AS history
        WHERE action = 'review' AND {completed} < ?
    """, (*bindings, through_text)).fetchone()[0]
    start_text = previous or start.astimezone(timezone.utc).isoformat().removesuffix("+00:00")
    legacy_work = goal["legacy_work_ids"] if "legacy_work_ids" in goal.keys() else None
    if legacy_work is None:
        selection, parameters = goal_work.selection(db), (goal["goal_id"],)
    elif legacy_work:
        selection = ", ".join("?" for _ in legacy_work)
        parameters = tuple(legacy_work)
    else:
        selection, parameters = "SELECT id FROM tasks WHERE 1=0", ()
    scope, bindings = ring1.visibility(db, "task.project_prefix", principal)
    event_at = ledger.event_time_sql("activity.at")
    rows = db.execute(f"""
        SELECT activity.id AS event_id, activity.at, task.id, task.project_number, task.project_prefix
        FROM events AS activity JOIN tasks AS task ON task.id = activity.task_id
        WHERE task.id IN ({selection}) AND task.project_prefix = ? AND {scope}
          AND {event_at} > ? AND {event_at} <= ? AND NOT activity.backfill
          AND (activity.action IN ('update', 'done', 'decide')
               OR (activity.action = 'log' AND {tasks_storage.json_value('activity.context', 'checkpoint')} IS NOT NULL))
        ORDER BY {event_at} DESC, activity.id DESC LIMIT 8
    """, (*parameters, goal["project"], *bindings, start_text, through_text))
    events = [{"ticket": projects.row_reference(row), "event_id": row["event_id"], "at": row["at"]} for row in rows]
    if events:
        sources = ", ".join(dict.fromkeys(item["ticket"] for item in events))
        message = f"Review linked work recorded in the preceding period for {sources}."
    else:
        message = "No progress seen in the past period."
        legacy_idle = (goals.exploration_criterion(db, goal["legacy_task_id"]) if goal["legacy_task_id"] is not None
                       else goal["idle_criterion"])
        if (setup is None and legacy_idle is None) or (setup is not None and setup["advance_mode"] is None):
            message += " Consider using a Decision to decide whether the Goal should switch to an Advance schedule."
    return {"message": message, "from": start_text + "Z", "through": through_text + "Z", "events": events}


def _review_history(db, goal, principal):
    legacy_ticket = _legacy_ticket(db, goal, principal)
    history, parameters = _run_history(db, goal, principal, legacy_ticket)
    if principal is None or legacy_ticket is None or not tasks_storage.has_table(db, "goal_wake_receipts"):
        return history, parameters

    task_id = goal["legacy_task_id"]
    interval = intervals.read(db, task_id)
    current_key = ""
    setup = goals.read_work_setup(db, goal["goal_id"])
    if interval is not None and goal["state"] == "open" and not (setup or {}).get("review_schedule_id"):
        slot = cadence.review_slot(db, task_id, outcome_timestamp(), interval=interval)
        if slot is not None:
            current_key = intervals.occurrence_key(legacy_ticket, slot)

    prefix = f"review:{legacy_ticket}:"
    interval_key = intervals.occurrence_pattern(legacy_ticket)
    stored_goal_id = None if "legacy_work_ids" in goal.keys() else goal["goal_id"]
    # Only the current recipient and verified deliveries made before a transfer
    # can use the current clock to establish supersession.
    return f"""
        WITH history_rows AS MATERIALIZED ({history}),
        accepted_intervals AS MATERIALIZED (
            SELECT receipt.occurrence_key AS key, receipt.recipient, receipt.observed_at,
                   edit.disposition, cutoff.value AS elapsed_before,
                   (receipt.recipient = ? OR {_receipt_before_transfer("?")}) AS current_chain
            FROM goal_wake_receipts AS receipt
            JOIN tasks AS anchor ON anchor.id = receipt.task_id AND anchor.project_prefix = ?
            LEFT JOIN goal_interval_review_history AS edit
              ON edit.task_id = receipt.task_id AND edit.recipient = receipt.recipient
              AND edit.occurrence_key = receipt.occurrence_key
            LEFT JOIN board_settings AS cutoff ON cutoff.key = ? || receipt.recipient
            WHERE receipt.task_id = ? AND receipt.acceptance = 'accepted'
              AND receipt.attempts > 0 AND receipt.occurrence_key LIKE ?
        ),
        successor AS (
            SELECT MAX(key) AS key FROM (
                SELECT key FROM accepted_intervals WHERE current_chain
                UNION ALL
                SELECT key FROM history_rows WHERE completed_at IS NOT NULL AND key LIKE ?
            ) AS observed
        ),
        missed_intervals AS (
            SELECT receipt.key, receipt.observed_at,
                   ROW_NUMBER() OVER (PARTITION BY receipt.key ORDER BY receipt.observed_at, receipt.recipient) AS position
            FROM accepted_intervals AS receipt
            CROSS JOIN successor
            WHERE receipt.key <> ?
              AND (receipt.disposition = 'expired'
                   OR (receipt.disposition IS NULL AND receipt.key < receipt.elapsed_before)
                   OR (receipt.current_chain AND COALESCE(receipt.disposition, '') <> 'interrupted'
                       AND (receipt.key < ? OR receipt.key < successor.key)))
              AND NOT EXISTS (SELECT 1 FROM history_rows WHERE history_rows.key = receipt.key)
        )
        SELECT history_rows.*, 0 AS expired_interval_review FROM history_rows
        UNION ALL
        SELECT ? AS goal_id, receipt.key, schedule.schedule_id,
               'review' AS action, SUBSTR(receipt.key, ?) AS due_at, 0 AS includes_advance,
               NULL AS delivered_at, NULL AS delivered_event_id, NULL AS started_at, NULL AS started_event_id,
               NULL AS completed_at, NULL AS completed_event_id, NULL AS missed_at, NULL AS missed_event_id,
               NULL AS decision_task_id, NULL AS decision_requested_event_id, NULL AS decision_answered_event_id,
               receipt.observed_at AS app_accepted_at, 1 AS expired_interval_review
        FROM missed_intervals AS receipt
        LEFT JOIN goal_outcome_schedules AS schedule
          ON schedule.schedule_id = ? AND schedule.legacy = 1
        WHERE receipt.position = 1
    """, (
        *parameters, goal["owner"], stored_goal_id, goal["project"], intervals.history_cutoff_prefix(task_id),
        task_id, interval_key, interval_key,
        current_key, current_key, goal["goal_id"], len(prefix) + 1,
        f"{stored_goal_id}-review" if stored_goal_id is not None else None,
    )


def presented_reviews(db, goal, principal, *, before, limit, event_evidence, event_id=None):
    if event_id is None:
        history, parameters = _review_history(db, goal, principal)
    else:
        if activity_deletions.contains(db, event_id):
            return {"items": [], "next_cursor": None}
        history, parameters = _run_history(
            db, goal, principal, _legacy_ticket(db, goal, principal), completed_event_id=event_id,
        )
    # Keep the same cursor position across database locales and ledger engines.
    collation = tasks_storage.binary_collation(db)
    sort_at = "COALESCE(" + ledger.event_time_sql("COALESCE(due_at, completed_at)") + f", '') COLLATE {collation}"
    sort_key = f"key COLLATE {collation}"
    cursor = f"AND ({sort_at}, {sort_key}) < (?, ?)" if before is not None else ""
    page_limit = "LIMIT ?" if event_id is None else ""
    page_args = (limit + 1,) if event_id is None else ()
    rows = db.execute(f"""
        SELECT history.*, {sort_at} AS sort_at FROM ({history}) AS history
        WHERE action = 'review' {cursor}
        ORDER BY sort_at DESC, {sort_key} DESC {page_limit}
    """, (*parameters, *(before or ()), *page_args)).fetchall()
    selected = rows[:limit] if event_id is None else rows
    events = _goal_activity(db, goal, principal, tuple({
        row["completed_event_id"] for row in selected if row["completed_event_id"] is not None
    }), allow_native=True)
    imported = review_import.review_events(db, goal, principal, tuple({
        row["completed_event_id"] for row in selected
        if row["key"].startswith("recurring-review:R-") and row["completed_event_id"] is not None
    }))
    results = {
        row["key"]: events[row["completed_event_id"]]
        for row in selected if _review_result(goal, row, events.get(row["completed_event_id"]))
    } | imported
    evidence = event_evidence(results.values())
    items = []
    for row in selected:
        run = _present_run(db, goal, row, principal)
        del run["sort_at"]
        completion_id = row["completed_event_id"]
        missed = bool(run.pop("expired_interval_review", False) or row["missed_at"])
        run["state"] = "completed" if row["completed_at"] else "missed" if missed else "pending"
        run["result"] = evidence[completion_id] if row["key"] in results else None
        if run["result"] is None:
            if event_id is not None:
                continue
            run["completed_event_id"] = None
        items.append(run)
        if event_id is not None:
            break
    last = selected[-1] if event_id is None and len(rows) > limit else None
    return {
        "items": items,
        "next_cursor": json.dumps([goal["goal_id"], last["sort_at"], last["key"]], ensure_ascii=False)
        if last is not None else None,
    }


def _stop_runs(db, goals, principal):
    ids = [goal["goal_id"] for goal in goals
           if goal["state"] == "stopped" and "legacy_work_ids" not in goal.keys()]
    if principal is None or not ids:
        return {}
    scope, bindings = ring1.visibility(db, "tasks.project_prefix", principal)
    rows = db.execute(f"""
        SELECT run.* FROM goal_outcome_runs AS run
        JOIN goal_outcomes AS goal ON goal.goal_id = run.goal_id
        JOIN events AS answer ON answer.id = run.decision_answered_event_id
        JOIN tasks ON tasks.id = answer.task_id
        WHERE run.goal_id IN ({", ".join("?" for _ in ids)})
          AND run.key LIKE 'final-review:%' AND run.action = 'review'
          AND run.completed_at IS NOT NULL AND run.missed_at IS NULL
          AND run.decision_task_id = tasks.id AND tasks.id = goal.legacy_task_id AND {scope}
          AND {tasks_storage.json_value('answer.context', 'goal_final_report_answer.choice')} = 'Stop'
        ORDER BY answer.id
    """, (*ids, *bindings))
    # Keep only the latest Stop response for each Goal, even when its binding is invalid.
    return {row["goal_id"]: row for row in rows}


def _final_stop(goal, run, events, event_evidence):
    received, answered, completed = (run[name] for name in (
        "decision_requested_event_id", "decision_answered_event_id", "completed_event_id",
    ))
    request, answer, report = (events.get(event_id) for event_id in (received, answered, completed))
    binding = _final_report_binding(run)
    if (
        request is None or answer is None or request["action"] != "log" or answer["action"] != "log"
        or ledger.event_context(request).get("goal_final_report_request") != binding
        or ledger.event_context(answer).get("goal_final_report_answer")
        != {**binding, "request_event_id": received, "choice": "Stop"}
        or request["waiting_on"] != answer["actor"]
    ):
        return None
    evidence = event_evidence([answer, report] if _review_result(goal, run, report) else [answer])
    return {**evidence[answered], "report": evidence.get(completed)}


def outcome_inputs(db, records, principal):
    runs = _stop_runs(db, records, principal)
    ids = {row["legacy_disposition_event_id"] for row in records}
    for run in runs.values():
        ids.update((run["decision_requested_event_id"], run["decision_answered_event_id"], run["completed_event_id"]))
    ids.discard(None)
    events = defaultdict(dict)
    if ids:
        scope, bindings = ring1.visibility(db, "tasks.project_prefix", principal)
        for event in db.execute(f"""
            SELECT events.* FROM events JOIN tasks ON tasks.id = events.task_id
            WHERE events.id IN ({", ".join("?" for _ in ids)}) AND {scope}
        """, (*ids, *bindings)):
            events[event["task_id"]][event["id"]] = event
    return runs, events


def presented_outcome(db, goal, principal, event_evidence, *, inputs=None):
    if goal["state"] == "open" or goal["legacy_task_id"] is None:
        return None
    runs, by_ticket = inputs if inputs is not None else outcome_inputs(db, [goal], principal)
    events = by_ticket[goal["legacy_task_id"]]
    run = runs.get(goal["goal_id"])
    if run is not None and (stop := _final_stop(goal, run, events, event_evidence)) is not None:
        return stop
    event = events.get(goal["legacy_disposition_event_id"])
    if event is None:
        return None
    closed = event["state"] == "closed" or (
        event["state"] == "done" and isinstance(ledger.event_context(event).get("closure"), dict)
    )
    completed = event["state"] == "done" and event["action"] == "done" and not closed
    if (goal["state"] == "stopped" and closed) or (goal["state"] == "completed" and completed):
        return event_evidence([event])[event["id"]]
    return None


def legacy_review_config(db, task_id):
    review_time, paused_time = cadence.schedule_times(db, task_id)
    interval = intervals.read(db, task_id)
    return _legacy_review_config(review_time, paused_time, interval)


def _legacy_review_config(review_time, paused_time, interval):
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


@dataclass
class SummaryInputs:
    legacy: dict | None
    archived: bool
    criterion: str | None
    schedules: list
    legacy_config: dict | None
    work_setup: dict | None
    can_edit: bool
    moves: dict
    linked_work: list | None = None


def _original_inputs(db, records, principal, progress_targets):
    settings = cadence.ticket_schedule_settings(db, tuple(row["id"] for row in records))
    moves = moved_slots(db, [f"legacy:{number}" for number in settings])
    by_ticket = defaultdict(list)
    for goal in records:
        for number in set(goal["legacy_work_ids"]):
            if number != goal["id"]:
                by_ticket[number].append(goal)
    linked = defaultdict(list)
    if by_ticket:
        scope, bindings = ring1.visibility(db, "current.project_prefix", principal)
        for row in db.execute(f"""
            WITH current AS ({ledger.current_tasks_sql(db)})
            SELECT current.* FROM current WHERE current.id IN ({", ".join("?" for _ in by_ticket)}) AND {scope}
            ORDER BY current.project_prefix, current.project_number, current.id
        """, (*by_ticket, *bindings)):
            for goal in by_ticket[row["id"]]:
                if goal["project"] == row["project_prefix"]:
                    linked[goal["id"]].append(row)
    return {
        row["goal_id"]: SummaryInputs(
            legacy=row, archived=False, criterion=row["criterion"], schedules=[], moves=moves,
            legacy_config=_legacy_review_config(*settings[row["id"]]), can_edit=False,
            work_setup=json.loads(row["work_setup"]) if row["work_setup"] is not None else None,
            linked_work=_work_items(db, linked[row["id"]], principal, progress_targets),
        )
        for row in records
    }


def list_inputs(db, records, principal, progress_targets):
    """Load saved Goals together. Ticket-only Goals retain their original work and schedule sources."""
    saved = [record for record in records if "legacy_work_ids" not in record.keys()]
    inputs = summary_inputs(db, saved, principal) if saved else {}
    originals = [record for record in records if "legacy_work_ids" in record.keys()]
    if originals:
        inputs.update(_original_inputs(db, originals, principal, progress_targets))
    if not saved:
        return inputs
    scope, bindings = ring1.visibility(db, "current.project_prefix", principal)
    grouped = defaultdict(list)
    for row in db.execute(f"""
        WITH current AS ({ledger.current_tasks_sql(db)})
        SELECT work.goal_id AS linked_goal_id, current.*
        FROM {goal_work.source(db)} AS work JOIN current ON current.id = work.task_id
        WHERE work.goal_id IN ({", ".join("?" for _ in saved)}) AND {scope}
        ORDER BY work.goal_id, current.project_prefix, current.project_number, current.id
    """, (*(row["goal_id"] for row in saved), *bindings)):
        grouped[row["linked_goal_id"]].append(row)
    for record in saved:
        key = record["goal_id"]
        inputs[key].linked_work = _work_items(db, grouped[key], principal, progress_targets)
    return inputs


def summary_inputs(db, records, principal):
    goal_ids = tuple(row["goal_id"] for row in records)
    marks = ", ".join("?" for _ in goal_ids)
    visible, bindings = ring1.visibility(db, "project.prefix", principal)
    rows = db.execute(f"""
        SELECT goal.goal_id, setup.value AS work_setup,
               ticket.id, ticket.project_prefix, ticket.project_number, ticket.record_kind, ticket.priority,
               active_goal.kind AS active_kind, exploration.value AS criterion
        FROM goal_outcomes AS goal
        LEFT JOIN board_settings AS setup ON setup.key = 'goal:' || goal.goal_id || ':work_setup'
        LEFT JOIN task_goals AS active_goal ON active_goal.task_id = goal.legacy_task_id AND active_goal.retired = 0
        LEFT JOIN tasks AS ticket ON ticket.id = goal.legacy_task_id AND EXISTS (
            SELECT 1 FROM projects AS project WHERE project.prefix = ticket.project_prefix AND {visible}
        )
        LEFT JOIN board_settings AS exploration ON exploration.key = ? || CAST(ticket.id AS TEXT)
        WHERE goal.goal_id IN ({marks})
    """, (*bindings, goals.EXPLORATION_SETTING, *goal_ids))
    settings = {row["goal_id"]: row for row in rows}
    schedule_settings = cadence.ticket_schedule_settings(
        db, tuple(row["id"] for row in settings.values() if row["id"] is not None),
    )
    schedules = defaultdict(list)
    for schedule in db.execute(f"SELECT * FROM goal_outcome_schedules WHERE goal_id IN ({marks})", goal_ids):
        schedules[schedule["goal_id"]].append(dict(schedule))

    keys = [f"legacy:{number}" for number in schedule_settings]
    keys.extend(item["schedule_id"] for group in schedules.values() for item in group)
    moves = moved_slots(db, keys)

    @cache
    def manages(project):
        return principal is not None and projects.manages(db, project, principal)

    result = {}
    for goal in records:
        goal_id = goal["goal_id"]
        row = settings[goal_id]
        legacy = dict(row) if row["id"] is not None else None
        result[goal_id] = SummaryInputs(
            legacy=legacy, moves=moves,
            archived=goal["work_conversion_event_id"] is not None and row["active_kind"] is None,
            criterion=row["criterion"] if legacy is not None else goal["idle_criterion"],
            schedules=schedules[goal_id],
            legacy_config=_legacy_review_config(*schedule_settings[row["id"]]) if legacy is not None else None,
            work_setup=json.loads(row["work_setup"]) if row["work_setup"] is not None else None,
            can_edit=principal == goal["owner"] or manages(goal["project"]),
        )
    return result


def presented_schedules(db, goal, now, *, legacy_ticket, legacy_completions=None, summary=None):
    if summary is None:
        stored_goal_id = None if "legacy_work_ids" in goal.keys() else goal["goal_id"]
        schedules = [dict(row) for row in db.execute(
            "SELECT * FROM goal_outcome_schedules WHERE goal_id = ?", (stored_goal_id,),
        )]
        setup = goals.read_work_setup(db, goal["goal_id"])
    else:
        schedules = summary.schedules
        setup = summary.work_setup
    if legacy_ticket is None:
        schedules = [schedule for schedule in schedules if not schedule["legacy"]]
    else:
        config = summary.legacy_config if summary is not None else legacy_review_config(db, goal["legacy_task_id"])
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
    moves = summary.moves if summary is not None else None
    native_review = (setup or {}).get("review_schedule_id") is not None
    for schedule in schedules:
        superseded = schedule["legacy"] and native_review
        if goal["state"] != "open" or superseded:
            schedule["next_at"] = None
        elif schedule["legacy"] and schedule["state"] == "active" and schedule["cadence"] == "daily":
            number = goal["legacy_task_id"]
            if legacy_completions is None:
                _, legacy_completions, _ = cadence.review_history(db, [{"id": number}])
            summary = cadence.describe_schedule(
                schedule["local_time"], None, legacy_completions.get(number), now.astimezone(goals.PACIFIC),
            )
            schedule["next_at"] = summary["next_at"]
        else:
            schedule["next_at"] = next_at(schedule, now)
        if schedule["state"] == "active" and goal["state"] == "open" and not superseded:
            if schedule["legacy"]:
                cadence.apply_move(db, goal["legacy_task_id"], schedule, now, moves=moves)
            elif move := moved_slot(db, schedule["schedule_id"], moves):
                schedule["next_at"] = move["target"]
            elif schedule.get("resumed_at") and utc(schedule["resumed_at"]) > now:
                schedule["next_at"] = next_at(schedule, utc(schedule["resumed_at"]))
        if schedule.pop("legacy"):
            schedule["legacy_ticket"] = legacy_ticket
            if superseded:
                schedule["superseded"] = True
        del schedule["goal_id"]
    return schedules


def visible_schedules(db, goal, principal, now):
    return presented_schedules(db, goal, now, legacy_ticket=_legacy_ticket(db, goal, principal))


def presented_schedule(db, goal, principal, schedule_id, now):
    return next((schedule for schedule in visible_schedules(db, goal, principal, now)
                 if schedule["schedule_id"] == schedule_id), None)


def work_setup_review_summary(db, task_id, schedule_id, *, now=None):
    goal = bound_to_ticket(db, task_id)
    schedules = presented_schedules(db, goal, now or outcome_timestamp(), legacy_ticket=None)
    return _review_summary(schedules, schedule_id)


def team_review_summaries(db, task_ids, principal, now):
    """Resolve replacement clocks in bulk for the already visible team tickets."""
    if not task_ids or not tasks_storage.has_table(db, "goal_outcomes"):
        return {}
    marks = ", ".join("?" for _ in task_ids)
    records = db.execute(f"""
        SELECT goal.* FROM goal_outcomes AS goal
        JOIN board_settings AS setup ON setup.key = 'goal:' || goal.goal_id || ':work_setup'
        WHERE goal.legacy_task_id IN ({marks})
    """, task_ids).fetchall()
    if not records:
        return {}
    summaries = summary_inputs(db, records, principal)
    result = {}
    for goal in records:
        summary = summaries[goal["goal_id"]]
        if schedule_id := summary.work_setup.get("review_schedule_id"):
            schedules = presented_schedules(db, goal, now, legacy_ticket=None, summary=summary)
            result[goal["legacy_task_id"]] = _review_summary(schedules, schedule_id)
    return result


def _review_summary(schedules, schedule_id):
    for schedule in schedules:
        if schedule["schedule_id"] == schedule_id and schedule["action"] == "review":
            summary = {key: schedule[key] for key in ("cadence", "state", "time_zone", "next_at")}
            if schedule["cadence"] == "daily":
                summary["review_time"] = schedule["local_time"]
            else:
                summary.update(cadence_hours=schedule["cadence_hours"], anchor_at=schedule["anchor_at"])
            return summary
    return None


def presented(db, goal, principal, now, *, detail=False, event_evidence=None, legacy_completions=None,
              include_work=True, deleted_assessments=(), summary=None, progress_targets=None):
    legacy = summary.legacy if summary is not None else _legacy_record(db, goal, principal)
    legacy_ticket = projects.row_reference(legacy) if legacy is not None else None
    archived = summary.archived if summary is not None else returned_to_work(db, goal)
    ticket = legacy_ticket if (
        legacy is not None and legacy["project_prefix"] == goal["project"] and not ledger.is_knowledge(legacy)
        and not archived
    ) else None
    legacy_work_ids = goal["legacy_work_ids"] if "legacy_work_ids" in goal.keys() else None
    if summary is None:
        criterion = (
            goals.exploration_criterion(db, goal["legacy_task_id"]) if legacy_ticket is not None else goal["idle_criterion"]
        )
    else:
        criterion = summary.criterion
    deadline = goal["deadline"]
    schedules = presented_schedules(db, goal, now, legacy_ticket=legacy_ticket, legacy_completions=legacy_completions,
                                    summary=summary)
    if principal is None:
        for schedule in schedules:
            schedule.pop("prompt", None)
    result = {
        "goal_id": goal["goal_id"], "project": goal["project"], "ticket": ticket, "legacy_ticket": legacy_ticket,
        "title": goal["title"], "owner": goal["owner"], "completion_check": goal["completion_check"],
        "state": goal["state"], "deadline": deadline,
        "deadline_missed": goal["state"] == "open" and deadline is not None
        and date.fromisoformat(deadline) < now.astimezone(goals.PACIFIC).date(),
        "schedules": schedules,
        "idle_advance": {"enabled": criterion is not None, "criterion": criterion},
        "can_edit": legacy_work_ids is None and not archived and (
            summary.can_edit if summary is not None else can_edit(db, goal, principal)
        ),
    }
    if include_work:
        if summary is not None and summary.linked_work is not None:
            result["linked_work"] = summary.linked_work
        else:
            result["linked_work"] = linked_work(db, goal["goal_id"], principal, event_evidence=event_evidence,
                                               legacy_work_ids=legacy_work_ids, progress_targets=progress_targets)
    if ticket is not None and principal is not None:
        result["priority"] = legacy["priority"]
    if detail:
        result["description"] = (legacy["brief"] or None) if legacy is not None else None
        result["runs"] = presented_runs(db, goal, principal, legacy_ticket=legacy_ticket)
    else:
        assessment = goals.present_assessment(goal, deleted=deleted_assessments)
        result.update(
            created_at=goal["created_at"],
            last_activity_at=goal["last_activity_at"],
            assessment=assessment,
            health_status=goals.health_status(
                assessment, deadline, open_goal=goal["state"] == "open",
                today=now.astimezone(goals.PACIFIC).date().isoformat(),
            ),
        )
    return result


def outcome_timestamp():
    return datetime.fromisoformat(ledger.timestamp()).astimezone(timezone.utc)
