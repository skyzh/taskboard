"""A project assignee's dated and standing goals."""

import json
from datetime import datetime, time, timedelta, timezone
from functools import cache
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import tasks_activity_deletions as activity_deletions
import tasks_core as ledger
from taskboard_server import goal_work
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage
import tasks_cue_pauses as cue_pauses
from tasks_workflow_settings import manager_explore_paused, routine_explore_paused
from taskboard_client.wake_text import RECHECK_INBOX
from taskboard_client.work import task_title


KEEP_EXPLORING_CUE = "While Keep exploring is active, check signed Inbox after every result and before ending any turn."
_GOAL_COMPLETION_ACTION = (
    "with `goal-complete` using the canonical goal ticket, exact occurrence key from Inbox, and outcome. "
    "If your checkout lacks that command, use the signed `complete-goal-occurrence` action "
    "with the same ticket ID, occurrence key, and outcome."
)
GOAL_REVIEW_ASSESSMENT = (
    "For a Review, give an on_track or at_risk status, a reason, and the next action using "
    "`--assessment STATUS REASON NEXT_ACTION` or the signed assessment fields. "
    "If Taskboard reports missing fields, fill them in or confirm with `--force-without-assessment` "
    "and `--force-without-assessment-reason`. In signed tools, send `force_without_assessment=true` "
    "and a specific `force_without_assessment_reason`."
)
GOAL_OCCURRENCE_COMPLETION = (
    f"Record the offered Explore or Review {_GOAL_COMPLETION_ACTION} "
    f"{GOAL_REVIEW_ASSESSMENT} Record each occurrence separately."
)
GOAL_REVIEW_COMPLETION = f"Record the offered Review {_GOAL_COMPLETION_ACTION} {GOAL_REVIEW_ASSESSMENT} {RECHECK_INBOX}"
EXPLORE_DEFERRAL_GUIDANCE = (
    "For a parked goal, use `remind TICKET --until DATETIME` to defer exploration and retain the review schedule. "
    "To pause automatic goal notices before recording a pass, use `cue-pause TICKET goal --until UTC --reason REASON`. "
    "Verify the expiry with `cue-pauses` or resume notices early with `cue-pause TICKET goal --clear`."
)

GOAL_CORRECTION = (
    "For monitoring-only Goals, stay within the agreed checks and escalation rules. "
    "For other Goals, if an improvement target remains unmet across runs, "
    "take an authorized corrective action "
    "and measure its impact against the baseline. Another reading alone is insufficient. "
    "If action or measurement is blocked, record the concrete blocker and link a follow-up "
    "with an owner and next check."
)
GOAL_FOLLOW_UP_LEAD = "Before recording the outcome, search for an existing ticket for each actionable follow-up or fix."
GOAL_FOLLOW_UP_GUIDANCE = (
    f"{GOAL_FOLLOW_UP_LEAD} "
    "Reuse it or create a focused ticket with an owner, evidence, and next action. "
    "Link each ticket from the Goal and cite it in the outcome. "
    "If there are no actionable follow-ups, record the outcome without creating a ticket."
)
GOAL_OUTCOME_GUIDANCE = f"{GOAL_CORRECTION} {GOAL_FOLLOW_UP_GUIDANCE}"
GOAL_OUTCOME = (
    "Record the goal outcome and evidence. Follow its saved exploration mode and stop condition. "
    "If the goal specifies a next Explore time, use its signed scheduling control when available. "
    "Otherwise record the intended time in the handoff. Preserve the review schedule and deadline."
)


SCHEMA = """
    CREATE TABLE IF NOT EXISTS board_project_goals (
        project TEXT NOT NULL REFERENCES projects (prefix),
        owner TEXT NOT NULL REFERENCES board_principals (ledger_key),
        summary TEXT NOT NULL,
        deadline TEXT NOT NULL,
        ticket_ids TEXT NOT NULL,
        PRIMARY KEY (project, owner)
    )
"""

STANDING_SCHEMA = """
    CREATE TABLE IF NOT EXISTS board_standing_goals (
        project TEXT NOT NULL REFERENCES projects (prefix),
        owner TEXT NOT NULL REFERENCES board_principals (ledger_key),
        summary TEXT NOT NULL,
        PRIMARY KEY (project, owner)
    )
"""
STANDING_LIMIT = 500
CRITERION_LIMIT = 500
EXPLORATION_SETTING = "standing_exploration:"
PACIFIC = ZoneInfo("America/Los_Angeles")

MILESTONE_SCHEMA = """
    CREATE TABLE IF NOT EXISTS board_goal_milestones (
        project TEXT NOT NULL REFERENCES projects (prefix),
        owner TEXT NOT NULL REFERENCES board_principals (ledger_key),
        summary TEXT NOT NULL,
        deadline TEXT NOT NULL,
        ticket_ids TEXT NOT NULL,
        PRIMARY KEY (project, owner, summary)
    )
"""

