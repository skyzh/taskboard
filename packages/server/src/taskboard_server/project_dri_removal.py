"""Preview and apply a project-scoped DRI removal inside a caller-owned transaction."""

from argparse import Namespace
from hashlib import sha256
import json

import tasks_audit as audit
import tasks_core as ledger
import tasks_peer_asks as peer_asks
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage
from taskboard_server import board_watcher_config, external_agents, project_admin, watcher_identity


def candidates(connection, project, server):
    people = {row["ledger_key"]: row for row in project_admin.registered_principals(connection, server)}
    if tasks_storage.has_table(connection, "external_agent_enrollments"):
        # Standalone enrollment profiles have a board-owned issuer rather than the Raft server ID.
        for row in connection.execute("""
            SELECT person.ledger_key, person.kind, person.name, person.username, person.subject,
                   NULL AS local_project
            FROM external_agent_enrollments AS enrollment
            JOIN board_principals AS person ON person.ledger_key = enrollment.principal
            WHERE enrollment.project = ? ORDER BY LOWER(person.name), person.ledger_key
        """, (project,)):
            people.setdefault(row["ledger_key"], row)
    people.update((row["ledger_key"], row) for row in watcher_identity.profiles(connection, project))
    return people.values()


def assignments(connection, project, principal):
    tasks = connection.execute(ledger.current_tasks_sql(connection) + """
        WHERE tasks.project_prefix = ? AND tasks.dri = ? AND events.state <> 'done'
        ORDER BY tasks.project_number
    """, (project, principal))
    affected = []
    receipts = []
    for task in tasks:
        item = {"key": projects.row_reference(task), "title": task["title"], "state": task["state"]}
        if peer_asks.find(connection, task["id"]):
            item["blocker"] = "Resolve the tracked peer request before removing its owner."
        elif ledger.task_goal_kind(connection, task["id"]):
            item["blocker"] = "Use the goal settings before removing its owner."
        elif ledger.has_live_ticket_recurrence(connection, task["id"]):
            item["blocker"] = "Cancel recurrence before removing this ticket's owner."
        affected.append(item)
        receipts.append((task["id"], task["event_id"]))
    return affected, receipts


def active_worker_runs(connection, project, principal):
    rows = connection.execute("""
        SELECT tasks.id, tasks.project_prefix, tasks.project_number, tasks.title, run.id AS run_id
        FROM worker_runs AS run JOIN tasks ON tasks.id = run.task_id
        WHERE tasks.project_prefix = ? AND run.worker = ? AND run.status IN ('planned', 'running')
        ORDER BY tasks.project_number, run.id
    """, (project, principal))
    return [{
        "key": projects.row_reference(row), "title": row["title"], "run": f"W-{row['run_id']}",
        "message": f"Finish or stop worker run W-{row['run_id']} before removing its DRI.",
    } for row in rows]


def preview(project, principal, affected, events, active_runs):
    return sha256(json.dumps([project, principal, affected, events, active_runs], separators=(",", ":")).encode()).hexdigest()


def prior_removal(connection, project, principal):
    return connection.execute(
        "SELECT preview, receipt FROM project_dri_removals WHERE project = ? AND principal = ?",
        (project, principal),
    ).fetchone()


def remove(connection, project, principal, destination, actor, affected, events, preview_key, *, project_manager=False):
    action = "unassign" if destination is None else "reassign"
    note = "Changed ticket ownership when its DRI was removed from this project."
    for number, _ in events:
        ledger.change_ownership(
            connection, Namespace(id=number, command=action, by=actor, dri=destination, note=note), [],
            context={"project_dri_removal": principal}, project_manager=project_manager,
        )

    if tasks_storage.has_table(connection, "external_agent_enrollments"):
        enrollments = connection.execute(
            "SELECT id, actions FROM external_agent_enrollments WHERE project = ? AND principal = ?",
            (project, principal),
        ).fetchall()
        for enrollment in enrollments:
            external_agents.revoke(connection, enrollment["id"])
            if (board_watcher_config.ACTIONS.issubset(enrollment["actions"].split(","))
                    and board_watcher_config.unbind(connection, principal)):
                ledger.bump_revision(connection)
    if ring1.private(connection, project):
        ring1.set_member(connection, project, principal, False)
    connection.execute(
        "DELETE FROM local_dri_watchers WHERE actor = ? AND actor IN (SELECT actor FROM local_dris WHERE project = ?)",
        (principal, project),
    )
    result = {
        "project": project, "principal": principal, "destination": destination, "assignments": affected,
        "receipt": "DRI removed from this project.",
    }
    connection.execute(
        "INSERT INTO project_dri_removals (project, principal, preview, receipt) VALUES (?, ?, ?, ?)",
        (project, principal, preview_key, json.dumps(result)),
    )
    audit.record(connection, scope="private", actor=actor,
                 operation="remove-project-dri", record_type="project-dri", record_id=f"{project}:{principal}",
                 at=ledger.timestamp())
    ledger.bump_revision(connection, project)
    return result
