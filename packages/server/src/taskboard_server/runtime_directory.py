"""Collect coarse Stats observations from the board's fixed Raft installation."""

from base64 import b64encode
from collections import Counter
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from fcntl import flock, LOCK_NB, LOCK_SH
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from urllib.parse import urlsplit
from urllib.request import Request
from uuid import uuid4

from raft_auth import _base_url, _BEARER, _canonical_uuid, _RAFT_API_ORIGIN, _send
from taskboard_server.ready_wake_operator import _private_file
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_runtime_observations as runtime
import tasks_storage


INSTALLATION_SETTING = "TASKS_RUNTIME_DIRECTORY_INSTALLATION_ID"
_ACTIVE = ("busy", "idle", "unknown")
_PROCESS_LIMIT = timedelta(seconds=20)
_SLOT_CUTOFF = timedelta(seconds=40)


class DirectoryError(ValueError):
    """A fixed diagnostic that excludes provider documents and credentials."""


class ScanAlreadyClaimed(DirectoryError):
    """Another collector already owns this minute or a later one."""


def _scan_root(db, environ):
    if isinstance(db, tasks_storage.Postgres):
        # The file-backed delivery host cannot share a PostgreSQL board.
        # Keep the original standalone operator unless a claim store is configured.
        if not environ.get("TASKS_RUNTIME_SCAN_DIR"):
            return None
        root = Path(environ["TASKS_RUNTIME_SCAN_DIR"])
    else:
        # Both hosts derive the same state from the board, independent of release paths.
        ledger = Path(db.execute("PRAGMA database_list").fetchone()[2])
        root = ledger.parent / ".taskboard-stats"
        root.mkdir(mode=0o700, exist_ok=True)
    if not root.is_absolute() or not root.is_dir() or root.stat().st_mode & 0o077:
        raise DirectoryError("Stats requires a private scan directory")
    return root


def _claim_scan(root, server, slot):
    # Commit before network I/O. A rolled-back reading still consumes the slot.
    with closing(sqlite3.connect(root / "directory-scans.sqlite", timeout=0.25)) as claims:
        with claims:
            claims.execute("CREATE TABLE IF NOT EXISTS scans (server TEXT PRIMARY KEY, slot TEXT NOT NULL)")
            changed = claims.execute("""
                INSERT INTO scans (server, slot) VALUES (?, ?)
                ON CONFLICT(server) DO UPDATE SET slot = excluded.slot WHERE scans.slot < excluded.slot
            """, (server, runtime.timestamp(slot))).rowcount
            if not changed:
                raise ScanAlreadyClaimed("Stats directory minute already claimed")


class CollectionWindowClosed(DirectoryError):
    """The worker has lost permission to write to this slot."""


def _now():
    return datetime.now(timezone.utc)


def _open_window(moment, window):
    if window is not None and not window[0] <= moment < window[1]:
        raise CollectionWindowClosed("Stats directory window closed")
    return moment


def _bound_writer(db, current, deadline):
    milliseconds = max(1, int((deadline - current).total_seconds() * 1000))
    if isinstance(db, tasks_storage.Postgres):
        budget = f"{milliseconds}ms"
        db.execute("SELECT set_config('lock_timeout', ?, false), set_config('statement_timeout', ?, false)",
                   (budget, budget))
    else:
        db.execute(f"PRAGMA busy_timeout = {milliseconds}")


def _request(origin, path, authorization, transport, body=None):
    headers = {"Accept": "application/json", "Authorization": authorization}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    try:
        status, document = transport(Request(origin + path, headers=headers, data=data))
    except (HTTPException, OSError, ValueError):
        raise DirectoryError("Raft directory request failed") from None
    if status != 200 or not isinstance(document, dict):
        raise DirectoryError("Raft directory request refused or malformed")
    return document