GOAL_TICKET_SCHEMA = """
    CREATE TABLE IF NOT EXISTS task_goals (
        task_id INTEGER PRIMARY KEY REFERENCES tasks (id),
        kind TEXT NOT NULL CHECK (kind IN ('standing', 'original', 'milestone')),
        deadline TEXT,
        ticket_ids TEXT NOT NULL,
        retired INTEGER NOT NULL DEFAULT 0
    )
"""
GOAL_MIGRATION = "goal_tickets_migrated"
LEGACY_GOAL_STEP = "Start or link a concrete investigation when there is work to do on this goal."
DATED_GOAL_STEP = "Review progress toward this milestone and record the result by its deadline."
# Existing goal creation events may carry the previous generated instructions.
PREVIOUS_STANDING_EXPLORATION = (
    "Start this goal ticket if this turn still allows exploration, and note what you plan to check. "
    "Explore the product, recent changes, or workflow evidence. "
    "Open or link a focused ticket if you find a bug or improvement. Otherwise, record what you checked. "
    "If you open a ticket from this standing goal, add the spontaneous tag."
)
PREVIOUS_ONE_PASS_EXPLORATION = (
    "Finish actionable work and reviews first. If your Inbox is clear and you have not explored this turn, "
    "start this goal ticket for one focused pass and say what you will check. "
    "Explore the product, recent changes, or workflow evidence. "
    "If you find a bug or improvement, search for an existing ticket before opening a focused one. "
    "If you open a ticket from this standing goal, add the spontaneous tag. "
    "Record the result and park this goal ticket. The completed pass counts as today's Pacific daily review. "
    "Recheck Inbox for actionable work and end exploration for the turn."
)
STANDING_EXPLORATION_LABEL = "Explore this goal"
STANDING_EXPLORATION_START = (
    "Finish actionable work and reviews first. If your Inbox is clear and you have not explored this turn, "
    "start this goal ticket for one focused pass and say what you will check."
)
STANDING_EXPLORATION = (
    f"{STANDING_EXPLORATION_START} Explore the product, recent changes, or workflow evidence. "
    "If you find a bug or improvement, search for an existing ticket before opening a focused one. "
    "If you open a ticket from this standing goal, add the spontaneous tag. "
    "Record the Explore result and park this goal ticket. "
    "Recheck Inbox for actionable work and end exploration for the turn. "
    "Complete any due Scheduled Review separately."
)
KEEP_EXPLORING_FLOW = (
    "Check signed Inbox and assigned reviews after each result and before ending any turn, including after an unrelated interruption. "
    "Finish the highest-priority actionable item or record its blocker and next owner. "
    "Choose a distinct check grounded in recent feedback, a finished ticket, or current product evidence. "
    "Verify a concrete finding and reuse an existing ticket before opening a new one. "
    "Make focused fixes within your ordinary permissions. Record a no-finding result only after an actual check. "
    "While Inbox is clear, continue with another useful bounded pass. Record its evidence and next action on the goal. "
    "End at the saved cutoff or stopping criterion, when a concrete blocker prevents more work, "
    "or when there is no distinct useful check left. Record the stop reason and what lets you resume. "
    "When the criterion is met, use `park --criterion-met` until the next daily review."
)
KEEP_EXPLORING = f"{KEEP_EXPLORING_FLOW} Use `update --standing-pass` to record a completed check."


REVIEW_ASSESSMENT_FIELDS = {"status": "Goal status", "reason": "reason", "next_action": "next action"}


class ReviewAssessmentConfirmation(ValueError):
    def __init__(self, missing_fields):
        self.missing_fields = missing_fields
        labels = ", ".join(REVIEW_ASSESSMENT_FIELDS[field] for field in missing_fields)
        super().__init__(
            f"Recommended Goal assessment fields are missing ({labels}). "
            "Fill them in or confirm completion without an assessment with "
            "force_without_assessment=true or CLI --force-without-assessment."
        )


def missing_review_assessment_fields(assessment):
    draft = assessment or {}
    return [field for field in REVIEW_ASSESSMENT_FIELDS if not draft.get(field)]


def validate_review_completion_input(review, assessment, force_without_assessment):
    if assessment is not None and not review:
        raise ValueError("An assessment belongs to a completed Review.")
    if force_without_assessment and (not review or not missing_review_assessment_fields(assessment)):
        raise ValueError("Use force_without_assessment only to complete a Review without a complete assessment.")


def read_work_setup(db, goal_id):
    row = db.execute("SELECT value FROM board_settings WHERE key = ?", (f"goal:{goal_id}:work_setup",)).fetchone()
    return json.loads(row["value"]) if row is not None else None


def read_ticket_work_setup(db, number):
    if not tasks_storage.has_table(db, "goal_outcomes"):
        return None
    row = db.execute("""
        SELECT setup.value
        FROM goal_outcomes AS goal
        JOIN tasks AS ticket ON ticket.id = goal.legacy_task_id AND ticket.project_prefix = goal.project
        JOIN board_settings AS setup ON setup.key = 'goal:' || goal.goal_id || ':work_setup'
        WHERE ticket.id = ?
    """, (number,)).fetchone()
    return json.loads(row["value"]) if row is not None else None


def owner_work_setups(db, owner, project):
    if not tasks_storage.has_table(db, "goal_outcomes"):
        return {}
    scope, arguments = ("AND goal.project = ?", (project,)) if project is not None else ("", ())
    rows = db.execute(f"""
        SELECT goal.legacy_task_id, setting.value
        FROM goal_outcomes AS goal
        JOIN board_settings AS setting ON setting.key = 'goal:' || goal.goal_id || ':work_setup'
        WHERE goal.owner = ? AND goal.state = 'open' AND goal.legacy_task_id IS NOT NULL
          {scope}
    """, (owner, *arguments))
    return {row["legacy_task_id"]: json.loads(row["value"]) for row in rows}


