"""One in-process Stats reader for a verified Taskboard sender."""

from collections import Counter
from contextlib import closing, contextmanager, nullcontext
from fcntl import flock, LOCK_NB, LOCK_SH
from functools import partial
import json
import os
import re
import subprocess
from uuid import uuid4

from taskboard_client.raft_status import named_status, runtime_status
from taskboard_server import runtime_directory as directory
from taskboard_server.ready_wake_operator import _private_file
import tasks_projects as projects
import tasks_storage
import tasks_runtime_observations as runtime
from tasks_storage import open_sqlite


@contextmanager
def _ownership(transfer, server, settings, slot):
    """Read the operator's minute assignment under the existing release lock."""
    assignment, release_lock = transfer
    with release_lock.open("rb") as lock:
        flock(lock, LOCK_SH | LOCK_NB)
        with os.fdopen(_private_file(assignment), encoding="utf-8") as source:
            policy = json.load(source)
        if policy == {}:
            yield False
            return
        if set(policy) != {"server", "project", "subjects", "from", "until"} or policy["server"] != server:
            raise ValueError("Invalid Stats ownership")
        subjects = policy["subjects"]
        if (not isinstance(subjects, list) or not subjects or len(set(subjects)) != len(subjects)
                or runtime.configuration(settings) != {policy["project"]: frozenset(subjects)}):
            raise ValueError("Stats ownership must match the exact enrolled project")
        start, end = runtime.utc(policy["from"]), runtime.utc(policy["until"])
        if start >= end or start.second or end.second or start.microsecond or end.microsecond:
            raise ValueError("Use whole UTC minutes for Stats ownership")
        yield start <= slot < end


def _bindings(db, settings, enrollments, server):
    # The configured roster only scopes eligibility. Never use it as a handle source.
    roster = projects.parse_roster(settings.get("TASKS_PROJECT_ROSTER")) or {}
    rows = db.execute("""SELECT subject, username FROM board_principals
                         WHERE server_id = ? AND kind = 'agent'""", (server,)).fetchall()
    handles = {row["subject"]: row["username"] for row in rows}
    counts = Counter(handle.casefold() for handle in handles.values())
    for project, subject, owner in directory._enrolled_owners(db, enrollments, roster, server):
        handle = handles[subject]
        if counts[handle.casefold()] != 1 or not re.fullmatch(r"[A-Za-z0-9_.-]+", handle):
            handle = None
        yield project, subject, owner, handle


def read_named(handle, *, timeout):
    return subprocess.run(
        ["raft", "user", "info", f"@{handle}", "--limit", "1"],
        check=True, capture_output=True, text=True, timeout=timeout,
    ).stdout


def _named(db, settings, server, lookup, clock, window, run_id, admission):
    enrollments = runtime.configuration(settings)
    if not enrollments:
        return None
    with tasks_storage.read(db):
        targets = list(_bindings(db, settings, enrollments, server))
    readings = {}
    for _, subject, _, handle in targets:
        if not handle or subject in readings:
            continue
        now = directory._open_window(clock(), window)
        readings[subject] = None
        try:
            text = lookup(handle, timeout=min(2, (window[1] - now).total_seconds()))
        except (OSError, subprocess.SubprocessError, UnicodeError):
            continue
        status = named_status(text, handle) if isinstance(text, str) else None
        if status and status.startswith("Status: active; online:") and status != "Status: active; online: Idle":
            continue
        if label := runtime_status(status):
            readings[subject] = handle, runtime.timestamp(directory._open_window(clock(), window)), label

    counts = dict(configured=sum(map(len, enrollments.values())), eligible=0, missing=0,
                  duplicate=0, recorded=0, already_sampled=0)
    directory._bound_writer(db, directory._open_window(clock(), window), window[1])
    with admission as publish, (tasks_storage.write(db) if publish else tasks_storage.read(db)):
        if not publish:
            counts["preview"] = 0
        for project, subject, owner, handle in _bindings(db, settings, enrollments, server):
            counts["eligible"] += 1
            reading = readings.get(subject)
            if not reading or reading[0] != handle or (project, subject, owner, handle) not in targets:
                counts["missing"] += 1
                continue
            if not publish:
                counts["preview"] += 1
                continue
            recorded = runtime.record(db, project, owner, reading[1], run_id, *reading[2])
            counts["recorded" if recorded else "already_sampled"] += 1
        directory._open_window(clock(), window)
    return counts


def sample(ledger, server, *, transfer=None, environ=None, clock=directory._now, transport=directory._send, lookup=None):
    """Read enrolled Stats on a private connection."""
    from tasks_core import live_board_url

    settings = os.environ if environ is None else environ
    if settings.get("TASKS_RAFT_SERVER_ID") != server:
        raise directory.DirectoryError("Stats server does not match the delivery server")
    started = clock()
    slot = started.replace(second=0, microsecond=0)
    deadline = min(started + directory._PROCESS_LIMIT, slot + directory._SLOT_CUTOFF)
    run_id = str(uuid4())
    receipt = {"slot": runtime.timestamp(slot), "run_id": run_id}
    if started >= deadline:
        return {**receipt, "status": "window_closed"}
    admission = _ownership(transfer, server, settings, slot) if transfer else nullcontext(False)
    with closing(open_sqlite(ledger, write_existing=bool(transfer))) as db:
        if not live_board_url(db):
            raise directory.DirectoryError("Stats requires a live board binding")
        if lookup is not None:
            counts = _named(db, settings, server, lookup, clock, (slot, deadline), run_id, admission)
        else:
            counts = directory.collect(db, settings, transport=transport, clock=clock,
                                       window=(slot, deadline), run_id=run_id, admission=admission)
    if counts is None:
        return {**receipt, "status": "disabled"}
    status = "preview" if "preview" in counts else "completed"
    return {**receipt, "status": status, "counts": counts}


def run(ledger, server, stop, report, *, transfer=None, collect=sample, clock=directory._now, lookup=None):
    """Attempt each UTC minute once. Failed or missed minutes are never backfilled."""
    if lookup is not None:
        collect = partial(collect, lookup=lookup)
    if transfer:
        collect = partial(collect, transfer=transfer)
    previous = None
    while not stop.is_set():
        slot = clock().replace(second=0, microsecond=0)
        if slot != previous:
            previous = slot
            try:
                receipt = collect(ledger, server)
            except directory.CollectionWindowClosed:
                receipt = {"slot": runtime.timestamp(slot), "status": "window_closed"}
            except Exception:
                # Keep transport details, credentials and database errors out of sender status.
                receipt = {"slot": runtime.timestamp(slot), "status": "failed"}
            report(receipt)
        stop.wait(max(0, (slot + runtime.MINUTE - clock()).total_seconds()))
