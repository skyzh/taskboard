"""Seed a saved dependency review from before ordinary Park became time-only."""

import json

import tasks_core
import tasks_projects
import tasks_readiness


def seed_legacy_park(db, ticket, source, note, criteria, **extra_context):
    task = tasks_core.get_task(db, tasks_projects.resolve(db, ticket))
    readiness = tasks_readiness.register(db, task, source, criteria)
    return tasks_core.record(
        db, task["id"], "park", task["dri"], "parked", note, None,
        json.loads(task["current_links"]), {"readiness": readiness, **extra_context},
    )
