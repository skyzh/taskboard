"""Observe a completed release from the elected server, independently of deployment."""

from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path

import tasks_extensions
from tasks_release_info import release_info
import tasks_release_watches
from tasks_storage import write


HEALTHY = {"idle", "awaiting_idle", "accepted", "already_accepted"}


def utc(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() != timedelta(0):
        raise ValueError("Expected a UTC release time.")
    return stamp


def observation(directory, release, status, recipients, now):
    outcome = json.loads((directory / "outcome.json").read_bytes())
    hosted = json.loads((directory / "hosted.json").read_bytes())
    github, build = hosted["github"], hosted["build"]
    active = release_info(release)
    commit, manifest = active["commit"], release.resolve().name
    started = utc(hosted["preparation_started_at"])
    if (not commit or outcome["status"] != "released"
            or any(row["commit"] != commit for row in (github, build, outcome, status))
            or github["main_tip"] != commit
            or not manifest == outcome["candidate"] == outcome["active"] == build["candidate"] == status["manifest"]
            or outcome["at"] != active["deployed_at"]):
        raise ValueError("Completed release does not match the serving artifact.")
    deployed = utc(outcome["at"])
    rows = status["scopes"]
    if (not started <= deployed <= now or status["pid"] != os.getpid()
            or status["scheduled_work"]["full"]["status"] != "completed"
            or not recipients or not status["active"] == status["enrolled"] == len(rows) == len(recipients)
            or {row["recipient"] for row in rows} != recipients
            or any(row["scope"] != "board" or row["status"] not in HEALTHY or row.get("reason") is not None
                   or not deployed < utc(row["observed_at"]) <= now for row in rows)):
        raise ValueError("Await a full scheduled pass and healthy post-release delivery.")
    item = dict(repo=github["repo"], commit=commit, main_tip=commit, condition="deployed",
                ancestors=[], attempt=outcome["release_id"], deployed_at=outcome["at"],
                observed_at=now.isoformat().replace("+00:00", "Z"))
    tasks_release_watches._validate(item)
    return item, started.isoformat().replace("+00:00", "Z")


def consume(directory, release, status_path, recipients, runtime, stop):
    # A process serves one immutable artifact. Once examined, no later wait
    # can predate its preparation. A new owner may safely replay the receipt.
    warned = False
    while not stop.wait(10):
        try:
            status = json.loads(status_path.read_bytes())
            item, start = observation(Path(directory), release, status, recipients, datetime.now(timezone.utc))
            config = tasks_extensions.configuration(os.environ.get("TASKS_PROJECT_EXTENSIONS"))
            with runtime.connection() as db, write(db):
                if stop.is_set():
                    return
                tasks_release_watches.apply_completed(db, config, item, started_at=start)
            return
        except Exception as error:
            if not warned:
                logging.getLogger(__name__).warning("Completed release pending (%s)", type(error).__name__)
                warned = True
