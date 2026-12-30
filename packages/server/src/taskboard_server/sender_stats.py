"""One in-process Stats reader for a verified Taskboard sender."""

from contextlib import closing
from functools import partial
import os
from uuid import uuid4

from taskboard_server import runtime_directory as directory
import tasks_runtime_observations as observations
from tasks_storage import check_job_binding, open_job_ledger, read


def sample(ledger, server, *, transfer=None, environ=None, clock=directory._now,
           transport=directory._send, runtime=None, serving=False):
    """Read one directory snapshot for all enrolled projects using one connection."""
    from tasks_core import live_board_url

    settings = os.environ if environ is None else environ
    if settings.get("TASKS_RAFT_SERVER_ID") != server:
        raise directory.DirectoryError("Stats server does not match the delivery server")
    started = clock()
    slot = started.replace(second=0, microsecond=0)
    deadline = min(started + directory._PROCESS_LIMIT, slot + directory._SLOT_CUTOFF)
    run_id = str(uuid4())
    receipt = {"slot": observations.timestamp(slot), "run_id": run_id}
    if started >= deadline:
        return {**receipt, "status": "window_closed"}
    lease = (runtime.connection() if runtime is not None
             else closing(open_job_ledger(ledger)))
    with lease as db:
        with read(db):
            check_job_binding(db, server)
            if not live_board_url(db):
                raise directory.DirectoryError("Stats requires a live board binding")
        try:
            counts = directory.collect(db, settings, transport=transport, clock=clock,
                                       window=(slot, deadline), run_id=run_id, sender=True, transfer=transfer,
                                       serving=serving)
        except directory.ScanAlreadyClaimed:
            return {**receipt, "status": "already_claimed"}
    if counts is None:
        return {**receipt, "status": "disabled"}
    if counts.get("pilot", {}).get("status") == "failed":
        return {**receipt, "status": "pilot_failed", "counts": counts}
    status = "preview" if "preview" in counts else "completed"
    return {**receipt, "status": status, "counts": counts}


def run(ledger, server, stop, report, *, transfer=None, collect=sample, clock=directory._now, runtime=None, serving=False):
    """Attempt each UTC minute once. Failed or missed minutes are never backfilled."""
    if serving:
        collect = partial(collect, serving=True)
    if transfer:
        collect = partial(collect, transfer=transfer)
    if runtime is not None:
        collect = partial(collect, runtime=runtime)
    previous = None
    while not stop.is_set():
        slot = clock().replace(second=0, microsecond=0)
        if slot != previous:
            previous = slot
            try:
                receipt = collect(ledger, server)
            except directory.CollectionWindowClosed:
                receipt = {"slot": observations.timestamp(slot), "status": "window_closed"}
            except Exception:
                # Keep transport details, credentials and database errors out of sender status.
                receipt = {"slot": observations.timestamp(slot), "status": "failed"}
            report(receipt)
        stop.wait(max(0, (slot + observations.MINUTE - clock()).total_seconds()))
