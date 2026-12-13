"""Wait-link table shared by revision 0019 and the reference schema."""

ATTENTION_WAIT_SCHEMA = """
    CREATE TABLE IF NOT EXISTS attention_wait_links (
        request_id INTEGER PRIMARY KEY REFERENCES attention_requests (id),
        event_id INTEGER NOT NULL REFERENCES events (id),
        ready_event_id INTEGER REFERENCES events (id),
        started_event_id INTEGER REFERENCES events (id)
    )
"""
