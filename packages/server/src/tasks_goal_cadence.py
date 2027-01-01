"""Select signed goal-review cues without changing ticket state or queue priority."""

from collections import Counter
from datetime import date, datetime, timedelta, timezone
import json
import re

import tasks_activity_deletions as activity_deletions
import tasks_core as ledger
import tasks_goals as goals
import tasks_goal_intervals as intervals
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage
from tasks_recurring import checked_slot, clear_move, moved_slot, moved_slots, utc, utc_text


DEADLINE_TIME = "09:00"


INACTIVE_REVIEW = "goal-review-inactive:"
REVIEW_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")


def inactive_key(number):
    return f"{INACTIVE_REVIEW}{number}"


def schedule_rows(db, owner, project):
    return db.execute(
        """SELECT tasks.id, review.review_time, paused.value AS paused_time
           FROM tasks
           JOIN task_goals AS goal ON goal.task_id = tasks.id AND goal.retired = 0
           LEFT JOIN goal_review_times AS review ON review.task_id = tasks.id
           LEFT JOIN board_settings AS paused ON paused.key = ? || CAST(tasks.id AS TEXT)
           WHERE tasks.dri = ? AND (? IS NULL OR tasks.project_prefix = ?)
             AND (review.review_time IS NOT NULL OR paused.value IS NOT NULL)""",
        (INACTIVE_REVIEW, owner, project, project),
    )


def schedule_times(db, number):
    row = db.execute(
        """SELECT review.review_time, paused.value AS paused_time FROM tasks
           LEFT JOIN goal_review_times AS review ON review.task_id = tasks.id
           LEFT JOIN board_settings AS paused ON paused.key = ?
           WHERE tasks.id = ?""", (inactive_key(number), number),
    ).fetchone()
    return row["review_time"], row["paused_time"]


def save_review_time(db, owner, number, value):
    return change_schedule(db, owner, number, "cancel" if value == "" else "enable", value)


def end_interval_review(db, number, now):
    if number is None or (schedule := intervals.read(db, number)) is None:
        return
    if not (goals.read_ticket_work_setup(db, number) or {}).get("review_schedule_id"):
        task = ledger.get_task(db, number)
        intervals.preserve_history(db, task["dri"], number, projects.row_reference(task), schedule, None, now)


