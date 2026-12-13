"""Carry Goal work across the 0020 upgrade and imports of earlier snapshots."""

import json


def migrate_links(source, destination):
    """Read the previous board, using materialized links in preference to legacy settings."""
    for task_id, anchor, goal_id in source.execute("""
        SELECT link.task_id, goal.legacy_task_id, goal.goal_id
        FROM goal_outcome_work AS link JOIN goal_outcomes AS goal ON goal.goal_id = link.goal_id
        ORDER BY link.goal_id, link.task_id
    """):
        target = f"task:{anchor}" if anchor is not None else f"goal:{goal_id}"
        insert_link(destination, task_id, target)


def migrate_legacy(destination):
    # A stale ticket_ids array must never resurrect a link removed through the Goal API.
    for anchor, saved, bound in destination.execute("""
        SELECT legacy.task_id, legacy.ticket_ids, goal.goal_id
        FROM task_goals AS legacy LEFT JOIN goal_outcomes AS goal ON goal.legacy_task_id = legacy.task_id
        ORDER BY legacy.task_id
    """):
        try:
            ids = json.loads(saved)
        except (TypeError, ValueError):
            continue
        # As in the legacy inventory, keep moved tickets by ID and leave malformed
        # settings for the inventory diagnostic, without creating dangling edges.
        if not isinstance(ids, list) or any(type(i) is not int or i <= 0 for i in ids):
            continue
        if bound is not None:
            # The earlier unlink API removed the edge but left the editor selection.
            # Otherwise explicitly reselecting the same ticket looks like a no-op.
            if ids:
                sources = {row[0] for row in destination.execute("""
                    SELECT source FROM task_relationships WHERE kind = 'contributes_to' AND target = :target
                """, {"target": f"task:{anchor}"})}
                current = [i for i in dict.fromkeys(ids) if f"task:{i}" in sources]
                if current != ids:
                    destination.execute("UPDATE task_goals SET ticket_ids = :ids WHERE task_id = :anchor",
                                        {"ids": json.dumps(current), "anchor": anchor})
            continue
        for task_id in dict.fromkeys(ids):
            if task_id != anchor and destination.execute("""
                SELECT id FROM tasks WHERE id = :id AND (record_kind = 'work' OR record_kind IS NULL)
            """, {"id": task_id}).fetchone():
                insert_link(destination, task_id, f"task:{anchor}")


def insert_link(db, task_id, target):
    db.execute("""
        INSERT INTO task_relationships (source, target, kind)
        VALUES (:source, :target, 'contributes_to') ON CONFLICT DO NOTHING
    """, {"source": f"task:{task_id}", "target": target})
