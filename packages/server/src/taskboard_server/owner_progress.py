"""Select the current owner's last progress on already scoped tickets."""

import tasks_activity_deletions as deletions
import tasks_core as ledger
import tasks_knowledge as knowledge


def event_sql(db, task):
    return _latest(task, ledger.has_event_context(db), "TRUE")


def _latest(task, has_context, visibility):
    context = "events.context" if has_context else "'{}'"
    return f"""
        SELECT MAX(events.id) FROM events
        WHERE events.task_id = {task}.id AND events.actor = {task}.dri
          AND NOT events.backfill AND ({visibility})
          AND ((events.state = 'in_progress' AND events.action IN ('start', 'update', 'resume'))
               OR (events.state IN ('in_progress', 'waiting') AND events.action = 'log'
                   AND json_extract({context}, '$.watcher_measurements') IS NULL
                   AND ({context} = '{{}}'
                        OR json_extract({context}, '$.activity_details') IS NOT NULL)))
    """


def reports(db, task_ids, principal):
    if not task_ids:
        return {}
    visible = deletions.visible_sql(db)
    has_context = ledger.has_event_context(db)

    def select(ids, condition, args=()):
        marks = ", ".join("?" for _ in ids)
        ordinary = knowledge.NON_STAGE_ACTIVITY_SQL if has_context else "TRUE"
        return db.execute(
            f"""
            SELECT tasks.id AS task_id, events.id, events.at, ({ordinary}) AS ordinary FROM tasks
            JOIN events ON events.id = ({_latest('tasks', has_context, condition)})
            WHERE tasks.id IN ({marks})
            """, (*args, *sorted(ids)),
        )

    # Only Knowledge stage events require a second record's visibility check.
    # Re-select those tickets together so a hidden event falls back to earlier evidence.
    result, staged = {}, set()
    for row in select(task_ids, visible):
        if row["ordinary"]:
            result[row["task_id"]] = {"id": row["id"], "at": row["at"]}
        else:
            staged.add(row["task_id"])
    if staged:
        scope, args = knowledge.stage_activity_scope(db, principal)
        for row in select(staged, f"{visible} AND {scope}", args):
            result[row["task_id"]] = {"id": row["id"], "at": row["at"]}
    return result


def attach(db, targets, principal):
    progress = reports(db, {number for number, _ in targets}, principal)
    for number, item in targets:
        item["reported_progress"] = progress.get(number)
