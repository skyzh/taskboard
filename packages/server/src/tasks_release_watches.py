"""Project the protected-main operator's observations in the ledger write transaction."""

from datetime import datetime, timezone
import re

from taskboard_server import watcher_identity
import tasks_core as ledger
import tasks_extensions as extensions
import tasks_projects as projects
from tasks_release_registration import release_source, require_release_schema
import tasks_ring1 as ring1
import tasks_wait_verifier as verifier


def _time(value):
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError("Expected a UTC release timestamp.")
    return datetime.fromisoformat(value)


def _validate(item):
    keys = {"repo", "commit", "main_tip", "condition", "attempt", "observed_at", "ancestors"}
    if not isinstance(item, dict) or not keys <= item.keys():
        raise ValueError("Incomplete release observation.")
    deployed = item["condition"] == "deployed"
    if deployed:
        keys.add("deployed_at")
    if (item.keys() != keys or item["condition"] not in ("eligible", "deployed")
            or not all(isinstance(item[k], str) for k in keys - {"ancestors"})
            or not extensions.REPOSITORY.fullmatch(item["repo"])
            or not isinstance(item["ancestors"], list)
            or not all(isinstance(s, str) and extensions.COMMIT.fullmatch(s)
                       for s in (item["commit"], item["main_tip"], *item["ancestors"]))
            or item["commit"] in item["ancestors"] or item["main_tip"] in item["ancestors"]):
        raise ValueError("Invalid protected-main observation.")
    pattern = (rf"release-main-{item['commit']}(?:-retry-[0-9a-f]{{32}})?" if deployed
               else r"[1-9][0-9]*(?::[1-9][0-9]*){2,}")
    observed = _time(item["observed_at"])
    at = _time(item["deployed_at"]) if deployed else observed
    if at > observed or observed > datetime.now(timezone.utc) or not re.fullmatch(pattern, item["attempt"]):
        raise ValueError("Invalid release attempt or time.")
    return at


def _matches(row, item, at):
    if row["created_at"] and at <= _time(row["created_at"]):
        return
    if row["previous"]:
        last = ledger.event_context({"context": row["previous"]})["release_watch"]
        if at <= _time(last["at"]):
            return
    try:
        kind, key, _ = release_source(row["target"], item["repo"].lower())
    except ValueError:
        return
    if kind != row["kind"]:
        return
    if kind == "github":
        if row["state"] != "merged" or not row["merged_at"] or at < _time(row["merged_at"]):
            return
        revision, target = row["merge_commit"], int(key.split("#")[-1])
    else:
        revision = target = key.split("@")[-1]
    if revision == item["commit"] or (row["contains_change"] and revision in item["ancestors"]):
        return target


def apply(db, config, item):
    at = _validate(item)
    require_release_schema(db)
    repo, condition, commit, attempt = (item[k] for k in ("repo", "condition", "commit", "attempt"))
    result = {"recorded": 0, "resumed": 0}
    rows = db.execute("""
        SELECT w.*, s.target, s.kind, g.state, g.merge_commit, g.merged_at, e.context AS previous
        FROM github_release_watches w JOIN sources s ON s.id = w.source_id
        LEFT JOIN github_source_status g ON g.source_id = s.id
        LEFT JOIN events e ON e.id = w.last_event_id
        WHERE w.condition = ? AND LOWER(s.target) LIKE ?
    """, (condition, f"https://github.com/{repo.lower()}/%")).fetchall()
    for row in rows:
        target = _matches(row, item, at)
        if not target:
            continue
        task_id, source, generation = (row[k] for k in ("task_id", "source_id", "generation"))
        task = ledger.get_task(db, task_id)
        project = projects.row_project(task)
        rule = config.get(project, {}).get(extensions.EVENTS)
        if (not rule or rule.repository != repo.lower() or ring1.private(db, project)
                or task["state"] in ("done", "closed")):
            continue
        actor = watcher_identity.resolve(db, project, extensions.EVENTS)
        if not actor:
            continue
        context = ledger.event_context(task)
        wait = context.get("external_wait") or {}
        expected = {"source_id": source, "generation": generation, "project": project,
                    "condition": condition, "repo": repo.lower(), "target": target}
        resume = (row["action"] == "resume" and task["state"] == "waiting" and task["dri"]
                  and wait.get("github_release") == expected and at > _time(task["at"])
                  and watcher_identity.eligible(db, project, task["dri"])
                  and verifier.external_wait_proof(db, task, context))
        evidence = {**expected, "commit": commit, "main_tip": item["main_tip"], "attempt": attempt,
                    "at": item.get("deployed_at", item["observed_at"]), "ready_owner": task["dri"] if resume else None}
        note = f"Protected main selected {commit} for release." if condition == "eligible" else f"Deployed {commit}."
        links = [("Selected revision", f"https://github.com/{repo}/commit/{commit}")]
        saved = extensions.record_observation(
            db, task_id, source, f"release:{generation}:{condition}:{commit}:{attempt}", actor, note, links,
            {"extension": extensions.EVENTS, "release_watch": evidence},
        )
        if not saved:
            continue
        db.execute("""UPDATE github_release_watches SET last_event_id = ?
                      WHERE task_id = ? AND source_id = ? AND condition = ?""", (saved[1], task_id, source, condition))
        result["recorded"] += 1
        if resume:
            ledger.record_confirmed_blocker(db, task, actor, note, links, {
                "verified_github_wait": {**wait, "event": condition, "owner": task["dri"], "release": evidence},
            })
            result["resumed"] += 1
        ledger.bump_revision(db, project)
    return result
