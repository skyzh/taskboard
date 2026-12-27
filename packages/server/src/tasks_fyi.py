"""Private snapshots of the prior text and evidence for an edited FYI."""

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
