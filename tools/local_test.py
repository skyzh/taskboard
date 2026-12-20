"""Run checkout tests in a disposable POSIX process group and source copy."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import signal
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
INPUTS = ("pyproject.toml", "uv.lock", "web/package.json", "web/pnpm-lock.yaml", "web/pnpm-workspace.yaml")
UV = ("uv", "sync", "--locked", "--link-mode", "copy", "--group", "lint")
PNPM = ("pnpm", "--dir", "web", "install", "--frozen-lockfile", "--package-import-method=copy")
SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)


class ShutdownError(RuntimeError):
    """Leave run-owned files intact if a command group is still alive."""


def signature(root, extras):
    def version(*command):
        return subprocess.check_output(command, cwd=root, text=True).strip()

    return {
        "inputs": {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in INPUTS},
        "platform": platform.platform(), "arch": platform.machine(),
        "python": [sys.executable, sys.version], "uv": version("uv", "--version"),
        "node": version("node", "--version"), "pnpm": version("pnpm", "--dir", "web", "--version"),
        "options": [*UV, *extras, *PNPM], "format": 1,
    }


def snapshot(root, dest):
    # Include staged additions and current edits. Never copy ignored environments or private scratch.
    dest.mkdir()
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=root).split(b"\0")
    for raw in filter(None, names):
        name = os.fsdecode(raw)
        source = root / name
        if source.is_symlink() or not source.resolve().is_relative_to(root):
            raise ValueError(f"Use regular checkout files for local tests: {name}")
        if source.is_file():
            (dest / name).parent.mkdir(exist_ok=True, parents=True)
            shutil.copy2(source, dest / name)


def cancel(number, _frame):
    raise SystemExit(128 + number)


def group_alive(group):
    # macOS can report EPERM for signal zero while a process is being reaped.
    rows = subprocess.check_output(["ps", "-ax", "-o", "pgid=,stat="], text=True)
    return any(int(pid) == group and not state.startswith("Z")
               for pid, state in (line.split() for line in rows.splitlines() if line.strip()))


def stop_group(child):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(child.pid, sig)
        except ProcessLookupError:
            return
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            child.poll()
            if not group_alive(child.pid):
                return
            time.sleep(0.05)
    raise ShutdownError("Cannot confirm child shutdown.")


@contextmanager
def launching():
    # A signal may arrive after fork but before Popen returns the child.
    # Use temporary handlers so the child inherits no blocked signal mask.
    pending = []

    def defer(number, _frame):
        pending.append(number)

    previous = {}
    try:
        for sig in SIGNALS:
            previous[sig] = signal.signal(sig, defer)
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    if pending:
        cancel(pending[0], None)


def run(command, cwd, env):
    child = None
    try:
        with launching():
            child = subprocess.Popen(command, cwd=cwd, env=env, start_new_session=True)
        status = child.wait()
    finally:
        previous = {sig: signal.signal(sig, signal.SIG_IGN) for sig in SIGNALS}
        try:
            if child is not None:
                stop_group(child)
                child.wait()
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            raise ShutdownError("Cannot verify child shutdown.") from error
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
    if status:
        raise SystemExit(status if status > 0 else 128 - status)


def install(source, directory, extras, env):
    # Keep tool stores but do not inherit install flags or an active project environment.
    env = {k: env[k] for k in ("PATH", "HOME", "TMPDIR", "UV_CACHE_DIR", "PNPM_HOME", "LANG") if k in env}
    env.update(npm_config_userconfig=os.devnull, CI="true")
    for name in INPUTS:
        (directory / name).parent.mkdir(exist_ok=True, parents=True)
        shutil.copy2(source / name, directory / name)
    run([*UV, "--python", sys.executable, *extras], directory, env)
    run(PNPM, directory, env)


def prepare(directory, key):
    # Freeze only a newly installed, independent copy. Never chmod a store hardlink.
    for path in directory.rglob("*"):
        if not path.is_symlink() and path.is_file() and path.stat().st_nlink != 1:
            raise ValueError("Shared installs require private copies.")
    for path in directory.rglob("*"):
        if not path.is_symlink():
            path.chmod(path.stat().st_mode & ~0o222)
    marker = directory / "match.json"
    marker.write_text(json.dumps(key))
    marker.chmod(0o400)
    directory.chmod(0o500)


def matches(shared, key):
    if not shared or not shared.is_dir() or shared.stat().st_mode & 0o222:
        return False
    marker = shared / "match.json"
    if not marker.is_file() or json.loads(marker.read_text()) != key:
        return False
    return all(not path.stat().st_mode & 0o222 for path in shared.rglob("*") if not path.is_symlink())


def remove_owned(path):
    # A failed preparation may already have frozen part of the new tree.
    for directory, _, _ in os.walk(path):
        os.chmod(directory, 0o700)
    shutil.rmtree(path)


def execute(root, scratch, args):
    source = scratch / "source"
    snapshot(root, source)
    extras = [arg for name in sorted(set(args.extra)) for arg in ("--extra", name)]
    env = os.environ.copy()
    for name in ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "PYTHONPATH", "TASKBOARD_TEST_POSTGRES_DSN",
                 "TASKS_POSTGRES_DSN", "TASKS_JOB_PLAN"):
        env.pop(name, None)
    env.update(TMPDIR=str(scratch), PYTHONDONTWRITEBYTECODE="1",
               RUFF_CACHE_DIR=str(scratch / "ruff"), PYTHONNOUSERSITE="1")
    key = signature(source, extras)
    shared = args.shared
    if args.prepare:
        if not shared or args.command:
            raise ValueError("Supply --shared NEW_DIRECTORY and no test command with --prepare.")
        shared.mkdir(mode=0o700)
        try:
            install(source, shared, extras, env)
            prepare(shared, key)
        except ShutdownError:
            raise
        except BaseException:
            remove_owned(shared)
            raise
        return
    if not args.command:
        raise ValueError("Supply a test command after --.")
    if matches(shared, key):
        deps = shared
        print("Matching read-only dependencies", flush=True)
    else:
        deps = scratch / "install"
        print("Private dependency install", flush=True)
        install(source, deps, extras, env)
    modules = source / "web/node_modules"
    modules.mkdir()
    for item in (deps / "web/node_modules").iterdir():
        if not item.name.startswith(".") or item.name == ".bin":
            (modules / item.name).symlink_to(item)
    env["VIRTUAL_ENV"] = str(deps / ".venv")
    env["PATH"] = os.pathsep.join([str(deps / ".venv/bin"), str(modules / ".bin"), env["PATH"]])
    env["XDG_CACHE_HOME"] = str(scratch / "cache")
    env["TMP"] = env["TEMP"] = str(scratch)
    run(args.command, source, env)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shared", type=lambda value: Path(value).resolve())
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--extra", action="append", default=["websocket"])
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.command[:1] == ["--"]:
        args.command.pop(0)
    for sig in SIGNALS:
        signal.signal(sig, cancel)
    scratch = Path(tempfile.mkdtemp(prefix="taskboard-test-"))
    try:
        execute(ROOT, scratch, args)
    except ShutdownError:
        print(f"Retained {scratch}", file=sys.stderr)
        scratch = None
        raise
    finally:
        if scratch:
            shutil.rmtree(scratch)


if __name__ == "__main__":
    main()
