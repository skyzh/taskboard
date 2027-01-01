"""Project the protected-main operator's observations in the ledger write transaction."""

from datetime import datetime, timezone
import re

from taskboard_server import watcher_identity
import tasks_core as ledger
import tasks_extensions as extensions
import tasks_projects as projects
from tasks_release_registration import release_source, require_release_schema
import tasks_ring1 as ring1
import tasks_release_proofs
import tasks_storage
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


def _registration(project, row):
    generation = row["generation"] if "generation" in row.keys() else None
    if type(generation) is not int or generation <= 0:
        return None
    return project, row["source_id"], row["task_id"], row["condition"], generation


def _merge_receipts(db, rows):
    # Restrict each batch to the projects and sources of the current watches.
    # Compare relational IDs in SQL and check the decoded integer in Python.
    projects_by_source = {}
    for row in rows:
        if row["kind"] == "github":
            projects_by_source.setdefault(row["project_prefix"], {})[row["source_id"]] = row["target"]
    proofs = {}
    capture = projects_by_source and tasks_storage.has_table(db, "github_release_proofs")
    for project, targets in projects_by_source.items():
        sources = list(targets)
        for start in range(0, len(sources), 500):
            batch = sources[start:start + 500]
            marks = ", ".join("?" for _ in batch)
            if capture:
                for p in tasks_release_proofs.receipts(db, project, batch, marks):
                    source = p["source_id"]
                    if p["target"] != targets[source].lower().rstrip("/"):
                        continue
                    marker = {"source_id": source, "base": p["base_ref"], "checked_at": p["accepted_at"]}
                    context = {"merge_commit": p["merge_commit"], "provider_at": p["merged_at"],
                               "verified_release_merge": marker}
                    proofs.setdefault((project, source), []).append(
                        (context, p["accepted_at"], _registration(p["project"], p)))
            receipts = db.execute(f"""
                SELECT ts.source_id, e.context, e.at FROM task_sources ts
                JOIN tasks t ON t.id = ts.task_id
                JOIN extension_deliveries d ON d.task_id = ts.task_id AND d.source_id = ts.source_id
                JOIN events e ON e.task_id = ts.task_id AND e.action = 'log'
                WHERE t.project_prefix = ? AND ts.source_id IN ({marks})
                  AND {tasks_storage.json_value('e.context', 'extension')} = 'github-events'
                  AND {tasks_storage.json_value('e.context', 'github_event')} = 'pull-merged'
                  AND d.observation = 'merged:' || {tasks_storage.json_value('e.context', 'merge_commit')}
            """, (project, *batch))
            for receipt in receipts:
                source = receipt["source_id"]
                context = ledger.event_context(receipt)
                # Legacy events have no marker. Keep every marked receipt
                # for this source so a valid sibling cannot mask a bad one.
                if ("verified_release_merge" in context
                        and context.get("github_source") == targets[source].lower().rstrip("/")):
                    proofs.setdefault((project, source), []).append((context, receipt["at"], None))
    return proofs


def _merge_revision(row, receipts, at):
    identity = None
    timely = False
    try:
        expected = _registration(row["project_prefix"], row)
        if expected is None:
            return None
        for context, saved, registration in receipts:
            proof = context["verified_release_merge"]
            revision = context.get("merge_commit")
            if (not isinstance(proof, dict) or type(proof.get("source_id")) is not int
                    or proof["source_id"] != row["source_id"] or proof.get("base") != "main"
                    or not isinstance(revision, str) or not extensions.COMMIT.fullmatch(revision)):
                return None
            merged_at = context.get("provider_at")
            merged = _time(merged_at)
            checked = _time(proof.get("checked_at"))
            recorded = _time(saved)
            if not merged <= checked <= recorded:
                return None
            if identity is not None and identity != (revision, merged_at):
                return None
            identity = revision, merged_at
            # Only the relational capture can authorize. Activity, even with
            # a generation in its JSON, contributes conflict evidence only.
            timely |= recorded <= at and registration == expected
        if not timely:
            return None
        # A pre-merge open snapshot is expected. Never override contrary merge evidence.
        if (row["merge_commit"] not in (None, revision) or row["merged_at"] not in (None, merged_at)
                or (row["state"] not in (None, "merged")
                    and (not row["checked_at"] or _time(row["checked_at"]) >= merged))):
            return None
    except ValueError:
        # A bad stored timestamp invalidates this source, not the whole selection.
        return None
    return revision


def _matches(row, item, at, receipts):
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
        revision, target = _merge_revision(row, receipts, at), int(key.split("#")[-1])
    else:
        revision = target = key.split("@")[-1]
    if revision == item["commit"] or (row["contains_change"] and revision in item["ancestors"]):
        return target


