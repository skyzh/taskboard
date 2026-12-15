"""Explicit source subscriptions. Only reviewed, current waits can transition."""

from datetime import datetime
from hashlib import sha256
import json

import tasks_core as ledger
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_wait_verifier as verifier
import watches
from tasks_done_verifier import setting
from tasks_guidance import set_project_value
from taskboard_server import watcher_identity, watcher_config


def same_json(left, right):
    # Python equality treats True and 1 as interchangeable. Watch criteria do not.
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def key(number, url):
    return f"source-watch:{number}:{sha256(url.encode()).hexdigest()}"


def canonical(url):
    return url.lower().rstrip("/") if url.lower().startswith("https://github.com/") else url


def remove(db, task, url):
    url = canonical(url)
    if ledger.event_context(task).get("external_wait", {}).get("source_watch", {}).get("url") == url:
        raise ValueError("Resolve the current source wait before removing its watch.")
    return watches.has_table(db, "board_settings") and set_project_value(db, key(task["id"], url), None)


def save(db, task, args, link):
    from tasks_source_adapters import normalize

    ledger.require_source_editor(db, task, args.by)
    project = projects.row_project(task)
    if ledger.is_knowledge(task) or ring1.private(db, project):
        raise ValueError("Source watches require a work ticket in a shared project.")
    if args.watch == {"remove": True} and args.watch["remove"] is True:
        if remove(db, task, args.url):
            ledger.record(db, task["id"], "log", args.by, task["state"], "Removed the source watch.",
                          None, [], {"audit": {"action": "source-unwatch", "url": args.url}})
            return "Source watch removed. The link stays attached."
        return "No matching source watch. Use --release-condition and --release-action remove for a release watch."
    rule = normalize(args.url, args.watch, args.project_extensions.get(project, {}))
    url = rule["url"]
    if rule["provider"] == "github" and rule["event"] in ("eligible", "deployed"):
        import tasks_release_registration
        args.release_condition, args.release_action = rule["event"], "resume"
        return tasks_release_registration.save(db, task, args, link)
    if (rule["provider"] == "github" and rule["event"] == "ci-result"
            and watcher_config.read(db, project)["settings"]["ci_mode"] != "summary"):
        raise ValueError("Enable the project's GitHub CI summary first.")
    if not watcher_identity.eligible(db, project, watcher_identity.key(project, rule["extension"])):
        raise ValueError("The watcher is unavailable for this project.")
    link(url)
    if rule["provider"] == "github":
        rule["source_id"] = next(row["id"] for row in watches.linked_sources(db, task["id"])
                                 if row["kind"] == "github" and row["target"].lower().rstrip("/") == url)
    storage = key(task["id"], url)
    saved = setting(db, storage)
    definition = dict(rule, project=project, owner=args.by, criteria=args.watch)
    if not saved or not same_json(definition, {k: v for k, v in saved.items() if k != "generation"}):
        remove(db, task, url)
        generation = ledger.record(db, task["id"], "log", args.by, task["state"],
                                   "Registered a source watch.", None, [],
                                   {"audit": {"action": "source-watch", "url": url, "criteria": args.watch}})
        saved = dict(definition, generation=generation)
        set_project_value(db, storage, json.dumps(saved))
    args.source_watch = saved
    return f"{projects.row_reference(task)} watches {saved['event']} on {url}."


def snapshot(db, task, reference):
    saved = setting(db, key(task["id"], reference["url"]))
    if (not saved or saved["generation"] != reference["generation"] or saved["owner"] != task["dri"]
            or saved["project"] != projects.row_project(task)):
        raise ValueError("Register this exact source watch on the current ticket first.")
    if saved["provider"] == "github":
        linked = any(row["id"] == saved["source_id"] and row["kind"] == "github"
                     and canonical(row["target"]) == saved["url"] for row in watches.linked_sources(db, task["id"]))
    else:
        linked = db.execute("SELECT 1 FROM task_references WHERE task_id = ? AND url = ?",
                            (task["id"], saved["url"])).fetchone()
    if not linked:
        raise ValueError("The watched source is no longer attached.")
    return saved


def configured(db, task, reference, rules):
    from tasks_source_adapters import normalize

    target = snapshot(db, task, reference)
    project = target["project"]
    if ring1.private(db, project) or not watcher_identity.eligible(
            db, project, watcher_identity.key(project, target["extension"])):
        raise ValueError("This watcher is no longer available.")
    current = normalize(target["url"], target["criteria"], rules)
    if any(target.get(k) != value for k, value in current.items()):
        raise ValueError("The configured source conditions changed. Register the watch again.")
    return target


