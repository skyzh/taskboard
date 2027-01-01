"""Match personal watches to their eligible Activity receipts."""

import tasks_storage
from urllib.parse import urlencode

import watches


LEGACY_OCCURRENCE = f"{tasks_storage.json_value('events.context', 'goal_occurrence')}"
LEGACY_TICKET = "goal_ticket.project_prefix || '-' || COALESCE(goal_ticket.project_number, goal_ticket.id)"

GOAL_COMPLETION_SQL = f"""
    (events.action = 'log' AND (EXISTS (
        SELECT 1 FROM goal_outcome_runs AS run
        JOIN goal_outcomes AS goal ON goal.goal_id = run.goal_id
        JOIN tasks AS goal_ticket ON goal_ticket.id = goal.legacy_task_id
        WHERE run.completed_event_id = events.id AND run.completed_at IS NOT NULL AND run.missed_at IS NULL
          AND goal_ticket.id = events.task_id AND goal_ticket.project_prefix = goal.project
          AND events.id > COALESCE(goal.work_conversion_event_id, 0)
    ) OR ({LEGACY_OCCURRENCE} IS NOT NULL AND EXISTS (
        SELECT 1 FROM tasks AS goal_ticket
        JOIN task_goals AS legacy ON legacy.task_id = goal_ticket.id AND legacy.retired = 0
        LEFT JOIN goal_outcomes AS goal ON goal.legacy_task_id = goal_ticket.id
        WHERE goal_ticket.id = events.task_id AND (goal.project IS NULL OR goal.project = goal_ticket.project_prefix)
          AND events.actor = COALESCE(goal.owner, goal_ticket.dri)
          AND events.id > COALESCE(goal.work_conversion_event_id, 0)
          AND ({LEGACY_OCCURRENCE} LIKE ('review:' || {LEGACY_TICKET} || ':_%')
               OR {LEGACY_OCCURRENCE} LIKE ('explore:' || {LEGACY_TICKET} || ':_%'))
          AND NOT EXISTS (
              SELECT 1 FROM goal_outcome_runs
              WHERE goal_id = goal.goal_id AND key = {LEGACY_OCCURRENCE}
          )
    ))))
"""

TICKET_INBOX_EVENTS = f"""
    SELECT events.at, events.id, events.task_id
    FROM task_watches JOIN events ON events.task_id = task_watches.task_id
    WHERE task_watches.watcher = ? AND {watches.INBOX_EVENT_SQL}
"""

GOAL_INBOX_EVENTS = f"""
    SELECT events.at, events.id, events.task_id
    FROM goal_watches JOIN events ON events.task_id = goal_watches.task_id
    WHERE goal_watches.watcher = ? AND {watches.GOAL_INBOX_EVENT_SQL}
      AND NOT events.backfill AND {GOAL_COMPLETION_SQL}
"""


def goal_outcome_href(reference, project, event_id):
    params = urlencode({"view": "goal", "project": project, "goal-event": event_id})
    return f"#task-{reference}?{params}"
