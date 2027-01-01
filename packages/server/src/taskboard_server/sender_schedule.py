"""Shared hints for when a managed sender must repeat signed selection.

Hints suppress repeated empty or presence-blocked polls. They never select a recipient,
authorize a send or advance a journal. A full poll remains the source of truth.
"""

import tasks_storage
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import json
import sqlite3
from threading import Lock
from time import monotonic, monotonic_ns, process_time_ns, thread_time_ns, time

from taskboard_server import ready_backlog_state
from taskboard_server.managed_ready import IDLE_RECOVERY_PROFILES
from taskboard_server.sender_journal import Journal
import tasks_agent_delivery as delivery
import tasks_goal_intervals as intervals
import tasks_goals as goals
from tasks_goal_cadence import DEADLINE_TIME
from tasks_app_wake_activity import IDLE_RECOVERY_INTERVAL
from tasks_core import CURRENT_STATE_EVENT
from tasks_storage import has_table, read
from tasks_wake_subscriptions import conflict_watches
import watches
from workers import LATEST_WAKE_CHECK


# Bound the effect of a missed hint, including legacy schedules and linked work.
RECONCILE_SECONDS = 60


def _task_rows(db, agents, watchers, cache, now, policies):
    # Current event lookup dominates quiet snapshots on boards with long
    # histories. Cache only these routing tuples, never authorization or due
    # decisions. Read settings, enrollment and non-event lanes every round.
    if cache is not None:
        revision = db.execute("""
            SELECT MAX(id), (SELECT value FROM board_settings WHERE key = 'revision') FROM events
        """).fetchone()
        key = (tuple(revision), tuple(agents), tuple(watchers), policies)
        if cache.get("key") == key and now < cache["expires"]:
            return cache["rows"]
    # A watched ticket or a wait can belong to someone outside the filter.
    scope, params = "", ()
    if agents:
        marks = ",".join("?" for _ in agents)
        watched = f" OR tasks.id IN ({','.join('?' for _ in watchers)})" if watchers else ""
        scope = f"AND (COALESCE(tasks.dri, '') = '' OR tasks.dri IN ({marks}) OR e.waiting_on IN ({marks}){watched})"
        params = (*agents, *agents, *watchers)
    rows = db.execute(f"""
        SELECT tasks.id, tasks.dri, tasks.project_prefix, tasks.priority, e.id, e.state, e.at, e.waiting_on,
               CASE WHEN e.state IN ('parked', 'waiting') THEN COALESCE(
                   {tasks_storage.json_value('e.context', 'defer_until')}, {tasks_storage.json_value('e.context', 'external_wait.recheck_at')},
                   {tasks_storage.json_value('e.context', 'review_after')}) END,
               (SELECT MAX(id) FROM events WHERE task_id = tasks.id)
        FROM tasks JOIN events e ON e.id = (
            SELECT MAX(id) FROM events WHERE task_id = tasks.id AND {CURRENT_STATE_EVENT}
        ) WHERE tasks.record_kind = 'work' {scope} ORDER BY tasks.id
    """, params)
    if cache is None:
        return rows
    cache.update(key=key, rows=[tuple(row) for row in rows], expires=now + RECONCILE_SECONDS)
    return cache["rows"]


