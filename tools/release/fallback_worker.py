"""Read-only evidence for an independently pinned board-wide sender."""

from contextlib import closing
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import shlex
import sqlite3
import stat
import subprocess

from notification_worker import _private_json, _roster
from operator_deploy import checked_main_receipt
from queue_provenance import SHA256
from release_plan import file_hash, verify_manifest
from tasks_release_info import release_info


def service(unit):
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*\.service", unit):
        raise ValueError("Expected one worker service.")
    keys = ("ActiveState", "MainPID", "ExecMainStartTimestampMonotonic", "InvocationID",
            "NeedDaemonReload", "ExecStart")
    output = subprocess.run(["systemctl", "--user", "show", unit, *("--property=" + key for key in keys)],
                            check=True, text=True, capture_output=True, timeout=5).stdout
    return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)


def process(pid):
    directory = Path("/proc") / str(pid)
    return (directory / "exe").resolve(strict=True), (directory / "cmdline").read_bytes().split(b"\0")


def identity_matches(plan, python, clients):
    props = service(plan["unit"])
    pid = plan["pid"]
    if (type(pid) is not int or pid <= 0 or props["ActiveState"] != "active"
            or props["NeedDaemonReload"] != "no" or props["MainPID"] != str(pid)
            or not re.fullmatch("[a-f0-9]{32}", props["InvocationID"])
            or props["InvocationID"] != plan["invocation_id"]
            or not 0 < int(props["ExecMainStartTimestampMonotonic"]) == plan["start_us"]):
        return False
    launch = shlex.split(props["ExecStart"].split("argv[]=", 1)[1].split(" ;", 1)[0])
    flag = "--notification-worker-pin"
    index = launch.index(flag)
    if launch.count(flag) != 1 or launch[index + 1:index + 4] != [
            plan["directory"], plan["manifest"], plan["commit"]]:
        return False
    exe, args = process(pid)
    entry = Path(plan["directory"]) / "tasks_managed_ready.py"
    expected = [python, "-B", entry, "run-service", "--config", plan["scope_config"], "--status", plan["status"]]
    # /proc terminates each argument with NUL. Remove only the final separator.
    if exe != Path(python).resolve(strict=True) or not args or args[-1] != b"":
        return False
    argv = args[:-1]
    if clients:
        if len(clients) != 1 or not argv or not re.fullmatch(rb"[1-9][0-9]{0,9}", argv[-1]):
            return False
        if not 3 <= int(argv[-1]) < 2**31:
            return False
        expected.extend(["--slot-credential", next(iter(clients)), argv[-1]])
    return argv == list(map(os.fsencode, expected))


def lock_table():
    return Path("/proc/locks").read_text()


def held_locks(pid):
    keys = set()
    for line in lock_table().splitlines():
        row = line.split()
        if row[1:5] == ["FLOCK", "ADVISORY", "WRITE", str(pid)]:
            major, minor, inode = row[5].split(":")
            keys.add((int(major, 16), int(minor, 16), int(inode)))
    return keys


def lock_key(state):
    path = Path(state)
    info = path.with_name(path.name + ".lock").lstat()
    if not path.is_absolute() or not stat.S_ISREG(info.st_mode):
        raise ValueError("Expected a regular sender lock.")
    return os.major(info.st_dev), os.minor(info.st_dev), info.st_ino


def fresh_status(path, seconds):
    before = path.stat()
    data = _private_json(path)
    after = path.stat()
    if (not os.path.samestat(before, after) or type(seconds) is not int or seconds <= 0
            or not 0 <= datetime.now(timezone.utc).timestamp() - after.st_mtime <= seconds):
        raise ValueError("Unstable or stale sender status.")
    return data


def read_only(path):
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)


def settled_journal(scope, binding):
    with closing(read_only(Path(scope["state"]))) as state:
        state.execute("BEGIN")
        saved = state.execute(
            "SELECT singleton, ledger, board, server, recipient, owner, app, attempt_event, stopped FROM sender"
        ).fetchall()
        if saved != [(1, *binding, None, None)]:
            return False
        return state.execute("""
            SELECT 1 FROM inbox_batch
            UNION ALL SELECT 1 FROM inbox_recovery_pending
            UNION ALL SELECT 1 FROM ready_backlog_episodes WHERE active = 1 AND accepted = 0
            LIMIT 1
        """).fetchone() is None


