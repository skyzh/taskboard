"""Opt-in placement for board-wide jobs in a web worker or a single watcher."""

from contextlib import ExitStack, closing, contextmanager
from functools import partial
import json
import os
from pathlib import Path
import signal
import sys
from threading import Event, Thread
from time import monotonic, time

import tasks_runtime_observations as runtime
from tasks_storage import PostgresUnavailable, job_ledger, require_placement, require_scan_directory, verify_job_ledger, worker_runtime
from taskboard_server import managed_ready_service as service, runtime_directory, sender_journal, sender_stats
from taskboard_server.due_work import tick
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


def load(path, host, *, database=None, postgres_dsn=None, raft=None, credential=None, enforce_placement=False):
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
    if not isinstance(plan["server"], str):
        raise ValueError("Supply a canonical Raft server ID.")
    server, slug = _uuid(plan["server"]), plan["slug"]
    ledger = job_ledger(plan["ledger"], path, serving=host == "server",
                        database=database, postgres_dsn=postgres_dsn)
    if enforce_placement:
        require_placement(ledger, split=host == "watcher" or set(jobs) != selected)
    if not isinstance(slug, str) or not slug:
        raise ValueError("Supply the server slug.")
    if host == "server" and (not raft or raft.get("server_id") != server):
        raise ValueError("Server jobs require this fixed Raft board.")
    if not selected:
        if host == "watcher":
            raise ValueError("No jobs are assigned to the watcher.")
        return None
    verify_job_ledger(ledger, server)
    scopes, secret = [], None
    if "delivery" in selected:
        board, identity, name, scopes = service._config(_path(plan["scope_config"]), job_board=ledger)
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
        require_scan_directory(ledger)
    return Host(path.with_name(path.name + "." + host + ".status"), ledger, server, slug,
                scopes, secret, selected, transfer)


class _JobTerm(Event):
    """Stop this election without stopping the host that must stand for election again."""

    def __init__(self, host, checks, runtime):
        super().__init__()
        self.host = host
        self.checks = checks
        self.runtime = runtime

    @contextmanager
    def connection(self):
        # Pool checkout can span a restart. Verify the old sessions *after* checkout.
        with self.runtime.connection() as db:
            if self.is_set():
                raise PostgresUnavailable
            yield db

    def is_set(self):
        if not super().is_set() and (self.host.stop.is_set() or not all(check() for check in self.checks)):
            self.host.active.clear()
            self.set()
        return super().is_set()

    def wait(self, timeout=None):
        # The status loop wakes every second. Sleeping senders need no extra
        # database probes until their own deadline or a shutdown signal.
        deadline = None if timeout is None else monotonic() + timeout
        while not self.host.stop.is_set():
            remaining = 1 if deadline is None else deadline - monotonic()
            if remaining <= 0:
                break
            if super().wait(min(1, remaining)):
                return True
        return self.is_set()


class Host:
    def __init__(self, status, ledger, server, slug, scopes, secret, selected, transfer):
        self.status, self.ledger = status, ledger
        self.server, self.slug = server, slug
        self.scopes, self.secret = scopes, secret
        self.selected, self.transfer = selected, transfer
        self.stop = Event()
        self.runtime = None
        self.clock = time
        self.state_factory = sender_journal.state_factory
        self.initialize_state = sender_journal.initialize_state
        self.active = Event()
        self.thread = None
        self.ready = None
        self.ready_worker = None

    def add_ready_watcher(self, board, owner, is_idle, notify, emit, **options):
        """Attach the signed agent client before starting this host. Never infer an agent from the server."""
        from taskboard_cli.ready_checkpoint import ReadyWatcher

        if self.ready or self.active.is_set() or self.thread:
            raise ValueError("Configure one Ready watcher before starting the host.")
        self.ready = partial(ReadyWatcher, board, owner, is_idle, notify, emit, **options)

    def _start_ready(self, board, stack):
        from taskboard_server.goal_wake_state import goal_wake_state_factory

        self.ready_worker = self.ready(goal_state_factory=goal_wake_state_factory(board))
        thread = Thread(target=self.ready_worker.start, name="taskboard-ready", daemon=True)
        thread.start()
        stack.callback(thread.join)
        stack.callback(self.ready_worker.stop)

    def health(self):
        if self.stop.is_set():
            return "stopped"
        if self.active.is_set():
            if self.ready_worker and self.ready_worker.health()["status"] in ("failed", "stopped"):
                return "failed"
            return "running"
        if self.thread and not self.thread.is_alive():
            return "failed"
        return "standby"

    def run(self):
        # Take jobs in fixed order. A candidate releases every partial lock before waiting.
        while not self.stop.is_set():
            with ExitStack() as locks:
                try:
                    checks = [locks.enter_context(ownership(self.ledger, job))
                              for job in JOBS if job in self.selected]
                except (BlockingIOError, PostgresUnavailable):
                    pass
                else:
                    try:
                        board = self.runtime or locks.enter_context(closing(worker_runtime(self.ledger, len(self.scopes))))
                        if any(checks):
                            term = _JobTerm(self, checks, board)
                            self._serve(locks, term, term)
                        else:
                            self._serve(locks, board, self.stop)
                            return
                    except PostgresUnavailable:
                        pass
            self.stop.wait(2)

    def _serve(self, locks, board, stop):
        service.require_current_jobs(board)
        if stop.is_set():
            return
        schedule = None
        if "schedule" in self.selected:
            schedule = ScheduledWork(self.ledger, server=self.server, clock=self.clock, issue=partial(tick, runtime=board))
        stats = partial(sender_stats.run, transfer=self.transfer, runtime=board) if "stats" in self.selected else None
        if self.ready:
            self._start_ready(board, locks)
        self.active.set()
        locks.callback(self.active.clear)
        service.serve(self.status, CHECKOUT or PACKAGE, self.ledger, self.server, self.slug,
                      self.scopes, stop, self.secret, stats=stats, scheduled_work=schedule,
                      planned=True, runtime=board, state_factory=self.state_factory,
                      initialize_state=self.initialize_state)

    @contextmanager
    def running(self):
        # Called after Gunicorn forks. Only the elected worker starts job threads.
        self.thread = Thread(target=self.run, name="taskboard-jobs", daemon=True)
        self.thread.start()
        try:
            yield
        finally:
            self.stop.set()
            self.thread.join()


def command(argv=None):
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--plan", required=True)
    parser.add_argument("--slot-credential", nargs=2)
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        host = load(args.plan, "watcher", credential=args.slot_credential, enforce_placement=True)
        with ExitStack() as cleanup:
            for name in (signal.SIGINT, signal.SIGTERM):
                old = signal.signal(name, lambda *_: host.stop.set())
                cleanup.callback(signal.signal, name, old)
            host.run()
    except (KeyError, OSError, TypeError, ValueError):
        parser.exit(1, "Cannot start the configured board jobs. Check the private plan and bindings.\n")
    return 0