def _signals(db, now, agents=None, task_cache=None):
    """Read one consistent, content-free routing snapshot across all scopes."""
    common = []
    owners = defaultdict(list)
    deadlines = {}

    instant = datetime.fromtimestamp(now, timezone.utc)
    today = instant.astimezone(goals.PACIFIC).date()

    def deadline(owner, at, delay=0):
        if isinstance(at, str) and len(at) == 10:
            at = goals.review_slot(date.fromisoformat(at), "00:00").isoformat()
        if isinstance(at, str) and len(at) > 10:
            due = datetime.fromisoformat(at).timestamp() + delay
            if due > now and (owner not in deadlines or due < deadlines[owner]):
                deadlines[owner] = due

    # A scope change can affect linked records in another project. Rescan
    # everyone for policy changes, including those made without an event.
    for query in (
        "SELECT prefix, dri FROM projects ORDER BY prefix",
        "SELECT project, revision FROM project_ring1 ORDER BY project",
        "SELECT project, principal FROM project_ring1_members ORDER BY project, principal",
        "SELECT project, principal FROM project_dri_removals ORDER BY project, principal",
        "SELECT project, principal FROM project_owner_grants ORDER BY project, principal",
        "SELECT principal FROM project_admin_grants ORDER BY principal",
        "SELECT key, value FROM board_settings WHERE key LIKE 'project:%' ORDER BY key",
    ):
        common.append(tuple(map(tuple, db.execute(query))))

    watchers = defaultdict(list)
    for watcher, number, _ in conflict_watches(db):
        watchers[number].append(watcher)

    if has_table(db, "github_release_watches"):
        for row in db.execute(f"""
            SELECT task_watches.watcher, registration.task_id, registration.last_event_id
            FROM github_release_watches registration
            JOIN task_watches ON task_watches.task_id = registration.task_id
            WHERE {watches.INBOX_MODE_SQL} AND registration.last_event_id > {watches.INBOX_CUTOFF_SQL}
            ORDER BY task_watches.watcher, registration.task_id, registration.last_event_id
        """):
            owners[row[0]].append(tuple(row))

    for row in _task_rows(db, agents, watchers, task_cache, now, tuple(common)):
        _, owner, _, _, _, state, at, waiting, reminder, _ = row
        if reminder:
            deadline(owner, reminder)
        if not owner:
            common.append(tuple(row))
        else:
            owners[owner].append(tuple(row))
        for watcher in watchers.get(row[0], ()):
            owners[watcher].append((row[0], row[-1]))
        if waiting:
            owners[waiting].append(tuple(row))
        if state == "ready":
            deadline(owner, at)
            for age in IDLE_RECOVERY_PROFILES.values():
                deadline(owner, at, age)
        elif state == "in_progress":
            deadline(owner, at, 120)

    for row in db.execute(f"""
        SELECT worker_runs.id, worker, tasks.dri, status, wake.id, {tasks_storage.json_value('wake.context', 'audit.at')},
               worker_runs.role, worker_runs.assigned_at
        FROM worker_runs JOIN tasks ON tasks.id = worker_runs.task_id
        LEFT JOIN events wake ON wake.id = ({LATEST_WAKE_CHECK})
        WHERE status IN ('planned', 'running', 'reported') ORDER BY worker_runs.id
    """):
        _, worker, owner, _, _, at, role, assigned = row
        if role == "review":
            for age in IDLE_RECOVERY_PROFILES.values():
                deadline(worker, assigned, age)
        owners[worker].append(tuple(row))
        owners[owner].append(tuple(row))
        deadline(worker, at)

    for row in db.execute("""
        SELECT id, sender, recipient, remind_on FROM attention_requests
        WHERE handled_at IS NULL AND canceled_at IS NULL ORDER BY id
    """):
        _, sender, recipient, remind = row
        for owner in (sender, recipient):
            owners[owner].append(tuple(row))
            deadline(owner, remind)

    if has_table(db, "requester_reviews"):
        for row in db.execute(f"""
            SELECT q.sender, r.kind, r.request_id, r.due_at FROM requester_reviews r
            JOIN attention_requests q ON q.id = r.request_id AND r.kind = 'attention'
            WHERE q.handled_at IS NULL AND q.canceled_at IS NULL
            UNION ALL
            SELECT e.actor, r.kind, r.request_id, r.due_at FROM requester_reviews r
            JOIN events e ON e.id = r.request_id AND r.kind = 'decision'
            WHERE NOT EXISTS (SELECT 1 FROM events WHERE task_id = e.task_id AND id > e.id AND {CURRENT_STATE_EVENT})
            ORDER BY 1, 2, 3
        """):
            owners[row[0]].append(tuple(row))
            deadline(row[0], row[-1])

    for query in (
        "SELECT owner, task_id, kind, until_at FROM cue_pauses ORDER BY owner, task_id, kind",
        "SELECT requester, cue_key, deferred_until FROM ask_recheck_deferrals ORDER BY requester, cue_key",
        """SELECT owner, goal_id, key, due_at FROM goal_outcome_runs JOIN goal_outcomes USING (goal_id)
           WHERE completed_at IS NULL AND missed_at IS NULL ORDER BY goal_id, key""",
    ):
        for row in db.execute(query):
            owners[row[0]].append(tuple(row))
            deadline(row[0], row[-1])
    for query in (
        "SELECT owner, project, event_type FROM wake_subscriptions ORDER BY owner, project, event_type",
        "SELECT requester, cue_key FROM ask_recheck_acknowledgments ORDER BY requester, cue_key",
        *(("SELECT owner, mechanism, revision FROM agent_delivery_enrollments ORDER BY owner",)
          if agents is None else ()),
    ):
        for row in db.execute(query):
            owners[row[0]].append(tuple(row))
    for row in db.execute("""
        SELECT actor, MAX(id) FROM audit_events WHERE record_type LIKE 'app-wake:%'
        AND operation IN ('accept-app-wake', 'accept-idle-recovery', 'recover-signed-work', 'resume-app-wake')
        GROUP BY actor
    """):
        owners[row[0]].append(tuple(row))
    # Native runs above carry exact due times. Legacy reviews follow Pacific
    # calendar slots (including DST gaps) or a saved anchor and interval.
    for row in db.execute("""
        SELECT t.dri, t.id, g.deadline, r.review_time, i.value
        FROM task_goals g JOIN tasks t ON g.task_id = t.id
        LEFT JOIN goal_review_times r ON r.task_id = t.id
        LEFT JOIN board_settings i ON i.key = 'goal-review-interval:' || CAST(t.id AS TEXT)
        WHERE g.retired = 0 ORDER BY t.id
    """):
        owner, _, day, daily, interval = row
        if agents is not None and owner not in agents:
            continue
        owners[owner].append(tuple(row))
        if interval:
            schedule = json.loads(interval)
            if not schedule["paused"]:
                deadline(owner, intervals.next_after(schedule, instant).isoformat())
        elif daily or day:
            when = today if daily else date.fromisoformat(day)
            slot = goals.review_slot(when, daily or DEADLINE_TIME)
            if slot <= instant:
                slot = goals.review_slot(today + timedelta(days=1), daily or DEADLINE_TIME)
            deadline(owner, slot.isoformat())
    if agents is not None:
        for owner, enrollment in agents.items():
            owners[owner].append((owner, enrollment["mechanism"], enrollment["revision"]))
        owners = {key: value for key, value in owners.items() if key in agents}
    return tuple(common), owners, deadlines