def change_schedule(db, owner, number, change, value=None, *, cadence_hours=None, next_at=None):
    task = ledger.find_task(db, number)
    if task is None or task["dri"] != owner:
        raise PermissionError("Choose a goal you own.")
    if task["state"] == "done" or ledger.task_goal_kind(db, number) is None:
        raise ValueError("Choose an active goal ticket.")
    project = projects.row_project(task)
    ticket = projects.row_reference(task)
    now = datetime.fromisoformat(ledger.timestamp())
    from tasks_goal_work_setup import change_combined_review_schedule

    combined = change_combined_review_schedule(db, task, change, value, now, cadence_hours=cadence_hours, next_at=next_at)
    if combined is not None:
        receipt, changed = combined
        if changed:
            ledger.bump_revision(db, project)
        return {"ticket": ticket, **receipt}
    current_time, paused_time = schedule_times(db, number)
    current_interval = intervals.read(db, number)
    next_interval = current_interval
    if change == "enable":
        if cadence_hours is not None or next_at is not None:
            if value is not None or type(cadence_hours) is not int or cadence_hours <= 0 or next_at is None:
                raise ValueError("Choose a daily Pacific time or a positive interval and its first Review time.")
            start = utc(next_at)
            checked_slot(start, cadence_hours)
            next_interval = {"cadence_hours": cadence_hours, "anchor_at": utc_text(start), "paused": False}
            if current_interval and not current_interval["paused"] and all(
                next_interval[field] == current_interval[field] for field in next_interval
            ):
                next_interval = current_interval
            next_time, next_paused = None, ""
        else:
            if not isinstance(value, str) or not REVIEW_TIME.fullmatch(value):
                raise ValueError("Provide a Pacific review time in HH:MM.")
            next_interval = None
            next_time, next_paused = value, None
    elif current_interval is not None:
        next_time, next_paused = None, ""
        if change == "pause":
            next_interval = {**current_interval, "paused": True}
        elif change == "resume":
            if current_interval["paused"]:
                next_interval = {**current_interval, "paused": False, "resumed_at": utc_text(now)}
        else:
            next_interval = None
    elif change == "pause":
        next_time, next_paused = None, current_time or paused_time
    elif change == "resume":
        next_time = paused_time or current_time
        next_paused = None if next_time else paused_time
    else:
        # Keep an empty marker so cancellation does not reactivate a superseded review date.
        next_time = None
        next_paused = "" if current_time is not None or paused_time is not None else None

    # Older builds read only the active table, so a paused reminder stays silent on rollback.
    if next_time != current_time:
        if next_time is None:
            db.execute("DELETE FROM goal_review_times WHERE task_id = ?", (number,))
        else:
            db.execute(
                """INSERT INTO goal_review_times (task_id, review_time) VALUES (?, ?)
                   ON CONFLICT (task_id) DO UPDATE SET review_time = excluded.review_time""",
                (number, next_time),
            )
    if next_paused != paused_time:
        if next_paused is None:
            db.execute("DELETE FROM board_settings WHERE key = ?", (inactive_key(number),))
        else:
            db.execute(
                """INSERT INTO board_settings (key, value) VALUES (?, ?)
                   ON CONFLICT (key) DO UPDATE SET value = excluded.value""",
                (inactive_key(number), next_paused),
            )
    if next_interval != current_interval:
        if not (goals.read_ticket_work_setup(db, number) or {}).get("review_schedule_id"):
            intervals.preserve_history(db, owner, number, ticket, current_interval, next_interval, now)
        intervals.write(db, number, next_interval)
    if (next_time, next_paused, next_interval) != (current_time, paused_time, current_interval):
        clear_move(db, f"legacy:{number}")
        ledger.bump_revision(db, project)
    if next_interval is not None:
        return {"ticket": ticket, "review_time": None, **describe_interval(db, task, next_interval, now)}
    return {"ticket": ticket, "review_time": next_time or next_paused or None,
            "state": "active" if next_time else "paused" if next_paused else None}


def completed_today(at, now):
    return at is not None and datetime.fromisoformat(at).astimezone(goals.PACIFIC).date() == now.date()


def review_slot(db, number, now, *, daily=None, interval=None):
    move = moved_slot(db, f"legacy:{number}")
    if move and now < utc(move["following"]):
        target = utc(move["target"])
        if daily and now.astimezone(goals.PACIFIC).date() != target.astimezone(goals.PACIFIC).date():
            return None
        return target if target <= now else None
    if daily:
        slot = goals.review_slot(now.date(), daily)
        return slot if slot <= now else None
    return intervals.current_slot(interval, now)


def apply_move(db, number, schedule, now, *, moves=None):
    if not schedule or schedule["state"] != "active":
        return schedule
    move = moved_slot(db, f"legacy:{number}", moves)
    if move and now < utc(move["following"]):
        target = utc(move["target"])
        if target > now:
            schedule["next_at"] = move["target"]
            return schedule
        if schedule["cadence"] == "daily":
            day = target.astimezone(goals.PACIFIC).date()
            key = f"review:{projects.for_task(db, number)}:{day}"
            consumed = now.astimezone(goals.PACIFIC).date() > day
        else:
            key = intervals.occurrence_key(projects.for_task(db, number), target)
            consumed = False
        if not consumed:
            consumed = occurrence_receipt(db, number, key, summary=moves is not None) is not None
        schedule["next_at"] = move["following"] if consumed else move["target"]
    return schedule


def describe_schedule(active_time, paused_time, last_completed, now):
    if not (active_time or paused_time):
        return None
    upcoming = None
    if active_time:
        day = now.date() + timedelta(days=1) if completed_today(last_completed, now) else now.date()
        upcoming = goals.review_slot(day, active_time).isoformat().replace("+00:00", "Z")
    return {"state": "active" if active_time else "paused", "review_time": active_time or paused_time,
            "cadence": "daily", "time_zone": "America/Los_Angeles", "next_at": upcoming}


