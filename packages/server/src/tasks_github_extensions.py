"""Refresh project GitHub extensions and match deployments to linked PRs."""

from datetime import datetime
from itertools import groupby
import json
from pathlib import Path
from time import time_ns

from taskboard_server import watcher_config
import tasks_core as ledger
import tasks_extensions as extensions
import tasks_github_webhooks as webhooks
from tasks_github import (
    RefreshDeferred, _ReadError, _source, _time, activity_read_bound, activity_rules, ci_job_receipts, linked_projects,
    observe_metadata,
    report_source_success,
    repository,
    save_updates,
)
from tasks_github_ci_delivery import deliver_ci
from tasks_release_info import release_info
import tasks_release_proofs as proofs
import tasks_storage
from taskboard_server import watcher_identity


_BATCH_SIZE = 10
_WEBHOOK_BATCH_SIZE = 5
_SOURCE_READ_BUDGET = 30
_WEBHOOK_READ_BUDGET = 15
_COMPARISONS_PER_REFRESH = 10


def _metadata_sources(db, configured, *, limit):
    filters, args = [], []
    for project, config in configured.items():
        args.append(project)
        if config.get(extensions.STATUS):
            filters.append("tasks.project_prefix = ?")
        else:
            rule = config[extensions.EVENTS]
            target = f"https://github.com/{rule.repository}/"
            if not rule.activity:
                target += "pull/"
            filters.append("(tasks.project_prefix = ? AND SUBSTR(LOWER(sources.target), 1, ?) = ?)")
            args.extend((len(target), target))
    scope = " OR ".join(filters)
    # Keep ordinary rotation even when many owners are waiting. The combined
    # list still shares the existing source and provider request budgets.
    priority = db.execute(
        f"""SELECT sources.*
            FROM sources LEFT JOIN github_source_status AS status ON status.source_id = sources.id
            WHERE sources.kind = 'github' AND EXISTS (
                SELECT 1 FROM task_sources JOIN tasks ON tasks.id = task_sources.task_id
                JOIN events AS current_wait ON current_wait.id = (
                    SELECT MAX(id) FROM events WHERE task_id = tasks.id AND {ledger.CURRENT_STATE_EVENT}
                )
                WHERE task_sources.source_id = sources.id AND ({scope}) AND current_wait.state = 'waiting'
                  AND CAST(json_extract(current_wait.context, '$.external_wait.github_ci.source_id') AS TEXT)
                      = CAST(sources.id AS TEXT)
            )
            ORDER BY COALESCE(status.attempted_at, ''), sources.id LIMIT 2""", args,
    ).fetchall()
    routine = db.execute(
        f"""SELECT sources.*
            FROM sources LEFT JOIN github_source_status AS status ON status.source_id = sources.id
            WHERE sources.kind = 'github' AND EXISTS (
                SELECT 1 FROM task_sources JOIN tasks ON tasks.id = task_sources.task_id
                WHERE task_sources.source_id = sources.id AND ({scope})
            )
            ORDER BY COALESCE(status.attempted_at, ''), sources.id LIMIT ?""",
        (*args, limit),
    ).fetchall()
    chosen = {row["id"] for row in priority}
    return (priority + [row for row in routine if row["id"] not in chosen])[:limit]


def _unresolved(db, configured):
    from tasks_knowledge import active_sql

    filters, args = [], []
    for project, options in configured.items():
        rule = options.get(extensions.EVENTS)
        if rule and rule.merge is not None:
            prefix = f"https://github.com/{rule.repository}/pull/"
            filters.append("(tasks.project_prefix = ? AND SUBSTR(LOWER(s.target), 1, ?) = ?)")
            args.extend((project, len(prefix), prefix))
    if not filters:
        return []
    return db.execute(f"""
        SELECT s.*, g.checked_at FROM sources s
        LEFT JOIN github_source_status g ON g.source_id = s.id
        WHERE s.kind = 'github' AND g.merge_commit IS NULL AND COALESCE(g.state, '') <> 'closed'
          AND EXISTS (SELECT 1 FROM task_sources ts JOIN tasks ON tasks.id = ts.task_id
                      WHERE ts.source_id = s.id AND {active_sql(db, 'tasks.id')} AND ({" OR ".join(filters)}))
        ORDER BY COALESCE(g.checked_at, ''), s.id
    """, args).fetchall()