def _read_directory(environ, installation, server, transport):
    origin = _base_url(environ.get("TASKS_RAFT_API_ORIGIN", _RAFT_API_ORIGIN))
    provider = urlsplit(origin)
    client_id = environ.get("TASKS_RAFT_CLIENT_ID")
    secret = environ.get("TASKS_RAFT_CLIENT_SECRET")
    if not client_id or not secret or (provider.scheme != "https"
                                      and provider.hostname not in ("localhost", "127.0.0.1", "::1")):
        raise DirectoryError("Raft directory credentials or origin are invalid")

    basic = "Basic " + b64encode(f"{client_id}:{secret}".encode()).decode()
    lookup = _request(origin, "/api/oauth/installations/lookup", basic, transport, {"server_id": server})
    if (lookup.get("server_id"), lookup.get("installation_id")) != (server, installation):
        raise DirectoryError("Raft directory installation lookup did not match")
    token_reply = _request(origin, "/api/oauth/installation-token", basic, transport, {
        "installation_id": installation, "groups": ["agent"],
    })
    if (token_reply.get("server_id"), token_reply.get("installation_id"), token_reply.get("groups")) != (
        server, installation, ["agent"],
    ):
        raise DirectoryError("Raft directory token binding did not match")
    token = token_reply.get("access_token")
    token_type = token_reply.get("token_type")
    lifetime = token_reply.get("expires_in")
    if (not isinstance(token, str) or not _BEARER.fullmatch(token)
            or not isinstance(token_type, str) or token_type.lower() != "bearer"
            or type(lifetime) is not int or lifetime <= 0):
        raise DirectoryError("Raft directory token response is malformed")

    directory = _request(origin, "/api/app-installation/agents", f"Bearer {token}", transport)
    if directory.get("installation_id") != installation or not isinstance(directory.get("agents"), list):
        raise DirectoryError("Raft directory response did not match the installation")
    return directory["agents"]


def _activity(row):
    activity, status, runtime_kind = row.get("activity"), row.get("status"), row.get("runtime")
    if status == "active" and activity in _ACTIVE:
        return activity
    if (status in ("inactive", "stopped") and "activity" in row and activity is None
            and isinstance(runtime_kind, str) and runtime_kind and runtime_kind != "external"):
        return "inactive"
    return "unknown"


def _enrolled_owners(db, enrollments, roster, server):
    bindings = {row["subject"]: row["ledger_key"] for row in db.execute(
        "SELECT subject, ledger_key FROM board_principals WHERE server_id = ? AND kind = 'agent'", (server,)
    )}
    for project, subjects in enrollments.items():
        project_roster = roster if project == projects.DEFAULT else {}
        if ring1.private(db, project):
            for subject in sorted(subjects & bindings.keys()):
                owner = bindings[subject]
                if any(agent["ledger_key"] == owner for agent in runtime.project_agents(
                    db, project, project_roster, principal=owner
                )):
                    yield project, subject, owner
        else:
            for agent in runtime.project_agents(db, project, project_roster, principal=None):
                subject, owner = agent["subject"], agent["ledger_key"]
                if subject in subjects and bindings.get(subject) == owner:
                    yield project, subject, owner


@contextmanager
def _ownership(transfer, server, enrollments, slot):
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
                or enrollments != {policy["project"]: frozenset(subjects)}):
            raise ValueError("Stats ownership must match the exact enrolled project")
        start, end = runtime.utc(policy["from"]), runtime.utc(policy["until"])
        if start >= end or start.second or end.second or start.microsecond or end.microsecond:
            raise ValueError("Use whole UTC minutes for Stats ownership")
        yield start <= slot < end


class _OrdinaryPlanError(DirectoryError):
    """Neither host may consume a minute under a mismatched ordinary plan."""


