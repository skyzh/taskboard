"""Run the ledger's existing due-work transactions independently of Raft I/O."""

from contextlib import contextmanager
from datetime import datetime, timezone
from fcntl import LOCK_EX, LOCK_NB, flock
from functools import partial
import os
from threading import Condition
from time import time

from tasks_storage import job_ownership


@contextmanager
def ownership(ledger, job="schedule"):
    with job_ownership(ledger, job) as (path, held):
        if path is None:
            yield held
            return
        flags = os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path, flags, 0o600), "rb") as lock:
            flock(lock, LOCK_EX | LOCK_NB)
            yield


class ScheduledWork:
    """Catch up once on startup and then follow UTC half-minute boundaries."""

    def __init__(self, ledger, *, server=None, clock=time, issue=None):
        if issue is None:
            from taskboard_server.due_work import tick as issue
        self.ledger = ledger
        self.clock = clock
        self.issue = partial(issue, server=server) if server else issue
        self.condition = Condition()
        self.finished = None
        self.jobs = {name: {"status": "starting"} for name in ("full", "deferrals")}

    def snapshot(self):
        with self.condition:
            return self.jobs.copy()

    def before_delivery(self):
        # Let issuance commit first at the boundary. A busy ledger must not
        # block delivery of work that was already committed.
        slot = int(self.clock()) // 30
        with self.condition:
            self.condition.wait_for(lambda: self.finished is not None and self.finished >= slot, timeout=1)

    def _attempt(self, name, at):
        try:
            self.issue(self.ledger, at, deferrals_only=name == "deferrals")
        except Exception:
            # Do not put database errors or ticket content in operator status.
            return {"status": "failed", "slot": at}
        return {"status": "completed", "slot": at}

    def run(self, stop):
        while not stop.is_set():
            now = int(self.clock())
            slot = now // 30
            if slot != self.finished:
                at = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                receipts = {}
                if self.finished is None or slot // 2 != self.finished // 2:
                    receipts["full"] = self._attempt("full", at)
                # A successful full transaction already released deferrals.
                if (not receipts or receipts["full"]["status"] == "failed") and not stop.is_set():
                    receipts["deferrals"] = self._attempt("deferrals", at)
                with self.condition:
                    self.jobs.update(receipts)
                    self.finished = slot
                    self.condition.notify_all()
            stop.wait(max(0, (slot + 1) * 30 - self.clock()))
