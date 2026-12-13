"""Verify clean client, CLI, MCP and server wheel installs with synthetic inputs."""

from collections import defaultdict
from contextlib import closing, suppress
import json
import os
import re
from pathlib import Path
import signal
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


def stop_installed_stdio(process_id):
    def stop_group(group):
        with suppress(ProcessLookupError):
            os.killpg(group, signal.SIGKILL)

    try:
        # Freeze the workers before finding the sessions opened by the MCP SDK.
        with suppress(ProcessLookupError):
            os.killpg(process_id, signal.SIGSTOP)
        snapshot = subprocess.check_output(["ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "pgid="],
                                           text=True, timeout=2)
        children = defaultdict(list)
        for row in snapshot.splitlines():
            pid, parent, group = map(int, row.split())
            children[parent].append((pid, group))
        descendants = list(children[process_id])
        for pid, group in descendants:
            descendants.extend(children[pid])
            if pid == group:
                stop_group(group)
    finally:
        stop_group(process_id)


def check_installed_stdio(command, *, cwd, environment, timeout=300):
    started = monotonic()
    # Give the wrapper, test groups and their fixture processes one deadline.
    with subprocess.Popen(command, cwd=cwd, env=environment, start_new_session=True) as process:
        try:
            status = process.wait(timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            stop_installed_stdio(process.pid)
            raise
    if status:
        raise subprocess.CalledProcessError(status, command)
    print(f"Installed MCP replay finished in {monotonic() - started:.3f}s.", flush=True)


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

    def install(name, components, *, locked_server=False, locked_mcp=False):
        venv = directory / name
        if locked_server:
            run(["uv", "sync", "--locked", "--no-dev", "--python", sys.executable],
                cwd=ROOT, environment={**environment, "UV_PROJECT_ENVIRONMENT": str(venv)})
        else:
            run(["uv", "venv", "--python", sys.executable, venv], cwd=directory, environment=environment)
        executable = venv / "bin" / "python"
        if locked_mcp:
            requirements = directory / "mcp-requirements.txt"
            run(["uv", "export", "--locked", "--script", ROOT / "tasks_mcp.py", "--output-file", requirements],
                cwd=ROOT, environment=environment)
            run(["uv", "pip", "sync", "--require-hashes", "--python", executable, requirements],
                cwd=directory, environment=environment)
        run(["uv", "pip", "install", "--python", executable, "--no-deps", "--no-index",
             *(wheel(wheels, component) for component in components)], cwd=directory, environment=environment)
        if locked_mcp:
            run(["uv", "pip", "check", "--python", executable], cwd=directory, environment=environment)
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
    mcp = install("mcp", ("client", "mcp"), locked_mcp=True)
    run([mcp / "taskboard-mcp"], cwd=directory, environment=fixture_env, input="", text=True, capture_output=True)
    run([mcp / "python", "-I", ROOT / "packages/mcp/tests/test_installed_mcp.py"],
        cwd=directory, environment=fixture_env)
    run([mcp / "python", "-I", "-c", "import importlib.util; assert importlib.util.find_spec('taskboard_cli') is None"],
        cwd=directory, environment=environment)

    server = install("server", ("client", "server"), locked_server=True)
    run([mcp / "python", "-I", ROOT / "tools/test_mcp_stdio_timeout.py"], cwd=directory, environment=environment)
    check_installed_stdio(
        [mcp / "python", "-I", ROOT / "tools/test_mcp_stdio.py", "--two-workers"], cwd=directory,
        environment={**environment, "TASKBOARD_MCP_FIXTURE_PYTHON": str(server / "python"),
                     "TASKBOARD_MCP_FIXTURE_ENTRYPOINT": str(mcp / "taskboard-mcp")},
    )
    database = directory / "preview.sqlite3"
    # Seed a pre-service ledger using only modules from the installed server wheel.
    run([server / "python", "-I", "-c", """
from argparse import Namespace
import sqlite3
import sys
import tasks_core

with sqlite3.connect(sys.argv[1]) as ledger:
    ledger.row_factory = sqlite3.Row
    tasks_core.ensure_schema(ledger)
    ticket = Namespace(title="Verify the installed board", dri="Avery", by="Avery",
                       brief="", step="Read installed assets.")
    tasks_core.add_task(ledger, ticket, [])
""", database], cwd=directory, environment=environment)
    with closing(socket.socket()) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    with subprocess.Popen(
        [server / "taskboard-serve", "--db", database, "--local-readonly", "--port", str(port)],
        cwd=directory, env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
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
    checked = run([server / "taskboard-migrate", "--db", database, "check"], cwd=directory,
                  environment=environment, capture_output=True, text=True)
    assert json.loads(checked.stdout)["recorded_revision"] == "0019_attention_wait_links"
    with closing(sqlite3.connect(database)) as ledger:
        ledger.execute("DROP TABLE taskboard_schema_revision")
        ledger.execute("DROP INDEX tasks_dri")
        ledger.execute("DROP TABLE watched_fyi_receipts")
        ledger.execute("DROP TABLE watched_fyi_preferences")
        ledger.execute("DROP TABLE agent_api_usage")
        ledger.execute("DROP TABLE recurring_review_runs")
        ledger.execute("DROP TABLE recurring_review_tickets")
        ledger.execute("ALTER TABLE board_principals DROP COLUMN short_role")
    upgraded = run([server / "taskboard-migrate", "--db", database, "upgrade"], cwd=directory,
                   environment=environment, capture_output=True, text=True)
    assert json.loads(upgraded.stdout)["applied_revision"] == "0019_attention_wait_links"


if __name__ == "__main__":
    with TemporaryDirectory(prefix="taskboard-package-proof-") as temporary:
        check(Path(temporary))
    print("Four clean installs passed. The installed server served React and the preserved SQLite ticket.")
