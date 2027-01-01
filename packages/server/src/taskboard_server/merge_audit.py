"""Bounded, aggregate diagnostics for observed merges in a scheduled pass."""

import tasks_storage
import tasks_activity_deletions as deletions
import tasks_extensions as extensions
from tasks_github import repository
from tasks_queries import BoardQueries
import tasks_ring1 as ring1
import watches
from taskboard_server import unified_inbox

MAX_LINKS = 10
MAX_WATCHES = 16


def collect(audit, source, item, commit, project, settings):
    # Reuse links selected inside the intake transaction. One extra signals truncation.
    for task, config in settings.items():
        if len(audit) > MAX_LINKS:
            break
        rule = config.get(extensions.EVENTS)
        if rule and rule.merge is not None and rule.repository == repository(item):
            audit.append((source, item.url, commit, project, task))


def audit_observations(db, observations, board_url):
    counts = dict(links=0, intake_gaps=0, eligible=0, projection_gaps=0)
    partial = len(observations) > MAX_LINKS
    remaining = MAX_WATCHES
    if observations:
        visible = ring1.principal_column_visibility(db, "tasks.project_prefix", "task_watches.watcher")
        undeleted = deletions.visible_sql(db, "events.id")
    for source, url, commit, project, task in observations[:MAX_LINKS]:
        counts["links"] += 1
        # Project-only webhook reads deliberately leave global status unchanged.
        saved = project is not None or db.execute(
            "SELECT 1 FROM github_source_status WHERE source_id = ? AND merge_commit = ?",
            (source, commit),
        ).fetchone()
        if not commit or not saved:
            counts["intake_gaps"] += 1
            continue
        events = db.execute(f"""
            SELECT e.id FROM events e
            JOIN extension_deliveries d ON d.task_id = e.task_id
            WHERE e.task_id = ? AND d.source_id = ? AND d.observation = ?
              AND {tasks_storage.json_value('e.context', 'github_event')} = 'pull-merged'
              AND {tasks_storage.json_value('e.context', 'github_source')} = ?
              AND {tasks_storage.json_value('e.context', 'merge_commit')} = ?
            LIMIT 2
        """, (task, source, "merged:" + commit, url, commit)).fetchall()
        if len(events) != 1:
            counts["intake_gaps"] += 1
            continue
        event = events[0][0]
        # Limit raw subscriptions before evaluating scope, mode and cutoff.
        rows = db.execute(f"""
            SELECT task_watches.watcher,
                   CASE WHEN {visible} AND {watches.INBOX_EVENT_SQL}
                        AND NOT events.backfill AND {undeleted} THEN 1 ELSE 0 END
            FROM (SELECT * FROM task_watches WHERE task_id = ? ORDER BY watcher LIMIT ?) AS task_watches
            JOIN tasks ON tasks.id = task_watches.task_id
            JOIN events ON events.task_id = tasks.id
            WHERE events.id = ?
            ORDER BY task_watches.watcher
        """, (task, remaining + 1, event)).fetchall()
        if len(rows) > remaining:
            partial = True
        for owner, eligible in rows[:remaining]:
            remaining -= 1
            if eligible:
                board = BoardQueries(db, board_url, principal=owner)
                counts["eligible"] += 1
                if unified_inbox.watch_visible(board, owner, event) is None:
                    counts["projection_gaps"] += 1
    return {**counts, "partial": partial, "attention": bool(partial or counts["intake_gaps"] or counts["projection_gaps"])}
