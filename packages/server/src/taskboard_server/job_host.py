"""Opt-in placement for board-wide jobs in a web worker or a single watcher."""

from contextlib import ExitStack, closing, contextmanager
from functools import partial
import json
import os
from pathlib import Path
import signal
import sqlite3
import sys
from threading import Event, Thread

import tasks_runtime_observations as runtime
from tasks_storage import open_sqlite
from taskboard_server import managed_ready_service as service, runtime_directory, sender_stats
from taskboard_server.paths import CHECKOUT, PACKAGE
from taskboard_server.ready_wake_operator import _Parser, _private_file, _uuid
from taskboard_server.scheduled_work import ScheduledWork, ownership


HOSTS = ("server", "watcher")
JOBS = ("schedule", "delivery", "stats")


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Assign each job once.")
    return result


def _path(value):
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError("Job paths must be absolute.")
    return Path(value)


def _check_binding(ledger, server):
    # Scheduling starts independently of Raft I/O. Never initialize or repin a ledger here.
    try:
        with closing(open_sqlite(ledger, write_existing=False)) as db:
            bindings = dict(db.execute(
                "SELECT key, value FROM board_settings "
                "WHERE key IN ('raft_server_id', 'marketplace_server_id', 'oidc_issuer')"
            ))
    except sqlite3.Error as error:
        raise ValueError("Cannot read the board binding.") from error
    if bindings != {"raft_server_id": server}:
        raise ValueError("Jobs require an existing fixed Raft board matching the plan.")


def load(path, host, *, database=None, raft=None, credential=None):
    """Validate the common plan, loading credentials only for local delivery."""
    path = _path(str(path))
    directory = path.parent.stat()
    if directory.st_uid != os.geteuid() or directory.st_mode & 0o077:
        raise ValueError("Keep the job plan in an operator-owned private directory.")
    with os.fdopen(_private_file(path), encoding="utf-8") as source:
        plan = json.load(source, object_pairs_hook=_unique)
    required = {"default", "jobs", "ledger", "server", "slug"}
    if (not isinstance(plan, dict) or plan.keys() - {"scope_config", "stats_transfer"} != required
            or plan["default"] not in HOSTS or host not in HOSTS):
        raise ValueError("Choose server or watcher and supply a complete job plan.")
    jobs = plan["jobs"]
    if (not isinstance(jobs, dict) or not jobs or jobs.keys() - set(JOBS)
            or any(owner not in (*HOSTS, "default") for owner in jobs.values())
            or ("delivery" in jobs) != ("scope_config" in plan)
            or ("stats" in jobs) != ("stats_transfer" in plan)):
        raise ValueError("Supply one owner and matching options for each enabled job.")
    transfer = plan.get("stats_transfer")
    if "stats" in jobs:
        if not isinstance(transfer, list) or len(transfer) != 2:
            raise ValueError("Supply the Stats assignment and release lock.")
        transfer = tuple(map(_path, transfer))
    selected = {job for job, target in jobs.items()
                if (plan["default"] if target == "default" else target) == host}
    ledger = _path(plan["ledger"]).resolve(strict=True)
    if not isinstance(plan["server"], str):
        raise ValueError("Supply a canonical Raft server ID.")
    server, slug = _uuid(plan["server"]), plan["slug"]
    if not ledger.is_file() or not isinstance(slug, str) or not slug:
        raise ValueError("Supply the existing SQLite ledger and server slug.")
    if host == "server" and (not database or Path(database).resolve(strict=True) != ledger
                             or not raft or raft.get("server_id") != server):
        raise ValueError("Server jobs require this fixed Raft board and its SQLite ledger.")
    if not selected:
        if host == "watcher":
            raise ValueError("No jobs are assigned to the watcher.")
        return None
    _check_binding(ledger, server)
    scopes, secret = [], None
    if "delivery" in selected:
        board, identity, name, scopes = service._config(_path(plan["scope_config"]))
        if (board, identity, name) != (ledger, server, slug) or not scopes[0].board_wide:
            raise ValueError("Delivery requires matching board-wide enrollment.")
        clients = {scope.client for scope in scopes if scope.secret is None}
        if host == "server" and clients:
            if clients != {raft["client_id"]} or not raft["client_secret"]:
                raise ValueError("Delivery must use the serving app client.")
            secret = raft["client_secret"]
        else:
            secret = service._read_slot_credential(scopes, credential)
    elif credential:
        raise ValueError("Only the delivery host needs a slot credential.")
    if "stats" in selected:
        if (os.environ.get("TASKS_RAFT_SERVER_ID") != server
                or not runtime.configuration(os.environ)
                or not os.environ.get(runtime_directory.INSTALLATION_SETTING)):
            raise ValueError("Bind the Stats host to the configured server, installation and enrollments.")
        _uuid(os.environ[runtime_directory.INSTALLATION_SETTING])
    return Host(path.with_name(path.name + "." + host + ".status"), ledger, server, slug,
                scopes, secret, selected, transfer)


class Host:
    def __init__(self, status, ledger, server, slug, scopes, secret, selected, transfer):
        self.status, self.ledger = status, ledger
        self.server, self.slug = server, slug
        self.scopes, self.secret = scopes, secret
        self.selected, self.transfer = selected, transfer
        self.stop = Event()

    def run(self):
        # Take jobs in fixed order. A candidate releases every partial lock before waiting.
        while not self.stop.is_set():
            with ExitStack() as locks:
                try:
                    for job in JOBS:
                        if job in self.selected:
                            locks.enter_context(ownership(self.ledger, job))
                except BlockingIOError:
                    pass
                else:
                    schedule = ScheduledWork(self.ledger) if "schedule" in self.selected else None
                    stats = partial(sender_stats.run, transfer=self.transfer) if "stats" in self.selected else None
                    service.serve(self.status, CHECKOUT or PACKAGE, self.ledger, self.server, self.slug,
                                  self.scopes, self.stop, self.secret, stats=stats, scheduled_work=schedule,
                                  planned=True)
                    return
            self.stop.wait(2)

    @contextmanager
    def running(self):
        # Called after Gunicorn forks. Only the elected worker starts job threads.
        thread = Thread(target=self.run, name="taskboard-jobs", daemon=True)
        thread.start()
        try:
            yield
        finally:
            self.stop.set()
            thread.join()


def command(argv=None):
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--plan", required=True)
    parser.add_argument("--slot-credential", nargs=2)
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        host = load(args.plan, "watcher", credential=args.slot_credential)
        with ExitStack() as cleanup:
            for name in (signal.SIGINT, signal.SIGTERM):
                old = signal.signal(name, lambda *_: host.stop.set())
                cleanup.callback(signal.signal, name, old)
            host.run()
    except (KeyError, OSError, TypeError, ValueError):
        parser.exit(1, "Cannot start the configured board jobs. Check the private plan and bindings.\n")
    return 0
