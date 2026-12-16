"""Read-only evidence for a pinned or managed board-wide sender."""

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import shlex
import sqlite3
import stat
import subprocess

from notification_worker import _private_json, _roster, schedule_matches, schedule_args
from operator_deploy import checked_main_receipt
from queue_provenance import SHA256
from release_plan import verify_manifest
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


@dataclass(frozen=True)
class ManagedEvidence:
    launch: tuple
    entry: Path
    journals: tuple
    locks: tuple


def _file_key(path):
    info = path.lstat()
    if (not path.is_absolute() or not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise ValueError("Expected a private operator-owned sender file.")
    return os.major(info.st_dev), os.minor(info.st_dev), info.st_ino


def _managed_files(layout, settings, schedule):
    states = [Path(scope["state"]) for scope in settings["scopes"]]
    locks = [state.with_name(state.name + ".lock") for state in states]
    if schedule:
        locks.append(layout.database.with_name(layout.database.name + ".schedule.lock"))
    journals = tuple(map(_file_key, states))
    keys = tuple(map(_file_key, locks))
    if len(set(journals + keys)) != len(journals) + len(keys):
        raise ValueError("Each journal and lock needs its own file.")
    return journals, keys


def _approved_members(layout, settings, plan, managed):
    """Join the independent recovery plan to current ledger and original journal owners."""
    roster = plan["approved_roster"]
    server = settings["server"]
    if (not isinstance(roster, list) or len(roster) != plan["enrolled"]
            or len(settings["scopes"]) != len(roster)
            or not isinstance(server, str) or not server.strip()):
        return False
    approved = {entry["recipient"]: entry for entry in roster}
    if len(approved) != len(roster) or len({entry["owner"] for entry in roster}) != len(roster):
        return False
    with closing(sqlite3.connect(layout.database.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
        db.execute("BEGIN")
        if db.execute("SELECT value FROM board_settings WHERE key='raft_server_id'").fetchone() != (server,):
            return False
        for scope, journal, lock in zip(settings["scopes"], managed.journals, managed.locks):
            subject = scope["recipient"]
            entry = approved.get(subject)
            if (not entry or entry["server"] != server or not isinstance(subject, str) or not subject.strip()
                    or not isinstance(entry["owner"], str) or not entry["owner"].strip()
                    or entry["journal"] != list(journal) or entry["lock"] != list(lock)):
                return False
            owner = db.execute(
                "SELECT ledger_key FROM board_principals WHERE server_id=? AND kind='agent' AND subject=?",
                (server, subject),
            ).fetchone()
            if owner != (entry["owner"],):
                return False
            uri = Path(scope["state"]).as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=0)) as state:
                binding = state.execute("SELECT server, recipient, owner FROM sender WHERE singleton=1").fetchone()
                if binding != (server, subject, entry["owner"]):
                    return False
    return True


def managed_evidence(config, layout, plan, config_path, source, *, read_roster=_private_json):
    """Bind the sender to the checked source before current and active-release move."""
    if "managed" not in plan:
        return None
    directory = layout.releases / source.manifest
    if (plan["managed"] is not True or "release_observation_worker" in config
            or not config.get("notification_worker")
            or type(plan["enrolled"]) is not int or plan["enrolled"] not in (17, 18)
            or plan["directory"] != str(directory) or plan["commit"] != source.commit
            or plan["manifest"] != source.manifest or layout.current.resolve(strict=True) != directory
            or release_info(directory)["commit"] != source.commit):
        raise ValueError("Bind the managed sender to the selected source release.")
    settings = read_roster(Path(plan["scope_config"]), expected_sha256=plan["scope_sha256"])
    journals, locks = _managed_files(layout, settings, schedule_args(config, layout))
    launch = ("/usr/bin/python3", "-B", str(Path(__file__).resolve().with_name("operator_deploy.py")),
              "--config", str(config_path.absolute()), "--run-notification-worker",
              plan["scope_config"], plan["status"])
    return ManagedEvidence(launch, layout.current / "tasks_managed_ready.py", journals, locks)


def identity_matches(plan, python, clients, *, schedule=(), managed=None):
    props = service(plan["unit"])
    pid = plan["pid"]
    if (type(pid) is not int or pid <= 0 or props["ActiveState"] != "active"
            or props["NeedDaemonReload"] != "no" or props["MainPID"] != str(pid)
            or not re.fullmatch("[a-f0-9]{32}", props["InvocationID"])
            or props["InvocationID"] != plan["invocation_id"]
            or not 0 < int(props["ExecMainStartTimestampMonotonic"]) == plan["start_us"]):
        return False
    command = props["ExecStart"]
    if command.count("argv[]=") != 1:
        return False
    launch = shlex.split(command.split("argv[]=", 1)[1].split(" ;", 1)[0])
    if managed is not None:
        if tuple(launch) != managed.launch:
            return False
        entry = managed.entry
    else:
        flag = "--notification-worker-pin"
        if launch.count(flag) != 1:
            return False
        index = launch.index(flag)
        if launch[index + 1:index + 4] != [plan["directory"], plan["manifest"], plan["commit"]]:
            return False
        entry = Path(plan["directory"]) / "tasks_managed_ready.py"
    exe, args = process(pid)
    expected = [python, "-B", entry, "run-service", "--config", plan["scope_config"], "--status", plan["status"]]
    expected.extend(schedule)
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


def fresh_status(path, seconds, *, read_roster=_private_json):
    before = path.stat()
    data = read_roster(path)
    after = path.stat()
    if (not os.path.samestat(before, after) or type(seconds) is not int or seconds <= 0
            or not 0 <= datetime.now(timezone.utc).timestamp() - after.st_mtime <= seconds):
        raise ValueError("Unstable or stale sender status.")
    return data


def worker_matches(config, layout, plan, *, after=None, managed=None, read_roster=_private_json,
                   on_binding_change=None):
    """Compare the same private plan before and after routing. Return no roster or paths."""
    if not plan or type(plan["max_scope_seconds"]) is not int or plan["max_scope_seconds"] <= 0:
        return False
    if ("managed" in plan) != (managed is not None):
        return False
    configured = config.get("notification_worker")
    if configured is not None and any(configured[key] != plan[key] for key in ("unit", "status", "scope_config")):
        return False
    schedule = schedule_args(config, layout)
    directory = Path(plan["directory"])
    digest, commit = plan["manifest"], plan["commit"]
    python = config["slots"]["python"]
    scope_file = Path(plan["scope_config"])
    settings = read_roster(scope_file, expected_sha256=plan["scope_sha256"])
    clients = {scope["client"] for scope in settings["scopes"] if scope["secret"] is None}
    if managed and bool(clients) != ("notification_slot_credential" in config):
        return False
    if (not directory.is_absolute() or directory.resolve(strict=True) != directory
            or not SHA256.fullmatch(digest)
            or not identity_matches(plan, python, clients, schedule=schedule, managed=managed)):
        return False
    receipt = checked_main_receipt(config, commit)
    outcome = _private_json(receipt)
    if (outcome["status"] != "released" or outcome["release_id"] != receipt.stem
            or outcome["commit"] != commit or not outcome["candidate"] == outcome["active"] == digest
            or Path("tasks_managed_ready.py") not in verify_manifest(directory, digest)):
        return False
    # The managed process keeps its startup build when the web metadata moves.
    # An independent worker must still have its own immutable metadata.
    if not managed:
        metadata = release_info(directory)
        if metadata["commit"] != commit or metadata["deployed_at"] != outcome["at"]:
            return False
    elif (_managed_files(layout, settings, schedule) != (managed.journals, managed.locks)
          or not _approved_members(layout, settings, plan, managed)):
        if on_binding_change is not None:
            on_binding_change()
        return False
    status = fresh_status(Path(plan["status"]), plan["max_status_seconds"], read_roster=read_roster)
    if not schedule_matches(status, schedule):
        return False
    scopes, rows = settings["scopes"], status["scopes"]
    count = plan["enrolled"]
    if (not scope_file.is_absolute() or not Path(plan["status"]).is_absolute()
            or not SHA256.fullmatch(plan["scope_sha256"]) or settings["board_wide"] is not True
            or Path(settings["ledger"]).resolve(strict=True) != layout.database
            or status["pid"] != plan["pid"] or status["manifest"] != digest or status["commit"] != commit
            or not 0 < count == len(scopes) == status["enrolled"] == status["active"] == len(rows)
            or _roster(scopes, board_wide=True) != _roster(rows, board_wide=True)):
        return False
    now = datetime.now(timezone.utc)
    for row in rows:
        observed = datetime.fromisoformat(row["observed_at"])
        if (row["scope"] != "board" or row["status"] not in {"idle", "awaiting_idle", "accepted", "already_accepted"}
                or not 0 <= (now - observed).total_seconds() <= plan["max_scope_seconds"]
                or (after is not None and observed <= after)):
            return False
    if managed:
        keys = set(managed.locks)
    else:
        keys = {lock_key(scope["state"]) for scope in scopes}
        if len(keys) != count:
            return False
    return keys <= held_locks(plan["pid"]) and identity_matches(
        plan, python, clients, schedule=schedule, managed=managed)
