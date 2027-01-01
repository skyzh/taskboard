"""Project-scoped delivery investigations issued by project and board ticks."""

import tasks_storage
from datetime import datetime, timedelta
import json
from types import SimpleNamespace

import tasks_agent_delivery as delivery
import tasks_app_wake_activity as activity
import tasks_ask_policy as ask_policy
import tasks_core as ledger
import tasks_profiles as profiles
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_runtime_observations as runtime
from tasks_storage import insert_id, row_lock

PREFIX = "self-diagnostics:"
LIMITS = {"daily_limit": 100, "open_limit": 100, "ready_minutes": 1440, "in_progress_minutes": 1440}


def defaults(project):
    return dict(enabled=False, resume_investigations=False, agent_scope="all", selected_agents=[],
                destination_project=project, investigator=None,
                daily_limit=3, open_limit=1, ready_minutes=10, in_progress_minutes=30)


def load(db, project):
    row = db.execute("SELECT value FROM board_settings WHERE key = ?", (PREFIX + project,)).fetchone()
    return json.loads(row["value"]) if row else {"settings": defaults(project), "cases": [], "seen": []}


def store(db, project, saved):
    db.execute("""INSERT INTO board_settings (key, value) VALUES (?, ?)
                  ON CONFLICT (key) DO UPDATE SET value = excluded.value""",
               (PREFIX + project, json.dumps(saved, sort_keys=True)))


def validate(data):
    if ("agent_scope" in data) != ("selected_agents" in data):
        raise ValueError("Supply both scope and selected agents.")
    if data.get("agent_scope", "all") not in ("all", "selected"):
        raise ValueError("Choose all or selected agents.")
    agents = data.get("selected_agents", [])
    if not isinstance(agents, list) or any(not isinstance(a, str) or not a.strip() for a in agents):
        raise ValueError("Supply a list of agent keys.")
    if type(data.get("resume_investigations", False)) is not bool:
        raise ValueError("Choose whether to resume investigations.")
    if type(data.get("enabled")) is not bool:
        raise ValueError("Choose whether to enable self-diagnostics.")
    for key, maximum in LIMITS.items():
        if type(data.get(key)) is not int or not 1 <= data[key] <= maximum:
            raise ValueError(f"Choose {key} between 1 and {maximum}.")
    if data["enabled"] or data.get("investigator") is not None:
        if not isinstance(data.get("investigator"), str) or not data["investigator"].strip():
            raise ValueError("Choose an investigator.")


def scan_time(db, owner, status):
    # A worker heartbeat can be fresh while selection was skipped.
    if status["runtime"]["state"] != "running":
        return None
    row = db.execute("""SELECT * FROM agent_delivery_runtime
                        WHERE owner = ? AND enrollment_revision = ?""", (owner, status["revision"])).fetchone()
    if row and "scan" in row.keys() and row["scan"]:
        return datetime.fromisoformat(json.loads(row["scan"])["at"])
    return None


READY_DEADLINE = timedelta(minutes=30)
READY_ALERT = "Ready for 30 minutes without pickup"
EXHAUSTED = "Reminder limit reached without pickup"


def exhausted_cues(db, owner, now):
    """Never combine lanes or different tickets to reach a reminder limit."""
    exhausted = set()
    for read in (activity.wake_attempts, activity.recovery_attempts):
        for cue, times in read(db, owner, now=now).items():
            if len(times) >= activity.LIMIT:
                exhausted.add(cue)
    return exhausted


def pickup_cue(db, task):
    """A re-completed blocker changes the Ready key without changing its Ready event."""
    from tasks_queries import BoardQueries

    state, event = task["state"], task["event_id"]
    key = f"{state}:{event}"
    if state == "ready" and task["current_action"] == "resume":
        wait = ledger.event_context(task).get("confirmed_blocker_event")
        if wait is not None and db.execute(
            "SELECT 1 FROM events WHERE id = ? AND actor = 'Taskboard'", (event,),
        ).fetchone():
            board = BoardQueries(db, "", principal=task["dri"])
            resolution = board.linked_wait_resolution(task["id"], task["project_prefix"], wait)
            if resolution:
                key += f":{wait}:{resolution['blocker_event']}"
    return state, key


