"""Board-backed goal reminders shared by all services for one watcher scope."""

from contextlib import contextmanager

from taskboard_client.goal_wake_policy import GoalWakePolicy
import tasks_storage


def scope_key(board_url, actor, project):
    # Keep the exact legacy identity used to derive standing handoff UUIDs.
    parts = board_url, actor, project
    if not all(isinstance(part, str) and part and "\n" not in part for part in parts):
        raise ValueError("Specify the board URL, actor and project for the goal wake state.")
    return "\n".join(parts)


def goal_wake_state_factory(runtime):
    """Inject into the Ready watcher instead of allocating private state files."""
    def goal_state_factory(board_url, actor, project):
        return GoalWakeState(runtime, board_url, actor, project)

    return goal_state_factory


class GoalWakeState(GoalWakePolicy):
    def __init__(self, runtime, board_url, actor, project):
        self.runtime = runtime
        self.scope = scope_key(board_url, actor, project)
        self.project = project
        self.working_seen = False
        with self.transaction() as db:
            db.execute("""
                INSERT INTO goal_wake_handoff (scope, busy, episode, drain_event)
                VALUES (?, 0, 0, 0) ON CONFLICT (scope) DO NOTHING
            """, (self.scope,))

    @contextmanager
    def transaction(self):
        with self.runtime.connection() as db:
            if db.in_transaction:
                raise ValueError("A goal wake reservation requires an idle board connection.")
            with tasks_storage.write(db):
                yield db

    def observe_busy(self):
        with self.transaction() as db:
            db.execute("UPDATE goal_wake_handoff SET busy = 1 WHERE scope = ? AND busy = 0", (self.scope,))

    def _handoff(self, db):
        return db.execute("SELECT busy, episode, drain_event FROM goal_wake_handoff WHERE scope = ?",
                          (self.scope,)).fetchone()

    def _advance(self, db, episode, drain_event):
        db.execute("UPDATE goal_wake_handoff SET busy = 0, episode = ?, drain_event = ? WHERE scope = ?",
                   (episode, drain_event, self.scope))

    def _cue(self, db, key):
        return db.execute("SELECT reminder FROM goal_wake_cue WHERE scope = ? AND key = ?",
                          (self.scope, key)).fetchone()

    def _insert(self, db, key, ticket, day, checks, outcome):
        return db.execute("""
            INSERT INTO goal_wake_cue VALUES (?, ?, ?, ?, ?, ?, NULL)
            ON CONFLICT (scope, key) DO NOTHING
        """, (self.scope, key, ticket, day, checks, outcome)).rowcount == 1

    def _release(self, db, key):
        return db.execute("DELETE FROM goal_wake_cue WHERE scope = ? AND key = ? AND outcome = 'unknown'",
                          (self.scope, key)).rowcount

    def _release_drain(self, db, key, day):
        db.execute("DELETE FROM goal_wake_cue WHERE scope = ? AND key = ? AND day = ? AND outcome = 'coalesced'",
                   (self.scope, key, day))

    def _record(self, db, key, reminder):
        db.execute("UPDATE goal_wake_cue SET outcome = 'requested', reminder = ? WHERE scope = ? AND key = ?",
                   (reminder, self.scope, key))

    def _previous(self, db, ticket, day):
        return db.execute("""
            SELECT MAX(completed_checks) FROM goal_wake_cue WHERE scope = ? AND ticket = ? AND day = ?
            AND key NOT LIKE 'explore:%' AND key NOT LIKE 'review:%'
        """, (self.scope, ticket, day)).fetchone()[0]


def import_in_transaction(db, source, *, board_url, actor, project):
    """Copy the exact selected scope. The worker importer verifies file identity and retries."""
    scope = scope_key(board_url, actor, project)
    tables = {row[0] for row in source.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if tables != {"handoff", "cue"}:
        raise ValueError("Choose a separate goal watcher state file.")
    rows = source.execute("SELECT id, scope, busy, episode, drain_event FROM handoff").fetchall()
    if len(rows) != 1 or tuple(rows[0][:2]) != (1, scope):
        raise ValueError("The goal watcher state belongs to another board, actor or project.")
    if db.execute("SELECT 1 FROM goal_wake_handoff WHERE scope = ?", (scope,)).fetchone():
        raise ValueError("Goal wake state already exists for this scope.")
    expected, = source.execute("SELECT COUNT(*) FROM cue").fetchone()
    db.execute("INSERT INTO goal_wake_handoff VALUES (?, ?, ?, ?)", (scope, *rows[0][2:]))
    for cue in source.execute("SELECT key, ticket, day, completed_checks, outcome, reminder FROM cue"):
        db.execute("INSERT INTO goal_wake_cue VALUES (?, ?, ?, ?, ?, ?, ?)", (scope, *cue))
    count, = db.execute("SELECT COUNT(*) FROM goal_wake_cue WHERE scope = ?", (scope,)).fetchone()
    if count != expected:
        raise ValueError("The imported cue count does not match the selected watcher.")
    return count + 1  # Include the handoff row, even when the queue is empty.
