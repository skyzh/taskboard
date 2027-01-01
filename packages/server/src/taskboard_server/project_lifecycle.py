"""Project archive eligibility and history inside a board transaction."""

import tasks_storage
import json

import tasks_audit as audit
import tasks_core as ledger
import tasks_projects as projects
from tasks_queries import TEAM_ASK_PROJECT


def archive_blockers(db, project):
    blockers = []

    def add(kind, message, count, href=None):
        if count:
            blocker = {"kind": kind, "message": message, "count": count}
            if href is not None:
                blocker["href"] = href
            blockers.append(blocker)

    default = projects.default_project(db)
    add("default_project", "The default project must stay active.", int(project == default))

    work, peer_requests = db.execute(
        f"""WITH current AS ({ledger.current_tasks_sql(db)})
        SELECT COUNT(*) - COUNT(peer.task_id), COUNT(peer.task_id)
        FROM current LEFT JOIN peer_asks AS peer ON peer.task_id = current.id
        WHERE current.project_prefix = ? AND current.state <> 'done' AND NOT (
            current.state = 'parked'
            AND {tasks_storage.json_value('current.context', 'defer_until')} IS NULL
            AND {tasks_storage.json_value('current.context', 'review_after')} IS NULL
            AND {tasks_storage.json_value('current.context', 'readiness')} IS NULL
            AND EXISTS (
                SELECT 1 FROM recurring_review_tickets AS review
                JOIN recurring_definitions AS definition ON definition.id = review.definition_id
                WHERE review.task_id = current.id AND definition.state = 'paused'
                  AND NOT EXISTS (
                      SELECT 1 FROM recurring_review_runs AS run WHERE run.definition_id = review.definition_id
                      AND run.completed_event_id IS NULL
                      AND run.ready_event_id = (SELECT MAX(saved.ready_event_id)
                          FROM recurring_review_runs AS saved WHERE saved.definition_id = review.definition_id)
                  )
            )
        )""", (project,),
    ).fetchone()
    goals = db.execute(
        "SELECT COUNT(*) FROM goal_outcomes WHERE project = ? AND state = 'open' AND legacy_task_id IS NULL",
        (project,),
    ).fetchone()[0]
    add("unfinished_work", "Finish the project's open work.", work + goals,
        f"/tasks?project={project}&unfinished=true#queue-heading")

    asks = db.execute(
        f"""SELECT COUNT(*) FROM attention_requests AS ask JOIN tasks ON tasks.id = ask.task_id
        WHERE tasks.project_prefix = ? AND ask.handled_at IS NULL AND ask.canceled_at IS NULL
          AND (ask.recipient <> '' OR COALESCE({tasks_storage.json_value('ask.question', TEAM_ASK_PROJECT)}, tasks.project_prefix)
               = tasks.project_prefix)
          AND COALESCE(ask.intent, 'ask') <> 'fyi'""", (project,),
    ).fetchone()[0]
    workers = db.execute(
        """SELECT COUNT(*) FROM worker_runs AS run JOIN tasks ON tasks.id = run.task_id
        WHERE tasks.project_prefix = ? AND run.status IN ('planned', 'running', 'reported')
          AND NOT EXISTS (SELECT 1 FROM peer_asks WHERE peer_asks.review_run_id = run.id)""", (project,),
    ).fetchone()[0]
    add("open_requests", "Resolve the project's open requests.", asks + peer_requests + workers,
        f"/inbox?project={project}&type=question")

    schedules = db.execute(
        """SELECT COUNT(*) FROM (
            SELECT 1 FROM recurring_definitions AS definition
            LEFT JOIN project_maintenance AS maintenance ON maintenance.definition_id = definition.id
            LEFT JOIN local_dris AS local ON local.actor = definition.owner
            WHERE COALESCE(maintenance.project, definition.project_prefix, local.project, ?) = ?
              AND definition.state = 'active'
            UNION ALL
            SELECT 1 FROM goal_outcome_schedules AS schedule
            JOIN goal_outcomes AS goal ON goal.goal_id = schedule.goal_id
            WHERE goal.project = ? AND schedule.state = 'active'
        ) AS enabled""", (default, project, project),
    ).fetchone()[0]
    add("enabled_schedules", "Pause or cancel the project's enabled schedules.", schedules,
        f"/schedules?project={project}")

    cues = db.execute(
        f"""SELECT COUNT(*) FROM (
            SELECT event.task_id FROM notification_log AS notice
            JOIN events AS event ON event.id = notice.source_event_id JOIN tasks ON tasks.id = event.task_id
            WHERE tasks.project_prefix = ? AND notice.pending = 1
            UNION
            SELECT event.task_id FROM wake_log AS wake
            JOIN events AS event ON event.id = wake.source_event_id JOIN tasks ON tasks.id = event.task_id
            WHERE tasks.project_prefix = ? AND wake.acceptance = 'pending' AND wake.delivery IS NULL
            UNION
            SELECT wake.task_id FROM goal_wake_receipts AS wake JOIN tasks ON tasks.id = wake.task_id
            WHERE tasks.project_prefix = ? AND wake.acceptance = 'pending'
            UNION
            SELECT event.task_id FROM wake_receipt_plans AS plan
            JOIN events AS event ON event.id = plan.source_event
            WHERE plan.project = ? AND {ledger.event_time_sql('plan.reconcile_until')} > ?
              AND EXISTS (SELECT 1 FROM wake_receipt_attempts AS attempt
                          WHERE attempt.plan_id = plan.plan_id AND attempt.acceptance IS NULL)
        ) AS pending""", (project, project, project, project, ledger.timestamp().removesuffix("Z")),
    ).fetchone()[0]
    add("outstanding_cues", "Resolve pending delivery for this project's work.", cues, f"/inbox?project={project}")
    return blockers


def change(db, project, actor, *, archive):
    previous = projects.lifecycle(db, project)
    archived = previous is not None and previous["restored_at"] is None
    if archived == archive:
        return
    at = ledger.timestamp()
    if archive:
        state = {"archived_at": at, "restored_at": None, "restored_after_event": None}
    else:
        event = db.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
        state = {**previous, "restored_at": at, "restored_after_event": event}
    db.execute(
        "INSERT INTO board_settings VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (projects.LIFECYCLE_SETTING + project, json.dumps(state)),
    )
    audit.record(db, scope="private", actor=actor, operation="archive-project" if archive else "restore-project",
                 record_type="project", record_id=project, at=at)
    ledger.bump_revision(db, project)