def _plan(root, server, enrolled, sender, transfer, slot, installation):
    # Only an explicit operator plan can delegate the ordinary feeds to the sender.
    with os.fdopen(_private_file(root / f"{server}.json"), encoding="utf-8") as source:
        plan = json.load(source)
    if isinstance(plan, dict) and "ordinary" in plan:
        try:
            if set(plan) != {"ordinary", "installation", "assignment", "release_lock"}:
                raise ValueError
            stock = runtime.configuration({"TASKS_RUNTIME_ENROLLMENTS": json.dumps(plan["ordinary"])})
            paths = tuple(Path(plan[key]) for key in ("assignment", "release_lock"))
            if (not stock or stock != enrolled or sum(map(len, stock.values())) != len(plan["ordinary"])
                    or plan["installation"] != installation or not all(path.is_absolute() for path in paths)
                    or paths[0] == paths[1] or (sender and tuple(transfer or ()) != paths)):
                raise ValueError
        except (TypeError, ValueError):
            raise _OrdinaryPlanError("Incompatible ordinary Stats plan") from None
        # All pairs are ordinary. No pilot assignment can add or expire a feed.
        return stock, {}, None
    if not isinstance(plan, dict) or set(plan) != {"stock", "pilot", "assignment", "release_lock"}:
        raise DirectoryError("Invalid Stats plan")
    stock, pilot = (runtime.configuration({"TASKS_RUNTIME_ENROLLMENTS": json.dumps(plan[key])})
                    for key in ("stock", "pilot"))
    paths = tuple(Path(plan[key]) for key in ("assignment", "release_lock"))
    if len(pilot) != 1 or stock.keys() & pilot.keys() or not all(path.is_absolute() for path in paths):
        raise DirectoryError("Invalid Stats project or transfer paths")
    if sender:
        if enrolled != stock | pilot or (stock and not transfer) or (transfer and tuple(transfer) != paths):
            raise DirectoryError("Sender must cover the exact Stats plan and transfer")
    elif enrolled != stock:
        raise DirectoryError("Operator enrollments changed")
    admission = nullcontext(False) if sender and not transfer else _ownership(paths, server, pilot, slot)
    return stock, pilot, admission


def collect(db, environ, *, transport=_send, clock=_now, window=None, run_id=None, sender=False, transfer=None):
    """Poll once outside the ledger transaction. Return only coverage counts."""
    installation = environ.get(INSTALLATION_SETTING)
    if not installation:
        return None
    server = environ.get("TASKS_RAFT_SERVER_ID")
    if not _canonical_uuid(installation) or not _canonical_uuid(server):
        raise DirectoryError("Raft directory requires fixed installation and server IDs")
    enrollments = runtime.configuration(environ)
    roster = projects.parse_roster(environ.get("TASKS_PROJECT_ROSTER")) or {}
    if not enrollments:
        return None

    started = _open_window(clock(), window)
    slot = started.astimezone(timezone.utc).replace(second=0, microsecond=0)
    root = _scan_root(db, environ)
    stock, pilot, admission = enrollments, {}, None
    if sender and root is None:
        raise DirectoryError("Sender requires persistent scan state")
    if root is not None:
        try:
            stock, pilot, admission = _plan(root, server, enrollments, sender, transfer, slot, installation)
        except _OrdinaryPlanError:
            raise
        except (OSError, TypeError, ValueError):
            if sender:
                raise DirectoryError("Missing or incompatible shared Stats plan") from None
            # Missing or invalid opt-in must never interrupt ordinary operator coverage.
        else:
            if not pilot:
                # A stale host must leave this minute available to the healthy peer.
                expected = {(project, subject) for project, subjects in stock.items() for subject in subjects}
                with tasks_storage.read(db):
                    eligible = {(project, subject) for project, subject, _ in
                                _enrolled_owners(db, stock, roster, server)}
                if eligible != expected:
                    raise _OrdinaryPlanError("Ordinary Stats roster does not match the ledger")
        _claim_scan(root, server, slot)
    if window is not None:
        _open_window(clock(), window)
    agents = _read_directory(environ, installation, server, transport)
    observed_at = runtime.timestamp(_open_window(clock(), window))
    run_id = run_id or str(uuid4())
    rows = [row for row in agents if isinstance(row, dict) and _canonical_uuid(row.get("id"))]
    occurrences = Counter(row["id"] for row in rows)
    activities = {row["id"]: _activity(row) for row in rows if occurrences[row["id"]] == 1}

    def project_counts(selected, gate):
        return _record(db, selected, roster, server, activities, occurrences, observed_at, run_id,
                       clock, window, gate)

    # Stock commits first. Preview, a refused assignment or a failed pilot cannot undo it.
    ordinary = project_counts(stock, nullcontext(True)) if stock else None
    if not pilot:
        return ordinary
    try:
        result = project_counts(pilot, admission)
    except (OSError, ValueError, sqlite3.Error):
        if not ordinary:
            raise
        return {**ordinary, "pilot": {"status": "failed"}}
    if not sender:
        return {**ordinary, "pilot": result}
    return {**result, "stock": ordinary} if ordinary else result


