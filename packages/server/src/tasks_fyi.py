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
        "SELECT * FROM attention_fyi_revisions WHERE request_id = ? AND revision = ?",
        (request_id, revision),
    ).fetchone()
