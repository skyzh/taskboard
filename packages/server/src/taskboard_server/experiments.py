"""Opt-in experiment checks. All changes share the normal board writer transaction."""

from datetime import datetime, timedelta
import json
from math import isfinite
from types import SimpleNamespace

import tasks_activity_deletions as deletions
import tasks_core as ledger
import tasks_profiles as profiles
import tasks_projects as projects
import tasks_ring1 as ring1
import workers


PREFIX = "experiment:"
WINDOW = timedelta(hours=24)


def load(db, number):
    row = db.execute("SELECT value FROM board_settings WHERE key = ?", (PREFIX + str(number),)).fetchone()
    return json.loads(row[0]) if row else None


def save(db, number, saved):
    db.execute("""INSERT INTO board_settings (key, value) VALUES (?, ?)
                  ON CONFLICT (key) DO UPDATE SET value = excluded.value""",
               (PREFIX + str(number), json.dumps(saved, allow_nan=False)))


def text(data, key):
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > 500:
        raise ValueError(f"Supply {key} in 1 to 500 characters.")
    return value.strip()


def numbers(values):
    if not isinstance(values, dict) or not 1 <= len(values) <= 12 or not all(
            isinstance(k, str) and 0 < len(k.strip()) <= 60 and type(v) in (float, int) and abs(v) < 1e20
            and isfinite(v) for k, v in values.items()):
        raise ValueError("Supply named numeric measurements.")
    return values


def eligible(db, project, key, roster):
    person = profiles.get(db, key)
    return (person and person["kind"] == "agent" and not key.startswith(("external-agent:", "watcher:"))
            and ring1.visible(db, project, key) and not ring1.dri_removed(db, project, key)
            and (project != projects.DEFAULT or roster is None
                 or person["subject"] in projects.writer_roster(db, roster)))


def log(db, task, note, at, context, actor="Taskboard"):
    return ledger.record(db, task["id"], "log", actor, task["state"], note, None, [],
                         {"experiment": context}, at=at)


def review(db, task, saved, reason):
    reviewer = saved["reviewer"]
    if reviewer == task["dri"]:
        raise ValueError("Choose a reviewer independent of the experiment owner.")
    largest = max(saved["cost_percent"], key=saved["cost_percent"].get)
    brief = (f"{reason} Independently review the code and full breakdown {saved['cost_percent']}. "
             f"Check whether to tackle {largest} first. Consider removing the cost. {saved['remove']}")
    args = SimpleNamespace(command="delegate", id=task["id"], worker=reviewer, role="review",
                           brief=brief,
                           effort="high", by=task["dri"])
    ledger.change_worker_run(db, args, [])
    saved["review"] = args.run
    saved.setdefault("reviews", []).append(args.run)


def cost_breakdown(data):
    costs = numbers(data.get("cost_percent"))
    if "unknown" not in costs or min(costs.values()) < 0 or abs(sum(costs.values()) - 100) > 0.001:
        raise ValueError("Account for 100% of cost including unknown.")
    return costs


def opened(db, task, data, at):
    saved = {k: text(data, k) for k in ("metric", "unit", "direction", "conditions", "reviewer",
                                        "remove", "alternative", "tradeoff")}
    if saved["direction"] not in ("lower", "higher"):
        raise ValueError("Choose lower or higher.")
    costs = cost_breakdown(data)
    targets = numbers(data.get("targets"))
    baseline = numbers(data["baseline"]) if "baseline" in data else {}
    if baseline and baseline.keys() != targets.keys():
        raise ValueError("Match each target to its own baseline.")
    saved.update(id=projects.row_reference(task), project=task["project_prefix"], started=at,
                 owner=task["dri"], cost_percent=costs, targets=targets, rounds={}, episodes=[],
                 watches={}, metrics={k: dict(best=baseline.get(k), since=at, flat=0) for k in targets})
    review(db, task, saved, "Experiment started.")
    return saved


def reached(saved, name):
    value = saved["metrics"][name]["best"]
    target = saved["targets"][name]
    return value is not None and (value <= target if saved["direction"] == "lower" else value >= target)