def describe_interval(db, task, schedule, now, *, completed=None):
    upcoming = None
    if not schedule["paused"]:
        slot = intervals.current_slot(schedule, now)
        if slot is not None:
            number = task["id"]
            key = intervals.occurrence_key(projects.row_reference(task), slot)
            exists = occurrence_receipt(db, number, key) if completed is None else (number, key) in completed
            if exists:
                slot = None
        if slot is None:
            slot = intervals.next_after(schedule, now)
        upcoming = utc_text(slot)
    return {"state": "paused" if schedule["paused"] else "active", "cadence": "interval",
            "cadence_hours": schedule["cadence_hours"], "anchor_at": schedule["anchor_at"], "next_at": upcoming}


def ticket_schedule(db, task, current_time, paused_time, *, now=None, last_completed=None):
    number = task["id"]
    interval = intervals.read(db, number)
    if interval is None and current_time is None and paused_time is None:
        return None
    supplied_time = now is not None
    now = now or datetime.fromisoformat(ledger.timestamp()).astimezone(goals.PACIFIC)
    if interval is not None:
        return apply_move(db, number, describe_interval(db, task, interval, now), now)
    if not supplied_time and current_time:
        _, history, _ = review_history(db, [task])
        last_completed = history.get(number)
    return apply_move(db, number, describe_schedule(current_time, paused_time, last_completed, now), now)


def first_ticket_review_at(db, task):
    current_time, paused_time = schedule_times(db, task["id"])
    schedule = ticket_schedule(db, task, current_time, paused_time)
    return schedule["next_at"] if schedule is not None else None


def ticket_schedule_settings(db, numbers):
    if not numbers:
        return {}
    marks = ", ".join("?" for _ in numbers)
    rows = db.execute(f"""
        SELECT tasks.id, review.review_time, paused.value AS paused_time, interval_config.value AS interval_config
        FROM tasks
        LEFT JOIN goal_review_times AS review ON review.task_id = tasks.id
        LEFT JOIN board_settings AS paused ON paused.key = ? || CAST(tasks.id AS TEXT)
        LEFT JOIN board_settings AS interval_config ON interval_config.key = ? || CAST(tasks.id AS TEXT)
        WHERE tasks.id IN ({marks})
    """, (INACTIVE_REVIEW, intervals.PREFIX, *numbers))
    return {
        row["id"]: (
            row["review_time"], row["paused_time"],
            json.loads(row["interval_config"]) if row["interval_config"] else None,
        )
        for row in rows
    }


def first_ticket_review_dates(db, tasks, now):
    settings = ticket_schedule_settings(db, tuple(task["id"] for task in tasks))
    daily = [task for task in tasks if settings[task["id"]][0] and settings[task["id"]][2] is None]
    _, completions, _ = review_history(db, daily)
    interval_keys = {}
    for task in tasks:
        number = task["id"]
        interval = settings[number][2]
        if interval is not None and (slot := intervals.current_slot(interval, now)) is not None:
            interval_keys[number] = intervals.occurrence_key(projects.row_reference(task), slot)
    completed = set()
    if interval_keys:
        marks = ", ".join("?" for _ in interval_keys)
        receipts = db.execute(f"""
            SELECT task_id, {tasks_storage.json_value('context', 'goal_occurrence')} AS occurrence_key
            FROM events
            WHERE task_id IN ({marks}) AND action = 'log'
              AND {tasks_storage.json_value('context', 'goal_occurrence')} IN ({marks})
        """, (*interval_keys, *interval_keys.values()))
        completed = {(row["task_id"], row["occurrence_key"]) for row in receipts}
    moves = moved_slots(db, (f"legacy:{number}" for number in settings))
    dates = {}
    for task in tasks:
        number = task["id"]
        current, paused, interval = settings[number]
        schedule = (describe_interval(db, task, interval, now, completed=completed) if interval is not None
                    else describe_schedule(current, paused, completions.get(number), now))
        apply_move(db, number, schedule, now, moves=moves)
        dates[number] = schedule["next_at"] if schedule is not None else None
    return dates


