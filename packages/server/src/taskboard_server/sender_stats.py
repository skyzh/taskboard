"""One in-process Stats reader for a verified Taskboard sender."""

from contextlib import closing, contextmanager, nullcontext
from fcntl import flock, LOCK_NB, LOCK_SH
from functools import partial
import json
import os
from uuid import uuid4

from taskboard_server import runtime_directory as directory
from taskboard_server.ready_wake_operator import _private_file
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


def sample(ledger, server, *, transfer=None, environ=None, clock=directory._now, transport=directory._send):
    """Read one directory snapshot for all enrolled projects using a private connection."""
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
        try:
            counts = directory.collect(db, settings, transport=transport, clock=clock,
                                       window=(slot, deadline), run_id=run_id, admission=admission)
        except directory.ScanAlreadyClaimed:
            return {**receipt, "status": "already_claimed"}
    if counts is None:
        return {**receipt, "status": "disabled"}
    status = "preview" if "preview" in counts else "completed"
    return {**receipt, "status": status, "counts": counts}


def run(ledger, server, stop, report, *, transfer=None, collect=sample, clock=directory._now):
    """Attempt each UTC minute once. Failed or missed minutes are never backfilled."""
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
