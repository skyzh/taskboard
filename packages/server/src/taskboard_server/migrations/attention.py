"""Frozen request table for revision 0018 and disposable schema fixtures."""

ATTENTION_SCHEMA = """
    CREATE TABLE IF NOT EXISTS attention_requests (
        id INTEGER PRIMARY KEY,
        task_id INTEGER NOT NULL REFERENCES tasks (id),
        sender TEXT NOT NULL,
        recipient TEXT NOT NULL,
        reason TEXT NOT NULL,
        links TEXT NOT NULL,
        raised_at TEXT NOT NULL,
        handled_at TEXT,
        answer TEXT,
        question TEXT,
        canceled_at TEXT,
        remind_on TEXT,
        unblocks_task_id INTEGER REFERENCES tasks (id),
        request_key TEXT,
        intent TEXT CHECK (intent IN ('ask', 'fyi')),
        resolved_by TEXT
    )
"""
