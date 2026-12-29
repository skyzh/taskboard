"""Scoped reminders and standing goal handoffs from the legacy private watcher."""

SCHEMA = (
    """CREATE TABLE goal_wake_handoff (
        scope TEXT NOT NULL PRIMARY KEY,
        busy INTEGER NOT NULL CHECK (busy IN (0, 1)),
        episode BIGINT NOT NULL CHECK (episode >= 0),
        drain_event BIGINT NOT NULL CHECK (drain_event >= 0)
    )""",
    """CREATE TABLE goal_wake_cue (
        scope TEXT NOT NULL REFERENCES goal_wake_handoff(scope),
        key TEXT NOT NULL,
        ticket TEXT NOT NULL,
        day TEXT NOT NULL,
        completed_checks BIGINT NOT NULL CHECK (completed_checks >= 0),
        outcome TEXT NOT NULL CHECK (outcome IN ('unknown', 'coalesced', 'requested')),
        reminder TEXT,
        PRIMARY KEY (scope, key)
    )""",
)