def _children_cpu_ns():
    # A single cumulative reading, never a sum of overlapping per-call deltas.
    try:
        import resource
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    except (ImportError, AttributeError, OSError, ValueError):
        return None
    return round((usage.ru_utime + usage.ru_stime) * 1_000_000_000)


def _thread_cpu_ns():
    try:
        return thread_time_ns()
    except Exception:  # A diagnostic clock failure must never interrupt delivery.
        return None


class SchedulerCounts:
    """Process-wide totals for the normal shared path, with no scope labels."""

    def __init__(self):
        self.lock = Lock()
        self.events = Counter()

    def add(self, event, amount=1):
        with self.lock:
            self.events[event] += amount

    @contextmanager
    def delivery_iteration(self):
        """Charge a complete iteration to its calling thread, including shared reads."""
        with self.lock:
            self.events["iterations"] += 1
            self.events["delivery_cpu_in_flight"] += 1
        start = _thread_cpu_ns()
        try:
            yield
        finally:
            end = _thread_cpu_ns()
            with self.lock:
                self.events["delivery_cpu_in_flight"] -= 1
                if start is None or end is None or end < start:
                    self.events["delivery_cpu_missing"] += 1
                else:
                    self.events["delivery_cpu_ns"] += end - start
                    self.events["delivery_cpu_completed"] += 1

    def snapshot(self):
        with self.lock:
            return {"monotonic_ns": monotonic_ns(), "parent_cpu_ns": process_time_ns(),
                    "children_cpu_ns": _children_cpu_ns(), "events": dict(self.events)}


