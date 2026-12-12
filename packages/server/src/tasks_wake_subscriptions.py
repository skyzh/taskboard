"""Agent-owned wake preferences for a project."""

OWNED_READY = "owned-ready"
GOAL_OCCURRENCES = "goal-occurrences"
MANAGED_READY_PROJECT = "T"
MANAGED_READY_PROJECTS = frozenset({MANAGED_READY_PROJECT, "TINYLLM"})

SCHEMA = """
    CREATE TABLE IF NOT EXISTS wake_subscriptions (
        project TEXT NOT NULL REFERENCES projects (prefix),
        owner TEXT NOT NULL REFERENCES board_principals (ledger_key),
        event_type TEXT NOT NULL,
        PRIMARY KEY (project, owner, event_type)
    )
"""


# Keep the activation boundary in the same subscription row. A repeated
# subscribe must not advance it and a new subscription never replays old logs.
CONFLICT = "pull-conflict:"


def set_conflict(db, project, owner, ticket, enabled):
    prefix = f"{CONFLICT}{ticket}:"
    if not enabled:
        return bool(db.execute(
            "DELETE FROM wake_subscriptions WHERE project = ? AND owner = ? AND event_type LIKE ?",
            (project, owner, prefix + "%"),
        ).rowcount)
    if CONFLICT + ticket in subscriptions(db, project, owner):
        return False
    after = db.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
    return set_subscription(db, project, owner, prefix + str(after), True)


def subscriptions(db, project, owner):
    return [event.rsplit(":", 1)[0] if event.startswith(CONFLICT) else event for (event,) in db.execute(
        "SELECT event_type FROM wake_subscriptions WHERE project = ? AND owner = ? ORDER BY event_type",
        (project, owner),
    )]


def conflict_watches(db, owner=None):
    """Start from subscriptions so SQLite skips the watch list when no agent opted in."""
    return db.execute("""
        SELECT sub.owner, task.id, sub.event_type
        FROM wake_subscriptions sub
        CROSS JOIN task_watches w
        JOIN tasks task ON task.id = w.task_id AND task.project_prefix = sub.project
        WHERE sub.event_type LIKE 'pull-conflict:%' AND w.watcher = sub.owner
          AND sub.event_type LIKE 'pull-conflict:' || task.project_prefix || '-' ||
              CAST(COALESCE(task.project_number, task.id) AS TEXT) || ':%'
          AND NOT EXISTS (SELECT 1 FROM project_ring1 WHERE project = sub.project)
    """ + (" AND sub.owner = ?" if owner is not None else ""), (owner,) if owner is not None else ())


def has_subscription(db, project, owner, event_type):
    return db.execute(
        "SELECT 1 FROM wake_subscriptions WHERE project = ? AND owner = ? AND event_type = ?",
        (project, owner, event_type),
    ).fetchone() is not None


def set_subscription(db, project, owner, event_type, enabled):
    key = (project, owner, event_type)
    if enabled:
        result = db.execute(
            "INSERT INTO wake_subscriptions (project, owner, event_type) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
            key,
        )
    else:
        result = db.execute(
            "DELETE FROM wake_subscriptions WHERE project = ? AND owner = ? AND event_type = ?",
            key,
        )
    return bool(result.rowcount)
