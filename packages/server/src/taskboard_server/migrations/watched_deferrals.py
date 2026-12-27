"""Existing watched reminder declaration. Installation remains in tasks_service."""

WATCHED_DEFERRALS = """
    CREATE TABLE IF NOT EXISTS watched_notification_deferrals (
        recipient TEXT NOT NULL REFERENCES board_principals (ledger_key),
        event_id BIGINT NOT NULL REFERENCES events (id),
        remind_on TEXT NOT NULL,
        PRIMARY KEY (recipient, event_id)
    )
"""
