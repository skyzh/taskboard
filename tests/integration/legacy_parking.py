"""Seed a saved dependency review from before ordinary Park became time-only."""

import json

import tasks_core
import tasks_projects


def seed_legacy_park(db, ticket, source, note, criteria, **extra_context):
    task = tasks_core.get_task(db, tasks_projects.resolve(db, ticket))
    source_id = tasks_projects.resolve(db, source)
    readiness = {
        "source_id": source_id, "source_key": tasks_projects.row_reference(tasks_core.get_task(db, source_id)),
        "criteria": criteria, "after_event": db.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0],
    }
    return tasks_core.record(
        db, task["id"], "park", task["dri"], "parked", note, None,
        json.loads(task["current_links"]), {"readiness": readiness, **extra_context},
    )