def settled_runtime(database, settings, plan):
    """Read one ledger snapshot and each journal separately. The sender can still advance."""
    limit = plan.get("max_runtime_seconds")
    if type(limit) is not int or limit <= 0:
        return False
    server = settings["server"]
    with closing(read_only(database)) as db:
        db.execute("BEGIN")
        board = dict(db.execute("SELECT key, value FROM board_settings WHERE key IN ('live_url', 'raft_server_id')"))
        if server != board["raft_server_id"] or not board["live_url"]:
            return False
        owners = set()
        for scope in settings["scopes"]:
            recipient = scope["recipient"]
            rows = db.execute("""
                SELECT p.ledger_key, r.observed_at
                FROM board_principals p
                LEFT JOIN agent_delivery_enrollments e ON e.owner = p.ledger_key
                JOIN agent_delivery_runtime r ON r.owner = p.ledger_key
                WHERE p.server_id = ? AND p.kind = 'agent' AND p.subject = ?
                  AND (SELECT COUNT(*) FROM agent_delivery_runtime WHERE owner = p.ledger_key) = 1
                  AND COALESCE(e.mechanism, 'raft_app') = 'raft_app'
                  AND r.enrollment_revision = COALESCE(e.revision, 0)
                  AND r.mode = 'raft_app' AND r.state = 'running' AND r.revision = ?
                  AND NOT EXISTS (SELECT 1 FROM goal_wake_receipts g
                                  WHERE g.recipient = p.ledger_key AND g.acceptance = 'pending')
            """, (server, recipient, plan["commit"])).fetchall()
            if len(rows) != 1:
                return False
            owner, observed = rows[0]
            age = datetime.now(timezone.utc) - datetime.fromisoformat(observed)
            if owner in owners or not 0 <= age.total_seconds() <= limit:
                return False
            owners.add(owner)
            binding = (str(database), board["live_url"].rstrip("/"), server, recipient, owner, scope["client"])
            if not settled_journal(scope, binding):
                return False
    return True


def worker_matches(config, layout, plan):
    """Compare the same private plan before and after routing. Return no roster or paths."""
    if not plan or type(plan["max_scope_seconds"]) is not int or plan["max_scope_seconds"] <= 0:
        return False
    configured = config.get("notification_worker")
    if configured is not None and any(configured[key] != plan[key] for key in ("unit", "status", "scope_config")):
        return False
    directory = Path(plan["directory"])
    digest, commit = plan["manifest"], plan["commit"]
    python = config["slots"]["python"]
    scope_file = Path(plan["scope_config"])
    settings = _private_json(scope_file)
    clients = {scope["client"] for scope in settings["scopes"] if scope["secret"] is None}
    if (not directory.is_absolute() or directory.resolve(strict=True) != directory
            or not SHA256.fullmatch(digest) or not identity_matches(plan, python, clients)):
        return False
    receipt = checked_main_receipt(config, commit)
    outcome = _private_json(receipt)
    metadata = release_info(directory)
    if (outcome["status"] != "released" or outcome["release_id"] != receipt.stem
            or outcome["commit"] != commit or not outcome["candidate"] == outcome["active"] == digest
            or Path("tasks_managed_ready.py") not in verify_manifest(directory, digest)
            or metadata["commit"] != commit
            or metadata["deployed_at"] != outcome["at"]):
        return False
    status = fresh_status(Path(plan["status"]), plan["max_status_seconds"])
    scopes, rows = settings["scopes"], status["scopes"]
    count = plan["enrolled"]
    if (not scope_file.is_absolute() or not Path(plan["status"]).is_absolute()
            or file_hash(scope_file) != plan["scope_sha256"] or settings["board_wide"] is not True
            or Path(settings["ledger"]).resolve(strict=True) != layout.database
            or status["pid"] != plan["pid"] or status["manifest"] != digest or status["commit"] != commit
            or not 0 < count == len(scopes) == status["enrolled"] == status["active"] == len(rows)
            or _roster(scopes, board_wide=True) != _roster(rows, board_wide=True)):
        return False
    now = datetime.now(timezone.utc)
    for row in rows:
        if (row["scope"] != "board" or row.get("pending") is not False
                or row["status"] not in {"idle", "awaiting_idle", "accepted", "already_accepted"}
                or not 0 <= (now - datetime.fromisoformat(row["observed_at"])).total_seconds()
                <= plan["max_scope_seconds"]):
            return False
    keys = {lock_key(scope["state"]) for scope in scopes}
    return (len(keys) == count and keys <= held_locks(plan["pid"])
            and settled_runtime(layout.database, settings, plan) and identity_matches(plan, python, clients))