def candidates(db, project, settings, now, at):
    from tasks_queries import INBOX_READY_CLAIM_FILTER, RUNNING

    # Collect diagnostic IDs once. A correlated lookup can scan every add event
    # for each project ticket before SQLite filters by current state.
    sql = ledger.current_tasks_sql(db) + f"""
        JOIN board_principals p ON p.ledger_key = tasks.dri AND p.kind = 'agent'
        WHERE tasks.project_prefix = ? AND events.state IN ('ready', 'in_progress')
          AND events.waiting_on IS NULL
          AND NOT EXISTS (SELECT 1 FROM task_goals WHERE task_id = tasks.id AND retired = 0)
          AND NOT EXISTS (SELECT 1 FROM worker_runs WHERE task_id = tasks.id AND ({RUNNING}))
          AND NOT EXISTS (SELECT 1 FROM cue_pauses WHERE task_id = tasks.id AND owner = tasks.dri AND until_at > ?)
          AND NOT EXISTS (SELECT 1 FROM stalled_cue_acknowledgments
                          WHERE task_id = tasks.id AND owner = tasks.dri AND source_event_id = events.id)
          AND tasks.id NOT IN (
              SELECT e.task_id FROM events e
              WHERE e.action = 'add' AND e.task_id IS NOT NULL
                AND {tasks_storage.json_value('e.context', 'diagnostic_project')} IS NOT NULL
          )
          AND {INBOX_READY_CLAIM_FILTER}
        ORDER BY events.id"""
    selected = None if settings.get("agent_scope", "all") == "all" else set(settings.get("selected_agents", []))
    statuses, scans, exhausted = {}, {}, {}

    def monitored(owner):
        if owner not in statuses:
            statuses[owner] = None
            if not ring1.visible(db, project, owner):
                return None
            status = delivery.status(db, {"agent_id": owner}, can_edit=False, now=now)
            # A prior report remains evidence of management during an outage.
            if (status["mechanism"] != "raft_app" or status["delivery"]["state"] == "off"
                    or not (status["revision"] or status["runtime"]["observed_at"])):
                return None
            statuses[owner] = status
            exhausted[owner] = set() if owner == settings["investigator"] else exhausted_cues(db, owner, now)
        return statuses[owner]

    restored_after = (projects.lifecycle(db, project) or {}).get("restored_after_event") or 0
    for row in db.execute(sql, (project, at, at)):
        state, owner = row["state"], row["dri"]
        if selected is not None and owner not in selected:
            continue
        if row["display_state"] != state or row["event_id"] <= restored_after:
            continue
        since = row["at"]
        if state == "in_progress":
            if row["eta"] and row["eta"] > at:
                continue
            last = db.execute("""SELECT MAX(at) FROM events WHERE task_id = ? AND id > ?
                                 AND actor = ? AND action = 'log' AND NOT backfill""",
                              (row["id"], row["event_id"], owner)).fetchone()[0]
            since = max(since, last or since)
        age = now - datetime.fromisoformat(since)
        if age < timedelta(0):
            continue
        status = monitored(owner)
        if not status:
            continue
        if exhausted[owner] and pickup_cue(db, row) in exhausted[owner]:
            reason = EXHAUSTED
        elif owner != settings["investigator"] and state == "ready" and age >= READY_DEADLINE:
            reason = READY_ALERT
        elif (age < timedelta(minutes=settings[state + "_minutes"])
              or status["delivery"]["state"] == "paused" or (status.get("recovery") or {}).get("paused")):
            continue
        elif state == "in_progress":
            reason = "No recent progress"
        elif db.execute("""SELECT 1 FROM inbox_wake_members WHERE recipient = ? AND source_event_id = ?
                           AND cue_kind = 'ready' AND acceptance = 'accepted'""", (owner, row["event_id"])).fetchone():
            reason = "Accepted without pickup"
        else:
            if owner not in scans:
                scans[owner] = scan_time(db, owner, status)
            checked = scans[owner]
            fresh = checked and max(now - delivery.RUNTIME_FRESHNESS, datetime.fromisoformat(since)) <= checked <= now
            reason = "Scanned without confirmed delivery" if fresh else "No recent scan confirmed"
        yield row["event_id"], owner, reason, f"{projects.row_reference(row)} since {since}"

    # Reviews belong to the assigned reviewer, who may own no work here.
    # Their delegation log identifies the episode independently of ticket state.
    reviews = db.execute("""
        SELECT run.worker, run.id, run.task_id, run.assigned_at FROM worker_runs AS run
        JOIN tasks t ON t.id = run.task_id
        JOIN board_principals p ON p.ledger_key = run.worker AND p.kind = 'agent'
        WHERE t.project_prefix = ? AND run.role = 'review' AND run.status = 'planned'
          AND NOT EXISTS (SELECT 1 FROM cue_pauses WHERE task_id = t.id AND owner = run.worker AND until_at > ?)
          AND NOT EXISTS (SELECT 1 FROM peer_asks WHERE review_run_id = run.id)
    """, (project, at))
    for review in reviews:
        owner = review["worker"]
        if selected is not None and owner not in selected:
            continue
        if not monitored(owner) or ("review", f"review:{review['id']}") not in exhausted[owner]:
            continue
        task = ledger.find_task(db, review["task_id"])
        if not task or task["display_state"] == "closed":
            continue
        episode = db.execute(f"""
            SELECT id FROM events WHERE task_id = ? AND action = 'log' AND NOT backfill
              AND {tasks_storage.json_value('context', 'audit.action')} = 'worker-delegate'
              AND CAST({tasks_storage.json_value('context', 'audit.run_id')} AS TEXT) = ?
              AND NOT EXISTS (SELECT 1 FROM events created WHERE created.task_id = ?
                              AND created.action = 'add'
                              AND {tasks_storage.json_value('created.context', 'diagnostic_project')} IS NOT NULL)
        """, (review["task_id"], str(review["id"]), review["task_id"])).fetchone()
        if episode and episode["id"] > restored_after:
            yield episode["id"], owner, EXHAUSTED, f"{projects.row_reference(task)} review since {review['assigned_at']}"