def review_completion_context(assessment, force_without_assessment):
    missing_fields = missing_review_assessment_fields(assessment)
    if not missing_fields:
        return {"goal_assessment": assessment}
    if force_without_assessment:
        return {"force_without_assessment": True}
    raise ReviewAssessmentConfirmation(missing_fields)


def occurrence_guidance(context, occurrences):
    explore_tickets = {occurrence["ticket"] for occurrence in occurrences if occurrence["kind"] == "explore"}
    if not explore_tickets:
        return GOAL_REVIEW_COMPLETION
    prompt = GOAL_OCCURRENCE_COMPLETION
    if any(goal["ticket"] in explore_tickets for goal in context.get("standing_goals", ())):
        prompt += " If you open a ticket from this standing goal, add the spontaneous tag."
    if any(goal.get("keep_exploring") and goal["ticket"] in explore_tickets
           for key in ("standing_goals", "dated_goals") for goal in context.get(key, ())):
        return f"{prompt} {KEEP_EXPLORING_FLOW} {EXPLORE_DEFERRAL_GUIDANCE}"
    return f"{prompt} Recheck signed Inbox after the result."


def ensure_extended_schema(db):
    db.execute(STANDING_SCHEMA)
    db.execute(MILESTONE_SCHEMA)


def migrate_goal_tickets(db):
    """Carry legacy project goals into ordinary ticket records in the caller's transaction."""
    db.execute(GOAL_TICKET_SCHEMA)
    if db.execute("SELECT 1 FROM board_settings WHERE key = ?", (GOAL_MIGRATION,)).fetchone():
        return
    rows = db.execute("""
        SELECT project, owner, summary, 'standing' AS kind, NULL AS deadline, '[]' AS ticket_ids
        FROM board_standing_goals
        UNION ALL
        SELECT project, owner, summary, 'original', deadline, ticket_ids FROM board_project_goals
        UNION ALL
        SELECT project, owner, summary, 'milestone', deadline, ticket_ids FROM board_goal_milestones
        ORDER BY project, owner, kind, summary
    """).fetchall()
    for row in rows:
        create_goal_ticket(db, row["project"], row["owner"], row["kind"], row["summary"],
                           row["deadline"], row["ticket_ids"])
    if rows:
        db.execute("INSERT INTO board_settings (key, value) VALUES (?, '1')", (GOAL_MIGRATION,))
        ledger.bump_revision(db)


def restore_legacy_goals(db):
    """Project current goals for an older server before reverting the application."""
    with tasks_storage.write(db):
        if not tasks_storage.table_columns(db, "task_goals"):
            return 0
        owners = [row[0] for row in db.execute(
            "SELECT DISTINCT tasks.dri FROM tasks JOIN task_goals ON tasks.id = task_goals.task_id"
        )]
        rows = goal_rows(db, owners)
        migrated = db.execute("SELECT 1 FROM board_settings WHERE key = ?", (GOAL_MIGRATION,)).fetchone()
        if not rows and not migrated:
            return 0
        for table in ("board_standing_goals", "board_project_goals", "board_goal_milestones"):
            db.execute(f"DELETE FROM {table}")
        for row in rows:
            common = (row["project_prefix"], row["owner"], row["summary"])
            if row["kind"] == "standing":
                db.execute("INSERT INTO board_standing_goals VALUES (?, ?, ?)", common)
            else:
                table = "board_project_goals" if row["kind"] == "original" else "board_goal_milestones"
                db.execute(f"INSERT INTO {table} VALUES (?, ?, ?, ?, ?)",
                           (*common, row["deadline"], row["ticket_ids"]))
            if row["state"] == "parked":
                args = SimpleNamespace(id=row["id"], by=row["owner"], note="Restored as a legacy goal.", related=None)
                ledger.close_task(db, args, [])
            db.execute("UPDATE task_goals SET retired=1 WHERE task_id=?", (row["id"],))
        db.execute("DELETE FROM board_settings WHERE key = ?", (GOAL_MIGRATION,))
        ledger.bump_revision(db)
        return len(rows)


def create_goal_ticket(db, project, owner, kind, summary, deadline, encoded_ids):
    args = SimpleNamespace(
        project=project, dri=owner, by=owner, title=summary, brief="",
        step=STANDING_EXPLORATION if kind == "standing" else DATED_GOAL_STEP,
    )
    task_id = ledger.create_task_record(db, args, [], state="parked")
    db.execute(
        "INSERT INTO task_goals (task_id, kind, deadline, ticket_ids) VALUES (?, ?, ?, ?)",
        (task_id, kind, deadline, encoded_ids),
    )
    return task_id


def parked_guidance(goal, note, standing_exploration):
    """Project the generated note against the current goal, leaving event history intact."""
    if goal["kind"] == "standing":
        return STANDING_EXPLORATION_LABEL, KEEP_EXPLORING if goal["stopping_criterion"] is not None else standing_exploration
    if note not in (LEGACY_GOAL_STEP, DATED_GOAL_STEP):
        return None
    has_work = goal["has_work"] if goal["has_work"] is not None else json.loads(goal["ticket_ids"])
    action = ("Review the linked tickets and record progress and blockers"
              if has_work else "Check milestone progress and record the outcome")
    deadline = f" by {goal['deadline']}" if goal["deadline"] else ""
    return "Review this milestone", f"{action}{deadline}."