def stop_if_due(db, task, saved, at):
    if saved.get("stalled"):
        return False
    due = []
    for name, metric in saved["metrics"].items():
        if reached(saved, name):
            continue
        expiry = datetime.fromisoformat(metric["since"]) + WINDOW
        if expiry <= datetime.fromisoformat(at):
            due.append(f"{name} had no verified gain by {expiry.isoformat()}")
        elif metric["flat"] >= 2:
            due.append(f"{name} had two unsuccessful rounds")
    if not due:
        return False
    recent = list(saved["rounds"].values())[-2:]
    attempts = " ".join(f"{r['hypothesis']} — {r['reason']}" for r in recent) or "No completed rounds."
    readings = ", ".join(f"{name} {values['best']} (target {saved['targets'][name]})"
                         for name, values in saved["metrics"].items())
    summary = (f"Experiment {saved['id']} stopped. {', '.join(due)}. "
               f"Best {saved['metric']} in {saved['unit']} · {readings}. Cost (%) {saved['cost_percent']}. "
               f"{attempts} Options 1. {saved['remove']} 2. {saved['alternative']} "
               f"Consider the tradeoff. {saved['tradeoff']}")
    event = log(db, task, summary, at, {"action": "stall", "due": due})
    review(db, task, saved, "Experiment stalled.")
    # Respect another sender's outstanding FYI. A separate action ticket
    # reaches the owner without replacing, editing or duplicating that FYI.
    if db.execute("""SELECT 1 FROM attention_requests WHERE task_id = ? AND intent = 'fyi'
                      AND handled_at IS NULL AND canceled_at IS NULL""", (task["id"],)).fetchone():
        args = SimpleNamespace(project=saved["project"], dri=task["dri"], by="Taskboard",
                               title=f"Choose a new approach for {saved['id']}", brief=summary,
                               step="Read the independent review and decide whether to restart.")
        ledger.create_task_record(db, args, [], context={"experiment_stall": event}, at=at)
    else:
        db.execute("""INSERT INTO attention_requests(task_id, sender, recipient, reason, links, raised_at, intent, request_key)
                  VALUES (?, 'Taskboard', ?, ?, '[]', ?, 'fyi', ?)""",
               (task["id"], task["dri"], summary, at, f"experiment-{event}"))
    saved["episodes"].append(dict(event=event, at=at, due=due, review=saved["review"], owner=task["dri"]))
    saved["stalled"] = event
    return True


def result(saved, data, at):
    key = text(data, "round")
    if any(r["evidence"] == data.get("evidence") for r in saved["rounds"].values()):
        raise ValueError("Use fresh measurement evidence for a different round.")
    entry = {k: text(data, k) for k in ("hypothesis", "remove", "reason", "conditions", "outcome")}
    if entry["outcome"] not in ("measured", "rejected"):
        raise ValueError("Choose measured or rejected.")
    values = {}
    if entry["outcome"] == "measured":
        values = numbers(data.get("values"))
        if values.keys() != saved["targets"].keys() or entry["conditions"] != saved["conditions"]:
            raise ValueError("Provide comparable live results for all target conditions.")
        if data.get("live") is not True or type(data.get("guardrails")) is not bool:
            raise ValueError("Confirm a live measurement and record the guardrail verdict.")
    entry.update(at=at, values=values, evidence=data["evidence"], guardrails=data.get("guardrails"))
    for name, metric in saved["metrics"].items():
        value, best = values.get(name), metric["best"]
        if value is None or not entry["guardrails"]:
            metric["flat"] += 1
        elif best is None:
            metric["best"] = value
        elif (value < best if saved["direction"] == "lower" else value > best):
            metric.update(best=value, since=at, flat=0)
            metric.setdefault("first_gain", at)
        else:
            metric["flat"] += 1
    if "cost_percent" in data:
        saved["cost_percent"] = cost_breakdown(data)
        entry["cost_percent"] = saved["cost_percent"]
    saved["rounds"][key] = entry


def record(db, task, actor, data, at, roster):
    project = task["project_prefix"]
    if task["dri"] != actor or task["state"] in ("done", "closed") or not eligible(db, project, actor, roster):
        raise PermissionError("Only the current agent owner of open work can change an experiment.")
    action = text(data, "action")
    saved = load(db, task["id"])
    if saved and saved["project"] != project:
        raise ValueError("The original project has changed.")
    if action == "start" and not saved:
        reviewer = text(data, "reviewer")
        if not eligible(db, project, reviewer, roster):
            raise ValueError("Choose an eligible reviewer.")
        saved = opened(db, task, data, at)
    elif not saved:
        raise ValueError("Start this experiment first.")
    elif action == "start" or (action == "result" and text(data, "round") in saved["rounds"]):
        return saved
    elif action == "end":
        if saved.get("ended"):
            return saved
        saved["ended"] = at
        saved["disposition"] = "target met" if all(reached(saved, k) for k in saved["metrics"]) else "stopped short"
    elif saved.get("ended") or not eligible(db, project, saved["reviewer"], roster):
        raise ValueError("Check the active experiment and reviewer.")
    elif action == "watch":
        ticket = text(data, "ticket")
        if projects.identifier(ticket)[0] != project:
            raise ValueError("Choose a ticket in this project.")
        child = ledger.get_work_task(db, projects.resolve(db, ticket))
        if child["project_prefix"] != project or child["dri"] != actor or child["state"] not in ("ready", "in_progress"):
            raise ValueError("Choose another open ticket you own in this project.")
        if child["id"] == task["id"] or ledger.task_goal_kind(db, child["id"]):
            raise ValueError("Use a separate handoff ticket.")
        if saved["watches"].get(str(child["id"])) == child["event_id"]:
            return saved
        saved["watches"][str(child["id"])] = child["event_id"]
    elif action in ("result", "restart"):
        if task["dri"] == saved["reviewer"]:
            raise ValueError("Reassign the experiment to an owner independent of the reviewer.")
        if stop_if_due(db, task, saved, at):
            save(db, task["id"], saved)
            return saved
        if action == "result" and saved.get("stalled"):
            return saved
        run = workers.get_run(db, saved["review"])
        if run["result"] != "completed" or run["worker"] == actor:
            raise ValueError("Complete the independent review first.")
        if action == "restart":
            if not saved.get("stalled") or data.get("episode") != saved["stalled"]:
                raise ValueError("Choose the current stall episode.")
            saved["episodes"][-1].update(decision=text(data, "decision"), approach=text(data, "approach"),
                                         by=actor, restarted=at)
            saved.pop("stalled")
            for metric in saved["metrics"].values():
                metric.update(flat=0, since=at)
        else:
            if type(data.get("evidence")) is not int or data["evidence"] <= saved["start_event"]:
                raise ValueError("Supply a new evidence event after enrollment.")
            result(saved, data, at)
            saved["remove"] = text(data, "remove")
            saved["rounds"][data["round"].strip()]["owner"] = actor
    else:
        raise ValueError("Choose start, watch, result, restart or end.")
    evidence = data.get("evidence")
    if type(evidence) is not int or not 0 < evidence <= projects.MAX_ID or not db.execute(f"""
        SELECT 1 FROM events WHERE id = ? AND task_id = ? AND {deletions.visible_sql(db)}
    """, (evidence, task["id"])).fetchone():
        raise ValueError("Link a visible evidence event on this ticket.")
    note = f"Experiment {saved['id']} · {action}. Evidence event {evidence}."
    if action == "result":
        note += f" {data['round']} · {data['reason']}."
    event = log(db, task, note,
                at, {"action": action, "evidence": evidence}, actor)
    if action == "start":
        saved.update(source=evidence, start_event=event)
    if action == "result":
        stop_if_due(db, task, saved, at)
    save(db, task["id"], saved)
    return saved


