"""Frozen requester deadline storage and one-time adoption of pending requests."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import inspect


TABLE = "requester_reviews"
REVISION = "0027_requester_reviews"
CREATE = """
    CREATE TABLE IF NOT EXISTS requester_reviews (
        kind TEXT NOT NULL CHECK (kind IN ('attention', 'decision')),
        request_id BIGINT NOT NULL,
        due_at TEXT NOT NULL,
        evidence TEXT,
        PRIMARY KEY (kind, request_id)
    )
"""


def require(connection):
    catalog = inspect(connection)
    columns = catalog.get_columns(TABLE) if catalog.has_table(TABLE) else []
    if ({column["name"]: (str(column["type"]), column["nullable"]) for column in columns} != {
        "kind": ("TEXT", False), "request_id": ("BIGINT", False),
        "due_at": ("TEXT", False), "evidence": ("TEXT", True),
    } or catalog.get_pk_constraint(TABLE)["constrained_columns"] != ["kind", "request_id"]):
        raise ValueError("Missing or invalid requester_reviews table.")


def backfill(driver, *, postgres):
    """Use the same instant for both request families, including pre-0027 imports."""
    due = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(timespec="seconds").replace("+00:00", "Z")
    marker = "%s" if postgres else "?"
    team_deadline = ("CAST(request.question AS JSONB) ->> 'sender_recheck_on'" if postgres else
                     "json_extract(request.question, '$.sender_recheck_on')")
    human_wait = ("CAST(original.context AS JSONB) ->> 'human_wait'" if postgres else
                  "json_extract(original.context, '$.human_wait')")
    # Match the original Ask policy, including pre-intent questions and linked waits.
    # Personal remind_on and decision_reminders belong to recipients.
    driver.execute(f"""
        INSERT INTO requester_reviews (kind, request_id, due_at)
        SELECT 'attention', request.id,
               COALESCE(CASE WHEN request.recipient = '' THEN {team_deadline} END, {marker})
        FROM attention_requests AS request
        WHERE request.handled_at IS NULL AND request.canceled_at IS NULL
          AND (request.intent = 'ask' OR (request.intent IS NULL AND
               (request.question IS NOT NULL OR request.unblocks_task_id IS NOT NULL OR EXISTS (
                    SELECT 1 FROM attention_wait_links WHERE request_id = request.id
               ))))
        ON CONFLICT (kind, request_id) DO NOTHING
    """, (due,))
    driver.execute(f"""
        INSERT INTO requester_reviews (kind, request_id, due_at)
        SELECT 'decision', original.id, {marker}
        FROM events AS original JOIN tasks ON tasks.id = original.task_id
        WHERE tasks.record_kind = 'work' AND original.state = 'human_review'
          AND original.action IN ('assign-human', 'redirect-decision')
          AND {human_wait} IS NULL
          AND NOT EXISTS (
              SELECT 1 FROM events AS newer WHERE newer.task_id = original.task_id
                AND newer.id > original.id AND newer.action NOT IN ('log', 'source-event')
          )
        ON CONFLICT (kind, request_id) DO NOTHING
    """, (due,))