def review_history(db, ticket_ids):
    context = "events.context" if ledger.has_event_context(db) else "'{}'"
    marks = ", ".join("?" for _ in ticket_ids)
    return db.execute(f"""
        SELECT task_id AS id, id AS event_id, action, state, note, links, {context} AS context
        FROM events WHERE task_id IN ({marks}) AND (
            action NOT IN ('source-event', 'log')
            OR (action = 'log' AND (
                json_extract({context}, '$.goal_occurrence') LIKE 'review:%'
                OR json_extract({context}, '$.goal_occurrence') LIKE 'explore:%'
            ))
        )
        ORDER BY task_id, event_id
    """, ticket_ids)


def review_events(events):
    """Classify each event in a goal history as a review start, outcome, or neither."""
    previous, open_checks = {}, {}
    for event in events:
        number = event["id"]
        review = None
        if event["action"] == "log":
            key = ledger.event_context(event).get("goal_occurrence", "")
            if number in open_checks and key.startswith("explore:"):
                # An ordinary Park can close this Explore without completing a Review.
                open_checks[number] = True
            yield event, "completed" if key.startswith("review:") else None
            continue
        if event["action"] == "start":
            open_checks[number] = False
            review = "start"
        elif (number in open_checks and event["action"] == "update"
              and ledger.event_context(event).get("goal_pass_complete")):
            review = "completed"
        elif number in open_checks and event["state"] in ("done", "parked"):
            explored = open_checks.pop(number)
            # Older reminder edits were stored as Park with the previous note and links.
            copied_reminder = (event["note"], event["links"]) == previous.get(number) and any(
                key in ledger.event_context(event) for key in ("review_after", "defer_until")
            )
            if event["action"] == "done" or (
                event["action"] == "park" and not copied_reminder and not explored
                and not ledger.event_context(event).get("goal_explore_only")
            ):
                review = "completed"
        previous[number] = (event["note"], event["links"])
        yield event, review


def activity_owner(event, current_owner, goal_id, *, ownership="events AS ownership"):
    """Recognize signed evidence from a prior owner without changing its actor."""
    return f"""({event}.actor = {current_owner} OR EXISTS (
        SELECT 1 FROM {ownership}
        WHERE ownership.task_id = {event}.task_id AND ownership.id > {event}.id
          AND ownership.action = 'log'
          AND json_extract(ownership.context, '$.goal_owner_transfer.goal_id') = {goal_id}
          AND json_extract(ownership.context, '$.goal_owner_transfer.previous_owner') = {event}.actor
    ))"""


def assessment_join(db, anchor):
    goal_id = f"(SELECT goal_id FROM goal_outcomes WHERE legacy_task_id = {anchor}.id)"
    owner = activity_owner("review", f"{anchor}.dri", goal_id)
    return f"""
        LEFT JOIN events AS assessment ON assessment.id = (
            SELECT review.id FROM {tasks_storage.goal_assessment_source(db, "review")}
            WHERE review.task_id = {anchor}.id AND review.action = 'log' AND {owner}
              AND json_type(review.context, '$.goal_assessment') = 'object'
              AND COALESCE(json_extract(review.context, '$.goal_assessment_submission.subject'), 'ticket') = 'ticket'
            ORDER BY {ledger.event_time_sql("review.at")} DESC, review.id DESC LIMIT 1
        )
    """


def present_assessment(row, *, deleted=()):
    if row["assessment_event_id"] is None:
        return None
    context = ledger.event_context({"context": row["assessment_context"]})
    return present_event_assessment(context, row["assessment_at"], row["assessment_event_id"], deleted=deleted)


def present_event_assessment(context, at, event_id, *, deleted=()):
    assessment = context["goal_assessment"]
    if event_id in deleted:
        assessment = {"status": assessment["status"], "reason": "", "next_action": ""}
    result = {**assessment, "at": at, "event_id": event_id}
    if "goal_assessment_submission" in context:
        result["source"] = "on_demand"
    return result


def health_status(assessment, deadline, *, open_goal, today):
    if not open_goal:
        return None
    if deadline and deadline < today:
        return "overdue"
    return assessment["status"] if assessment is not None else "unassessed"