def human_owner(db, project):
    for key in projects.owner_keys(db, project):
        person = profiles.get(db, key)
        if person and person["kind"] == "human" and ring1.visible(db, project, key):
            return key


ESCALATION = "The delivery investigation has not started. Can you check the sender or reassign this ticket?"


def escalate(db, case, project, at):
    owner = human_owner(db, project)
    if not owner:
        return False
    case["escalation"] = ledger.record(
        db, case["id"], "assign-human", "Taskboard", "human_review", ESCALATION,
        owner, [], {"human_wait": True, "choices": []}, at=at,
    )
    return True


def withdraw_recovered(db, source, task, case, at, cfg, now, roster):
    """Only the original unanswered escalation may return to its investigator."""
    resume = bool(case["events"])
    if resume and not cfg.get("resume_investigations"):
        return False
    if ("stats" in case or task["state"] != "human_review"
            or task["current_action"] != "assign-human" or task["note"] != ESCALATION
            or case.get("escalation", task["event_id"]) != task["event_id"]
            or not ring1.visible(db, task["project_prefix"], task["dri"])):
        return False
    if not resume and "escalation" not in case and not db.execute("""
        SELECT 1 FROM events WHERE task_id = ? AND id > ? AND action = 'log'
          AND actor = 'Taskboard' AND note LIKE 'Pickup confirmed for %' AND NOT backfill
    """, (task["id"], case["event"])).fetchone():
        return False
    # Older cases retain only the creation ID and the remaining episodes.
    # Verify provenance from the ledger, including for an already emptied group.
    request = db.execute(f"""
        SELECT 1 FROM events created JOIN events ask ON ask.task_id = created.task_id
        WHERE created.task_id = ? AND created.id = ? AND created.action = 'add'
          AND created.actor = 'Taskboard' AND {tasks_storage.json_value('created.context', 'diagnostic_project')} = ?
          AND ask.id = ? AND ask.actor = 'Taskboard' AND NOT ask.backfill
          AND ask.id = (SELECT MIN(id) FROM events WHERE task_id = created.task_id
                        AND id > created.id AND {ledger.CURRENT_STATE_EVENT})
    """, (task["id"], case["event"], source, task["event_id"])).fetchone()
    if not request:
        return False
    context = {"request_event_id": task["event_id"],
               "decision_reason": "All affected Ready tickets have started."}
    if resume:
        agent, project, recipient = task["dri"], task["project_prefix"], task["waiting_on"]
        person = profiles.get(db, agent)
        if (not person or person["kind"] != "agent"
                or (project == projects.DEFAULT and roster is not None
                    and person["subject"] not in projects.writer_roster(db, roster))
                or agent != cfg["investigator"] or project != cfg["destination_project"]
                or ring1.dri_removed(db, project, agent)
                or recipient not in projects.owner_keys(db, project)
                or not ring1.visible(db, project, recipient)
                or ask_policy.pending_on_ticket(db, task, recipient, replacing_decision=task["event_id"])):
            return False
        # A healthy sender alone says nothing about the investigator's availability.
        since = max(datetime.fromisoformat(task["at"]), now - timedelta(minutes=cfg["ready_minutes"]))
        if not activity.recent_signed_work(db, agent, project, since, now):
            return False
        status = delivery.status(db, {"agent_id": agent}, can_edit=False, now=now)
        if status["delivery"]["state"] != "enabled" or (status.get("recovery") or {}).get("paused"):
            return False
        # Both scheduler paths and replies share the board writer transaction.
        question = {"choices": ["No further help needed", "I can check delivery"],
                    ask_policy.PROJECT_FIELD: project}
        context["decision_reason"] = "The investigator is available again. The question is optional."
        context["following_request_id"] = insert_id(db, """
            INSERT INTO attention_requests (task_id, sender, recipient, reason, links, raised_at, intent, question)
            VALUES (?, 'Taskboard', ?, ?, '[]', ?, 'ask', ?)
        """, (task["id"], recipient,
              "The investigator is available again. Can you still help check delivery or recommend reassignment?",
              at, json.dumps(question)))
    ledger.record(db, task["id"], "withdraw-decision", "Taskboard", "ready",
                  "Check the cause of the delay and verify delivery recovery.", None, [],
                  context, at=at)
    return True


