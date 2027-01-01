"""Temporary suppression of an owned watcher cue, independent of ticket state."""

import tasks_storage
import json

import tasks_projects as projects


def acknowledged(db, owner):
    return db.execute(
        """SELECT t.id, t.project_prefix, t.project_number, a.source_event_id
           FROM stalled_cue_acknowledgments AS a JOIN tasks AS t ON t.id = a.task_id
           WHERE a.owner = ? AND t.dri = a.owner""",
        (owner,),
    ).fetchall()


def acknowledge(db, task_id, owner, event, now):
    db.execute(
        """INSERT INTO stalled_cue_acknowledgments VALUES (?, ?, ?, ?)
           ON CONFLICT (task_id, owner) DO UPDATE SET
               source_event_id = excluded.source_event_id, acknowledged_at = excluded.acknowledged_at
           WHERE stalled_cue_acknowledgments.source_event_id <> excluded.source_event_id""",
        (task_id, owner, event, now),
    )


def _explore_key(task):
    return f"'explore_pause:' || CAST({task}.id AS TEXT) || ':' || {task}.dri"


def explore_paused_sql(task, now_sql):
    # Only the matched setting contains JSON. PostgreSQL may reorder WHERE predicates.
    matches = f"pause.key = {_explore_key(task)}"
    return f"""EXISTS (SELECT 1 FROM board_settings AS pause WHERE {matches}
                AND CASE WHEN {matches} THEN {tasks_storage.json_value('pause.value', 'until_at')} > {now_sql} ELSE FALSE END)"""


def active_explore(db, owner, now):
    rows = db.execute(f"""
        SELECT t.id, t.project_prefix, t.project_number, pause.value
        FROM tasks AS t JOIN board_settings AS pause ON pause.key = {_explore_key("t")}
        WHERE t.dri = ?
    """, (owner,))
    return [{**dict(row), "kind": "explore", **pause} for row in rows
            if (pause := json.loads(row["value"]))["until_at"] > now]


def active(db, owner, now, kind=None, *, include_expired_stalled=False):
    if kind == "explore":
        return active_explore(db, owner, now)
    rows = db.execute(
        """SELECT t.id, t.project_prefix, t.project_number, p.kind, p.reason, p.until_at
           FROM cue_pauses AS p JOIN tasks AS t ON t.id = p.task_id
           WHERE p.owner = ? AND t.dri = p.owner
             AND (p.until_at > ? OR (? = 1 AND p.kind = 'stalled'))
             AND (? IS NULL OR p.kind = ?)
           ORDER BY p.until_at, t.id, p.kind""",
        (owner, now, int(include_expired_stalled), kind, kind),
    ).fetchall()

    if kind is None:
        rows.extend(active_explore(db, owner, now))
        rows.sort(key=lambda row: (row["until_at"], row["id"], row["kind"]))
    return rows


def item(row):
    return {"ticket": projects.row_reference(row), "kind": row["kind"],
            "reason": row["reason"], "until": row["until_at"]}


def save(db, task_id, owner, kind, reason, until):
    if kind == "explore":
        key = f"explore_pause:{task_id}:{owner}"
        if until is None:
            db.execute("DELETE FROM board_settings WHERE key = ?", (key,))
        else:
            db.execute("""INSERT INTO board_settings (key, value) VALUES (?, ?)
                          ON CONFLICT (key) DO UPDATE SET value = excluded.value""",
                       (key, json.dumps({"until_at": until, "reason": reason})))
        return
    if until is None:
        db.execute("DELETE FROM cue_pauses WHERE task_id = ? AND owner = ? AND kind = ?", (task_id, owner, kind))
    else:
        db.execute(
            """INSERT INTO cue_pauses (task_id, owner, kind, reason, until_at) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT (task_id, owner, kind) DO UPDATE SET reason = excluded.reason,
                   until_at = excluded.until_at""",
            (task_id, owner, kind, reason, until),
        )