def schedules(db, owner, project, now):
    from tasks_goal_outcomes import work_setup_review_summary

    active = goals.goal_rows(db, [owner], project)
    times = {row["id"]: row for row in schedule_rows(db, owner, project)}
    setups = goals.owner_work_setups(db, owner, project)
    native_review_ids = {number: setup["review_schedule_id"] for number, setup in setups.items()
                         if setup["review_schedule_id"] is not None}
    _, last_completed, _ = review_history(db, [
        row for row in active if row["id"] in times and row["id"] not in native_review_ids
    ])
    result = {}
    for row in active:
        number = row["id"]
        if schedule_id := native_review_ids.get(number):
            description = work_setup_review_summary(db, number, schedule_id, now=now)
        else:
            saved = times.get(number)
            description = ticket_schedule(
                db, row, saved["review_time"] if saved else None, saved["paused_time"] if saved else None,
                now=now, last_completed=last_completed.get(number),
            )
        if description:
            result[projects.row_reference(row)] = description
    return result


def occurrence_receipt(db, number, occurrence_key, *, summary=False):
    source = tasks_storage.moved_review_source(db) if summary else "events"
    matches = f"""SELECT id, at, context FROM {source} WHERE task_id = ? AND action = 'log'
                  AND {tasks_storage.json_value('context', 'goal_occurrence')} = ?"""
    if summary:
        # Filter before ordering. With a missing key PostgreSQL can otherwise
        # walk the entire event primary key looking for the first match.
        matches = f"WITH receipts AS MATERIALIZED ({matches}) SELECT * FROM receipts"
    return db.execute(f"{matches} ORDER BY id LIMIT 1", (number, occurrence_key)).fetchone()


def occurrences(db, owner, project, now, *, review_cues=None):
    """Offer exact Explore and Review occurrences on the same goal."""
    slots = list(_occurrence_slots(db, owner, project, now))
    # Fill the existing Explore slots with first passes, then least recently
    # completed repeats. A delivery receipt does not count as a completed pass.
    explores = iter(sorted((slot for slot in slots if slot[1]["kind"] == "explore"), key=lambda slot: slot[0]))
    for _, offer in slots:
        yield next(explores)[1] if offer["kind"] == "explore" else offer
    if review_cues is None:
        _, review_cues = due_reviews(db, owner, project, now, principal=owner, deadlines_only=True)
    scheduled = {offer["ticket"] for _, offer in slots if offer["kind"] == "review"}
    for cue in review_cues:
        ticket = cue["ticket"]
        if cue["kind"] != "deadline" or ticket in scheduled:
            continue
        deadline = date.fromisoformat(cue["key"].rsplit(":", 1)[1])
        review_time, _ = schedule_times(db, projects.resolve(db, ticket))
        due_at = goals.review_slot(deadline, review_time or DEADLINE_TIME)
        day = cue["day"]
        yield {"kind": "review", "ticket": ticket, "key": f"review:{ticket}:{day}", "day": day,
               "due_at": due_at.isoformat().replace("+00:00", "Z")}


def _occurrence_slots(db, owner, project, now):
    daily = {row["id"]: row["review_time"] for row in schedule_rows(db, owner, project)}
    setups = goals.owner_work_setups(db, owner, project)
    paused = goals.exploration_pauses(db, owner, now)
    day = now.date().isoformat()
    for row in goals.goal_rows(db, [owner], project):
        number = row["id"]
        review_time = daily.get(number)
        if row["state"] == "closed" or not ring1.visible(db, row["project_prefix"], owner):
            continue
        if not projects.current_cue(db, row["project_prefix"], None, event=row["event_id"]):
            continue
        ticket = projects.row_reference(row)
        deferred_until = ledger.event_context(row).get("defer_until")
        setup = setups.get(number)
        idle_advance = setup is not None and setup["advance_mode"] == "idle"
        if ((setup is None or idle_advance) and row["state"] in ("parked", "ready", "in_progress")
                and (not deferred_until or now >= datetime.fromisoformat(deferred_until))
                and not paused(row["project_prefix"], number)
                and goals.exploration_available(db, row, now)):
            key = f"explore:{ticket}:{day}"
            offer = {"kind": "explore", "ticket": ticket, "key": key, "day": day}
            if row["stopping_criterion"]:
                offer["stopping_criterion"] = row["stopping_criterion"]
            completed = occurrence_receipt(db, number, key)
            if completed is None:
                yield 0, offer
            elif idle_advance or row["stopping_criterion"] is not None:
                last = db.execute(
                    f"""SELECT id FROM events WHERE task_id = ? AND action = 'log'
                       AND {tasks_storage.json_value('context', 'goal_occurrence')} LIKE ?
                       ORDER BY id DESC LIMIT 1""",
                    (number, key + ":%"),
                ).fetchone()
                last_completed = (last or completed)["id"]
                yield last_completed, {**offer, "key": f"{key}:{last_completed}"}
        if setup is not None and setup["review_schedule_id"] is not None:
            # Only the already-due occurrence survives adoption, never the old clock.
            pending = setup.get("legacy_review_at_cutover")
            if not pending or pending["ticket"] != ticket or not db.execute("""
                SELECT 1 FROM goal_outcome_schedules
                WHERE schedule_id = ? AND action = 'review' AND state = 'active'
            """, (setup["review_schedule_id"],)).fetchone():
                continue
        else:
            pending = legacy_review_slot(db, number, ticket, now, review_time)
        if (pending and occurrence_receipt(db, number, pending["key"]) is None
                and projects.current_cue(db, row["project_prefix"], pending["due_at"])):
            yield 0, pending


