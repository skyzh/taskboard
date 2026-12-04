"""Save the owner and timing of Goal work through existing schedule records."""

import json
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import tasks_goal_cadence as cadence
import tasks_goal_outcomes as outcomes
from tasks_goals import CRITERION_LIMIT, EXPLORATION_SETTING, exploration_criterion, read_work_setup
from tasks_guidance import set_project_value
from tasks_recurring import checked_slot, utc, utc_text


MODES = {"with_review", "daily", "interval", "idle"}
FIELDS = {"advance_owner", "advance_mode", "review", "advance_schedule", "stopping_criterion"}
ADVISORY = {
    "code": "goal_advance_unset",
    "message": "Make sure this goal is advanced by other agents.",
}
SETUP_PROMPT = (
    "Choose who advances the Goal. If others do the work, schedule a Review. "
    "If you do the work, choose Advance with Review, daily, at an hourly interval, or continuously when idle. "
    "For continuously when idle with a stop condition, provide a written stopping criterion. "
    "A blank Advance can be saved. If Advance is unset, make sure this goal is advanced by other agents. "
    "A Review recommends a Goal assessment."
)


def _daily(data):
    if not isinstance(data, dict) or set(data) != {"local_time", "time_zone"}:
        raise ValueError("Provide a local_time and time_zone for a daily schedule.")
    local, zone = data["local_time"], data["time_zone"]
    if not isinstance(local, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", local):
        raise ValueError("Provide a daily time in HH:MM.")
    if not isinstance(zone, str) or len(zone) > 80:
        raise ValueError("Provide an IANA time zone.")
    try:
        ZoneInfo(zone)
    except (ValueError, ZoneInfoNotFoundError) as error:
        raise ValueError("Provide an IANA time zone.") from error
    return {"local_time": local, "time_zone": zone}


def _interval(data):
    if not isinstance(data, dict) or set(data) != {"cadence_hours", "anchor_at"}:
        raise ValueError("Provide cadence_hours and anchor_at for interval Advance.")
    hours, raw_anchor = data["cadence_hours"], data["anchor_at"]
    if type(hours) is not int or not 1 <= hours <= 8760:
        raise ValueError("Provide a positive interval of at most 8760 hours.")
    if not isinstance(raw_anchor, str) or len(raw_anchor) > 35:
        raise ValueError("Provide an interval start with a UTC offset.")
    try:
        anchor = datetime.fromisoformat(raw_anchor)
        if anchor.utcoffset() is None:
            raise ValueError("Use an offset.")
        anchor = utc(anchor.astimezone(timezone.utc))
        checked_slot(anchor, hours)
    except (OverflowError, TypeError, ValueError) as error:
        raise ValueError("Provide an interval start with an offset and whole seconds.") from error
    return {"cadence_hours": hours, "anchor_at": utc_text(anchor)}


def validate(data):
    if not isinstance(data, dict) or "review" not in data or data.keys() - FIELDS:
        raise ValueError("Provide the Goal's daily Review schedule.")
    owner, mode = data.get("advance_owner"), data.get("advance_mode")
    if owner not in ("others", "agent", None):
        raise ValueError("Choose others or agent for advance_owner.")
    if mode is not None and (owner != "agent" or not isinstance(mode, str) or mode not in MODES):
        raise ValueError("Choose with_review, daily, interval, or idle for agent Advance.")
    timing = data.get("advance_schedule")
    if mode == "daily":
        timing = _daily(timing)
    elif mode == "interval":
        timing = _interval(timing)
    elif timing is not None:
        raise ValueError("Advance timing applies only to daily or interval Advance.")
    setup = {"advance_owner": owner, "advance_mode": mode, "review": _daily(data["review"]), "advance_schedule": timing}
    if "stopping_criterion" in data:
        criterion = data["stopping_criterion"]
        if criterion is not None:
            if mode != "idle":
                raise ValueError("A stopping criterion applies only to idle Advance.")
            if (not isinstance(criterion, str) or len(criterion) > CRITERION_LIMIT
                    or not criterion.strip() or not criterion.isprintable()):
                raise ValueError(f"Provide a one-line stopping criterion of up to {CRITERION_LIMIT} characters.")
            criterion = criterion.strip()
        if mode == "idle":
            setup["stopping_criterion"] = criterion
    return setup


def _select(schedules, action):
    return next((item for item in schedules if item["action"] == action and item["state"] != "canceled"), None)


def _timing(schedule):
    if schedule["cadence"] == "daily":
        return {key: schedule[key] for key in ("local_time", "time_zone")}
    return {key: schedule[key] for key in ("cadence_hours", "anchor_at")}


def present(db, goal, schedules, *, legacy_idle):
    stored = read_work_setup(db, goal["goal_id"])
    if stored is None:
        review = _select(schedules, "review")
        advance = _select(schedules, "advance")
        if advance:
            owner, mode = "agent", advance["cadence"]
        else:
            owner, mode = ("agent", "idle") if legacy_idle else (None, None)
    else:
        owner, mode = stored["advance_owner"], stored["advance_mode"]
        by_id = {item["schedule_id"]: item for item in schedules}
        review, advance = by_id.get(stored["review_schedule_id"]), by_id.get(stored.get("advance_schedule_id"))
    criterion = (
        exploration_criterion(db, goal["legacy_task_id"])
        if mode == "idle" and goal["legacy_task_id"] is not None else None
    )
    return {
        "advance_owner": owner,
        "advance_mode": mode,
        "review": _timing(review) if review else None,
        "advance_schedule": _timing(advance) if advance and mode in ("daily", "interval") else None,
        "stopping_criterion": criterion or None,
        "advisory": ADVISORY if mode is None and goal["state"] == "open" else None,
    }


def _configuration(action, cadence, timing, previous, *, active=True):
    return {
        "action": action, "state": (previous["state"] if previous else "active") if active else "paused",
        "cadence": cadence, "time_zone": timing.get("time_zone", "UTC"),
        "local_time": timing.get("local_time"), "cadence_hours": timing.get("cadence_hours"),
        "anchor_at": timing.get("anchor_at"), "stop_after": previous["stop_after"] if previous else None,
        "prompt": previous["prompt"] if previous else None,
    }


def save(db, goal, data, now):
    goal_id = goal["goal_id"]
    if data.get("stopping_criterion") is not None and goal["legacy_task_id"] is None:
        raise ValueError("Choose a Goal ticket that supports idle exploration.")
    stored = read_work_setup(db, goal_id)
    schedules = [dict(row) for row in db.execute(
        """SELECT * FROM goal_outcome_schedules WHERE goal_id = ? AND legacy = 0
           ORDER BY CASE state WHEN 'active' THEN 0 ELSE 1 END, schedule_id""", (goal_id,),
    )]
    by_id = {item["schedule_id"]: item for item in schedules}
    review = by_id.get(stored["review_schedule_id"]) if stored else _select(schedules, "review")
    advance = by_id.get(stored.get("advance_schedule_id")) if stored else _select(schedules, "advance")
    legacy = outcomes.legacy_review_config(db, goal["legacy_task_id"]) if goal["legacy_task_id"] else None
    review_config = _configuration("review", "daily", data["review"], review)
    if not review and legacy and legacy["state"] == "paused":
        review_config["state"] = "paused"
    review_id, changed = outcomes.save_schedule(db, goal_id, review["schedule_id"] if review else None, review_config, now)
    advance_id = advance["schedule_id"] if advance else None
    mode = data["advance_mode"]
    if mode in ("daily", "interval"):
        config = _configuration("advance", mode, data["advance_schedule"], advance)
        if advance and stored and stored["advance_mode"] not in ("daily", "interval"):
            config["state"] = "active"
        advance_id, saved = outcomes.save_schedule(db, goal_id, advance_id, config, now)
        changed = changed or saved
    elif advance and advance["state"] == "active":
        config = _configuration("advance", advance["cadence"], _timing(advance), advance, active=False)
        _, saved = outcomes.save_schedule(db, goal_id, advance_id, config, now)
        changed = changed or saved
    document = {
        "advance_owner": data["advance_owner"], "advance_mode": mode,
        "review_schedule_id": review_id, "advance_schedule_id": advance_id,
    }
    if document != stored:
        if stored is None:
            cadence.end_interval_review(db, goal["legacy_task_id"], now)
        db.execute("""INSERT INTO board_settings (key, value) VALUES (?, ?)
                      ON CONFLICT (key) DO UPDATE SET value = excluded.value""",
                   (f"goal:{goal_id}:work_setup", json.dumps(document, sort_keys=True)))
        changed = True
    if "stopping_criterion" in data and goal["legacy_task_id"] is not None:
        criterion_saved = set_project_value(
            db, EXPLORATION_SETTING + str(goal["legacy_task_id"]), data["stopping_criterion"],
        )
        changed = changed or criterion_saved
    return changed
