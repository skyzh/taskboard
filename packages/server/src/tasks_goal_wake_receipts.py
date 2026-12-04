"""Durable delivery attempts for exact goal occurrences, independent of goal outcomes."""

import json

import tasks_goal_intervals as intervals
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage


SCHEMA = """
    CREATE TABLE IF NOT EXISTS goal_wake_receipts (
        recipient TEXT NOT NULL REFERENCES board_principals (ledger_key),
        occurrence_key TEXT NOT NULL,
        task_id BIGINT NOT NULL REFERENCES tasks (id),
        acceptance TEXT NOT NULL CHECK (acceptance IN ('pending', 'accepted', 'unknown', 'unsendable')),
        attempts INTEGER NOT NULL,
        first_attempt DOUBLE PRECISION NOT NULL,
        retry_at DOUBLE PRECISION NOT NULL,
        renewed INTEGER NOT NULL CHECK (renewed IN (0, 1)),
        observed_at TEXT NOT NULL,
        interval_disposition TEXT CHECK (interval_disposition IN ('expired', 'interrupted')),
        PRIMARY KEY (recipient, occurrence_key)
    )
"""


def ensure_schema(db):
    db.execute(SCHEMA)
    if "interval_disposition" not in tasks_storage.table_columns(db, "goal_wake_receipts"):
        if_not_exists = "IF NOT EXISTS " if isinstance(db, tasks_storage.Postgres) else ""
        db.execute(f"""
            ALTER TABLE goal_wake_receipts ADD COLUMN {if_not_exists}interval_disposition TEXT
            CHECK (interval_disposition IN ('expired', 'interrupted'))
        """)


def preserve_interval_history(db, owner, task_id, ticket, previous, replacement, now):
    current = intervals.current_slot(previous, now) if previous is not None else None
    if current is None:
        return
    next_current = intervals.current_slot(replacement, now) if replacement is not None else None
    current_key = intervals.occurrence_key(ticket, current)
    interrupted_key = current_key if next_current != current else ""
    # The outgoing clock proves that older slots elapsed. A slot still open
    # when it is withdrawn must not become Missed when the new clock advances.
    db.execute("""
        UPDATE goal_wake_receipts
        SET interval_disposition = CASE WHEN occurrence_key < ? THEN 'expired' ELSE 'interrupted' END
        WHERE recipient = ? AND task_id = ? AND occurrence_key LIKE ?
          AND interval_disposition IS NULL AND (occurrence_key < ? OR occurrence_key = ?)
    """, (current_key, owner, task_id, intervals.occurrence_pattern(ticket), current_key, interrupted_key))


def receipt(db, owner, occurrence_key):
    return db.execute(
        "SELECT * FROM goal_wake_receipts WHERE recipient = ? AND occurrence_key = ?",
        (owner, occurrence_key),
    ).fetchone()


def record(db, owner, key, task_id, *, acceptance, attempts, first_attempt, retry_at, renewed, observed_at):
    with tasks_storage.write(db):
        record_in_transaction(db, owner, key, task_id, acceptance=acceptance, attempts=attempts,
                              first_attempt=first_attempt, retry_at=retry_at, renewed=renewed, observed_at=observed_at)


def record_in_transaction(db, owner, key, task_id, *, acceptance, attempts, first_attempt, retry_at, renewed, observed_at):
    db.execute("""
        INSERT INTO goal_wake_receipts (recipient, occurrence_key, task_id, acceptance,
            attempts, first_attempt, retry_at, renewed, observed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (recipient, occurrence_key) DO UPDATE SET
            acceptance = excluded.acceptance, attempts = excluded.attempts, first_attempt = excluded.first_attempt,
            retry_at = excluded.retry_at, renewed = excluded.renewed, observed_at = excluded.observed_at
        """, (owner, key, task_id, acceptance, attempts, first_attempt, retry_at, int(renewed), observed_at))


def restore(db, owner, key, previous):
    if previous is None:
        with tasks_storage.write(db):
            db.execute(
                "DELETE FROM goal_wake_receipts WHERE recipient = ? AND occurrence_key = ?", (owner, key),
            )
        return
    fields = ("acceptance", "attempts", "first_attempt", "retry_at", "renewed", "observed_at")
    record(db, owner, key, previous["task_id"], **{field: previous[field] for field in fields})