def goal_rows(db, owners, project=None, kind=None, *, ticket_id=None, exclude_watched_by=None, include_assessment=False):
    if not owners:
        return []
    placeholders = ", ".join("?" for _ in owners)
    filters = [f"tasks.dri IN ({placeholders})", "events.state <> 'done'", "goals.retired = 0"]
    args = list(owners)
    if project is not None:
        filters.append("tasks.project_prefix = ?")
        args.append(project)
    if kind is not None:
        filters.append("goals.kind = ?")
        args.append(kind)
    if ticket_id is not None:
        filters.append("tasks.id = ?")
        args.append(ticket_id)
    if exclude_watched_by is not None:
        filters.append("""NOT EXISTS (
            SELECT 1 FROM task_watches WHERE task_id = tasks.id AND watcher = ?
            UNION ALL
            SELECT 1 FROM goal_watches WHERE task_id = tasks.id AND watcher = ?
        )""")
        args.extend((exclude_watched_by, exclude_watched_by))
    assessment_fields, assessment_joins = "", ""
    if include_assessment:
        assessment_fields = """,
               assessment.id AS assessment_event_id, assessment.at AS assessment_at,
               assessment.context AS assessment_context, native.state AS native_state,
               setup.value AS native_work_setup"""
        assessment_joins = f"""
        LEFT JOIN goal_outcomes AS native ON native.legacy_task_id = tasks.id AND native.project = tasks.project_prefix
        LEFT JOIN board_settings AS setup ON setup.key = 'goal:' || native.goal_id || ':work_setup'
        {assessment_join(db, "tasks")}"""
    return db.execute(f"""
        SELECT tasks.id, tasks.project_prefix, tasks.project_number, tasks.dri AS owner, tasks.title AS summary, tasks.priority,
               goals.kind, goals.deadline, goals.ticket_ids, events.state, events.at, events.context,
               events.id AS event_id,
               exploration.value AS stopping_criterion {assessment_fields}
        FROM task_goals AS goals JOIN tasks ON tasks.id = goals.task_id
        LEFT JOIN board_settings AS exploration ON exploration.key = '{EXPLORATION_SETTING}' || CAST(tasks.id AS TEXT)
        JOIN events ON events.id = (
            SELECT MAX(id) FROM events WHERE task_id = tasks.id AND action NOT IN ('source-event', 'log')
        )
        {assessment_joins}
        WHERE {' AND '.join(filters)}
        ORDER BY tasks.project_prefix,
                 CASE goals.kind WHEN 'standing' THEN 0 WHEN 'original' THEN 1 ELSE 2 END,
                 goals.deadline, tasks.title, tasks.id
    """, args).fetchall()


def standing_summary(row, *, include_ticket=False):
    result = {"project": row["project_prefix"], "summary": row["summary"]}
    if include_ticket:
        result["ticket"] = projects.row_reference(row)
    if row["stopping_criterion"] is not None:
        result.update(keep_exploring=True, stopping_criterion=row["stopping_criterion"])
    return result


def standing(db, owner, project=None, *, include_ticket=False):
    return [standing_summary(row, include_ticket=include_ticket)
            for row in goal_rows(db, [owner], project, "standing")]


def review_slot(day, review_time, *, time_zone=PACIFIC):
    """Use the first occurrence on a clock repeat and the first valid minute after a gap."""
    local = datetime.combine(day, time.fromisoformat(review_time))
    while True:
        instant = local.replace(tzinfo=time_zone).astimezone(timezone.utc)
        if instant.astimezone(time_zone).replace(tzinfo=None) == local:
            return instant
        local += timedelta(minutes=1)


def criterion_review_schedule(db, number):
    """Resolve the active Review that controls resuming a stopped Explore pass."""
    from tasks_goal_intervals import read as read_interval

    if schedule_id := (read_ticket_work_setup(db, number) or {}).get("review_schedule_id"):
        schedule = db.execute("""
            SELECT schedule.cadence, schedule.state, schedule.local_time, schedule.time_zone,
                schedule.resumed_at, schedule.stop_after
            FROM goal_outcomes AS goal JOIN goal_outcome_schedules AS schedule ON schedule.goal_id = goal.goal_id
            WHERE goal.legacy_task_id = ? AND schedule.schedule_id = ?
                AND schedule.action = 'review' AND schedule.cadence = 'daily'
                AND schedule.state = 'active' AND schedule.legacy = 0
        """, (number, schedule_id)).fetchone()
        return dict(schedule) if schedule is not None else None

    if (interval := read_interval(db, number)) is not None:
        return {"cadence": "interval", **interval} if not interval["paused"] else None
    daily = db.execute("SELECT review_time FROM goal_review_times WHERE task_id = ?", (number,)).fetchone()
    if daily is not None:
        return {"cadence": "daily", "local_time": daily["review_time"], "time_zone": PACIFIC.key}
    return None


def daily_criterion_review_at(schedule, criterion_at):
    zone = ZoneInfo(schedule["time_zone"])
    next_day = criterion_at.astimezone(zone).date() + timedelta(days=1)
    slot = review_slot(next_day, schedule["local_time"], time_zone=zone)
    if (resumed := schedule.get("resumed_at")) and slot <= datetime.fromisoformat(resumed):
        from tasks_goal_outcomes import next_at

        upcoming = next_at(schedule, datetime.fromisoformat(resumed))
        if upcoming is None:
            return None
        slot = datetime.fromisoformat(upcoming)
    # The recurrence writer reserves the cutoff itself for the final Review.
    if (cutoff := schedule.get("stop_after")) and slot >= datetime.fromisoformat(cutoff):
        return None
    return slot


def exploration_pauses(db, owner, now):
    """Snapshot discretionary pauses for one owner without changing scheduled runs."""
    if isinstance(now, str):
        now = datetime.fromisoformat(now)
    instant = now.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    @cache
    def tickets():
        paused = {row["id"] for row in cue_pauses.active_explore(db, owner, instant)}
        for row in db.execute("""
            SELECT t.id, t.project_prefix, s.value FROM board_settings s JOIN tasks t
              ON s.key = 'experiment:' || CAST(t.id AS TEXT)
            WHERE s.key LIKE 'experiment:%' AND t.dri = ?
        """, (owner,)):
            experiment = json.loads(row["value"])
            if (experiment.get("stalled") and not experiment.get("ended")
                    and experiment["project"] == row["project_prefix"]):
                paused.add(row["id"])
        return paused

    @cache
    def project_paused(project):
        return routine_explore_paused(db, project) or manager_explore_paused(db, project, owner, now)

    def paused(project, number=None):
        return project_paused(project) or (number is not None and number in tickets())

    return paused


