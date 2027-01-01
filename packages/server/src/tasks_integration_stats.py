"""Project-scoped counts from existing GitHub and Raft receipt records."""

from collections import defaultdict

import tasks_extensions as extensions
import tasks_github as github
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage
from tasks_core import has_event_context


def _project_scope(db, column, project, actor):
    visible, bindings = ring1.visibility(db, column, actor)
    if project:
        return f"{visible} AND {column} = ?", (*bindings, project)
    return visible, bindings


def _github_identity(row):
    if row["repository"] and row["activity_id"]:
        return row["repository"], row["activity_id"]
    if row["kind"] == "pull-merged" and row["target"]:
        try:
            key, url = github.linked_source(row["target"])
        except ValueError:
            return None
        if url.rsplit("/", 2)[-2] == "pull":
            repository, number = key.split("#")
            return repository, f"github:pull-merged:{number}"
    return None


def _github_counts(db, bounds, project, actor):
    if not has_event_context(db):
        return 0, False, {}
    scope, bindings = _project_scope(db, "tasks.project_prefix", project, actor)
    rows = db.execute(
        f"""
        WITH activity AS (
            SELECT tasks.project_prefix AS project, {tasks_storage.json_value('context', 'provider_at')} AS provider_at,
                   {tasks_storage.json_value('context', 'github_repository')} AS repository,
                   {tasks_storage.json_value('context', 'github_activity_id')} AS activity_id,
                   COALESCE({tasks_storage.json_value('context', 'github_event')}, {tasks_storage.json_value('context', 'event_kind')}) AS kind,
                   {tasks_storage.json_value('context', 'github_source')} AS target
            -- Start at the indexed log and source-event actions before looking up visible tasks.
            -- A late receipt can have a provider time outside the ledger window.
            FROM events CROSS JOIN tasks
            WHERE tasks.id = events.task_id AND (
                (action = 'log' AND (actor = ? OR actor LIKE 'watcher:%' OR actor LIKE 'external-agent:%')
                 AND {tasks_storage.json_value('context', 'extension')} = ?)
                OR (action = 'source-event' AND actor = 'GitHub' AND {tasks_storage.json_value('context', 'source_kind')} = 'github')
            ) AND {scope}
        )
        SELECT DISTINCT project, repository, activity_id, kind, target FROM activity
        WHERE kind <> 'deployed' AND SUBSTR(provider_at, 1, 19) >= ? AND SUBSTR(provider_at, 1, 19) < ?
        """, (extensions.ACTOR, extensions.EVENTS, *bindings, *bounds),
    )
    identities = set()
    pull_requests = defaultdict(lambda: {"opened": set(), "merged": set()})
    for row in rows:
        identity = _github_identity(row)
        identities.add(identity)
        if identity is None:
            continue
        kind = identity[1].rsplit(":", 1)[0]
        if kind == "github:pull-opened":
            pull_requests[row["project"]]["opened"].add(identity)
        elif kind == "github:pull-merged":
            pull_requests[row["project"]]["merged"].add(identity)
    older_records = None in identities
    identities.discard(None)
    return len(identities), older_records, pull_requests


def _pull_request_projects(db, project, actor, github_enabled, project_extensions, pull_requests, covered_projects):
    scope, bindings = _project_scope(db, "projects.prefix", project, actor)
    rows = db.execute(
        f"SELECT prefix, title FROM projects WHERE {scope} ORDER BY {tasks_storage.case_insensitive('title')}, prefix",
        bindings,
    )

    def metric(count, automatic):
        return {"count": count if count or automatic else None,
                "status": "recorded" if automatic else ("manual" if github_enabled else "unavailable")}

    result = []
    for row in rows:
        prefix = row["prefix"]
        configuration = project_extensions.get(prefix, {}).get(extensions.EVENTS)
        covered = prefix in covered_projects
        counts = pull_requests.get(prefix, {})
        result.append({
            "project": prefix, "title": row["title"],
            "opened": metric(len(counts.get("opened", ())),
                             covered or (configuration is not None and "opened" in configuration.activity)),
            "merged": metric(len(counts.get("merged", ())),
                             covered or (configuration is not None and configuration.merge is not None)),
        })
    return result


def _raft_notices(db, bounds, project, actor):
    if actor is None:
        return {"status": "sign_in", "count": None}
    if not tasks_storage.has_table(db, "notification_log"):
        return {"status": "unavailable", "count": None}
    scope, bindings = _project_scope(db, "tasks.project_prefix", project, actor)
    row = db.execute(
        f"""
        SELECT COUNT(*) AS known,
               COUNT(CASE WHEN SUBSTR(log.send_confirmed_at, 1, 19) >= ? THEN 1 END) AS period_count
        FROM notification_log AS log
        JOIN events ON events.id = log.source_event_id
        JOIN tasks ON tasks.id = events.task_id
        JOIN projects ON projects.prefix = tasks.project_prefix
        WHERE SUBSTR(log.send_confirmed_at, 1, 19) < ?
          AND (projects.prefix IN ({projects.MANAGED_BY}) OR log.recipient = ?) AND {scope}
        """, (bounds[0], bounds[1], actor, actor, actor, *bindings),
    ).fetchone()
    if not row["known"]:
        return {"status": "unavailable", "count": None}
    if project:
        managed = projects.manages(db, project, actor)
        status = "recorded" if managed else "visible"
    else:
        status = "visible"
    return {"status": status, "count": row["period_count"]}


def snapshot(db, bounds, *, project, actor, github_enabled, project_extensions, covered_projects=()):
    # Provider times are UTC. Compare whole-second prefixes so each instant on
    # a boundary, including a receipt with fractional seconds, has one window.
    bounds = tuple(at[:19] for at in bounds)
    count, older_records, pull_requests = _github_counts(db, bounds, project, actor)
    configured = (
        [project_extensions.get(project, {})] if project else project_extensions.values()
    )
    pull_request_projects = _pull_request_projects(
        db, project, actor, github_enabled, project_extensions, pull_requests, covered_projects,
    )
    automatic = (
        any(options.get(extensions.EVENTS) for options in configured)
        or any(row["project"] in covered_projects for row in pull_request_projects)
    )
    github_status = "recorded" if automatic else ("manual" if github_enabled else "disabled")
    return {
        "github": {
            "status": github_status, "count": count if count or (automatic and not older_records) else None,
            "older_records": older_records,
        },
        "github_pull_requests": pull_request_projects,
        "raft_messages": {"status": "unavailable", "count": None},
        "raft_notices": _raft_notices(db, bounds, project, actor),
    }
