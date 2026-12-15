"""Explicit release watches on a ticket's GitHub pull request or commit."""

import re

import tasks_core as ledger
import tasks_extensions as extensions
import tasks_projects as projects
import tasks_ring1 as ring1
import watches


def release_source(url, repository):
    prefix = f"https://github.com/{repository}/"
    path = url.removesuffix("/")
    if path.lower().startswith(prefix):
        target = path[len(prefix):]
        if target.startswith("commit/") and extensions.COMMIT.fullmatch(target[7:]):
            return "github_commit", f"{repository}@{target[7:]}", prefix + target
        if re.fullmatch(r"pull/[1-9][0-9]{0,18}", target) and int(target[5:]) <= 2**63 - 1:
            return "github", f"{repository}#{target[5:]}", prefix + target
    raise ValueError("Use a GitHub pull request or full main commit URL in the project's configured repository.")


def require_release_schema(db):
    if not watches.has_table(db, "github_release_watches"):
        raise ValueError("Release watches require the release watch schema upgrade.")


def save(db, task, args, link):
    ledger.require_source_editor(db, task, args.by)
    if ledger.is_knowledge(task):
        raise ValueError("Register release watches on a work ticket.")
    project = projects.row_project(task)
    rule = getattr(args, "project_extensions", {}).get(project, {}).get(extensions.EVENTS)
    if not rule or ring1.private(db, project):
        raise ValueError("GitHub release watches require a signed project with GitHub events enabled.")
    require_release_schema(db)
    kind, key, url = release_source(args.url, rule.repository)
    action, condition = args.release_action, args.release_condition
    if action not in ("notify", "resume", "remove") or condition not in ("eligible", "deployed"):
        raise ValueError("Choose a release condition (eligible or deployed) and action (notify, resume or remove).")
    if action == "remove":
        if args.contains_change or args.icon or args.duplicate_reason:
            raise ValueError("Remove the release watch separately from editing its source.")
    else:
        link(url)
        if kind == "github_commit":
            watches.link_source(db, task["id"], kind, key, url)

    source = next((row for row in watches.linked_sources(db, task["id"])
                   if row["kind"] == kind and row["target"].lower().rstrip("/") == url), None)
    if source is None:
        raise ValueError("This release source is not attached to the ticket.")
    identity = task["id"], source["id"], condition
    existing = db.execute(
        """SELECT * FROM github_release_watches WHERE task_id = ? AND source_id = ? AND condition = ?""",
        identity,
    ).fetchone()
    watch = {"source_id": source["id"], "condition": condition, "action": action,
             "contains_change": args.contains_change}
    args.release_watch = watch
    if existing and existing["action"] == action and bool(existing["contains_change"]) == args.contains_change:
        watch["generation"] = existing["generation"]
    elif not existing and action == "remove":
        return "No matching release watch remains."
    else:
        if task["state"] == "waiting":
            active = ledger.event_context(task).get("external_wait", {}).get("github_release", {})
            if active.get("source_id") == source["id"] and active.get("condition") == condition:
                raise ValueError("Resolve or replace the active GitHub wait before changing this watch.")
        at = ledger.timestamp()
        note = f"Removed the {condition} watch." if action == "remove" else f"Registered the {condition} watch ({action})."
        event = ledger.record(db, task["id"], "log", args.by, task["state"], note, None, [],
                              {"audit": {"action": "release-watch", "url": url, "watch": dict(watch)}}, at=at)
        if action == "remove":
            db.execute("DELETE FROM github_release_watches WHERE task_id = ? AND source_id = ? AND condition = ?", identity)
            return note
        db.execute(
            """INSERT INTO github_release_watches
               (task_id, source_id, condition, action, generation, contains_change, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (task_id, source_id, condition) DO UPDATE SET
                 action = excluded.action, generation = excluded.generation, last_event_id = NULL,
                 contains_change = excluded.contains_change, created_at = excluded.created_at""",
            (*identity, action, event, args.contains_change, at),
        )
        watch["generation"] = event
    return f"{projects.row_reference(task)} watches {condition} ({action}), source {source['id']}, generation {watch['generation']}."