def exploration_available(db, row, now):
    context = ledger.event_context(row)
    if (row["state"] != "parked" or not row["stopping_criterion"]
            or not context.get("goal_criterion_met")):
        return True
    schedule = criterion_review_schedule(db, row["id"])
    if schedule is None:
        return False
    criterion_at = datetime.fromisoformat(context.get("goal_criterion_at", row["at"]))
    if schedule["cadence"] == "interval":
        from tasks_goal_intervals import current_slot, next_after

        slot = current_slot(schedule, now)
        return slot is not None and slot >= next_after(schedule, criterion_at)
    slot = daily_criterion_review_at(schedule, criterion_at)
    return slot is not None and now >= slot


def exploration_criterion(db, number):
    saved = db.execute("SELECT value FROM board_settings WHERE key = ?",
                       (EXPLORATION_SETTING + str(number),)).fetchone()
    return saved["value"] if saved is not None else None


def active_exploration_criterion(db, number):
    criterion = exploration_criterion(db, number)
    if criterion is None:
        return None
    setup = read_ticket_work_setup(db, number)
    return criterion if setup is None or setup["advance_mode"] == "idle" else None


def write_goal(db, project, owner, kind, row, goal):
    if goal is None:
        if row is not None:
            args = SimpleNamespace(id=row["id"], by=owner, note="Removed this goal.", related=None)
            ledger.close_task(db, args, [])
        return
    summary, deadline, ids = goal
    if row is None or summary != row["summary"]:
        summary = task_title(summary)
    encoded = json.dumps(ids)
    if row is None:
        return create_goal_ticket(db, project, owner, kind, summary, deadline, encoded)
    previous = row["ticket_ids"]
    if deadline is not None:
        # An older writer can unlink without clearing the saved editor selection.
        # Compare explicit edits with what the editor actually shows.
        selected = tickets(db, project, owner, json.loads(previous), goal_ticket=row["id"])
        previous = json.dumps([item["id"] for item in selected])
    if (summary, deadline, encoded) == (row["summary"], row["deadline"], previous):
        return
    db.execute("UPDATE tasks SET title = ? WHERE id = ?", (summary, row["id"]))
    db.execute("UPDATE task_goals SET deadline = ?, ticket_ids = ? WHERE task_id = ?",
               (deadline, encoded, row["id"]))
    from tasks_goal_outcomes import sync_legacy_settings

    dated = (deadline, previous, ids) if deadline is not None else None
    sync_legacy_settings(db, row["id"], summary, dated=dated)
    current = ledger.get_task(db, row["id"])
    ledger.record(db, row["id"], "log", owner, current["state"], "Updated this goal.", None, [])


def save_standing(db, project, owner, summary, *, create=False, ticket_id=None, keep_exploring=None, criterion=""):
    rows = [] if create else goal_rows(db, [owner], project, "standing", ticket_id=ticket_id)
    if len(rows) > 1:
        raise ValueError("Choose an exact standing Goal ticket or explicitly create a new Goal.")
    row = next(iter(rows), None)
    if ticket_id is not None and row is None:
        raise LookupError("Standing Goal not found.")
    previous_criterion = row["stopping_criterion"] if row is not None else None
    saved_criterion = previous_criterion if keep_exploring is None else (criterion if keep_exploring else None)
    if (row["summary"] if row is not None else None) == summary and previous_criterion == saved_criterion:
        saved = standing_summary(row, include_ticket=True) if row is not None else None
        return saved, None, False
    created = write_goal(db, project, owner, "standing", row, (summary, None, []) if summary is not None else None)
    if summary is None:
        db.execute("DELETE FROM board_settings WHERE key = ?", (EXPLORATION_SETTING + str(row["id"]),))
        return None, None, True
    selected = created if created is not None else row["id"]
    if keep_exploring is True:
        db.execute(
            """INSERT INTO board_settings (key, value) VALUES (?, ?)
               ON CONFLICT (key) DO UPDATE SET value = excluded.value WHERE board_settings.value <> excluded.value""",
            (EXPLORATION_SETTING + str(selected), criterion),
        )
    elif keep_exploring is False:
        removed = db.execute("DELETE FROM board_settings WHERE key = ?", (EXPLORATION_SETTING + str(selected),))
        if removed.rowcount and row is not None and row["state"] == "in_progress":
            previous = ledger.event_context(row)
            context = {field: previous[field] for field in ledger.PARKED_REMINDER_FIELDS if field in previous}
            context["goal_explore_only"] = True
            ledger.record(db, selected, "park", owner, "parked", "Switched to One pass.", None, [], context)
    saved, = goal_rows(db, [owner], project, "standing", ticket_id=selected)
    return standing_summary(saved, include_ticket=True), created, True


def pending_legacy_reviews(db, project, principal, rows, today, *, owner=None, include_public=False):
    if (principal is None and not include_public) or not any(
        row["state"] != "closed" and row["deadline"] and row["deadline"] < today for row in rows
    ):
        return set()
    from tasks_goal_list_evidence import pending_first_review_ids

    _, pending = pending_first_review_ids(db, project, principal, today, owner=owner, originals=True)
    return pending