def legacy_review_slot(db, number, ticket, now, review_time):
    """Use the exact key and due time the owner sees, including a moved slot."""
    if review_time:
        due_at = review_slot(db, number, now, daily=review_time)
    else:
        schedule = intervals.read(db, number)
        due_at = review_slot(db, number, now, interval=schedule) if schedule else None
    if due_at is None:
        return None
    day = now.date().isoformat()
    key = f"review:{ticket}:{day}" if review_time else intervals.occurrence_key(ticket, due_at)
    return {"kind": "review", "ticket": ticket, "key": key, "day": day, "due_at": utc_text(due_at)}


def drain_event(db, owner):
    """Return the latest ordinary-work disposition recorded by the signed owner."""
    ordinary = db.execute(
        f"""SELECT e.id
           FROM events AS e
           JOIN events AS previous ON previous.id = (
               SELECT id FROM events
               WHERE task_id = e.task_id AND id < e.id AND action NOT IN ('source-event', 'log')
               ORDER BY id DESC LIMIT 1
           )
           WHERE e.actor = ? AND previous.state IN ('ready', 'in_progress')
             AND (e.action IN ('done', 'park', 'wait', 'transfer', 'assign-human')
                  OR (e.action = 'update' AND e.state = 'done'))
             AND (e.action <> 'transfer' OR COALESCE({tasks_storage.json_value('e.context', 'previous_dri')}, e.actor) = e.actor)
             AND (e.action <> 'update' OR EXISTS (SELECT 1 FROM tasks WHERE id = e.task_id AND dri = e.actor))
             AND NOT EXISTS (
                 SELECT 1 FROM task_goals AS marker
                 LEFT JOIN goal_outcomes AS goal ON goal.legacy_task_id = marker.task_id
                 WHERE marker.task_id = e.task_id AND (
                     marker.retired = 0 OR goal.work_conversion_event_id IS NULL OR e.id <= goal.work_conversion_event_id
                 )
             )
           ORDER BY e.id DESC LIMIT 1""",
        (owner,),
    ).fetchone()
    worker = db.execute(
        f"""SELECT e.id
           FROM events AS e
           JOIN worker_runs AS run ON run.task_id = e.task_id
           WHERE e.actor = ? AND e.action = 'log'
             AND NOT EXISTS (SELECT 1 FROM peer_asks WHERE review_run_id = run.id)
             AND (
                 (run.id = {tasks_storage.json_value('e.context', 'worker_report_id')} AND run.worker = e.actor
                  AND run.role = 'review' AND run.status IN ('reported', 'collected'))
                 OR (run.id = {tasks_storage.json_value('e.context', 'worker_disposition_id')}
                     AND run.status = 'collected')
             )
           ORDER BY e.id DESC LIMIT 1""",
        (owner,),
    ).fetchone()
    return max(ordinary["id"] if ordinary else 0, worker["id"] if worker else 0)


