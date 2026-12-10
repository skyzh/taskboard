"""Human-owned, project-scoped agent identities and watcher leases."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from tasks_storage import table_columns


LOCAL_PROMPT = "local_prompt"
TASKBOARD = "taskboard"
QUESTION_MODES = (LOCAL_PROMPT, TASKBOARD)
QUESTION_COLUMN = "human_questions TEXT NOT NULL DEFAULT 'local_prompt' CHECK (human_questions IN ('local_prompt', 'taskboard'))"


SCHEMA = (
    f"""
    CREATE TABLE IF NOT EXISTS local_dris (
        actor TEXT PRIMARY KEY REFERENCES board_principals (ledger_key),
        owner TEXT NOT NULL REFERENCES board_principals (ledger_key),
        project TEXT NOT NULL REFERENCES projects (prefix),
        name TEXT NOT NULL,
        {QUESTION_COLUMN},
        UNIQUE (owner, project, name)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS local_dri_watchers (
        actor TEXT PRIMARY KEY REFERENCES local_dris (actor),
        watcher TEXT NOT NULL,
        requester TEXT NOT NULL REFERENCES board_principals (ledger_key),
        expires_at TEXT NOT NULL
    )
    """,
)
LEASE = timedelta(minutes=6)
WATCHER_REQUIRED = "local_dri_watcher_required"
QUESTION_REQUIRED = "Use the local question prompt for a Local DRI's human questions."
DELIVERY_ACTION = "local-dri-delivery"


def ensure_schema(db):
    for statement in SCHEMA:
        db.execute(statement)
    if "human_questions" not in table_columns(db, "local_dris"):
        db.execute(f"ALTER TABLE local_dris ADD COLUMN {QUESTION_COLUMN}")


def now():
    return datetime.now(timezone.utc)


def register(db, owner, server, project, name, human_questions=LOCAL_PROMPT):
    existing = db.execute(
        "SELECT actor FROM local_dris WHERE owner = ? AND project = ? AND name = ?", (owner, project, name),
    ).fetchone()
    if existing is not None:
        return existing["actor"]
    subject = str(uuid4())
    actor = f"local-dri:{subject}"
    db.execute(
        "INSERT INTO board_principals (ledger_key, server_id, kind, subject, name) VALUES (?, ?, 'agent', ?, ?)",
        (actor, server, subject, name),
    )
    db.execute(
        "INSERT INTO local_dris (actor, owner, project, name, human_questions) VALUES (?, ?, ?, ?, ?)",
        (actor, owner, project, name, human_questions),
    )
    return actor


def set_human_questions(db, actor, owner, mode):
    return db.execute(
        "UPDATE local_dris SET human_questions = ? WHERE actor = ? AND owner = ?", (mode, actor, owner),
    ).rowcount > 0


def registration(db, actor):
    if not isinstance(actor, str) or not actor.startswith("local-dri:"):
        return None
    return db.execute("SELECT * FROM local_dris WHERE actor = ?", (actor,)).fetchone()


def ready(db, actor, project, *, requester=None):
    return db.execute(
        """
        SELECT 1 FROM local_dri_watchers AS watcher JOIN local_dris AS local ON local.actor = watcher.actor
        WHERE watcher.actor = ? AND local.project = ? AND watcher.expires_at > ?
          AND (? IS NULL OR watcher.requester = ?)
        """, (actor, project, now().isoformat(), requester, requester),
    ).fetchone() is not None


def ready_pairs(db, pairs):
    if not pairs:
        return set()
    pairs = sorted(pairs)
    values = ", ".join("(?, ?)" for _ in pairs)
    bindings = tuple(value for pair in pairs for value in pair)
    return {
        (row["actor"], row["project"])
        for row in db.execute(
            f"""
            WITH selected(actor, project) AS (VALUES {values})
            SELECT watcher.actor, local.project
            FROM selected
            JOIN local_dris AS local ON local.actor = selected.actor AND local.project = selected.project
            JOIN local_dri_watchers AS watcher ON watcher.actor = local.actor
            WHERE watcher.expires_at > ?
            """, (*bindings, now().isoformat()),
        )
    }


def owned(db, owner, *, project=None):
    project_clause = "AND local.project = ?" if project is not None else ""
    parameters = (owner, project) if project is not None else (owner,)
    rows = db.execute(
        f"""
        SELECT local.actor AS id, local.project, local.name, local.human_questions, watcher.expires_at
        FROM local_dris AS local LEFT JOIN local_dri_watchers AS watcher ON watcher.actor = local.actor
        WHERE local.owner = ? {project_clause} ORDER BY local.project, local.name, local.actor
        """, parameters,
    ).fetchall()
    instant = now().isoformat()
    return [
        {"id": row["id"], "name": row["name"], "project": row["project"],
         "human_questions": row["human_questions"], "watcher_ready": bool(row["expires_at"] and row["expires_at"] > instant)}
        for row in rows
    ]


def delivery_registrations(db, project, server, *, actor=None, before=None, limit=20):
    rows = db.execute("""
        SELECT local.actor AS id, local.name
        FROM local_dris AS local
        JOIN board_principals AS profile ON profile.ledger_key = local.actor
        WHERE local.project = ? AND profile.server_id = ? AND profile.kind = 'agent'
          AND local.actor = COALESCE(?, local.actor) AND local.actor > ?
          AND NOT EXISTS (SELECT 1 FROM project_dri_removals AS removal
                          WHERE removal.project = local.project AND removal.principal = local.actor)
          AND (NOT EXISTS (SELECT 1 FROM project_ring1 WHERE project = local.project)
               OR EXISTS (SELECT 1 FROM project_ring1_members AS membership
                          WHERE membership.project = local.project AND membership.principal = local.actor))
        ORDER BY local.actor LIMIT ?
    """, (project, server, actor, before or "", limit + 1)).fetchall()
    return {
        "items": [dict(row) for row in rows[:limit]],
        "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None,
    }


def mark_watcher(db, actor, watcher, requester):
    if requester is not None:
        db.execute(
            """
            INSERT INTO local_dri_watchers (actor, watcher, requester, expires_at) VALUES (?, ?, ?, ?)
            ON CONFLICT (actor) DO UPDATE SET watcher = excluded.watcher, requester = excluded.requester,
                expires_at = excluded.expires_at
            """, (actor, watcher, requester, (now() + LEASE).isoformat()),
        )
    else:
        db.execute("DELETE FROM local_dri_watchers WHERE actor = ? AND watcher = ?", (actor, watcher))