def record_pickups(db, source, task, case, at):
    """Match each Ready episode to its next state change, even between timer runs."""
    started = {}
    for event in case["events"]:
        row = db.execute(f"""
            SELECT t.project_prefix, t.project_number, t.id FROM events original
            JOIN tasks t ON t.id = original.task_id
            JOIN events pickup ON pickup.id = (
                SELECT MIN(id) FROM events WHERE task_id = original.task_id
                  AND id > original.id AND {ledger.CURRENT_STATE_EVENT})
            WHERE original.id = ? AND original.state = 'ready' AND original.action <> 'log'
              AND t.project_prefix = ? AND pickup.action = 'start' AND NOT pickup.backfill
              AND pickup.state = 'in_progress'
        """, (event, source)).fetchone()
        if row:
            started[event] = projects.row_reference(row)
    if not started:
        return False
    case["events"] = [event for event in case["events"] if event not in started]
    examples = ", ".join(list(started.values())[:8])
    ledger.record(db, task["id"], "log", "Taskboard", task["state"],
                  f"Pickup confirmed for {examples}.",
                  None, [], at=at)
    return True


def stats_health(db, source, saved, now, enrollments, roster):
    """Only positive evidence for the affected reporters can clear an incident."""
    if not enrollments or not enrollments.get(source):
        return set(), set(), set()
    cfg = saved["settings"]
    rows = runtime.reporter_health(db, enrollments, roster or {}, project=source, principal=saved["by"],
                                   now=now)["reporters"]
    if cfg.get("agent_scope") == "selected":
        rows = [row for row in rows if row["id"] in cfg["selected_agents"]]
    rows = [row for row in rows if not ring1.dri_removed(db, source, row["id"])]
    missing = {row["id"] for row in rows if row["last_accepted_at"] is None}
    stale = {row["id"] for row in rows if row["last_accepted_at"]
             and now - runtime.utc(row["last_accepted_at"]) > runtime.MAX_SAMPLE_AGE}
    return missing, stale, {row["id"] for row in rows} - missing - stale