def review_history(db, active):
    if not active:
        return Counter(), {}, {}
    placeholders = ", ".join("?" for _ in active)
    rows = db.execute(
        f"""SELECT task_id AS id, action, state, at, note, links, context FROM events
            WHERE task_id IN ({placeholders}) AND
              (action NOT IN ('source-event', 'log') OR {tasks_storage.json_value('context', 'goal_occurrence')} IS NOT NULL)
            ORDER BY task_id, events.id""",
        [row["id"] for row in active],
    )
    counts, last_completed, last_review = Counter(), {}, {}
    exact_occurrences = set()
    for event, review in goals.review_events(rows):
        number = event["id"]
        key = ledger.event_context(event).get("goal_occurrence", "") if event["action"] == "log" else ""
        if key.startswith(("explore:", "review:")):
            exact_occurrences.add(number)
        if review == "completed":
            counts[number] += 1
            last_review[number] = event["at"]
            # Keep legacy completions before the first exact occurrence. After that,
            # only an exact daily Review consumes the daily slot.
            if number not in exact_occurrences or (key.startswith("review:") and key.count(":") == 2):
                last_completed[number] = event["at"]
    return counts, last_completed, last_review


def completed_schedule_reviews(db, visible_task_ids, *, limit, visible_only=False):
    """Return original completed Review events for already-visible schedule rows."""
    if not visible_task_ids:
        return []
    placeholders = ", ".join("?" for _ in visible_task_ids)
    legacy_key = f"{tasks_storage.json_value('event.context', 'goal_occurrence')}"
    typed_key = f"{tasks_storage.json_value('event.context', 'goal_run.key')}"
    completed_at = ledger.event_time_sql("at")
    # SQLite otherwise repeats a board-wide scan of log actions for each
    # older owner's receipt. The existing task index bounds each lookup.
    owner = goals.activity_owner(
        "event", "ticket.dri", "goal.goal_id", ownership=tasks_storage.review_ownership_source(db),
    )
    visible = activity_deletions.visible_sql(db, "completed.id") if visible_only else "TRUE"
    candidates, events, selected = tasks_storage.schedule_review_source(db, placeholders)
    return db.execute(f"""
        WITH {candidates} completed AS (
            SELECT event.*, COALESCE(run.due_at, {tasks_storage.json_value('event.context', 'goal_review_due_at')}) AS review_due_at,
              ROW_NUMBER() OVER (
                PARTITION BY event.task_id, COALESCE({legacy_key}, CAST(event.id AS TEXT))
                ORDER BY event.id
            ) AS receipt_position
            FROM {events}
            JOIN tasks AS ticket ON ticket.id = event.task_id
            LEFT JOIN goal_outcomes AS goal ON goal.legacy_task_id = ticket.id AND goal.project = ticket.project_prefix
            LEFT JOIN goal_outcome_runs AS run ON run.goal_id = goal.goal_id AND run.key = {typed_key}
            LEFT JOIN goal_review_receipts AS receipt ON receipt.event_id = event.id
                AND receipt.task_id = ticket.id AND receipt.occurrence_key = {legacy_key}
                AND (receipt.goal_id IS NULL OR receipt.goal_id = goal.goal_id)
            WHERE ticket.id IN ({selected}) AND event.action = 'log' AND (
                ({legacy_key} LIKE 'review:' || ticket.project_prefix || '-'
                    || COALESCE(ticket.project_number, ticket.id) || ':_%'
                    AND (receipt.event_id IS NOT NULL OR {owner}))
                OR (run.action = 'review' AND run.schedule_id IS NOT NULL AND run.due_at IS NOT NULL
                    AND run.completed_at IS NOT NULL
                    AND run.completed_event_id = event.id
                    AND {tasks_storage.json_value('event.context', 'goal_run.goal_id')} = goal.goal_id
                    AND {tasks_storage.json_value('event.context', 'goal_run.action')} = 'review'
                    AND {tasks_storage.json_value('event.context', 'goal_run.stage')} = 'complete')
            )
        ), ranked AS (
            SELECT completed.*, ROW_NUMBER() OVER (
                PARTITION BY task_id ORDER BY {completed_at} DESC, id DESC
            ) AS recent_position
            FROM completed WHERE receipt_position = 1 AND {visible}
        )
        SELECT * FROM ranked WHERE recent_position <= ? ORDER BY task_id, recent_position
    """, (*visible_task_ids, limit)).fetchall()


