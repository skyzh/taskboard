"""Reports Summary viewer presence and recent agent activity."""

import tasks_storage
from datetime import datetime, timedelta, timezone
from time import time

import tasks_ring1 as ring1

TTL = 45
AGENT_WINDOW = timedelta(minutes=5)


def update(db, viewer, view_id, visit, project, *, leave):
    now = int(time())
    scope = project or ""
    db.execute("DELETE FROM reports_presence WHERE expires_at <= ?", (now,))
    # Keep a departed visit until its normal expiry so an in-flight renewal cannot reopen it.
    db.execute(
        """INSERT INTO reports_presence (viewer, view_id, visit, active, project, expires_at)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT (viewer, view_id) DO UPDATE
           SET visit = excluded.visit, active = excluded.active,
               project = excluded.project, expires_at = excluded.expires_at
           WHERE reports_presence.visit < excluded.visit
              OR (reports_presence.visit = excluded.visit AND reports_presence.project = excluded.project
                  AND reports_presence.active)""",
        (viewer, view_id, visit, not leave, scope, now + TTL),
    )
    membership = ""
    if ring1.private(db, project):
        membership = """ AND EXISTS (
            SELECT 1 FROM project_ring1_members AS member
            WHERE member.project = presence.project AND member.principal = presence.viewer
        )"""
    count = db.execute(
        f"""SELECT COUNT(DISTINCT presence.viewer) FROM reports_presence AS presence
            WHERE presence.project = ? AND presence.active AND presence.expires_at > ?{membership}""",
        (scope, now),
    ).fetchone()[0]
    return {"count": count, "active_agents": active_agents(db, viewer, project, now)}


def active_agents(db, viewer, project, now):
    latest = datetime.fromtimestamp(now, timezone.utc)
    cutoff = (latest - AGENT_WINDOW).isoformat(timespec="seconds").replace("+00:00", "Z")
    through = latest.isoformat(timespec="seconds").replace("+00:00", "Z")
    visibility, args = ring1.visibility(db, "ticket.project_prefix", viewer)
    project_filter = ""
    if project is not None:
        project_filter = "AND ticket.project_prefix = ?"
        args = (*args, project)
    # Scheduled tickets and imported review results may carry a real agent's ledger key.
    return db.execute(
        f"""SELECT COUNT(DISTINCT principal.ledger_key)
            FROM events AS activity
            JOIN tasks AS ticket ON ticket.id = activity.task_id
            JOIN board_principals AS principal ON principal.ledger_key = activity.actor
            WHERE activity.at >= ? AND activity.at <= ? AND principal.kind = 'agent'
              AND NOT activity.backfill
              AND activity.action <> 'source-event'
              AND {tasks_storage.json_value('activity.context', 'recurring')} IS NULL
              AND {tasks_storage.json_value('activity.context', 'extension')} IS NULL
              AND {tasks_storage.json_value('activity.context', 'stamp_verdict')} IS NULL
              AND {tasks_storage.json_value('activity.context', 'stamp_imported_result')} IS NULL
              AND {tasks_storage.json_value('activity.context', 'demo_comparison')} IS NULL
              AND {tasks_storage.json_value('activity.context', 'watcher_measurements')} IS NULL
              AND COALESCE({tasks_storage.json_value('activity.context', 'audit.action')}, '') <> 'worker-check'
              AND {visibility} {project_filter}""",
        (cutoff, through, *args),
    ).fetchone()[0]
