"""Read the ticket-visible Question and Decision list for a signed viewer."""

import tasks_storage
import json

import tasks_activity_deletions as activity_deletions
import tasks_profiles as profiles
from tasks_queries import ATTENTION_FROM, TASK_REFERENCE, TICKET_ASK_VISIBLE


KINDS = ("question", "decision")


def listing(board, *, project, kind, request_id, before, limit, count, open_recipient=None):
    scope, scope_args = board.project_visibility("tasks.project_prefix", active_only=open_recipient is not None)
    blocked_scope, blocked_args = board.project_visibility("blocked.project_prefix")
    current, current_args = board.current_visible_tasks()
    request_visible = activity_deletions.visible_sql(board.db, "original.id")
    answer_visible = activity_deletions.visible_sql(board.db, "answer.id")
    conditions = []
    filters = []
    if open_recipient is not None:
        conditions.append("recipient = ? AND state = 'open'")
        filters.append(open_recipient)
    if kind is not None:
        conditions.append("kind = ?")
        filters.append(kind)
    if request_id is not None:
        conditions.append("id = ?")
        filters.append(request_id)
    if before is not None:
        conditions.append("(at, kind, id) < (?, ?, ?)")
        filters.extend(before)
    where = "WHERE " + " AND ".join(conditions) if conditions else ""
    count_column = ", COUNT(*) OVER () AS remaining_count" if count else ""
    rows = board.db.execute(f"""
        WITH current AS ({current}), asks AS (
            SELECT attention_requests.id, 'question' AS kind, {TASK_REFERENCE} AS ticket,
                   tasks.title AS ticket_title, attention_requests.reason AS question,
                   attention_requests.sender, attention_requests.recipient,
                   SUBSTR(attention_requests.raised_at, 1, 19) || 'Z' AS at,
                   CASE WHEN attention_requests.handled_at IS NULL THEN 'open' ELSE 'answered' END AS state
            {ATTENTION_FROM}
            WHERE (? IS NULL OR tasks.project_prefix = ?) AND {scope}
              AND (blocked.id IS NULL OR ({blocked_scope}))
              AND {TICKET_ASK_VISIBLE}
              AND NOT (attention_requests.sender = 'Taskboard'
                  AND COALESCE(SUBSTR(attention_requests.request_key, 1, 8), '') = 'rollout-')
            UNION ALL
            SELECT original.id, 'decision', {TASK_REFERENCE}, tasks.title, original.note,
                   original.actor, original.waiting_on, SUBSTR(original.at, 1, 19) || 'Z',
                   CASE
                       WHEN current.event_id = original.id AND current.state = 'human_review' THEN 'open'
                       WHEN EXISTS (
                           SELECT 1 FROM events AS answer
                           WHERE answer.task_id = original.task_id AND answer.action = 'decide'
                             AND answer.id > original.id
                             AND {tasks_storage.json_value('answer.context', 'request_event_id')} = original.id
                             AND (answer.actor = original.waiting_on
                                  OR {tasks_storage.json_value('answer.context', 'routed_to')} = original.waiting_on)
                             AND {answer_visible}
                       ) THEN 'answered'
                       ELSE 'closed'
                   END
            FROM tasks JOIN events AS original ON original.task_id = tasks.id
            LEFT JOIN current ON current.id = tasks.id
            WHERE (? IS NULL OR tasks.project_prefix = ?) AND {scope}
              AND original.action IN ('assign-human', 'redirect-decision')
              AND original.waiting_on <> '' AND {request_visible}
        )
        SELECT asks.*{count_column} FROM asks {where}
        ORDER BY at DESC, kind DESC, id DESC LIMIT ?
    """, (*current_args, project, project, *scope_args, *blocked_args, board.principal,
           project, project, *scope_args, *filters, limit + 1)).fetchall()

    selected = rows[:limit]
    people = profiles.visible_by_keys(board.db, {
        row[field] for row in selected for field in ("sender", "recipient")
    }, board.base)
    items = [{
        **{key: row[key] for key in ("id", "kind", "ticket", "ticket_title", "question",
                                     "sender", "recipient", "at", "state")},
        "sender_profile": people.get(row["sender"]),
        "recipient_profile": people.get(row["recipient"]),
    } for row in selected]
    cursor = json.dumps([selected[-1][field] for field in ("at", "kind", "id")]) if len(rows) > limit else None
    result = {"items": items, "next_cursor": cursor}
    if count:
        result["remaining_count"] = rows[0]["remaining_count"] if rows else 0
    return result