def _record(db, enrollments, roster, server, activities, occurrences, observed_at, run_id, clock, window, admission):
    configured = sum(map(len, enrollments.values()))
    counts = dict(eligible=0, missing=0, duplicate=0, recorded=0, already_sampled=0)
    if window is not None:
        _bound_writer(db, _open_window(clock(), window), window[1])
    # Both hosts check ownership after network I/O and holds it through transaction exit.
    with admission as publish, (
        tasks_storage.write(db) if publish else tasks_storage.read(db)
    ):
        if not publish:
            counts["preview"] = 0
        if window is not None:
            _open_window(clock(), window)
        for project, subject, owner in _enrolled_owners(db, enrollments, roster, server):
            counts["eligible"] += 1
            if subject not in activities:
                counts["duplicate" if occurrences[subject] else "missing"] += 1
                continue
            if not publish:
                counts["preview"] += 1
                continue
            recorded = runtime.record_directory(db, project, owner, observed_at, run_id, activities[subject])
            counts["recorded" if recorded else "already_sampled"] += 1
        if window is not None:
            _open_window(clock(), window)
    return {"configured": configured, **counts}


def run_for_tick(as_of, path, *, clock=_now):
    """Reap only the collector after its bounded run and return a terminal receipt."""
    tick = runtime.utc(as_of)
    slot = tick.replace(second=0, microsecond=0)
    started = clock()
    deadline = min(started + _PROCESS_LIMIT, slot + _SLOT_CUTOFF)
    run_id = str(uuid4())
    receipt = {"slot": runtime.timestamp(slot), "run_id": run_id}
    invocation = os.environ.get("INVOCATION_ID", "")
    if re.fullmatch(r"[0-9a-f]{32}", invocation):
        receipt["invocation_id"] = invocation
    can_launch = tick <= started < deadline
    start = {**receipt, "status": "starting" if can_launch else "skipped"}
    print("Taskboard Stats directory start: " + json.dumps(start, sort_keys=True), file=sys.stderr, flush=True)
    remaining = (deadline - clock()).total_seconds()
    if not can_launch or remaining <= 0:
        return {**receipt, "status": "window_closed"}
    command = [sys.executable, "-B", "-m", __name__, str(path) if path is not None else "-",
               slot.isoformat(), deadline.isoformat(), run_id]
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    try:
        child = subprocess.run(command, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, timeout=remaining, check=False)
    except subprocess.TimeoutExpired:
        return {**receipt, "status": "timed_out"}
    except OSError:
        return {**receipt, "status": "launch_failed"}
    if child.returncode:
        return {**receipt, "status": "worker_failed"}
    try:
        return {**receipt, **json.loads(child.stdout)}
    except (TypeError, ValueError):
        return {**receipt, "status": "worker_failed"}


def worker(database, slot, deadline, run_id):
    from tasks_core import live_board_url

    window = (runtime.utc(slot), runtime.utc(deadline))
    errors = (ValueError, RuntimeError, OSError, sqlite3.Error)
    if database == "-":
        from psycopg import Error as PostgresError

        errors += (PostgresError,)
    try:
        _open_window(_now(), window)
        connection = (tasks_storage.Postgres(os.environ.get("TASKS_POSTGRES_DSN")) if database == "-"
                      else tasks_storage.open_sqlite(Path(database)))
        with closing(connection) as db:
            counts = collect(db, os.environ, clock=_now, window=window, run_id=run_id) if live_board_url(db) else None
    except CollectionWindowClosed:
        return {"status": "window_closed"}
    except ScanAlreadyClaimed:
        return {"status": "already_claimed"}
    except DirectoryError:
        return {"status": "directory_failed"}
    except errors:
        return {"status": "configuration_or_ledger_failed"}
    return {"status": "completed", "counts": counts} if counts is not None else {"status": "disabled"}


if __name__ == "__main__":
    print(json.dumps(worker(*sys.argv[1:]), sort_keys=True))
