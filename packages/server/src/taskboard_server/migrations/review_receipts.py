"""Install exact Goal Review links once tasks, events and outcomes exist."""


SCHEMA = """
    CREATE TABLE IF NOT EXISTS goal_review_receipts (
        event_id BIGINT PRIMARY KEY NOT NULL REFERENCES events (id),
        task_id BIGINT NOT NULL REFERENCES tasks (id),
        goal_id TEXT REFERENCES goal_outcomes (goal_id),
        occurrence_key TEXT NOT NULL,
        UNIQUE (task_id, occurrence_key)
    )
"""


def install(connection):
    connection.execute(SCHEMA)