def _coverage(db, configured):
    rows = _unresolved(db, configured)
    now = datetime.fromisoformat(ledger.timestamp())
    # Link audits predate provider status. Older imported links may have
    # no audit, so report unknown age separately instead of assuming freshness.
    missing = [r["id"] for r in rows if not r["checked_at"]]
    linked_at = {}
    for offset in range(0, len(missing), 400):
        ids = missing[offset:offset + 400]
        linked_at.update(db.execute(f"""
            SELECT ts.source_id, MIN(e.at) FROM task_sources ts JOIN events e ON e.task_id = ts.task_id
            WHERE ts.source_id IN ({",".join("?" for _ in ids)})
              AND CAST(json_extract(e.context, '$.audit.source_id') AS TEXT) = CAST(ts.source_id AS TEXT)
            GROUP BY ts.source_id
        """, ids).fetchall())
    ages = [max(0, int((now - datetime.fromisoformat(stamp)).total_seconds()))
            for r in rows if (stamp := _time(r["checked_at"] or linked_at.get(r["id"])))]
    return {"unresolved": len(rows), "never_checked": sum(not r["checked_at"] for r in rows),
            "unknown_age": len(rows) - len(ages), "oldest_seconds": max(ages, default=None),
            "stale": sum(age >= extensions.STALE_AFTER.total_seconds() for age in ages)}


