"""Private snapshots of the prior text and evidence for an edited FYI."""

from collections import Counter
from hashlib import sha256
import json

import tasks_storage

SCHEMA = """
    CREATE TABLE IF NOT EXISTS attention_fyi_revisions (
        request_id BIGINT NOT NULL REFERENCES attention_requests (id),
        revision BIGINT NOT NULL CHECK (revision >= 0),
        reason TEXT NOT NULL,
        links TEXT NOT NULL,
        superseded_at TEXT NOT NULL,
        PRIMARY KEY (request_id, revision)
    )
"""


# Like Ask adjustments, non-default priorities travel with board_settings.
# A revision key describes the superseded version, never the current one.
def priority_sql(alias):
    return f"""COALESCE((SELECT value FROM board_settings
                         WHERE key = 'fyi_priority:' || CAST({alias}.id AS TEXT)), 'normal')"""


HISTORY = """
    SELECT version.*, COALESCE(urgency.value, 'normal') AS fyi_priority
    FROM attention_fyi_revisions AS version
    LEFT JOIN board_settings AS urgency
      ON urgency.key = 'fyi_priority:' || CAST(version.request_id AS TEXT) || ':' || CAST(version.revision AS TEXT)
"""


def priority(db, request_id, revision=None):
    suffix = "" if revision is None else f":{revision}"
    row = db.execute("SELECT value FROM board_settings WHERE key = ?",
                     (f"fyi_priority:{request_id}{suffix}",)).fetchone()
    return row[0] if row else "normal"


def save_priority(db, request_id, value, revision=None):
    suffix = "" if revision is None else f":{revision}"
    key = f"fyi_priority:{request_id}{suffix}"
    if value == "normal":
        db.execute("DELETE FROM board_settings WHERE key = ?", (key,))
    else:
        db.execute("INSERT INTO board_settings (key, value) VALUES (?, ?) "
                   "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, value))


def has_tags(db):
    return "tags" in tasks_storage.table_columns(db, "attention_requests")


def saved_tags(row):
    # Requests and their earlier FYI revisions can predate 0024.
    return json.loads(row["tags"]) if "tags" in row.keys() else []


def revisions(db, request_ids):
    if not request_ids:
        return {}
    marks = ", ".join("?" for _ in request_ids)
    return {
        row["request_id"]: row["revision"]
        for row in db.execute(
            f"""SELECT request_id, MAX(revision) + 1 AS revision FROM attention_fyi_revisions
                WHERE request_id IN ({marks}) GROUP BY request_id""", tuple(request_ids),
        )
    }


def snapshot(db, request_id, revision):
    return db.execute(
        HISTORY + " WHERE request_id = ? AND revision = ?",
        (request_id, revision),
    ).fetchone()


def fingerprint(row):
    """Bind the displayed payload even if lost history reuses a revision number."""
    fields = (row["id"], row["task_id"], row["sender"], row["recipient"], row["raised_at"],
              row["reason"], row["links"], saved_tags(row), row["fyi_priority"])
    return sha256(json.dumps(fields).encode()).hexdigest()


def intact_history(db, number, revision, sender):
    """Every surviving edit audit needs its own corresponding snapshot."""
    versions = db.execute(
        "SELECT revision, superseded_at FROM attention_fyi_revisions WHERE request_id = ? ORDER BY revision",
        (number,),
    ).fetchall()
    if len(versions) != revision or any(row[0] != i for i, row in enumerate(versions)):
        return False
    if not tasks_storage.has_table(db, "audit_events"):
        return revision == 0
    witnesses = Counter(row[1] for row in versions)
    for actor, at in db.execute(
        "SELECT actor, at FROM audit_events WHERE operation = 'edit-fyi' AND record_id = ?",
        (str(number),),
    ):
        if actor != sender or not witnesses[at]:
            return False
        witnesses[at] -= 1
    return True


# Handled FYIs use the request's private JSON payload. The receipt has the
# same retention and import lifecycle as the FYI, never an answer or event.
def suggestion(row):
    if row["intent"] == "fyi" and row["handled_at"] and row["question"]:
        return json.loads(row["question"]).get("fyi_suggestion")
    return None


def owner_suggestions(db, task, owner):
    rows = db.execute(f"""
        SELECT question FROM attention_requests
        WHERE task_id = ? AND sender = ? AND intent = 'fyi' AND handled_at IS NOT NULL
          AND question IS NOT NULL AND {tasks_storage.json_value('question', 'fyi_suggestion.ready_event_id')} IS NOT NULL
        ORDER BY CAST({tasks_storage.json_value('question', 'fyi_suggestion.ready_event_id')} AS BIGINT) DESC
        LIMIT 10
    """, (task, owner))
    return [value for row in rows if (value := json.loads(row[0])["fyi_suggestion"])["owner"] == owner]