def report_summaries(db, project, owners, *, exclude_watched_by=None, include_latest_review=False,
                     summary_rows=False, principal=None, review_evidence=None):
    summaries = {}
    review_summaries = {}
    now = datetime.fromisoformat(ledger.timestamp()).astimezone(PACIFIC)
    today = now.date().isoformat()
    rows = list(goal_rows(db, owners, project, exclude_watched_by=exclude_watched_by, include_assessment=True))
    pending = pending_legacy_reviews(db, project, principal, rows, today, include_public=summary_rows)
    deleted = activity_deletions.deleted_ids(db, (row["assessment_event_id"] for row in rows
                                                 if row["assessment_event_id"] is not None))
    for row in rows:
        if summary_rows and (row["state"] == "closed" or row["native_state"] not in (None, "open")):
            continue
        assessment = present_assessment(row, deleted=deleted)
        health = health_status(
            assessment, row["deadline"],
            open_goal=row["state"] != "closed" and row["native_state"] in (None, "open"), today=today,
        )
        summary = {
            "kind": row["kind"], "summary": row["summary"], "deadline": row["deadline"],
            "ticket": projects.row_reference(row),
            "assessment": assessment,
            "health_status": "pending_done" if health == "overdue" and row["id"] in pending else health,
        }
        if summary_rows:
            setup = json.loads(row["native_work_setup"]) if row["native_work_setup"] is not None else None
            idle = row["stopping_criterion"] is not None and (setup is None or setup["advance_mode"] == "idle")
            summary.update(project=row["project_prefix"], title=row["summary"], state="open", priority=row["priority"],
                           advance_mode="idle" if idle else None)
        summaries.setdefault(row["owner"], []).append(summary)
        if include_latest_review and (
            summary_rows
            or (assessment and assessment.get("source") == "on_demand")
        ):
            review_summaries[row["id"]] = summary
    if review_summaries:
        from tasks_goal_cadence import completed_schedule_reviews, first_ticket_review_dates

        receipts = completed_schedule_reviews(db, tuple(review_summaries), limit=1, visible_only=summary_rows)
        evidence = review_evidence(receipts) if review_evidence is not None else {}
        for event in receipts:
            review_summaries[event["task_id"]]["latest_review"] = evidence.get(
                event["id"], {"event_id": event["id"], "at": event["at"]},
            )
        if summary_rows:
            deleted_events = activity_deletions.deleted_ids(db, (row["event_id"] for row in rows))
            first_reviews = first_ticket_review_dates(db, [
                row for row in rows
                if (summary := review_summaries.get(row["id"])) is not None
                and not summary.get("latest_review") and not summary["assessment"]
            ], now)
            for row in rows:
                summary = review_summaries.get(row["id"])
                if summary is None:
                    continue
                if row["id"] in first_reviews:
                    summary["first_review_at"] = first_reviews[row["id"]]
                if row["event_id"] not in deleted_events:
                    summary["last_activity_at"] = row["at"]
    return summaries


def ticket_details(db, task, *, principal=None):
    if not tasks_storage.table_columns(db, "task_goals"):
        return None
    row = db.execute("SELECT kind, deadline, ticket_ids FROM task_goals WHERE task_id=? AND retired=0",
                     (task["id"],)).fetchone()
    if row is None:
        return None
    result = {"kind": row["kind"], "deadline": row["deadline"],
              "tickets": tickets(db, projects.row_project(task), task["dri"], json.loads(row["ticket_ids"]),
                                 goal_ticket=task["id"], include_all=True, principal=principal)}
    criterion_context = None
    if (criterion := active_exploration_criterion(db, task["id"])) is not None:
        result.update(keep_exploring=True, stopping_criterion=criterion)
        if task["state"] == "parked":
            context = ledger.event_context(task)
            if context.get("goal_criterion_met"):
                criterion_context = context
    if criterion_context is not None:
        result["resume_review_time"] = None
        schedule = criterion_review_schedule(db, task["id"])
        criterion_at = datetime.fromisoformat(criterion_context.get("goal_criterion_at", task["at"]))
        if schedule and schedule["cadence"] == "daily" and daily_criterion_review_at(schedule, criterion_at) is not None:
            result["resume_review_time"] = schedule["local_time"]
            if schedule["time_zone"] != PACIFIC.key:
                result["resume_review_time_zone"] = schedule["time_zone"]
    if (row["kind"] == "standing" and task["state"] == "parked"
            and task["note"] not in (LEGACY_GOAL_STEP, PREVIOUS_STANDING_EXPLORATION,
                                     PREVIOUS_ONE_PASS_EXPLORATION, STANDING_EXPLORATION)):
        result["parked_note"] = task["note"]
    return result


def remove_legacy_ticket(db, goal_id, task_id):
    """Forget an unlinked selection so a subsequent legacy edit can re-add it."""
    row = db.execute("""
        SELECT task_id, ticket_ids FROM task_goals JOIN goal_outcomes ON legacy_task_id = task_id
        WHERE goal_id = ?
    """, (goal_id,)).fetchone()
    if row is not None:
        ids = json.loads(row["ticket_ids"])
        if task_id in ids:
            db.execute("UPDATE task_goals SET ticket_ids = ? WHERE task_id = ?",
                       (json.dumps([i for i in ids if i != task_id]), row["task_id"]))


