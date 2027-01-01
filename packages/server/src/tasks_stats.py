"""Aggregate board-visible ledger records over one rolling UTC window."""

from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import datetime, timezone
from functools import lru_cache
from itertools import chain, groupby, islice
from math import ceil
from statistics import median
import json

import tasks_activity_deletions as activity_deletions
from tasks_ask_policy import ASK_REQUEST
import tasks_profiles as profiles
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage
from taskboard_server import owner_progress
from tasks_core import (
    CURRENT_STATE_EVENT, display_state_sql, event_label, has_event_context, task_columns,
)
from tasks_queries import TEAM_ASK_PROJECT, subagent_launch_match


PERIODS = {"hour": (12, 300), "day": (24, 3600), "week": (28, 21600)}
ROW_LIMIT = 25
TASK_GROUP_LIMIT = 256
AGENT_GROUP_LIMIT = 64
OPEN_ACTIONS = {"start", "resume"}
BOUNDARIES = OPEN_ACTIONS | {"wait", "done", "park", "transfer", "assign-human"}
BOUNDARY_ACTIONS = ", ".join(repr(action) for action in sorted(BOUNDARIES))


def utc_text(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def ledger_seconds(value):
    if value is None:
        return None
    try:
        at = datetime.fromisoformat(value)
        return int(at.timestamp()) if at.tzinfo is not None else None
    except (OverflowError, ValueError):
        return None


def task_scope(db, project, principal=None):
    columns = task_columns(db)
    prefix = "project_prefix" if "project_prefix" in columns else "'T'"
    number = "project_number" if "project_number" in columns else "NULL"
    query = f"SELECT id, title, dri, {prefix} AS project_prefix, {number} AS project_number FROM tasks"
    visibility, bindings = ring1.visibility(db, prefix, principal)
    terms = [visibility]
    if "record_kind" in columns:
        terms.append("record_kind = 'work'")
    if project is not None:
        terms.append(f"{prefix} = ?")
    where = " WHERE " + " AND ".join(terms) if terms else ""
    return query + where, (*bindings, project) if project is not None else bindings


def _live_event_window(event_columns):
    # Peer cohorts and ticket flow use ledger history, including backfilled events.
    window = "events.at >= ? AND events.at < ?"
    return window + " AND NOT events.backfill" if "backfill" in event_columns else window


def decision_interactions(db, scope, bounds, event_columns):
    selection, params = scope
    live = _live_event_window(event_columns)
    return db.execute(
        f"""
        WITH selected AS ({selection}), interactions AS (
            SELECT events.action, person.kind, request.id AS answered_request
            FROM events JOIN selected ON selected.id = events.task_id
            LEFT JOIN board_principals AS person ON person.ledger_key = CASE events.action
                WHEN 'decide' THEN events.actor ELSE events.waiting_on END
            LEFT JOIN events AS request ON events.action = 'decide'
                AND request.id = {tasks_storage.json_value('events.context', 'request_event_id')}
                AND request.task_id = events.task_id AND request.id < events.id
                AND request.action IN ('assign-human', 'redirect-decision')
            WHERE {live}
              AND (events.action = 'decide' OR (events.action = 'assign-human'
                AND {tasks_storage.json_value('events.context', 'human_wait')} IS NULL
                AND {tasks_storage.json_value('events.context', 'attention_escalation.request_id')} IS NULL))
        )
        SELECT COUNT(CASE WHEN action = 'decide' AND kind = 'human' AND answered_request IS NOT NULL THEN 1 END)
                   AS decisions,
               COUNT(CASE WHEN action = 'decide' AND (kind IS NULL OR (kind = 'human' AND answered_request IS NULL))
                          THEN 1 END) AS unknown_decisions,
               COUNT(CASE WHEN action = 'assign-human' AND kind = 'human' THEN 1 END) AS questions,
               COUNT(CASE WHEN action = 'assign-human' AND kind IS NULL THEN 1 END) AS unknown_questions
        FROM interactions
        """, (*params, *bounds),
    ).fetchone()


def posted_attention(db, scope, bounds):
    selection, params = scope
    return db.execute(
        f"""
        WITH selected AS ({selection}), posts AS (
            SELECT person.kind, CASE WHEN {ASK_REQUEST} THEN 'ask' ELSE request.intent END AS intent
            FROM attention_requests AS request JOIN selected ON selected.id = request.task_id
            LEFT JOIN board_principals AS person ON person.ledger_key = request.recipient
            WHERE request.raised_at >= ? AND request.raised_at < ?
              AND (request.recipient <> '' OR {tasks_storage.json_value('request.question', TEAM_ASK_PROJECT)} IS NULL)
              AND NOT (request.sender = 'Taskboard' AND COALESCE(request.request_key, '') LIKE 'rollout-%')
        )
        SELECT COUNT(CASE WHEN kind = 'human' AND intent = 'ask' THEN 1 END) AS questions,
               COUNT(CASE WHEN kind = 'human' AND intent = 'fyi' THEN 1 END) AS fyis,
               COUNT(CASE WHEN (intent IS NULL AND (kind IS NULL OR kind = 'human'))
                            OR (intent = 'ask' AND kind IS NULL) THEN 1 END) AS unknown_questions,
               COUNT(CASE WHEN (intent IS NULL AND (kind IS NULL OR kind = 'human'))
                            OR (intent = 'fyi' AND kind IS NULL) THEN 1 END) AS unknown_fyis
        FROM posts
        """, (*params, *bounds),
    ).fetchone()


def human_attention(db, scope, bounds):
    def metric(count=None, incomplete=False):
        return {"count": count, "status": "unavailable" if count is None else "partial" if incomplete else "recorded"}

    event_columns = tasks_storage.table_columns(db, "events")
    principal_columns = tasks_storage.table_columns(db, "board_principals")
    request_columns = tasks_storage.table_columns(db, "attention_requests")
    principals = {"ledger_key", "kind"} <= principal_columns
    decisions = decision_interactions(db, scope, bounds, event_columns) if principals and {
        "id", "task_id", "action", "actor", "waiting_on", "at", "context",
    } <= event_columns else None
    posts = posted_attention(db, scope, bounds) if principals and {
        "id", "task_id", "recipient", "sender", "raised_at", "request_key", "intent", "question", "unblocks_task_id",
    } <= request_columns and tasks_storage.has_table(db, "attention_wait_links") else None
    return {
        "decisions_made": metric(decisions["decisions"], decisions["unknown_decisions"]) if decisions else metric(),
        "questions_asked": metric(
            sum(source["questions"] for source in (decisions, posts) if source is not None),
            any(source is None or source["unknown_questions"] for source in (decisions, posts)),
        ) if decisions is not None or posts is not None else metric(),
        "fyis_posted": metric(posts["fyis"], posts["unknown_fyis"]) if posts else metric(),
    }


def activity_series(db, scope, bounds, context, bucket_starts, live):
    selection, params = scope
    reuse = tasks_storage.reuse_activity_counts(db)
    task_column = "events.task_id, " if reuse else ""
    tasks = {} if reuse else None
    agents = {} if reuse else None
    rows = db.execute(
        f"""
        WITH selected AS ({selection})
        SELECT {task_column}events.at, events.action, events.actor, {context} AS context, p.kind,
               COALESCE(NULLIF(p.name, ''), NULLIF(p.username, ''), p.ledger_key) AS name
        FROM events JOIN selected ON selected.id = events.task_id
        LEFT JOIN board_principals p ON p.ledger_key = events.actor
        WHERE {live}
        """, (*params, *bounds),
    )
    totals = {"events": 0, "completions": 0, "tasknote_events": 0}
    actors, types = {}, {}

    @lru_cache(maxsize=512)
    def label_for(action, context):
        try:
            return event_label(action, json.loads(context))
        except KeyError:
            return "Other activity"

    for row in rows:
        index = bisect_right(bucket_starts, row["at"]) - 1
        action = row["action"]
        totals["events"] += 1
        totals["completions"] += action == "done"
        tasknote = action == "source-event" and row["actor"] == "TaskNote"
        totals["tasknote_events"] += tasknote
        kind = row["kind"]
        if tasks is not None:
            task_id, actor = row["task_id"], row["actor"]
            # Drop both maps before inserting an excess group. Finish the series in its
            # original order and let SQL rank the entire window, including earlier rows.
            if ((len(tasks) == TASK_GROUP_LIMIT and task_id not in tasks)
                    or (kind == "agent" and len(agents) == AGENT_GROUP_LIMIT and actor not in agents)):
                tasks = agents = None
            else:
                if task_id not in tasks:
                    tasks[task_id] = [0, 0, 0]
                counts = tasks[task_id]
                counts[0] += 1
                counts[1] += action == "done"
                counts[2] += tasknote
                if kind == "agent":
                    if actor not in agents:
                        agents[actor] = {"actor": actor, "name": row["name"], "events": 0, "completions": 0}
                    agents[actor]["events"] += 1
                    agents[actor]["completions"] += action == "done"

        if kind == "agent":
            key = (kind, row["actor"])
            label = row["name"]
        elif kind == "human":
            key, label = (kind, None), "People"
        else:
            key, label = (None, None), "System or unattributed"
        if key not in actors:
            actors[key] = {"label": label, "counts": [0] * len(bucket_starts)}
        actors[key]["counts"][index] += 1
        label = label_for(action, row["context"])
        if label not in types:
            types[label] = {"label": label, "counts": [0] * len(bucket_starts)}
        types[label]["counts"][index] += 1

    def ranked(groups):
        return sorted(groups.values(), key=lambda group: (-sum(group["counts"]), group["label"].casefold()))

    return totals, {"agent": ranked(actors), "type": ranked(types)}, tasks, agents


def activity_totals(db, scope, bounds):
    """Count all visible live events without loading their contexts or ranking details."""
    selection, params = scope
    live = _live_event_window(tasks_storage.table_columns(db, "events"))
    row = db.execute(
        f"""
        WITH selected AS ({selection})
        SELECT COUNT(*) AS events,
               COUNT(CASE WHEN events.action = 'done' THEN 1 END) AS completions,
               COUNT(CASE WHEN events.action = 'source-event' AND events.actor = 'TaskNote' THEN 1 END)
                   AS tasknote_events,
               COUNT(DISTINCT events.task_id) AS task_count,
               COUNT(DISTINCT agent.ledger_key) AS agent_count,
               COUNT(*) - COUNT(agent.ledger_key) AS other_events
        FROM events JOIN selected ON selected.id = events.task_id
        LEFT JOIN board_principals AS agent ON agent.ledger_key = events.actor AND agent.kind = 'agent'
        WHERE {live}
        """, (*params, *bounds),
    ).fetchone()
    return dict(row)


def ranked_tasks(db, scope, bounds, context, live, counts):
    selection, params = scope
    if counts is None:
        ranking = f"""ranked AS (
            SELECT task_id, COUNT(*) AS events, COUNT(CASE WHEN action = 'done' THEN 1 END) AS completions,
                   COUNT(CASE WHEN action = 'source-event' AND actor = 'TaskNote' THEN 1 END) AS tasknote_events,
                   COUNT(*) OVER () AS group_count
            FROM events JOIN selected ON selected.id = events.task_id
            WHERE {live} GROUP BY task_id
            ORDER BY events DESC, task_id
            LIMIT ?
        )"""
        args = (*bounds, ROW_LIMIT)
    else:
        if not counts:
            return []
        top = sorted(counts, key=lambda task: (-counts[task][0], task))[:ROW_LIMIT]
        marks = ", ".join("(?, ?, ?, ?, ?)" for _ in top)
        ranking = f"ranked(task_id, events, completions, tasknote_events, group_count) AS (VALUES {marks})"
        args = [value for task in top for value in (task, *counts[task], len(counts))]
    return db.execute(
        f"""
        WITH selected AS ({selection}), {ranking}
        SELECT t.id, t.project_prefix, t.project_number,
               t.title, ranked.events, ranked.completions, ranked.tasknote_events,
               events.state, {display_state_sql(context)} AS display_state,
               (EXISTS (SELECT 1 FROM tasknote_snapshots n WHERE n.task_id = t.id) OR
                EXISTS (SELECT 1 FROM task_sources l JOIN sources s ON s.id = l.source_id
                        WHERE l.task_id = t.id AND s.kind = 'tasknote')) AS has_tasknote,
               ranked.group_count
        FROM ranked JOIN selected t ON t.id = ranked.task_id
        LEFT JOIN events ON events.id = (
            SELECT MAX(id) FROM events WHERE task_id = t.id AND {CURRENT_STATE_EVENT}
        )
        ORDER BY ranked.events DESC, t.id
        """, (*params, *args),
    ).fetchall()


def ranked_agents(db, scope, bounds, live, counts):
    if counts is not None:
        ordered = sorted(counts.values(), key=lambda row: (-row["events"], row["name"], row["actor"]))
        return ordered[:ROW_LIMIT], len(ordered), sum(row["events"] for row in ordered)

    selection, params = scope
    agents = db.execute(
        f"""
        WITH selected AS ({selection}), counts AS (
            SELECT events.actor, COUNT(*) AS events, COUNT(CASE WHEN events.action = 'done' THEN 1 END) AS completions
            FROM events JOIN board_principals p ON p.ledger_key = events.actor AND p.kind = 'agent'
            JOIN selected ON selected.id = events.task_id
            WHERE {live} GROUP BY events.actor
        )
        SELECT counts.actor, COALESCE(NULLIF(p.name, ''), NULLIF(p.username, ''), p.ledger_key) AS name,
               counts.events, counts.completions,
               COUNT(*) OVER () AS group_count, SUM(counts.events) OVER () AS event_count
        FROM counts JOIN board_principals p ON p.ledger_key = counts.actor
        ORDER BY counts.events DESC, name, counts.actor
        LIMIT ?
        """, (*params, *bounds, ROW_LIMIT),
    ).fetchall()
    # PostgreSQL returns numeric for SUM(bigint). Keep JSON event counts integral.
    return agents, agents[0]["group_count"] if agents else 0, int(agents[0]["event_count"]) if agents else 0


def activity_counts(db, bounds, base, scope, context, bucket_starts, principal):
    live = _live_event_window(tasks_storage.table_columns(db, "events"))
    totals, series, by_task, by_agent = activity_series(db, scope, bounds, context, bucket_starts, live)
    tasks = ranked_tasks(db, scope, bounds, context, live, by_task)
    agents, agent_count, agent_events = ranked_agents(db, scope, bounds, live, by_agent)
    progress = owner_progress.reports(db, {row["id"] for row in tasks if row["state"] == "in_progress"}, principal)
    agent_profiles = profiles.visible_by_keys(db, (row["actor"] for row in agents), base)
    return {
        **totals,
        "series": series,
        "tasks": [
            {
                **{key: row[key] for key in ("id", "title", "state", "events", "completions", "tasknote_events", "has_tasknote")},
                **({"display_state": "closed"} if row["display_state"] == "closed" else {}),
                "key": projects.row_reference(row),
                **({"reported_progress": progress.get(row["id"])} if row["state"] == "in_progress" else {}),
            }
            for row in tasks
        ],
        "task_count": tasks[0]["group_count"] if tasks else 0,
        "agents": [{
            "name": row["name"], "events": row["events"], "completions": row["completions"],
            "avatar_url": agent_profiles[row["actor"]]["avatar_url"],
        } for row in agents],
        "agent_count": agent_count,
        "other_events": totals["events"] - agent_events,
    }


def closure_sql(context):
    return f"(action = 'update' AND state = 'done' AND {tasks_storage.json_kind(context, 'closure')} = 'object')"


class Lifecycle:
    """Aggregate elapsed seconds without retaining task or response content."""

    def __init__(self):
        self.done = Timing()
        self.pauses = {state: Counter(human=0, agent=0, other=0) for state in ("waiting", "parked")}
        self.unknown = 0

    def pause(self, state, kind, start, end, first):
        if start is None or end is None or end <= start:
            self.unknown += 1
        else:
            self.pauses[state][kind if kind in ("human", "agent") else "other"] += end - max(first, start)

    def summary(self):
        timing = self.done.summarize()
        timing.pop("examples")
        durations = self.done.durations
        timing["mean_seconds"] = sum(durations) / len(durations) if durations else None
        return {
            "creation_to_done": timing, "unknown_intervals": self.unknown,
            **{state: {"seconds": sum(parts.values()), **parts} for state, parts in self.pauses.items()},
        }


def owner_group(row):
    if row["owner_kind"] == "agent":
        return row["dri"], row["owner_name"] or "Agent"
    return None, "People" if row["owner_kind"] == "human" else "Other or unassigned"


def interval_transitions(db, bounds, scope, context, replay=()):
    # Recover both seeds in one historical pass. An update can describe the
    # current state but cannot establish a Start for the concurrency chart.
    selection, params = scope
    boundary = f"(action IN ({BOUNDARY_ACTIONS}) OR {closure_sql(context)})"
    before, since = "at < ?", "at >= ?"
    limits = (bounds[0], *bounds)
    if replay:
        markers = ", ".join("(?, ?)" for _ in replay)
        selection = f"""
            WITH cuts(ticket, first_id) AS (VALUES {markers})
            SELECT scoped.*, cuts.first_id FROM ({selection}) AS scoped JOIN cuts ON cuts.ticket = scoped.id
        """
        params = (*[value for pair in replay for value in pair], *params)
        before, since = "events.id < first_id AND at < ?", "events.id >= first_id"
        limits = (bounds[1], bounds[1])
    return db.execute(
        f"""
        WITH selected AS ({selection}), seed AS (
            SELECT MAX(CASE WHEN {boundary} THEN events.id END) AS active_id,
                   MAX(events.id) AS state_id, MAX(events.at) AS latest_at
            FROM events JOIN selected ON selected.id = events.task_id
            WHERE {CURRENT_STATE_EVENT} AND {before} GROUP BY task_id
        ), recent AS (
            SELECT events.id, task_id FROM events JOIN selected ON selected.id = events.task_id
            WHERE {CURRENT_STATE_EVENT} AND {since} AND at < ?
        ), relevant AS (
            SELECT active_id AS id, 0 AS track_state, NULL AS seed_at, 0 AS phase FROM seed WHERE active_id <> state_id
            -- A completed ticket without a transition in this window contributes
            -- neither an open interval nor a pause. Keep backdated transitions.
            UNION ALL SELECT state_id, 1, latest_at, 0 FROM seed JOIN events ON events.id = seed.state_id
                WHERE events.action <> 'done' OR COALESCE(events.state, '') <> 'done'
                   OR events.task_id IN (SELECT task_id FROM recent)
            UNION ALL SELECT id, 1, NULL, 1 FROM recent
        )
        SELECT events.task_id, events.action, events.actor, events.at, events.id, events.state, track_state, seed_at,
               CASE WHEN {boundary} THEN 1 ELSE 0 END AS boundary,
               tasks.dri, owner.kind AS owner_kind, COALESCE(NULLIF(owner.name, ''), owner.username) AS owner_name,
               CASE WHEN state = 'human_review'
                         AND CAST({tasks_storage.json_value(context, 'human_wait')} AS TEXT) IN ('1', 'true')
                    THEN 'waiting' ELSE state END AS pause_state,
               CASE WHEN state = 'waiting' AND (
                         {tasks_storage.json_value(context, 'wait_kind')} IN ('automation', 'external', 'ticket-change', 'resource', 'feedback')
                         OR {tasks_storage.json_value(context, 'blocked_by')} IS NOT NULL) THEN NULL
                    ELSE person.kind END AS participant
        FROM relevant JOIN events ON relevant.id = events.id JOIN tasks ON tasks.id = events.task_id
        LEFT JOIN board_principals owner ON owner.ledger_key = tasks.dri
        LEFT JOIN board_principals person ON person.ledger_key =
            CASE WHEN state = 'parked' THEN events.actor ELSE events.waiting_on END
        ORDER BY events.task_id, relevant.phase, events.id
        """, (*params, *limits),
    )


def interval_histories(db, bounds, scope, context):
    def groups(replay=()):
        rows = interval_transitions(db, bounds, scope, context, replay)
        return groupby(rows, key=lambda row: row["task_id"])

    # A later ledger ID with a pre-window timestamp displaced the real seed.
    # Recover that seed by ID in bounded batches, retaining the original scope.
    replay = []
    for task_id, history in groups():
        # SQL returns at most two seed rows before the in-window rows.
        # Only this boundary can reverse ledger order. A replay partitions
        # by ID instead, so each corrected group streams in ledger order.
        prefix = list(islice(history, 3))
        for prior, current in zip(prefix, prefix[1:]):
            if current["id"] < prior["id"]:
                replay.append((task_id, current["id"]))
                break
        else:
            yield chain(prefix, history)
        if len(replay) == 128:
            for _, corrected in groups(replay):
                yield corrected
            replay.clear()
    if replay:
        for _, corrected in groups(replay):
            yield corrected


def dri_intervals(db, bounds, first, end, scope, context, totals, by_owner):
    for history in interval_histories(db, bounds, scope, context):
        opened = pause = latest_at = None
        for event in history:
            at = ledger_seconds(event["at"])
            # A carried pause can itself predate a previously recorded transition.
            if event["seed_at"] is not None:
                latest_at = ledger_seconds(event["seed_at"])
            # Ledger order is authoritative. A backdated state cannot begin a
            # measurable delay until timestamps catch up to the latest transition.
            if at is not None and (latest_at is None or at > latest_at):
                latest_at = at
            # A carried-in state ending exactly at the window start has no overlap.
            if pause and not (at == first and pause[2] is not None and pause[2] < first):
                for group in (totals, by_owner[owner_group(event)]):
                    group.pause(*pause, at, first)
            pause = None
            if event["track_state"] and event["pause_state"] in totals.pauses:
                pause = (event["pause_state"], event["participant"], at if at == latest_at else None)
            if not event["boundary"]:
                continue
            if at is not None and opened is not None and opened[1] < at:
                yield (*opened, at)
            if at is not None and event["action"] in OPEN_ACTIONS and event["state"] == "in_progress" and event["actor"]:
                opened = (event["actor"], at)
            else:
                opened = None
        if pause:
            for group in (totals, by_owner[owner_group(event)]):
                group.pause(*pause, end, first)
        if opened is not None and opened[1] < end:
            yield (*opened, end)


def worker_intervals(db, bounds, first, end, scope):
    intervals = []
    coverage = {"measured_runs": 0, "unclosed_runs": 0, "invalid_runs": 0}
    selection, params = scope
    rows = db.execute(
        f"""
        WITH selected AS ({selection}), timings AS (
            SELECT worker, started_at,
                   CASE WHEN status IN ('reported', 'collected') THEN reported_at
                        WHEN status = 'stopped' THEN finalized_at END AS ended_at
            FROM worker_runs JOIN selected ON selected.id = worker_runs.task_id
            WHERE started_at < ?
        )
        SELECT * FROM timings WHERE ended_at IS NULL OR started_at >= ? OR ended_at > ?
        """, (*params, bounds[1], bounds[0], bounds[0]),
    )
    elapsed = 0
    for row in rows:
        since = ledger_seconds(row["started_at"])
        until = ledger_seconds(row["ended_at"])
        if since is None or not row["worker"] or (until is not None and until < since):
            coverage["invalid_runs"] += 1
        elif row["ended_at"] is not None and until is None:
            coverage["invalid_runs"] += 1
        elif until is None or until > end:
            coverage["unclosed_runs"] += 1
        elif until > first and since < end:
            start = max(since, first)
            if start < until:
                intervals.append((row["worker"], start, until))
                coverage["measured_runs"] += 1
                elapsed += until - start
    return intervals, {"elapsed_seconds": elapsed, **coverage}


def recorded_subagent_launches(db, bounds, scope):
    selection, params = scope
    return db.execute(
        f"""
        WITH selected AS ({selection})
        SELECT COUNT(DISTINCT worker_runs.id)
        FROM worker_runs JOIN selected ON selected.id = worker_runs.task_id
        CROSS JOIN events AS launch
        WHERE {subagent_launch_match(db, indexed=True)} AND launch.at >= ? AND launch.at < ?
        """, (*params, *bounds),
    ).fetchone()[0]


def concurrent_run_spans(runs):
    changes = Counter()
    for start, end in runs:
        changes[start] += 1
        changes[end] -= 1
    active = peak = 0
    spans = []
    for at, change in sorted(changes.items()):
        if not active and change > 0:
            start = at
        active += change
        peak = max(peak, active)
        if not active and change < 0:
            spans.append((start, at))
    return peak, spans


def measured_working(interval):
    """Return True for work, False for measured inactivity and None without evidence."""
    if not interval["readings"] or interval.get("directory_activity"):
        return None
    activity = interval.get("raft_activity") or interval["state"]
    if activity in ("working", "thinking"):
        return True
    if activity in ("idle", "offline") or (
        activity == "online" and (interval.get("raft_status") or "").endswith(": Idle")
    ):
        return False
    return None


def sample_spans(intervals, first, end):
    """Use exact, ordered timeline intervals before chart bucketing."""
    active = []
    covered = 0
    cursor = first
    for interval in intervals:
        working = measured_working(interval)
        if working is None:
            continue
        low, high = (ledger_seconds(interval[key]) for key in ("start_at", "end_at"))
        if low is None or high is None:
            continue
        low, high = max(cursor, low), min(end, high)
        if low >= high:
            continue
        cursor = high
        covered += high - low
        if working:
            if active and active[-1][1] == low:
                active[-1] = (active[-1][0], high)
            else:
                active.append((low, high))
    return active, covered


def concurrency(spans, window, *, measured):
    if not measured:
        return {"peak": None, "average": None, "active_seconds": None, "additive_seconds": None}
    peak, union = concurrent_run_spans(spans)
    additive = sum(high - low for low, high in spans)
    return {"peak": peak, "average": additive / window, "active_seconds": sum(high - low for low, high in union),
            "additive_seconds": additive}


def runtime_metrics(timeline, children, first, end):
    """Use the same visible minutes and marked worker starts as the two source panels."""
    window = end - first
    names = {row["id"]: row["name"] for row in timeline}
    names.update((actor, entry[0]) for actor, entry in children.items())
    samples = {row["id"]: row["intervals"] for row in timeline}
    all_active, all_runs, rows = [], [], []
    covered = missing_runs = 0
    for actor, name in sorted(names.items(), key=lambda item: (item[1].casefold(), item[0])):
        active, observed = sample_spans(samples.get(actor, ()), first, end)
        _, runs, missing = children.get(actor, (name, (), 0))
        all_active.extend(active)
        all_runs.extend(runs)
        covered += observed
        missing_runs += missing
        rows.append({
            "id": actor, "name": name, "covered_seconds": observed, "in_timeline": actor in samples,
            "active_seconds": sum(high - low for low, high in active) if observed else None,
            "longest_seconds": max((high - low for low, high in active), default=0) if observed else None,
            "subagents": {**concurrency(runs, window, measured=bool(runs)), "unmeasured": missing},
        })
    return {
        "window_seconds": window, "by_dri": rows,
        "agents": {**concurrency(all_active, window, measured=bool(covered)),
                   "covered_seconds": covered, "possible_seconds": window * len(samples),
                   "longest_seconds": max((high - low for low, high in all_active), default=0) if covered else None},
        "subagents": {**concurrency(all_runs, window, measured=bool(all_runs)),
                      "measured": len(all_runs), "unmeasured": missing_runs},
    }


def measured_overlap(spans, intervals):
    if not spans:
        return None, 0
    covered = working = index = 0
    for interval in intervals:
        is_working = measured_working(interval)
        if is_working is None:
            continue
        start, end = (ledger_seconds(interval[name]) for name in ("start_at", "end_at"))
        while index < len(spans) and spans[index][1] <= start:
            index += 1
        while index < len(spans) and spans[index][0] < end:
            low, high = spans[index]
            overlap = min(end, high) - max(start, low)
            covered += overlap
            if is_working:
                working += overlap
            if high > end:
                break
            index += 1
    return working if covered else None, covered


def subagent_parallelism(db, snapshot, *, project, principal):
    start_at, end_at = snapshot["from"], snapshot["to"]
    first, end = ledger_seconds(start_at), ledger_seconds(end_at)
    selection, params = task_scope(db, project, principal)
    rows = db.execute(f"""
        WITH selected AS ({selection}), timings AS (
            SELECT DISTINCT worker_runs.id, launch.actor, launch.at, worker_runs.started_at,
                   COALESCE(NULLIF(person.name, ''), NULLIF(person.username, ''), 'Raft agent') AS name,
                   CASE WHEN worker_runs.status IN ('reported', 'collected') THEN worker_runs.reported_at
                        WHEN worker_runs.status = 'stopped' THEN worker_runs.finalized_at END AS ended_at
            FROM worker_runs JOIN selected ON selected.id = worker_runs.task_id
            -- Keep SQLite on per-task worker-start receipts instead of scanning all events before the window end.
            CROSS JOIN events AS launch
            JOIN board_principals AS person ON person.ledger_key = launch.actor AND person.kind = 'agent'
            WHERE {subagent_launch_match(db, indexed=True)} AND launch.at < ? AND launch.actor = worker_runs.worker
        )
        SELECT * FROM timings WHERE at >= ? OR ended_at IS NULL OR ended_at > ?
        ORDER BY name, actor, at, id
    """, (*params, end_at[:-1], start_at[:-1], start_at[:-1]))
    agents = snapshot.get("runtime_timeline", {}).get("agents", [])
    timeline = {agent["id"]: agent["intervals"] for agent in agents}
    children = {}
    result = []
    for (name, actor), records in groupby(rows, key=lambda row: (row["name"], row["actor"])):
        runs = {}
        launches = set()
        unmeasured = set()
        for row in records:
            identifier = row["id"]
            if row["at"] >= start_at[:-1]:
                launches.add(identifier)
            started = ledger_seconds(row["started_at"])
            ended = ledger_seconds(row["ended_at"])
            if started is None or ended is None or ended <= started or ended > end:
                unmeasured.add(identifier)
                continue
            if max(first, started) < ended:
                runs[identifier] = (max(first, started), ended)
        peak, spans = concurrent_run_spans(runs.values())
        overlap, covered = measured_overlap(spans, timeline.get(actor, ()))
        if launches or spans or unmeasured:
            children[actor] = (name, tuple(runs.values()), len(unmeasured))
            result.append({"id": actor, "name": name, "launches": len(launches), "peak": peak if spans else None,
                           "unmeasured": len(unmeasured), "overlap_seconds": overlap,
                           "presence_covered_seconds": covered,
                           "measured_seconds": sum(high - low for low, high in spans)})
    return result, runtime_metrics(agents, children, first, end)


class Timing:
    def __init__(self):
        self.eligible = 0
        self.durations = []
        self.examples = []

    def observe(self, task, start, finish):
        self.eligible += 1
        since = ledger_seconds(start["at"]) if start is not None else None
        until = ledger_seconds(finish["at"]) if finish is not None else None
        if since is None or until is None or since >= until:
            return
        self.durations.append(until - since)
        if len(self.examples) < 3:
            self.examples.append({
                "task": projects.row_reference(task), "start_event": start["event_id"], "end_event": finish["event_id"],
            })

    def summarize(self):
        measured = len(self.durations)
        return {
            "eligible": self.eligible, "measured": measured, "unknown": self.eligible - measured,
            "median_seconds": median(self.durations) if measured else None, "examples": self.examples,
        }


# Find the first add for each ticket in one pass. A correlated lookup can use
# the action index and rescan the board's adds for every matching ticket.
FIRST_ADDS = "SELECT task_id, MIN(id) AS id FROM events WHERE action = 'add' GROUP BY task_id"


def ticket_flow(db, scope, context, bounds, first, width, count, totals, by_owner):
    selection, params = scope
    closed = closure_sql(context)
    # SQLite otherwise scans action histories before completions and rereads
    # whole task histories before checking relevant event IDs.
    by_id = tasks_storage.drive_ticket_flow_from_ids(db)
    join = "CROSS JOIN" if by_id else "JOIN"
    recent = "AS MATERIALIZED" if by_id else "AS"
    rows = db.execute(
        f"""
        WITH selected AS ({selection}), first_adds AS ({FIRST_ADDS}), recent {recent} (
            SELECT events.id, task_id, action FROM events JOIN selected ON selected.id = events.task_id
            WHERE at >= ? AND at < ? AND (action IN ('add', 'done') OR {closed})
        ), completions AS (
            SELECT task_id, MAX(id) AS last_done FROM recent WHERE action = 'done' GROUP BY task_id
        ), relevant AS (
            SELECT id FROM recent
            UNION
            SELECT events.id FROM completions {join} events ON events.task_id = completions.task_id
            WHERE events.id <= completions.last_done AND (action IN ('add', 'start', 'done') OR {closed}
                OR (action = 'transfer' AND {tasks_storage.json_value(context, 'ownership_action')} = 'reopen'))
        )
        SELECT selected.id, project_prefix, project_number, events.id AS event_id, at,
               selected.dri, owner.kind AS owner_kind, COALESCE(NULLIF(owner.name, ''), owner.username) AS owner_name,
               CASE WHEN {closed} THEN 'closed'
                    WHEN action = 'transfer' THEN 'reopen' ELSE action END AS stage
        FROM relevant {join} events ON events.id = relevant.id JOIN selected ON selected.id = events.task_id
        LEFT JOIN board_principals owner ON owner.ledger_key = selected.dri
        -- Compute first adds once. A correlated MIN can rescan every add per ticket.
        WHERE action <> 'add' OR events.id IN (SELECT id FROM first_adds)
        ORDER BY selected.id, events.id
        """, (*params, *bounds),
    )
    counts = {"new": 0, "done": 0, "closed": 0}
    trend = [counts.copy() for _ in range(count)]
    turnaround = Timing()
    for _, history in groupby(rows, key=lambda row: row["id"]):
        start = created = None
        for row in history:
            stage = row["stage"]
            if stage == "add":
                created = row
            if stage == "start" and start is None:
                start = row
            at = ledger_seconds(row["at"])
            if stage in ("add", "done", "closed") and at is not None and 0 <= at - first < width * count:
                key = "new" if stage == "add" else stage
                counts[key] += 1
                trend[(at - first) // width][key] += 1
                if stage == "done":
                    turnaround.observe(row, start, row)
                    for group in (totals, by_owner[owner_group(row)]):
                        group.done.observe(row, created, row)
            if stage in ("done", "closed", "reopen"):
                start = None
    return {**counts, "start_to_done": turnaround.summarize()}, trend


def peer_timings(db, scope, context, bounds, first, end):
    counts = dict.fromkeys(("opened", "pending", "awaiting_ack", "acknowledged", "canceled", "closed", "already_started"), 0)
    stages = {name: Timing() for name in ("add_to_start", "start_to_result", "add_to_result", "result_to_ack")}
    if tasks_storage.has_table(db, "peer_asks"):
        selection, params = scope
        rows = db.execute(
            f"""
            WITH selected AS ({selection}), first_adds AS ({FIRST_ADDS}), cohort AS (
                SELECT selected.id, selected.project_prefix, selected.project_number,
                       peer_asks.requester, peer_asks.result_event_id, worker_runs.started_at AS linked_start,
                       opened.id AS added_id
                FROM peer_asks JOIN selected ON selected.id = peer_asks.task_id
                LEFT JOIN worker_runs ON worker_runs.id = peer_asks.review_run_id
                JOIN first_adds ON first_adds.task_id = peer_asks.task_id
                JOIN events AS opened ON opened.id = first_adds.id
                WHERE opened.at >= ? AND opened.at < ?
            )
            SELECT cohort.*, events.id AS event_id, at,
                   CASE WHEN {closure_sql(context)}
                             THEN COALESCE({tasks_storage.json_value(context, 'closure.peer_outcome')}, 'closed')
                        WHEN action = 'done' AND {tasks_storage.json_value(context, 'peer_correction')} IS NOT NULL THEN 'corrected'
                        WHEN action = 'transfer' AND events.id = cohort.result_event_id THEN 'result'
                        WHEN action = 'done' AND actor = requester THEN 'ack'
                        ELSE action END AS stage
            FROM cohort JOIN events ON events.task_id = cohort.id AND events.id >= cohort.added_id
            WHERE at < ? AND (action IN ('add', 'start', 'transfer', 'done') OR {closure_sql(context)})
            ORDER BY cohort.id, events.id
            """, (*params, *bounds, bounds[1]),
        )
        for _, history in groupby(rows, key=lambda row: row["id"]):
            added = next(history)
            added_at = ledger_seconds(added["at"])
            if added_at is None or not first <= added_at < end:
                continue
            counts["opened"] += 1
            start = result = acknowledged = None
            closed = None
            corrected = False
            for row in history:
                stage = row["stage"]
                if stage == "start" and start is None and result is None:
                    start = row
                elif stage == "result":
                    result = row
                elif stage == "ack" and result is not None:
                    acknowledged = row
                    break
                elif stage in ("canceled", "superseded", "closed_without_response", "closed"):
                    closed = "canceled" if stage == "canceled" else "closed"
                elif stage == "corrected":
                    acknowledged = row
                    closed = None
                    corrected = True
                    break

            if start is not None:
                start_at = ledger_seconds(start["at"])
                prestarted = start_at is not None and start_at < added_at
                if prestarted and start["at"] == added["linked_start"]:
                    counts["already_started"] += 1
                else:
                    if prestarted:
                        start = None
                    stages["add_to_start"].observe(added, added, start)
            elif not closed and not corrected:
                stages["add_to_start"].observe(added, added, None)

            if result is not None:
                stages["start_to_result"].observe(added, start, result)
                stages["add_to_result"].observe(added, added, result)
            if acknowledged is not None and not corrected:
                stages["result_to_ack"].observe(added, result, acknowledged)
            if closed:
                counts[closed] += 1
            elif acknowledged is not None:
                counts["acknowledged"] += 1
            elif result is not None:
                counts["awaiting_ack"] += 1
            else:
                counts["pending"] += 1
    return {**counts, "timings": {name: timing.summarize() for name, timing in stages.items()}}


def bucket_peaks(intervals, first, width, count):
    """Count distinct active identities across half-open buckets in one sweep."""
    limit = first + width * count
    points = []
    for identity, start, end in intervals:
        start, end = max(first, start), min(limit, end)
        if start < end:
            points.append((start, 1, identity))
            points.append((end, -1, identity))

    # At equal times, ends precede the bucket boundary and starts follow it.
    # This counts carried runs even if they end before any new start.
    points.extend((first + index * width, 0, None) for index in range(count))
    active = Counter()
    peaks = []
    for _, change, identity in sorted(points):
        if change == 0:
            peaks.append(len(active))
        else:
            active[identity] += change
            if not active[identity]:
                del active[identity]
            if change > 0:
                peaks[-1] = max(peaks[-1], len(active))
    return peaks


def snapshot(db, period, now=None, *, base="", watcher_task=None, project=None, principal=None,
             include_human_attention=False, counts_only=False):
    count, width = PERIODS[period]
    # Ledger timestamps have whole-second precision. Keep the upper bound
    # exclusive without dropping events from the current partial second.
    end = ceil((now or datetime.now(timezone.utc)).timestamp())
    first = end - count * width
    start_at, end_at = utc_text(first), utc_text(end)
    # Compare whole UTC seconds consistently for both Z and legacy +00:00 rows.
    bounds = (start_at[:-1], end_at[:-1])
    scope = task_scope(db, project, principal)
    summary = {
        "period": period, "project": project, "from": start_at, "to": end_at,
        "recorded_subagent_launches": recorded_subagent_launches(db, bounds, scope),
    }
    if counts_only:
        return {**summary, "activity": activity_totals(db, scope, bounds)}
    selection, params = scope
    context = "events.context" if has_event_context(db) else "'{}'"
    bucket_starts = [utc_text(first + index * width)[:-1] for index in range(count)]
    totals, by_owner = Lifecycle(), defaultdict(Lifecycle)
    intervals = dri_intervals(db, bounds, first, end, scope, context, totals, by_owner)
    active = bucket_peaks(intervals, first, width, count)
    worker_runs, workers = worker_intervals(db, bounds, first, end, scope)
    worker_counts = bucket_peaks(worker_runs, first, width, count)
    flow, trend = ticket_flow(db, scope, context, bounds, first, width, count, totals, by_owner)
    flow["lifecycle"] = {
        **totals.summary(),
        "by_dri": [{"id": key, "name": name, **row.summary()}
                   for (key, name), row in sorted(by_owner.items(), key=lambda entry: entry[0][1])],
    }
    measurements = None if watcher_task is None else db.execute(
        f"""
        WITH selected AS ({selection})
        SELECT {tasks_storage.json_value(context, 'watcher_measurements')}, events.id, events.at
        FROM events JOIN selected ON selected.id = events.task_id
        WHERE task_id = ? AND action = 'log' AND {tasks_storage.json_kind(context, 'watcher_measurements')} = 'object'
          AND {activity_deletions.visible_sql(db)}
        ORDER BY events.id DESC LIMIT 1
        """, (*params, watcher_task),
    ).fetchone()
    return {
        **summary, "bucket_seconds": width,
        "ticket_flow": flow, "peer_requests": peer_timings(db, scope, context, bounds, first, end),
        "activity": activity_counts(db, bounds, base, scope, context, bucket_starts, principal), "worker_hours": workers,
        **({"human_attention": human_attention(db, scope, bounds)} if include_human_attention else {}),
        **({
            "watcher_measurements": json.loads(measurements[0]),
            "watcher_source": {"event_id": measurements[1], "published_at": measurements[2]},
        } if measurements else {}),
        "buckets": [
            {"from": utc_text(first + index * width), "to": utc_text(first + (index + 1) * width),
             "dris": active[index], "workers": worker_counts[index], **trend[index]}
            for index in range(count)
        ],
    }
