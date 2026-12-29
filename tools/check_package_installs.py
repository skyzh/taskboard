"""Verify clean client, CLI and server wheel installs with synthetic inputs."""

from contextlib import closing
import json
import os
import re
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.error import URLError
from urllib.request import urlopen

from build_packages import build
from checkout import ROOT


def run(args, *, cwd, environment, timeout=90, **kwargs):
    return subprocess.run(args, cwd=cwd, env=environment, check=True, timeout=timeout, **kwargs)


def wheel(directory, component):
    return next(directory.glob(f"taskboard_{component}-*.whl"))


def check(directory):
    wheels = directory / "wheels"
    build(wheels)
    environment = {key: value for key, value in os.environ.items() if not key.startswith(("TASKS_", "TASKBOARD_"))}
    shim = directory / "bin"
    shim.mkdir()
    raft = shim / "raft"
    raft.write_text(f"""#!{sys.executable}
import json
import sys
assert sys.argv[1:5] == ["integration", "invoke", "--service", "fixture-board"]
assert sys.argv[6] == "context"
actor = {{"id": "raft:agent:fixture", "name": "Avery", "username": "avery", "kind": "agent"}}
print(json.dumps({{"ok": True, "data": {{"result": {{"actor": actor, "board": "https://example.test/tasks/"}}}}}}))
""")
    raft.chmod(0o700)
    fixture_env = {**environment, "PATH": os.pathsep.join((str(shim), environment["PATH"])),
                   "TASKS_RAFT_SERVICE": "fixture-board"}

    def install(name, components, *, locked_server=False):
        venv = directory / name
        if locked_server:
            run(["uv", "sync", "--locked", "--no-dev", "--python", sys.executable],
                cwd=ROOT, environment={**environment, "UV_PROJECT_ENVIRONMENT": str(venv)})
        else:
            run(["uv", "venv", "--python", sys.executable, venv], cwd=directory, environment=environment)
        executable = venv / "bin" / "python"
        run(["uv", "pip", "install", "--python", executable, "--no-deps", "--no-index",
             *(wheel(wheels, component) for component in components)], cwd=directory, environment=environment)
        return venv / "bin"

    client = install("client", ("client",))
    run([client / "python", "-I", "-c", "from taskboard_client import SharedBoard; assert SharedBoard('sample').service == 'sample'"],
        cwd=directory, environment=fixture_env)
    cli = install("cli", ("client", "cli"))
    for mode in ([], ["--shared"]):
        result = run([cli / "tasks", *mode, "context"], cwd=directory, environment=fixture_env,
                     capture_output=True, text=True)
        assert "Avery" in result.stdout and "https://example.test/tasks/" in result.stdout
    rejected = subprocess.run(
        [cli / "tasks", "--db", directory / "unused.sqlite3", "show", "T-1"], cwd=directory,
        env=fixture_env, capture_output=True, text=True, timeout=10,
    )
    assert rejected.returncode == 2 and "require a running Taskboard server" in rejected.stderr
    assert not (directory / "unused.sqlite3").exists()
    run([cli / "python", "-I", "-c", "import importlib.util; assert importlib.util.find_spec('tasks_core') is None"],
        cwd=directory, environment=environment)
    server = install("server", ("client", "server"), locked_server=True)
    database = directory / "preview.sqlite3"
    # Seed a pre-service ledger using only modules from the installed server wheel.
    run([server / "python", "-I", "-c", """
from argparse import Namespace
import sqlite3
import sys
import tasks_core
from taskboard_server.migrations.settings import CREATE_SETTINGS

with sqlite3.connect(sys.argv[1]) as ledger:
    ledger.row_factory = sqlite3.Row
    # The predecessor created settings before seeding its first ticket.
    ledger.execute(CREATE_SETTINGS)
    tasks_core.ensure_schema(ledger)
    ticket = Namespace(title="Verify the installed board", dri="Avery", by="Avery",
                       brief="", step="Read installed assets.")
    tasks_core.add_task(ledger, ticket, [])
""", database], cwd=directory, environment=environment)

    def rows(path):
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            return (db.execute("SELECT * FROM tasks ORDER BY id").fetchall(),
                    db.execute("SELECT * FROM events ORDER BY id").fetchall())

    original = rows(database)
    assert len(original[0]) == len(original[1]) == 1
    seed = database.read_bytes()
    scratch = directory / "scratch"
    scratch.mkdir()
    with closing(socket.socket()) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    with subprocess.Popen(
        [server / "taskboard-serve", "--db", database, "--local-readonly", "--port", str(port)],
        cwd=directory, env={**environment, "TMPDIR": str(scratch)}, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    ) as process:
        try:
            origin = f"http://127.0.0.1:{port}/"
            deadline = monotonic() + 12
            while monotonic() < deadline and process.poll() is None:
                try:
                    with urlopen(origin, timeout=1) as response:
                        markup = response.read().decode()
                    break
                except URLError:
                    sleep(0.05)
            else:
                raise RuntimeError("The installed server did not start.")
            assert "Taskboard" in markup
            assert len(list(scratch.glob("taskboard-preview-*"))) == 1
            for asset in re.findall(r'(?:href|src)="\./(assets/[^"]+)"', markup):
                with urlopen(origin + asset, timeout=2) as response:
                    assert response.read(1)
            with urlopen(origin + "assets/licenses/lucide-react.LICENSE", timeout=2) as response:
                assert response.read(1)
            with urlopen(origin + "api/v1/tasks/1", timeout=2) as response:
                assert json.load(response)["task"]["note"] == "Read installed assets."
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)
    assert not list(scratch.glob("taskboard-preview-*"))
    assert database.read_bytes() == seed and rows(database) == original

    # Migration needs service initialization. Keep the pre-service refusals
    # separate from the recovery exercise on a second, closed seed.
    for operation in ("check", "upgrade"):
        refusal = subprocess.run([server / "taskboard-migrate", "--db", database, operation],
                                 cwd=directory, env=environment, capture_output=True, text=True, timeout=15)
        assert refusal.returncode == 1
        assert refusal.stderr.strip() == "Taskboard schema migration: Initialize a Taskboard ledger before checking its schema."
        assert database.read_bytes() == seed and rows(database) == original

    database = directory / "recovery.sqlite3"
    database.write_bytes(seed)
    run([server / "python", "-I", "-c", """
from pathlib import Path
import sys
import tasks_service
tasks_service.prepare(Path(sys.argv[1]), "https://fixture.invalid/tasks/", None,
                      initial_project=("T", "Taskboard"), require_initial=True)
""", database], cwd=directory, environment=environment)
    assert rows(database) == original
    # Exercise the scheduled service from the installed wheel without Raft or timers.
    run([server / "python", "-I", "-c", """
from pathlib import Path
import sys
from taskboard_server.scheduled_work import ownership
from taskboard_server.due_work import tick
from taskboard_server.managed_ready_service import command

ledger = Path(sys.argv[1])
with ownership(ledger):
    tick(ledger, "2030-04-01T17:00:00Z")
    tick(ledger, "2030-04-01T17:00:30Z", deferrals_only=True)
""", database], cwd=directory, environment=environment)
    checked = run([server / "taskboard-migrate", "--db", database, "check"], cwd=directory,
                  environment=environment, capture_output=True, text=True)
    assert json.loads(checked.stdout)["recorded_revision"] == "0030_legacy_create_receipts"
    def recovery_objects(db):
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_schema")}
        columns = {row[1] for row in db.execute("PRAGMA table_info(board_principals)")}
        expected = {"taskboard_schema_revision", "tasks_dri", "watched_fyi_receipts",
                    "watched_fyi_preferences", "agent_api_usage", "recurring_review_runs",
                    "recurring_review_tickets"}
        return len(expected & names) + int("short_role" in columns)

    with closing(sqlite3.connect(database)) as ledger:
        assert recovery_objects(ledger) == 8
        ledger.execute("DROP TABLE taskboard_schema_revision")
        ledger.execute("DROP INDEX tasks_dri")
        ledger.execute("DROP TABLE watched_fyi_receipts")
        ledger.execute("DROP TABLE watched_fyi_preferences")
        ledger.execute("DROP TABLE agent_api_usage")
        ledger.execute("DROP TABLE recurring_review_runs")
        ledger.execute("DROP TABLE recurring_review_tickets")
        ledger.execute("ALTER TABLE board_principals DROP COLUMN short_role")
        assert recovery_objects(ledger) == 0
    upgraded = run([server / "taskboard-migrate", "--db", database, "upgrade"], cwd=directory,
                   environment=environment, capture_output=True, text=True)
    assert json.loads(upgraded.stdout)["applied_revision"] == "0030_legacy_create_receipts"
    recovered = run([server / "taskboard-migrate", "--db", database, "check"], cwd=directory,
                    environment=environment, capture_output=True, text=True)
    assert json.loads(recovered.stdout)["recorded_revision"] == "0030_legacy_create_receipts"
    assert rows(database) == original
    with closing(sqlite3.connect(database)) as ledger:
        assert recovery_objects(ledger) == 8


if __name__ == "__main__":
    with TemporaryDirectory(prefix="taskboard-package-proof-") as temporary:
        check(Path(temporary))
    print("Three clean installs passed. The installed server served React and the preserved SQLite ticket.")