def tickets(db, project, owner, ids, *, goal_ticket=None, include_all=False, principal=None):
    if not ids and not include_all:
        return []
    if (goal_ticket is not None and tasks_storage.has_table(db, "goal_outcomes")
            and db.execute("SELECT 1 FROM goal_outcomes WHERE legacy_task_id = ?", (goal_ticket,)).fetchone()):
        # The legacy editor controls only its own selection. Ticket detail displays all contributions.
        scope, bindings = (ring1.visibility(db, "tasks.project_prefix", principal) if include_all
                           else ("tasks.project_prefix = ?", (project,)))
        rows = db.execute(f"""
            SELECT tasks.id, tasks.title, tasks.project_prefix, tasks.project_number
            FROM {goal_work.source(db)} AS link
            JOIN goal_outcomes AS goal ON goal.goal_id = link.goal_id
            JOIN tasks ON tasks.id = link.task_id
            WHERE goal.legacy_task_id = ? AND {scope}
            ORDER BY tasks.project_prefix, tasks.project_number, tasks.id
        """, (goal_ticket, *bindings)).fetchall()
        if include_all:
            ids = [row["id"] for row in rows]
    elif ids:
        placeholders = ", ".join("?" for _ in ids)
        rows = db.execute(f"""
            SELECT id, title, project_prefix, project_number
            FROM tasks WHERE project_prefix = ? AND dri = ? AND id IN ({placeholders})
        """, (project, owner, *ids))
    else:
        return []
    by_id = {
        row["id"]: {"id": row["id"], "key": projects.row_reference(row), "title": row["title"]}
        for row in rows
    }
    return [by_id[number] for number in ids if number in by_id]


def get(db, project, owner):
    row = next(iter(goal_rows(db, [owner], project, "original")), None)
    return dated_goal(db, project, owner, row) if row is not None else None


def dated_goal(db, project, owner, row, *, pending_first_review=False):
    return {
        "summary": row["summary"],
        "deadline": row["deadline"],
        "tickets": tickets(db, project, owner, json.loads(row["ticket_ids"]), goal_ticket=row["id"]),
        **({"health_status": "pending_done"} if pending_first_review else {}),
        **({"keep_exploring": True, "stopping_criterion": row["stopping_criterion"]}
           if row["stopping_criterion"] else {}),
    }


def queue_context(db, owner, project=None, *, principal=None, now=None):
    now = now or datetime.fromisoformat(ledger.timestamp()).astimezone(PACIFIC)
    standing_goals = []
    dated_goals = []
    setups = owner_work_setups(db, owner, project)
    paused = exploration_pauses(db, owner, now)
    paused_projects = set()
    rows = goal_rows(db, [owner], project)
    pending = pending_legacy_reviews(db, project, principal, rows, now.astimezone(PACIFIC).date().isoformat(),
                                     owner=owner)
    for row in rows:
        prefix = row["project_prefix"]
        if row["state"] == "closed" or not ring1.visible(db, prefix, principal):
            continue
        reference = {"project": prefix, "ticket": projects.row_reference(row)}
        project_paused = paused(prefix)
        if project_paused:
            paused_projects.add(prefix)
        if row["kind"] == "standing":
            setup = setups.get(row["id"])
            if (not paused(prefix, row["id"]) and (setup is None or setup["advance_mode"] == "idle")
                    and exploration_available(db, row, now)):
                standing = standing_summary(row, include_ticket=True)
                if setup is not None:
                    standing["keep_exploring"] = True
                standing_goals.append(standing)
        else:
            dated = dated_goal(db, prefix, owner, row, pending_first_review=row["id"] in pending)
            if paused(prefix, row["id"]):
                dated["routine_explore_paused"] = True
            dated_goals.append({**reference, **dated})
    return {"standing_goals": standing_goals, "dated_goals": dated_goals,
            **({"routine_explore_paused_projects": sorted(paused_projects)} if paused_projects else {})}


def save(db, project, owner, goal):
    row = next(iter(goal_rows(db, [owner], project, "original")), None)
    related = owned_tickets(db, project, owner, goal[2]) if goal is not None else None
    created = write_goal(db, project, owner, "original", row, goal)
    saved = {"summary": goal[0], "deadline": goal[1], "tickets": related} if goal is not None else None
    return saved, created


def owned_tickets(db, project, owner, ids):
    related = tickets(db, project, owner, ids)
    if len(related) != len(ids):
        raise ValueError("Choose tickets you own in this project.")
    return related


def milestones(db, project, owner, *, include_ticket=False):
    return [
        {**dated_goal(db, project, owner, row),
         **({"ticket": projects.row_reference(row)} if include_ticket else {})}
        for row in goal_rows(db, [owner], project, "milestone")
    ]


def save_milestone(db, project, owner, previous, goal, *, allow_exact_retry=False):
    rows = {row["summary"]: row for row in goal_rows(db, [owner], project, "milestone")}
    row = rows.get(previous)
    if goal is None:
        write_goal(db, project, owner, "milestone", row, None)
        return None, None
    summary, deadline, ids = goal
    related = owned_tickets(db, project, owner, ids)
    saved = {"summary": summary, "deadline": deadline, "tickets": related}
    if summary != previous and summary in rows:
        if previous is not None:
            raise ValueError("Choose a different milestone name.")
        existing = rows[summary]
        if allow_exact_retry and (deadline, json.dumps(ids)) == (existing["deadline"], existing["ticket_ids"]):
            return saved, None
        raise ValueError("A milestone with this name already exists. Edit it or choose a different name.")
    if previous is not None and row is None:
        raise LookupError("Milestone not found in your goals.")
    created = write_goal(db, project, owner, "milestone", row, goal)
    return saved, created