def _spare_pulls(db, configured, attempted, remaining):
    # Only after the full rotation stops do we know the cost of CI pagination.
    limit = min(_BATCH_SIZE - len(attempted), remaining)
    if limit <= 0:
        return []
    rows = [r for r in _unresolved(db, configured) if r["id"] not in attempted]
    new = [r for r in rows if not r["checked_at"]]
    open_pulls = [r for r in rows if r["checked_at"]]
    split = max(limit // 2, limit - len(open_pulls))
    first = new[:split]
    return first + open_pulls[:limit - len(first)]


def _deployment_candidates(db, project):
    return db.execute(
        """SELECT tasks.id AS task_id, sources.id AS source_id, sources.target, status.merge_commit, status.merged_at
           FROM tasks JOIN task_sources ON task_sources.task_id = tasks.id
           JOIN sources ON sources.id = task_sources.source_id
           JOIN github_source_status AS status ON status.source_id = sources.id
           WHERE tasks.project_prefix = ? AND status.merge_commit IS NOT NULL
           ORDER BY sources.id, tasks.id""", (project,),
    ).fetchall()


def _deployed(db, reader, compare, project, rule, running_release, board_url, result, require_reads):
    if rule.deployment.provider == "github":
        if require_reads is not None:
            require_reads(2)
        deployed = reader.deployed_commit(rule)
    else:
        commit, at = running_release.get("commit"), _time(running_release.get("deployed_at"))
        if not commit or not at:
            result["errors"].append({"project": project, "error": "pi_release_unverified"})
            return False
        deployed = commit, at, board_url.rstrip("/") + "/api/v1/release"
    if deployed is None:
        return True
    commit, at, url = deployed
    environment = rule.deployment.environment
    cache_key = f"github-deployment:{project}:{rule.repository}:{rule.deployment.provider}:{environment}"
    saved = db.execute("SELECT value FROM board_settings WHERE key = ?", (cache_key,)).fetchone()
    cache = json.loads(saved["value"]) if saved else {}
    matches = cache["matches"] if cache.get("commit") == commit else {}
    checked = True
    for row in _deployment_candidates(db, project):
        item = _source(row["target"])
        if repository(item) != rule.repository or row["merged_at"] > at:
            continue
        merged = row["merge_commit"]
        key = f"deploy:{rule.deployment.provider}:{environment}:{merged}"
        if extensions.already_recorded(db, row["task_id"], row["source_id"], key):
            continue
        if merged not in matches:
            included = compare(rule.repository, merged, commit)
            if included is None:
                checked = False
                continue
            matches[merged] = included
            with tasks_storage.write(db):
                db.execute(
                    "INSERT INTO board_settings VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                    (cache_key, json.dumps({"commit": commit, "matches": matches})),
                )
        if not matches[merged]:
            continue
        evidence = {
            "kind": "deployed", "at": at, "note": f"Pull request #{item.number} deployed to {environment}.",
            "links": [("Deployment evidence", url), ("GitHub pull request", item.url)],
            "context": {"merge_commit": merged, "deployed_commit": commit, "environment": environment,
                        "github_source": item.url},
        }
        with tasks_storage.write(db):
            linked = db.execute("SELECT 1 FROM task_sources WHERE task_id = ? AND source_id = ?",
                                (row["task_id"], row["source_id"])).fetchone()
            if linked and extensions.record(db, row["task_id"], row["source_id"], key, evidence, rule.deployment.actions):
                ledger.bump_revision(db)
                result["deployments"] += 1
    return checked


def _read_observations(item, reader, settings, remaining, *, read_ci, observe_conflicts, require_reads):
    rules = activity_rules(settings, item)
    issue_status = any(options.get(extensions.STATUS) for options in settings.values())
    review_comments = any("review_comment" in policies for policies in rules.values())
    bound = activity_read_bound(item, issue_status=issue_status, review_comments=review_comments) if rules else 1
    total = bound + int(read_ci)
    if total > remaining:
        return None
    if require_reads is not None:
        require_reads(total)
    read_started_ns = None

    def read_metadata(source):
        nonlocal read_started_ns
        if observe_conflicts:
            read_started_ns = time_ns()
        return reader.read_metadata(source)

    if rules:
        observation = reader._read_item(item, issue_status=issue_status, review_comments=review_comments,
                                        read_metadata=read_metadata)
    else:
        try:
            observation = (), None, (), read_metadata(item)
        except _ReadError as error:
            observation = (), None, (("status", str(error)),), None
    return bound, observation, read_started_ns


def _ci_policies(settings, item):
    if item.kind != "pull":
        return {}
    return {
        number: rule.ci_jobs for number, options in settings.items()
        if (rule := options.get(extensions.EVENTS)) and rule.repository == repository(item) and rule.ci_jobs is not None
    }


def _record_conflicts(db, source_id, item, metadata, projects, checked_at, read_started_ns):
    base = metadata.get("base")
    base_ref = base.get("ref") if isinstance(base, dict) else None
    mergeable = metadata.get("mergeable")
    if metadata["state"] == "closed" or (isinstance(base_ref, str) and base_ref and base_ref != "main"):
        state = "inactive"
    elif base_ref == "main" and type(mergeable) is bool:
        state = "clean" if mergeable else "conflict"
    else:
        return 0

    placeholders = ", ".join("?" for _ in projects)
    linked = db.execute(
        f"""SELECT tasks.project_prefix, tasks.id FROM task_sources JOIN tasks ON tasks.id = task_sources.task_id
            WHERE task_sources.source_id = ? AND tasks.project_prefix IN ({placeholders})
            ORDER BY tasks.project_prefix, tasks.id""", (source_id, *projects),
    ).fetchall()
    count = 0
    for project, tasks in groupby(linked, key=lambda row: row["project_prefix"]):
        previous = db.execute(
            "SELECT state, episode, read_started_ns FROM github_pull_conflicts WHERE project = ? AND source_id = ?",
            (project, source_id),
        ).fetchone()
        if previous is not None and read_started_ns <= previous["read_started_ns"]:
            continue
        # A repeated definitive state also takes precedence over an older response.
        notify = state == "conflict" and previous is not None and previous["state"] == "clean"
        episode = (previous["episode"] if previous else 0) + int(notify)
        db.execute(
            """INSERT INTO github_pull_conflicts (project, source_id, state, episode, read_started_ns)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT (project, source_id) DO UPDATE SET state = excluded.state, episode = excluded.episode,
                   read_started_ns = excluded.read_started_ns""",
            (project, source_id, state, episode, read_started_ns),
        )
        if notify:
            evidence = {
                "kind": "pull-conflict", "at": checked_at,
                "note": f"Pull request #{item.number} now conflicts with main. Update the branch to resolve it.",
                "links": [("GitHub pull request", item.url)],
                "context": {"github_repository": repository(item), "github_source": item.url, "base_ref": "main",
                            "conflict_episode": f"{source_id}:{episode}"},
            }
            for task in tasks:
                count += int(extensions.record(db, task["id"], source_id, f"conflict:{project}:{episode}", evidence,
                                               extensions.Actions(notify_dri=True), release_wait=False))
    return count


def refresh(db, reader, configured, *, release_source=None, board_url, require_reads=None, report_coverage=False):
    """Run one bounded provider read and project rule pass outside service requests."""
    configured = {key: value for key, value in configured.items()
                  if (value.get(extensions.STATUS) or value.get(extensions.EVENTS))
                  and watcher_identity.eligible(db, key, watcher_identity.key(key, extensions.EVENTS))}
    result = {"sources": 0, "activity": 0, "deployments": 0, "errors": []}
    try:
        _refresh(db, reader, configured, release_source, board_url, require_reads, result)
    except RefreshDeferred as deferred:
        result["deferred"] = {"reason": deferred.reason, "retry_at": deferred.retry_at}
    if report_coverage:
        result["merge_coverage"] = _coverage(db, configured)
    return result


def _refresh(db, reader, configured, release_source, board_url, require_reads, result):
    if not configured:
        return
    watcher_settings = {
        project: watcher_config.read(db, project, report_conflicts=rule.report_conflicts)
        for project, options in configured.items() if (rule := options.get(extensions.EVENTS))
    }
    ci_evidence_available = tasks_storage.has_table(db, "github_ci_evidence")
    applied_revisions = {
        project: document["revision"] for project, document in watcher_settings.items()
        if document["revision"] >= watcher_config.FIRST_MANAGED_REVISION and (
            (document["settings"]["batch_window_seconds"] == 0 and document["settings"]["ci_mode"] == "individual")
            or (ci_evidence_available and configured[project][extensions.EVENTS].ci_jobs is not None
                and (document["settings"]["ci_mode"] == "individual"
                     or configured[project][extensions.EVENTS].tracked_checks))
        )
    }
    remaining_reads = _SOURCE_READ_BUDGET
    remaining_webhook_reads = _WEBHOOK_READ_BUDGET
    pending = webhooks.pending(db, min(_WEBHOOK_BATCH_SIZE, _BATCH_SIZE - 1))
    routine = _metadata_sources(db, configured, limit=_BATCH_SIZE - len(pending))
    routine_ids = {source["id"] for source in routine}
    overlapping = {}
    candidates = []
    for queued in pending:
        if queued["id"] in routine_ids:
            overlapping.setdefault(queued["id"], []).append(queued)
        else:
            candidates.append((queued, queued["project"], (queued,)))
    candidates.extend((source, None, overlapping.get(source["id"], ())) for source in routine)
    attempted = set()
    metadata_only = False
    while candidates:
        source, project, cues = candidates.pop(0)
        attempted.add(source["id"])
        checked_at = ledger.timestamp()
        try:
            item = _source(source["target"])
        except _ReadError as error:
            result["errors"].append({"source": source["source_key"], "error": str(error)})
            with tasks_storage.write(db):
                for cue in cues:
                    webhooks.acknowledge(db, cue)
                if project is None:
                    extensions.save_status(db, source["id"], None, checked_at)
                    ledger.bump_revision(db)
            continue
        scope = configured
        if project is not None:
            options = configured.get(project, {})
            rule = options.get(extensions.EVENTS)
            scope = {project: options} if rule and rule.repository == repository(item) else {}
        selected = linked_projects(db, source["id"], scope)
        settings = {number: scope[prefix] for number, prefix in selected.items()}
        if project is not None and not settings:
            with tasks_storage.write(db):
                webhooks.acknowledge(db, source)
            continue
        read_ci = not metadata_only and bool(_ci_policies(settings, item))
        conflict_projects = [prefix for prefix, options in scope.items() if item.kind == "pull"
                             and (rule := options.get(extensions.EVENTS))
                             and watcher_settings[prefix]["settings"]["report_conflicts"]
                             and rule.repository == repository(item)]
        budget = remaining_reads if project is None else remaining_webhook_reads
        watched = proofs.watched(db, source["id"], item, selected, scope)
        observation = _read_observations(item, reader, {} if metadata_only else settings, budget, read_ci=read_ci,
                                         observe_conflicts=bool(conflict_projects), require_reads=require_reads)
        if observation is None:
            if project is not None:
                continue
            if pending or metadata_only:
                break
            # Preserve the next full cursor, even if its metadata fits now.
            attempted.remove(source["id"])
            metadata_only = True
            candidates = [(row, None, ()) for row in _spare_pulls(db, configured, attempted, remaining_reads)]
            continue
        reads, (updates, review_state, errors, metadata), read_started_ns = observation
        cost = reads + int(read_ci and metadata is not None)
        remaining_reads -= cost
        if project is not None:
            remaining_webhook_reads -= cost
        checks = summary_checks = ()
        snapshot = None
        extra_deferred = None
        if read_ci and metadata is not None:
            tracked = {
                check for number in _ci_policies(settings, item)
                if watcher_settings[selected[number]]["settings"]["ci_mode"] == "summary"
                for check in settings[number][extensions.EVENTS].tracked_checks
            } if ci_evidence_available else set()

            def reserve_extra_page():
                nonlocal remaining_reads, remaining_webhook_reads, extra_deferred
                try:
                    if require_reads is not None:
                        require_reads(1)
                except RefreshDeferred as deferred:
                    extra_deferred = deferred
                    return False
                remaining_reads -= 1
                if project is not None:
                    remaining_webhook_reads -= 1
                return True

            try:
                if tracked:
                    extra = min(remaining_reads, remaining_webhook_reads) if project is not None else remaining_reads
                    head, observed, warning = reader.ci_snapshot(
                        item, metadata, tracked=tracked, page_limit=1 + max(0, extra),
                        before_extra_page=reserve_extra_page,
                    )
                    snapshot = (head, observed)
                    checks = ci_job_receipts(item, head, observed.first_page)
                    summary_checks = list(dict([*checks, *ci_job_receipts(item, head, observed.jobs)]).items())
                else:
                    checks, warning = reader.completed_ci_jobs(item, metadata)
                    summary_checks = checks
            except _ReadError as error:
                warning = str(error)
            if warning:
                errors = (*errors, ("checks", warning))
        result["errors"].extend({"source": source["source_key"], "error": error} for _, error in errors)
        rate_limited = any(error == "github_rate_limited" for _, error in errors)
        if rate_limited and (snapshot is None or not snapshot[1].first_page):
            return
        with tasks_storage.write(db):
            current = linked_projects(db, source["id"], scope)
            settings = {number: scope[prefix] for number, prefix in current.items()}
            # First-page receipts can commit while the throttled cue remains eligible for retry.
            if extra_deferred is None and not rate_limited:
                for cue in cues:
                    webhooks.acknowledge(db, cue)
            # Keep the ordinary poll's priority based on its own attempts.
            proofs.capture(db, source["id"], item, metadata, watched, current, scope)
            merged = observe_metadata(db, source, item, metadata, settings, checked_at,
                                      update_status=project is None, metadata_only=metadata_only)
            if metadata_only:
                ledger.bump_revision(db)
                result["sources"] += 1
                continue
            result["activity"] += save_updates(
                db, source, item, updates, settings, activity_rules(settings, item),
                review_state=review_state, merged=merged,
            )
            if read_started_ns is not None and metadata is not None:
                result["activity"] += _record_conflicts(db, source["id"], item, metadata, conflict_projects,
                                                        checked_at, read_started_ns)
            for number, policy in _ci_policies(settings, item).items():
                if not ci_evidence_available:
                    for key, evidence in checks:
                        result["activity"] += int(extensions.record(db, number, source["id"], key, evidence, policy))
                    continue
                prefix = current[number]
                config = watcher_settings[prefix]["settings"]
                evidence = summary_checks if config["ci_mode"] == "summary" else checks
                result["activity"] += deliver_ci(db, prefix, number, source["id"], item,
                                                 settings[number][extensions.EVENTS], config, checked_at,
                                                 evidence, snapshot, open_pull=bool(metadata and metadata["state"] == "open"))
            report_source_success(db, scope, set(selected.values()).intersection(current.values()),
                                  item, metadata, errors, update_status=project is None, scheduled=True,
                                  applied_revisions=applied_revisions)
            ledger.bump_revision(db)
        result["sources"] += 1
        if extra_deferred is not None:
            raise extra_deferred
        if rate_limited:
            return
    running_release = release_info(Path(release_source)) if release_source is not None else {}
    remaining = _COMPARISONS_PER_REFRESH

    def compare(repository, merged, deployed):
        nonlocal remaining
        if merged == deployed:
            return True
        if not remaining:
            return None
        remaining -= 1
        return reader.includes_commit(repository, merged, deployed)

    for project, options in configured.items():
        rule = options.get(extensions.EVENTS)
        if rule and rule.deployment:
            try:
                checked = _deployed(db, reader, compare, project, rule, running_release, board_url, result, require_reads)
                if checked:
                    with tasks_storage.write(db):
                        extensions.report_success(db, project, extensions.EVENTS, ledger.timestamp())
            except _ReadError as error:
                result["errors"].append({"project": project, "error": str(error)})
                if str(error) == "github_rate_limited":
                    break