def return_unclaimed(db, task, saved, floor, at, roster):
    if (not task or task["project_prefix"] != saved["project"] or task["state"] != "ready"
            or task["current_action"] != "transfer" or task["event_id"] <= floor
            or datetime.fromisoformat(at) - datetime.fromisoformat(task["at"]) < timedelta(minutes=30)):
        return False
    context = ledger.event_context(task)
    sender, recipient = context.get("previous_dri"), task["dri"]
    if (context.get("experiment_return") or context.get("ownership_action")
            or context.get("next_dri") != recipient or not sender
            or not all(eligible(db, saved["project"], key, roster) for key in (sender, recipient))):
        return False
    # Only an owner-initiated handoff qualifies. A wake receipt is not pickup.
    if not db.execute("SELECT 1 FROM events WHERE id = ? AND actor = ? AND NOT backfill",
                      (task["event_id"], sender)).fetchone():
        return False
    if db.execute("""SELECT 1 FROM events WHERE task_id = ? AND action = 'transfer' AND id > ? AND id < ?""",
                  (task["id"], floor, task["event_id"])).fetchone():
        return False
    if db.execute("""SELECT 1 FROM events WHERE task_id = ? AND id > ? AND actor = ?
                      AND action = 'log' AND NOT backfill
                      AND json_extract(context, '$.audit.action') IS NULL
                   UNION ALL SELECT 1 FROM worker_runs w JOIN events e ON w.task_id = e.task_id
                     WHERE w.task_id = ? AND w.worker = ? AND e.id > ? AND e.action = 'log'
                       AND json_extract(e.context, '$.audit.action') = 'worker-start'
                       AND CAST(json_extract(e.context, '$.audit.run_id') AS BIGINT) = w.id
                   UNION ALL SELECT 1 FROM cue_pauses WHERE task_id = ? AND owner = ? AND until_at > ?""",
                  (task["id"], task["event_id"], recipient, task["id"], recipient, task["event_id"],
                   task["id"], recipient, at)).fetchone():
        return False
    db.execute("UPDATE tasks SET dri = ? WHERE id = ?", (sender, task["id"]))
    ledger.record(db, task["id"], "transfer", "Taskboard", "ready",
                  "Not picked up within 30 minutes. Take the work, choose another owner or escalate.",
                  None, [], {"experiment_return": task["event_id"], "experiment_id": saved["id"],
                             "previous_dri": recipient, "next_dri": sender}, at=at)
    return True


def tick(db, at, touched, project, roster):
    for row in db.execute("SELECT key, value FROM board_settings WHERE key LIKE 'experiment:%'").fetchall():
        saved = json.loads(row["value"])
        scope = saved["project"]
        if saved.get("ended") or (project and scope != project) or projects.archived_at(db, scope):
            continue
        number = int(row["key"][len(PREFIX):])
        task = ledger.find_task(db, number)
        if (not task or task["project_prefix"] != scope or task["state"] in ("done", "closed")
                or not eligible(db, scope, task["dri"], roster)):
            continue
        for ticket, floor in saved["watches"].items():
            if return_unclaimed(db, ledger.find_task(db, int(ticket)), saved, floor, at, roster):
                touched.add(scope)
        if (saved["reviewer"] != task["dri"] and eligible(db, scope, saved["reviewer"], roster)
                and stop_if_due(db, task, saved, at)):
            save(db, number, saved)
            touched.add(scope)
