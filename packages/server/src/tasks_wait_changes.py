"""Release a reviewed ticket-change wait on new, attributable Activity."""

import json

import tasks_projects as projects
import tasks_ring1 as ring1

PREFIX = "ticket-change-wait:"
CHANGES = {
    "start", "update", "done", "close", "reopen", "resume", "transfer",
    "assign-human", "redirect-decision", "decide",
    "log", "source-event",
}


def latest_event(db, ticket):
    return db.execute("SELECT COALESCE(MAX(id), 0) FROM events WHERE task_id = ? AND NOT backfill", (ticket,)).fetchone()[0]


def register(db, source, task, wait_event):
    db.execute("""
        INSERT INTO board_settings (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
    """, (f"{PREFIX}{source}:{task}", json.dumps(wait_event)))


def review_or_comment(db, source_id, action, context):
    if "manual_review_result" in context or "stamp_verdict" in context:
        return True
    if action != "log":
        return False
    if context.keys() <= {"transition_override", "activity_details"}:
        return True
    if run := context.get("worker_report_id"):
        return db.execute(
            "SELECT 1 FROM worker_runs WHERE id = ? AND task_id = ? AND role = 'review'", (run, source_id),
        ).fetchone() is not None
    goal = context.get("goal_run", {})
    return (context.get("wait_review") == "verdict" or context.get("done_verification") == "verdict"
            or str(context.get("goal_occurrence", "")).startswith("review:")
            or (goal.get("action") == "review" and goal.get("stage") == "complete"))


def release(db, source_id, event_id, at, action, actor, context, board_url):
    if "ticket_feedback" in context:
        return
    first = f"{PREFIX}{source_id}:"
    rows = db.execute("SELECT key, value FROM board_settings WHERE key LIKE ?", (first + "%",)).fetchall()
    if not rows:
        return

    # Preserve the original trigger for existing waits. A verdict is a structured
    # log distinct from the ordinary Activity notes accepted by both triggers.
    ordinary = (action != "log" or context.keys() <= {"transition_override", "activity_details"}
                or context.get("activity_details") or context.get("audit", {}).get("action") == "checklist-complete")
    reviewed = review_or_comment(db, source_id, action, context)
    if not (ordinary or reviewed):
        return

    import tasks_core as ledger
    import tasks_notification_log as notifications
    import tasks_profiles as profiles

    if profiles.get(db, actor) is None and action != "source-event":
        return
    source = ledger.find_task(db, source_id)
    if source is None or ledger.is_knowledge(source):
        return
    source_project = projects.row_project(source)
    for row in rows:
        number = int(row["key"].removeprefix(first))
        task = ledger.find_task(db, number)
        wait = ledger.event_context(task).get("ticket_change_wait", {}) if task is not None else {}
        if (task is None or task["state"] != "waiting" or task["event_id"] != json.loads(row["value"])
                or wait.get("source_id") != source_id):
            db.execute("DELETE FROM board_settings WHERE key = ?", (row["key"],))
            continue
        if wait.get("event") == "review-or-comment":
            # The Stamp watcher records the observation on behalf of the reviewer.
            if not reviewed or context.get("stamp_verdict", {}).get("reviewer") == task["dri"]:
                continue
        elif not ordinary:
            continue
        project = projects.row_project(task)
        if (not task["dri"] or task["dri"] == actor or source_project != wait["project"]
                or event_id <= wait["after_event"] or not ring1.visible(db, source_project, task["dri"])
                or ring1.crosses_private_boundary(db, project, source_project)):
            continue
        key = projects.row_reference(source)
        ready = ledger.record_confirmed_blocker(
            db, task, "Taskboard", f"{key} changed. Review whether this condition is met: {wait['condition']}",
            [("Ticket change", f"{board_url.rstrip('/')}/#event-{event_id}-log")],
            {"ticket_change_event": event_id, "ticket_change_wait": wait},
        )
        notifications.queue_owned_ready(db, number, ready, at)
        db.execute("DELETE FROM board_settings WHERE key = ?", (row["key"],))
        if project != source_project:
            ledger.bump_revision(db, project)