def release(db, task, target, event, event_id, at, metadata):
    project = projects.row_project(task)
    context = ledger.event_context(task)
    if (task["state"] != "waiting" or not task["dri"] or target["event"] != event
            or target["owner"] != task["dri"] or target["project"] != project
            or context.get("external_wait", {}).get("source_watch") != target
            or not verifier.external_wait_proof(db, task, context)
            or not watcher_identity.eligible(db, project, task["dri"]) or ring1.private(db, project)
            or datetime.fromisoformat(at) <= datetime.fromisoformat(task["at"])):
        return 0
    if target["provider"] != "github":
        if (metadata.get("provider") != target["provider"]
                or not same_json(target["criteria"], metadata.get("criteria"))):
            return 0
    elif "state" in target and target["state"] != metadata.get("state"):
        return 0
    actor = watcher_identity.resolve(db, project, target["extension"])
    if not actor:
        return 0
    receipt = sha256(json.dumps([target["url"], event_id]).encode()).hexdigest()
    if not db.execute("INSERT INTO board_settings (key, value) VALUES (?, ?) ON CONFLICT DO NOTHING",
                      (f"source-delivery:{task['id']}:{receipt}", str(task["event_id"]))).rowcount:
        return 0
    ledger.record_confirmed_blocker(
        db, task, actor, f"The source reported {event}. Reassess the next step.",
        [("Watched source", target["url"])],
        {"verified_source_watch": {"generation": target["generation"], "event": event,
                                   "provider_at": at, "event_id": event_id}},
    )
    ledger.bump_revision(db, project)
    return 1


def deliver(db, project, rules, url, event, *, event_id, at, metadata=None):
    """Trusted adapter entry point within the caller's writer transaction."""
    if event == "ci-result" and canonical(url).startswith("https://github.com/"):
        raise ValueError("Use the verified GitHub CI summary for this wait.")
    if not isinstance(event_id, str) or not event_id.strip() or not datetime.fromisoformat(at).tzinfo:
        raise ValueError("A provider ID and timestamp with offset are required.")
    count = 0
    url = canonical(url)
    if url.startswith("https://github.com/"):
        query = """SELECT DISTINCT t.id FROM tasks t JOIN task_sources r ON t.id = r.task_id
                   JOIN sources s ON s.id = r.source_id WHERE t.project_prefix = ? AND s.kind = 'github'
                   AND LOWER(RTRIM(s.target, '/')) = ?"""
    else:
        query = """SELECT t.id FROM task_references r JOIN tasks t ON t.id = r.task_id
                   WHERE t.project_prefix = ? AND r.url = ?"""
    for row in db.execute(query, (project, url)).fetchall():
        task = ledger.get_task(db, row["id"])
        target = ledger.event_context(task).get("external_wait", {}).get("source_watch")
        if not target or target["url"] != url:
            continue
        try:
            current = configured(db, task, target, rules)
        except ValueError:
            continue
        count += release(db, task, current, event, event_id, at, metadata or {})
    return count


def accept_payload(db, project, rules, provider, payload):
    from tasks_source_adapters import provider_event

    evidence = provider_event(provider, payload, rules)
    return deliver(db, project, rules, evidence["url"], evidence["event"],
                   event_id=evidence["event_id"], at=evidence["at"], metadata=evidence)


def github_activity(db, task, target, source_id, evidence):
    if target.get("source_id") != source_id or target["provider"] != "github":
        return
    kind = evidence["kind"]
    if kind in ("review-approved", "review-changes-requested", "review-commented", "review-dismissed"):
        event = "review"
        metadata = {"state": kind.removeprefix("review-").replace("-", "_")}
    else:
        return
    try:
        current = snapshot(db, task, target)
    except ValueError:
        return
    if current == target:
        release(db, task, target, event, evidence["context"]["github_activity_id"], evidence["at"], metadata)


def pending(db, project, rules, provider):
    """Only expose reviewed, active targets to the configured in-process reader."""
    from tasks_source_adapters import ADAPTERS

    if provider not in ADAPTERS or provider + "-events" not in rules:
        return []
    urls = set()
    for task in db.execute("SELECT * FROM (" + ledger.current_tasks_sql(db) +
                           ") current_tasks WHERE project_prefix = ? AND state = 'waiting'", (project,)).fetchall():
        context = ledger.event_context(task)
        target = context.get("external_wait", {}).get("source_watch")
        if (not target or target["provider"] != provider or not verifier.external_wait_proof(db, task, context)
                or not watcher_identity.eligible(db, project, task["dri"])):
            continue
        try:
            if configured(db, task, target, rules) == target:
                urls.add(target["url"])
        except ValueError:
            continue
    return sorted(urls)


def collect(db, project, rules, provider, read):
    """Read outside the writer lock. Revalidate each event against the current waits."""
    from tasks_source_adapters import provider_event
    from tasks_storage import write

    count = 0
    for url in pending(db, project, rules, provider):
        for payload in read(url):
            try:
                evidence = provider_event(provider, payload, rules)
            except ValueError:
                # Unrelated or invalid events cannot release a wait or hide later events.
                continue
            if evidence["url"] != url:
                continue
            with write(db):
                count += deliver(db, project, rules, url, evidence["event"],
                                 event_id=evidence["event_id"], at=evidence["at"], metadata=evidence)
    return count