class SenderSchedule:
    """Coalesce concurrent reads without sharing connections or delivery state."""

    def __init__(self, interval, *, clock=monotonic, wall=time, counts=None, board=None):
        self.counts = counts
        self.board = board
        self.task_cache = {} if board else None
        self.enrollments = {}
        self.slots = {}
        self.interval = interval
        self.clock = clock
        self.wall = wall
        self.lock = Lock()
        self.snapshot = None
        self.refresh = 0

    def _refresh(self, db):
        now = self.clock()
        if self.snapshot is not None and now < self.refresh:
            return
        try:
            with read(db):
                agents = None
                if self.board:
                    server, recipients = self.board
                    agents = {
                        owner: {"mechanism": mechanism or delivery.DEFAULT_MECHANISM, "revision": revision or 0}
                        for owner, mechanism, revision in db.execute(f"""
                            SELECT p.ledger_key, e.mechanism, e.revision FROM board_principals p
                            LEFT JOIN agent_delivery_enrollments e ON e.owner = p.ledger_key
                            WHERE p.server_id = ? AND p.kind = 'agent'
                              AND p.subject IN ({','.join('?' for _ in recipients)})
                            ORDER BY p.ledger_key
                        """, (server, *recipients))
                    }
                self.snapshot = _signals(db, self.wall(), agents, self.task_cache)
                self.enrollments = agents or {}
                self.slots = {owner: index for index, owner in enumerate(self.enrollments)}
        except (sqlite3.Error, ValueError, OSError):
            self.snapshot = None
            self.enrollments = {}
            return
        if self.counts and self.board:
            self.counts.add("board_polls")
        self.refresh = now + (self.interval if self.board else self.interval / 2)

    def enrollment(self, db, owner):
        with self.lock:
            self._refresh(db)
            if owner in self.enrollments:
                return self.enrollments[owner]
        with read(db):
            return delivery.get(db, owner)

    def plan(self, db, owner):
        with self.lock:
            self._refresh(db)
            if self.snapshot is None or (self.board and owner not in self.enrollments):
                return None
            common, owners, deadlines = self.snapshot
            return common, owners.get(owner), deadlines.get(owner)


class ScopeSchedule:
    """Settled journals can wait for changes, deadlines or explicit Idle."""

    def __init__(self, shared, owner):
        self.shared = shared
        self.owner = owner
        self.counts = shared.counts
        self.previous = None
        self.waiting_for_idle = False
        self.due = 0
        self.reconcile = None

    def poll(self, db, gate=None):
        current = self.shared.plan(db, self.owner)
        now = self.shared.clock()
        if current is not None and current == self.previous and now < self.due:
            if self.waiting_for_idle and (gate is None or gate.eligible()):
                # Recheck visibility and actionability before sending anything.
                if self.counts:
                    self.counts.add("idle_eligible")
                return True
            if self.counts:
                self.counts.add("skips")
            return False
        if self.counts:
            if current is None:
                self.counts.add("missing_snapshot")
            elif self.previous is None:
                self.counts.add("initial_or_reset")
            elif current[0] != self.previous[0]:
                self.counts.add("shared_change")
            elif current != self.previous:
                self.counts.add("owner_change")
            else:
                self.counts.add("deadline")
        self.previous = current
        # Spread safety checks across rounds even after a board-wide change.
        if self.reconcile is None:
            rounds = max(1, int(RECONCILE_SECONDS / self.shared.interval))
            offset = self.shared.slots.get(self.owner, 0) % rounds
            self.reconcile = now + RECONCILE_SECONDS - offset * self.shared.interval
        elif now >= self.reconcile:
            self.reconcile = now + RECONCILE_SECONDS
        self.due = self.reconcile
        if current is not None and current[2] is not None:
            self.due = min(self.due, now + current[2] - self.shared.wall())
        return True

    def observe(self, sender, outcome, progress):
        # Quiet delivery and Online trials can send without sustained Idle.
        self.waiting_for_idle = (outcome == "awaiting_idle" and sender.app_delivery != "inbox"
                                 and sender.online_ready is None)
        if outcome != "idle" and not self.waiting_for_idle:
            return self.reset("reset_retry" if outcome == "retry" else "reset_non_idle")
        if progress["pending"]:
            return self.reset("reset_pending")
        if progress["retry_at"] > sender.clock():
            return self.reset("reset_retry")
        if ready_backlog_state.pending(sender.state):
            return self.reset("reset_backlog")
        if sender.recovery_profile:
            if isinstance(sender.state, Journal):
                submitted = sender.state.sender()["last_recovery"]
            else:
                submitted, = sender.state.execute(
                    "SELECT MAX(submitted_at) FROM inbox_batch_lanes WHERE lane = 'recovery'"
                ).fetchone()
            if submitted is not None:
                delay = submitted + IDLE_RECOVERY_INTERVAL.total_seconds() - sender.clock()
                if delay > 0:
                    self.due = min(self.due, self.shared.clock() + delay)

    def reset(self, reason):
        if self.counts:
            self.counts.add(reason)
        self.previous = None
        self.waiting_for_idle = False
