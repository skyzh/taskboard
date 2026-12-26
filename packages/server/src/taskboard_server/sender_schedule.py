"""Shared hints for when a managed sender must repeat signed selection.

Hints suppress repeated empty or presence-blocked polls. They never select a recipient,
authorize a send or advance a journal. A full poll remains the source of truth.
"""

from collections import Counter, defaultdict
from datetime import datetime
import sqlite3
from threading import Lock
from time import monotonic, monotonic_ns, process_time_ns, time

from taskboard_server.managed_ready import IDLE_RECOVERY_PROFILES
from tasks_app_wake_activity import IDLE_RECOVERY_INTERVAL
from tasks_core import CURRENT_STATE_EVENT
from tasks_storage import has_table, read
from tasks_wake_subscriptions import conflict_watches
import watches
from workers import LATEST_WAKE_CHECK


# Bound the effect of a missed hint, including legacy schedules and linked work.
RECONCILE_SECONDS = 60


def _signals(db, now):
    """Read one consistent, content-free routing snapshot across all scopes."""
    common = []
    owners = defaultdict(list)
    deadlines = {}

    def deadline(owner, at, delay=0):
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

    for row in db.execute(f"""
        SELECT tasks.id, tasks.dri, tasks.project_prefix, tasks.priority, e.id, e.state, e.at, e.waiting_on,
               (SELECT MAX(id) FROM events WHERE task_id = tasks.id)
        FROM tasks JOIN events e ON e.id = (
            SELECT MAX(id) FROM events WHERE task_id = tasks.id AND {CURRENT_STATE_EVENT}
        ) WHERE tasks.record_kind = 'work' ORDER BY tasks.id
    """):
        _, owner, _, _, _, state, at, waiting, _ = row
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
        SELECT worker_runs.id, worker, tasks.dri, status, wake.id, json_extract(wake.context, '$.audit.at')
        FROM worker_runs JOIN tasks ON tasks.id = worker_runs.task_id
        LEFT JOIN events wake ON wake.id = ({LATEST_WAKE_CHECK})
        WHERE status IN ('planned', 'running', 'reported') ORDER BY worker_runs.id
    """):
        _, worker, owner, _, _, at = row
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
        "SELECT owner, mechanism, revision FROM agent_delivery_enrollments ORDER BY owner",
    ):
        for row in db.execute(query):
            owners[row[0]].append(tuple(row))
    for row in db.execute("""
        SELECT actor, MAX(id) FROM audit_events WHERE record_type LIKE 'app-wake:%'
        AND operation IN ('accept-app-wake', 'accept-idle-recovery', 'recover-signed-work', 'resume-app-wake')
        GROUP BY actor
    """):
        owners[row[0]].append(tuple(row))
    # A minute boundary covers local-date and minute-based review schedules.
    return (tuple(common), int(now // 60)), owners, deadlines


def _children_cpu_ns():
    # A single cumulative reading, never a sum of overlapping per-call deltas.
    try:
        import resource
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    except (ImportError, AttributeError, OSError, ValueError):
        return None
    return round((usage.ru_utime + usage.ru_stime) * 1_000_000_000)


class SchedulerCounts:
    """Process-wide totals for the normal shared path, with no scope labels."""

    def __init__(self):
        self.lock = Lock()
        self.events = Counter()

    def add(self, event, amount=1):
        with self.lock:
            self.events[event] += amount

    def snapshot(self):
        with self.lock:
            return {"monotonic_ns": monotonic_ns(), "parent_cpu_ns": process_time_ns(),
                    "children_cpu_ns": _children_cpu_ns(), "events": dict(self.events)}


class SenderSchedule:
    """Coalesce concurrent reads without sharing connections or delivery state."""

    def __init__(self, interval, *, clock=monotonic, wall=time, counts=None):
        self.counts = counts
        self.interval = interval
        self.clock = clock
        self.wall = wall
        self.lock = Lock()
        self.snapshot = None
        self.refresh = 0

    def plan(self, db, owner):
        with self.lock:
            now, wall = self.clock(), self.wall()
            if self.snapshot is None or now >= self.refresh:
                try:
                    with read(db):
                        self.snapshot = _signals(db, wall)
                except (sqlite3.Error, ValueError, OSError):
                    # The normal poll can still work with an older ledger.
                    self.snapshot = None
                    return None
                self.refresh = now + self.interval / 2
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
        self.due = now + RECONCILE_SECONDS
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
        if sender.state.execute(
            "SELECT 1 FROM ready_backlog_episodes WHERE active = 1 AND accepted = 0 LIMIT 1"
        ).fetchone():
            return self.reset("reset_backlog")
        if sender.recovery_profile:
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