def _check_trial(db, trial, item):
    ids = ("task_id", "source_id", "generation")
    if (not isinstance(trial, dict) or set(trial) != {*ids, "expires_at", "grant_id"}
            or any(type(trial[k]) is not int or trial[k] <= 0 for k in ids)
            or not isinstance(trial["grant_id"], str) or not re.fullmatch("[a-f0-9]{32}", trial["grant_id"])
            or item["condition"] != "deployed" or item["ancestors"]
            or item["attempt"] != "release-main-" + item["commit"]
            or datetime.now(timezone.utc) >= _time(trial["expires_at"])):
        raise ValueError("Invalid or expired exact deployment trial.")
    watches = db.execute("SELECT * FROM github_release_watches LIMIT 2").fetchall()
    if (len(watches) != 1 or any(watches[0][k] != trial[k] for k in ids)
            or watches[0]["condition"] != "deployed" or watches[0]["action"] != "resume"
            or watches[0]["contains_change"]):
        raise ValueError("The approved deployment registration changed.")


def apply_completed(db, config, item, *, started_at):
    """Consume a verified completed release within the caller's ledger transaction."""
    deployed = _validate(item)
    start = _time(started_at)
    if (item["condition"] != "deployed" or item["ancestors"]
            or item["main_tip"] != item["commit"] or start > deployed):
        raise ValueError("Expected an exact completed deployment.")
    # Ledger timestamps have whole-second precision. An event in the same
    # second cannot prove it preceded the start of preparation.
    return _apply(db, config, item, deployed, before=start.replace(microsecond=0))


def apply(db, config, item):
    trial = None
    if isinstance(item, dict) and "trial" in item:
        item = item.copy()
        trial = item.pop("trial")
        if not isinstance(trial, dict):
            raise ValueError("Expected an exact deployment trial.")
    return _apply(db, config, item, _validate(item), trial=trial)


def _apply(db, config, item, at, *, trial=None, before=None):
    require_release_schema(db)
    repo, condition, commit, attempt = (item[k] for k in ("repo", "condition", "commit", "attempt"))
    result = {"recorded": 0, "resumed": 0}
    rows = db.execute("""
        SELECT w.*, t.project_prefix, s.target, s.kind, g.state, g.checked_at, g.merge_commit, g.merged_at, e.context AS previous
        FROM github_release_watches w JOIN sources s ON s.id = w.source_id
        JOIN tasks t ON t.id = w.task_id
        LEFT JOIN github_source_status g ON g.source_id = s.id
        LEFT JOIN events e ON e.id = w.last_event_id
        WHERE w.condition = ? AND LOWER(s.target) LIKE ?
    """, (condition, f"https://github.com/{repo.lower()}/%")).fetchall()
    if trial is not None:
        _check_trial(db, trial, item)
        if len(rows) != 1 or rows[0]["kind"] != "github_commit":
            raise ValueError("An exact commit watch is required.")
        previous = rows[0]["previous"]
        if previous:
            receipt = ledger.event_context({"context": previous})["release_watch"]
            if (receipt.get("grant_id") == trial["grant_id"] and receipt.get("ready_owner")
                    and all(receipt[k] == trial[k] for k in ("source_id", "generation"))
                    and receipt["commit"] == commit and receipt["attempt"] == attempt
                    and receipt["at"] == item["deployed_at"]):
                return result
            raise ValueError("A different deployment has already been recorded.")
    if before is not None:
        rows = [row for row in rows if row["kind"] == "github_commit"
                and row["action"] == "resume" and not row["contains_change"]
                and row["created_at"] and _time(row["created_at"]) < before]
    proofs = _merge_receipts(db, rows)
    for row in rows:
        key = (row["project_prefix"], row["source_id"])
        target = _matches(row, item, at, proofs.get(key, ()))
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
        if before is not None and (not resume or _time(task["at"]) >= before):
            continue
        evidence = {**expected, "commit": commit, "main_tip": item["main_tip"], "attempt": attempt,
                    "at": item.get("deployed_at", item["observed_at"]), "ready_owner": task["dri"] if resume else None}
        if trial is not None:
            if not resume:
                raise ValueError("The exact reviewed deployment wait is no longer active.")
            evidence["grant_id"] = trial["grant_id"]
            evidence["observed_at"] = item["observed_at"]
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
    if trial is not None and (result["resumed"] != 1 or datetime.now(timezone.utc) >= _time(trial["expires_at"])):
        # The caller holds the ledger write transaction. An expired attempt must roll back.
        raise ValueError("Deployment trial expired or failed to resume the reviewed wait.")
    return result