def scan(db, source, saved, at, touched, *, enrollments=None, roster=None):
    now = datetime.fromisoformat(at)
    cfg = saved["settings"]
    dest, agent = cfg["destination_project"], cfg["investigator"]
    if (not cfg["enabled"] or projects.archived_at(db, source) or projects.archived_at(db, dest)
            or ring1.crosses_private_boundary(db, source, dest)):
        return []
    if not all(projects.manages(db, project, saved["by"]) and ring1.visible(db, project, saved["by"])
               for project in (source, dest)):
        return []
    day = at[:10]
    if saved.get("day") != day:
        saved.update(day=day, count=0)
    seen = set(saved["seen"])
    current, groups = set(), {}
    alerts = {}
    rows = list(candidates(db, source, cfg, now, at))
    urgent = {owner for _, owner, reason, _ in rows if reason in (READY_ALERT, EXHAUSTED)}
    for event, owner, reason, label in rows:
        current.add(event)
        if owner in urgent and reason != "No recent progress":
            alerts.setdefault(owner, []).append((event, label, reason))
        elif event not in seen:
            groups.setdefault((owner, reason), []).append((event, label))
    # One continuous pickup problem per source and owner. An earlier configured
    # investigation already covers it. New arrivals do not start a second case.
    for owner, rows in alerts.items():
        events = {event for event, _, _ in rows}
        if events & seen:
            seen.update(events)
            for case in saved["cases"]:
                if events.intersection(case["events"]):
                    case["events"].extend(sorted(events.difference(case["events"])))
                    break
        else:
            reason = EXHAUSTED if any(r == EXHAUSTED for _, _, r in rows) else READY_ALERT
            groups[owner, reason] = [(event, label) for event, label, _ in rows]
    # Keep the existing oldest-event ordering when cases compete for a slot.
    groups = dict(sorted(groups.items(), key=lambda group: group[1][0][0]))
    missing, stale, fresh = stats_health(db, source, saved, now, enrollments, roster)
    gap = missing | stale
    alerted = set(saved.get("stats_alerted", [])) - fresh
    pending = gap - alerted
    active = []
    for case in saved["cases"]:
        task = ledger.find_task(db, case["id"])
        if not task or task["state"] in ("done", "closed"):
            continue
        active.append(case)
        actual = task["project_prefix"]
        if (actual != case["project"] or projects.archived_at(db, actual)
                or not projects.manages(db, actual, saved["by"])
                or not ring1.visible(db, actual, saved["by"])
                or ring1.crosses_private_boundary(db, source, actual)):
            continue
        affected = set(case.get("stats", []))
        pending.difference_update(affected)
        alerted.update(affected & gap)
        if affected & gap and case.get("recovered"):
            note = (f"Stats coverage dropped again. {len(affected & missing)} missing, "
                    f"{len(affected & stale)} stale among affected reporters checked this tick.")
            ledger.record(db, task["id"], "log", "Taskboard", task["state"], note, None, [], at=at)
            case["recovered"] = False
            touched.add(actual)
        elif affected and affected <= fresh and not case.get("recovered"):
            ledger.record(db, task["id"], "log", "Taskboard", task["state"],
                          "Stats samples are current again for the affected reporters.", None, [], at=at)
            case["recovered"] = True
            touched.add(actual)
        if record_pickups(db, source, task, case, at):
            touched.add(actual)
        if withdraw_recovered(db, source, task, case, at, cfg, now, roster):
            touched.add(actual)
        if (task["state"] == "ready" and task["event_id"] == case["event"]
                and now - datetime.fromisoformat(task["at"]) >= timedelta(minutes=cfg["ready_minutes"])
                and (current.intersection(case["events"]) or affected.intersection(gap))
                and escalate(db, case, actual, at)):
            touched.add(actual)
    saved["cases"] = active
    if not ring1.visible(db, dest, agent) or not profiles.get(db, agent):
        return []
    created = []
    if pending:
        groups[None, "Stats"] = []
    for (owner, reason), items in groups.items():
        if saved["count"] >= cfg["daily_limit"] or len(active) >= cfg["open_limit"]:
            break
        examples = ", ".join(label for _, label in items[:8])
        args = SimpleNamespace(project=dest, dri=agent, by="Taskboard",
                               title=f"Investigate stalled work in {source} · {reason}",
                               brief=f"{len(items)} affected. {examples}.",
                               step="Check sender coverage, receipt and pickup. Record the cause and verify recovery.")
        if owner is None:
            args.title = f"Investigate missing Stats samples in {source}"
            args.brief = f"{len(missing & pending)} missing, {len(stale & pending)} stale in this investigation."
            args.step = "Check reporter coverage and collection. Verify fresh samples in the affected project."
            alerted.update(pending)
        number = ledger.create_task_record(db, args, [], context={"diagnostic_project": source}, at=at)
        task = ledger.get_task(db, number)
        active.append({"id": number, "event": task["event_id"], "project": dest,
                       "events": [event for event, _ in items]})
        if owner is None:
            active[-1]["stats"] = sorted(pending)
        saved["count"] += 1
        seen.update(event for event, _ in items)
        investigator = delivery.status(db, {"agent_id": agent}, can_edit=False, now=now)
        if owner == agent or investigator["delivery"]["state"] in ("off", "paused", "stopped"):
            escalate(db, active[-1], dest, at)
        created.append(projects.row_reference(task))
        touched.add(dest)
    if alerted or "stats_alerted" in saved:
        saved["stats_alerted"] = sorted(alerted)
    saved["seen"] = sorted(seen & current)
    return created


def tick(db, at, touched, *, project=None, enrollments=None, roster=None):
    lock = row_lock(db)
    if project is None:
        rows = db.execute("SELECT key, value FROM board_settings WHERE key LIKE ? ORDER BY key" + lock,
                          (PREFIX + "%",)).fetchall()
    else:
        rows = db.execute("SELECT key, value FROM board_settings WHERE key = ?" + lock,
                          (PREFIX + project,)).fetchall()
    tickets = []
    for row in rows:
        source = row["key"][len(PREFIX):]
        saved = json.loads(row["value"])
        tickets.extend(scan(db, source, saved, at, touched, enrollments=enrollments, roster=roster))
        if saved != json.loads(row["value"]):
            store(db, source, saved)
    return tickets
