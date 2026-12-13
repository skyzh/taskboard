"""Opt-in protected-main intake for the operator's existing extension tick."""

from argparse import Namespace
from functools import partial
import json
import os
from pathlib import Path

from taskboard_server import extension_tick, watcher_identity
import tasks_core as ledger
import tasks_extensions as extensions
from tasks_github import RefreshDeferred, github_request
import tasks_profiles as profiles
import tasks_projects as projects
from tasks_queries import BoardQueries

from local_queue import queue_lock
from watch_main_ci import PROJECT, REPO, WORKFLOW, poll, public_github_read


def intake(db, configured, budget, board, *, directory):
    """Use the transferred cursor. Never bootstrap a second writer from an empty directory."""
    actor = watcher_identity.key(PROJECT, extensions.EVENTS)
    queries = BoardQueries(db, board, principal=actor)
    with queue_lock(directory):
        state = directory / "main-ci.json"
        saved = json.loads(state.read_text())
        owner = saved["owner"]
        grant = {"project": PROJECT, "repository": REPO, "workflow": WORKFLOW,
                 "board": board.rstrip("/"), "owner": owner, "actor": actor}
        if (saved["board"] != grant["board"] or not isinstance(owner, str) or not owner
                or not isinstance(saved["attempts"], dict)):
            raise ValueError("Verify the transferred main CI cursor and board.")

        def authorize(connection, *, writing=False):
            policy = configured.get(PROJECT, {}).get(extensions.EVENTS)
            if (not policy or policy.repository != REPO or policy.ci_jobs is None
                    or json.loads((directory / "grant.json").read_text()) != grant
                    or owner.startswith("watcher:") or profiles.get(connection, owner) is None
                    or not watcher_identity.eligible(connection, PROJECT, owner)
                    or not watcher_identity.eligible(connection, PROJECT, actor)):
                raise PermissionError("Protected main intake is not granted for this watcher and owner.")
            if writing and watcher_identity.resolve(connection, PROJECT, extensions.EVENTS) != actor:
                raise PermissionError("The GitHub watcher is no longer available.")
            return PROJECT

        def read(path):
            status, _, document = budget.send(github_request(path, token=budget.token))
            if status != 200:
                raise ValueError(f"Protected main evidence unavailable (HTTP {status}).")
            return document

        def invoke(action, data, *, write=False):
            authorize(db)
            if action == "context":
                return {"board": board, "actor": {"id": actor}}
            if action == "search-activity":
                return queries.search_activity(data["q"], project=PROJECT, before=None, limit=data["limit"])
            if "id" in data:
                number = projects.resolve(db, data["id"])
                task = ledger.get_task(db, number)
                if projects.row_project(task) != PROJECT:
                    raise PermissionError("CI evidence must stay in the configured project.")
                if action == "task-activity":
                    return queries.ticket_activity(number, actor, limit=data["limit"], before=data["before"])
                if action == "task":
                    return {"task": {"state": task["state"]}}
            if not write or action not in ("create-task", "record-activity"):
                raise ValueError("Unsupported main CI action.")
            args = Namespace(by=actor, project=PROJECT, authorize=partial(authorize, writing=True))
            if action == "create-task":
                args.command, args.dri = "add", owner
                args.title, args.brief, args.step = data["title"], data["brief"], data["step"]
            else:
                args.command, args.id = "log", number
                args.note, args.details = data["note"], data["details"]
            return {"receipt": ledger.save_task(db, args, [(data["label"], data["url"])])}

        try:
            return poll(partial(public_github_read, read=read), invoke, state, since=saved["since"],
                        board=board, owner=owner, server_job=True, dry_run=False)
        except RefreshDeferred as deferred:
            return {"deferred": deferred.reason, "retry_at": deferred.retry_at}


def main():
    folder = os.environ.get("TASKS_MAIN_CI_STATE")
    callback = partial(intake, directory=Path(folder)) if folder else None
    return extension_tick.main(after_refresh=callback)


if __name__ == "__main__":
    raise SystemExit(main())