def candidates(db, owner, project, now, *, busy, ordinary_busy, include_timed=False):
    """Read actor-owned cues. A consumer deduplicates each stable key across wakes."""
    today = now.date().isoformat()
    result = {
        "busy": busy, "ordinary_busy": ordinary_busy, "day": today,
        "standing": None, "cues": [], "drain_event": drain_event(db, owner),
    }
    if ordinary_busy:
        return result

    standing, cues = due_reviews(db, owner, project, now, principal=owner, include_timed=include_timed)
    if not busy or (standing and "continuation_event" in standing):
        result.update(standing=standing, cues=cues)
    return result


def continues_standing(row):
    return row["kind"] == "standing" and row["state"] == "in_progress" and bool(row["stopping_criterion"])


def due_reviews(db, owner, project, now, *, principal, include_timed=True, deadlines_only=False):
    """Project the same due review for Inbox and the wake carrier."""
    today = now.date().isoformat()
    instant = now.astimezone(timezone.utc)
    active = [
        row for row in goals.goal_rows(db, [owner], project)
        if (row["state"] == "parked" or continues_standing(row))
        and ring1.visible(db, row["project_prefix"], principal)
        and projects.current_cue(db, row["project_prefix"], None, event=row["event_id"])
        and (not deadlines_only or (row["deadline"] and row["deadline"] <= today))
    ]
    if not active:
        return None, []
    times = {row["id"]: row for row in schedule_rows(db, owner, project)}
    setups = goals.owner_work_setups(db, owner, project)
    counts, last_completed, last_review = review_history(db, active)
    paused = goals.exploration_pauses(db, owner, now)
    standing_offer = None
    deadlines, timed, scheduled = [], [], []
    for row in active:
        number = row["id"]
        ticket = projects.row_reference(row)
        summary = {"ticket": ticket, "summary": row["summary"], "completed_checks": counts[number]}
        standing = row["kind"] == "standing"
        setup = setups.get(number)
        if standing and (setup is None or setup["advance_mode"] == "idle") and not paused(row["project_prefix"], number):
            if not goals.exploration_available(db, row, now):
                continue
            if row["stopping_criterion"] or setup is not None:
                summary["keep_exploring"] = True
            standing_offer = summary
            if continues_standing(row):
                summary["continuation_event"] = row["event_id"]
                continue
        if include_timed and (until := ledger.event_context(row).get("defer_until")):
            due = datetime.fromisoformat(until)
            if instant >= due and projects.current_cue(db, row["project_prefix"], until):
                timed.append((due, {**summary, "kind": "timed", "key": f"timed:{ticket}:{until}", "day": today}))
                continue
        native_review = setup is not None and setup["review_schedule_id"] is not None
        interval = intervals.read(db, number) if not native_review else None
        if interval:
            if (slot := review_slot(db, number, now, interval=interval)) is not None:
                key = intervals.occurrence_key(ticket, slot)
                if occurrence_receipt(db, number, key) is None:
                    scheduled.append({**summary, "kind": "interval", "key": key, "day": today})
            # A saved interval owns the Review cadence even between slots and while paused.
            continue
        schedule = times.get(number)
        review_time = schedule["review_time"] if schedule and not native_review else None
        deadline = row["deadline"]
        if completed_today(last_completed.get(number), now):
            continue
        daily_due = review_time is not None and review_slot(db, number, now, daily=review_time) is not None
        deadline_due = deadline and (
            deadline < today or (deadline == today and instant >= goals.review_slot(now.date(), review_time or DEADLINE_TIME))
        )
        # The deadline and daily clock can describe the same review. Keep the deadline key
        # on its date and the daily key for later slots, including after a watcher restart.
        if deadline_due and (not daily_due or deadline == today):
            canceled = schedule and schedule["paused_time"] == ""
            completed = (last_review if canceled else last_completed).get(number)
            if completed:
                completed_day = datetime.fromisoformat(completed).astimezone(goals.PACIFIC).date().isoformat()
                if completed_day >= deadline:
                    continue
            deadlines.append((deadline, {
                **summary, "kind": "deadline", "key": f"deadline:{ticket}:{deadline}", "day": today,
            }))
        elif daily_due:
            scheduled.append({
                **summary, "kind": "standing-daily" if standing else "daily", "key": f"daily:{ticket}:{today}", "day": today,
            })
    return standing_offer, ([cue for _, cue in sorted(deadlines, key=lambda item: item[0])]
                            + [cue for _, cue in sorted(timed, key=lambda item: item[0])] + scheduled)
