"""One receipt check for imported reviews, independent of current project visibility."""

import tasks_storage
from tasks_core import event_time_sql


NATIVE = "native.key NOT LIKE 'recurring-review:R-%'"


def completion(alias):
    return f"""({alias}.action = 'park' AND {alias}.state = 'parked' AND NOT {alias}.backfill AND {alias}.actor <> ''
      AND {tasks_storage.json_kind(f'{alias}.context', 'recurring_review_completed')} IN ('true', 'boolean')
      AND CAST({tasks_storage.json_value(f'{alias}.context', 'recurring_review_completed')} AS TEXT) IN ('1', 'true')
      AND {tasks_storage.json_value(f'{alias}.context', 'recurring')} = 'R-' || mapping.definition_id
      AND {tasks_storage.json_value(f'{alias}.context', 'due_at')} = run.due_at)"""


def instant(column):
    return event_time_sql(column, trim_fractional_zeros=True)


# Correlate by the stored completion, never by the current project of a movable ticket.
RECEIPT = f"""
    SELECT 1 FROM goal_recurring_review_imports AS mapping
    JOIN recurring_review_runs AS run ON run.definition_id = mapping.definition_id
    JOIN events AS event ON event.id = run.completed_event_id
    JOIN events AS ready ON ready.id = run.ready_event_id AND ready.task_id = event.task_id
    JOIN tasks AS source ON source.id = event.task_id
    WHERE mapping.goal_id = native.goal_id AND run.completed_event_id = native.completed_event_id
      AND native.key = 'recurring-review:R-' || mapping.definition_id || ':' || run.due_at
      AND native.due_at = run.due_at AND native.completed_at = event.at
      AND native.action = 'review' AND native.schedule_id IS NULL AND native.includes_advance = 0
      AND native.start_before IS NULL AND native.delivered_at IS NULL AND native.delivered_event_id IS NULL
      AND native.started_at IS NULL AND native.started_event_id IS NULL
      AND native.missed_at IS NULL AND native.missed_event_id IS NULL
      AND native.decision_task_id IS NULL AND native.decision_requested_event_id IS NULL
      AND native.decision_answered_event_id IS NULL
      AND {instant("ready.at")} BETWEEN {instant("run.due_at")} AND {instant("event.at")}
      AND ready.id < event.id AND ready.action IN ('add', 'unpark') AND ready.state = 'ready' AND NOT ready.backfill
      AND {tasks_storage.json_value('ready.context', 'recurring')} = 'R-' || mapping.definition_id
      AND {tasks_storage.json_value('ready.context', 'due_at')} = run.due_at
      AND {completion("event")}
      AND NOT EXISTS (
          SELECT 1 FROM events AS competing
          WHERE competing.task_id = event.task_id AND competing.id <> event.id AND {completion("competing")}
      )
      AND NOT EXISTS (
          SELECT 1 FROM goal_outcome_runs AS other WHERE other.completed_event_id = native.completed_event_id
            AND (other.goal_id <> native.goal_id OR other.key <> native.key)
      )
"""