def outcome_key_matches(context, key):
    return f"""(json_extract({context}, '$.goal_occurrence') = {key}
        OR (json_extract({context}, '$.goal_run.stage') = 'complete'
            AND json_extract({context}, '$.goal_run.key') = {key}))"""


def latest_signed_outcome(db, project, recipient):
    if not tasks_storage.has_table(db, "goal_wake_receipts"):
        return None
    row = db.execute(
        f"""SELECT outcome.id AS event_id, outcome.at, tasks.id, tasks.project_prefix, tasks.project_number
           FROM goal_wake_receipts AS receipt
           JOIN tasks ON tasks.id = receipt.task_id
           JOIN events AS outcome ON outcome.task_id = receipt.task_id AND outcome.actor = receipt.recipient
               AND outcome.action = 'log' AND {outcome_key_matches("outcome.context", "receipt.occurrence_key")}
           WHERE tasks.project_prefix = ? AND receipt.recipient = ? AND receipt.attempts > 0
           ORDER BY outcome.id DESC LIMIT 1""", (project, recipient),
    ).fetchone()
    if row is None:
        return None
    return {"event_id": row["event_id"], "at": row["at"], "ticket": projects.row_reference(row)}


def _cursor(row):
    return json.dumps([row["observed_at"], row["occurrence_key"], row["recipient"]], separators=(",", ":"))


def listing(db, project, recipient, *, before, limit, principal, attempted_only=False, include_cursors=False):
    visibility, visible_args = ring1.visibility(db, "tasks.project_prefix", principal)
    filters, bindings = [visibility], list(visible_args)
    if project is not None:
        filters.append("tasks.project_prefix = ?")
        bindings.append(project)
    if recipient is not None:
        filters.append("receipts.recipient = ?")
        bindings.append(recipient)
    if attempted_only:
        filters.append("receipts.attempts > 0")
    if before is not None:
        try:
            cursor = json.loads(before)
            if not isinstance(cursor, list) or len(cursor) != 3 or not all(isinstance(field, str) for field in cursor):
                raise ValueError
        except ValueError:
            raise ValueError("Use the cursor returned by goal wake activity.") from None
        filters.append("(receipts.observed_at, receipts.occurrence_key, receipts.recipient) < (?, ?, ?)")
        bindings.extend(cursor)
    if not tasks_storage.has_table(db, "goal_wake_receipts"):
        return {"items": [], "next_cursor": None}
    # Resolve the signed event only after limiting the visible receipt page.
    rows = db.execute(
        f"""
        WITH page AS MATERIALIZED (
            SELECT receipts.*, tasks.id, tasks.project_prefix, tasks.project_number, principals.name
            FROM goal_wake_receipts AS receipts
            JOIN tasks ON tasks.id = receipts.task_id
            JOIN board_principals AS principals ON principals.ledger_key = receipts.recipient
            WHERE {' AND '.join(filters)}
            ORDER BY receipts.observed_at DESC, receipts.occurrence_key DESC, receipts.recipient DESC LIMIT ?
        )
        SELECT page.*, outcomes.id AS outcome_id, outcomes.at AS outcome_at
        FROM page
        LEFT JOIN events AS outcomes ON outcomes.id = (
            SELECT id FROM events
            WHERE task_id = page.task_id AND actor = page.recipient AND action = 'log'
                AND {outcome_key_matches("context", "page.occurrence_key")}
            ORDER BY id LIMIT 1
        )
        ORDER BY page.observed_at DESC, page.occurrence_key DESC, page.recipient DESC
        """, (*bindings, limit + 1),
    ).fetchall()
    cursor = None
    if len(rows) > limit:
        cursor = _cursor(rows[limit - 1])
    return {
        "items": [{
            "id": f"{row['occurrence_key']}:{row['recipient']}",
            "kind": "wake", "recipient": row["name"],
            **({"carrier": "raft_app"} if row["attempts"] > 0 else {}),
            "task_id": row["task_id"], "task": projects.row_reference(row),
            "source_at": row["observed_at"], "acceptance": row["acceptance"], "acceptance_at": row["observed_at"],
            "reason": "goal_review" if row["occurrence_key"].startswith(("review:", "final-review:")) else "goal_explore",
            **({"cursor": _cursor(row)} if include_cursors else {}),
            **({"goal_outcome": {"id": row["outcome_id"], "at": row["outcome_at"]}}
               if row["outcome_id"] is not None else {}),
        } for row in rows[:limit]],
        "next_cursor": cursor,
    }
