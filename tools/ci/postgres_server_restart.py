"""Exercise the normal Waitress command across loss of the CI PostgreSQL service."""

import argparse
from contextlib import ExitStack, closing, contextmanager
from functools import partial
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from urllib.request import Request
from unittest.mock import patch
from uuid import uuid4

from tools.checkout import ROOT, add_packages, add_tests

add_packages("client", "cli", "server")
add_tests()

from flask import Flask, request
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from werkzeug.serving import make_server

from tasks_storage import Postgres, PostgresUnavailable
from test_tasks_service import BASE, CLIENT, PORTAL_FIXTURE, PORTAL_HEADER, SERVER, FixtureRaft


TIMEOUT = 20


def expect(condition, message):
    if not condition:
        raise AssertionError(message)


@contextmanager
def fixture_provider():
    provider = FixtureRaft()
    app = Flask(__name__)

    @app.post("/api/oauth/token")
    @app.get("/api/oauth/userinfo")
    def oauth():
        data = request.get_data() if request.method == "POST" else None
        status, payload = provider(Request(request.url, data=data, headers=dict(request.headers)))
        return payload, status

    with make_server("127.0.0.1", 0, app) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(timeout=5)


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@contextmanager
def waitress_server(source, scratch, name, environment, port):
    with (scratch / f"{name}.log").open("w+") as log:
        command = [sys.executable, "-B", "tasks", "--postgres", "serve", "--port", str(port),
                   "--config", scratch / "board.toml"]
        process = subprocess.Popen(command, cwd=source, env=environment, stdout=log, stderr=subprocess.STDOUT)
        try:
            yield process
        except BaseException:
            log.seek(0)
            print(log.read(), file=sys.stderr, end="")
            raise
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


class Board:
    def __init__(self, port):
        self.port = port
        self.cookie = None

    def exchange(self, path, data=None):
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=5)) as connection:
            headers = {PORTAL_HEADER: PORTAL_FIXTURE}
            if self.cookie is not None:
                headers["Cookie"] = self.cookie
            if data is not None:
                headers["Content-Type"] = "application/json"
                headers["Origin"] = f"https://127.0.0.1:{self.port}"
            connection.request("GET" if data is None else "POST", BASE + path,
                               None if data is None else json.dumps(data), headers)
            with connection.getresponse() as response:
                return response.status, response.read(), response.getheader("Set-Cookie")

    def read(self, path, status=200, data=None):
        actual, body, _ = self.exchange(path, data)
        expect(actual == status, f"{path} returned HTTP {actual}, expected {status}: {body[:180]!r}")
        return json.loads(body)

    def sign_in(self):
        status, _, cookie = self.exchange("/auth/callback?code=Avery")
        expect(status == 200 and cookie, f"Fixture sign-in returned HTTP {status}.")
        self.cookie = cookie.split(";", 1)[0]

    def action(self, action, *, data=None, status=200):
        return self.read("/api/v1/raft/" + action, status, data)

    def ticket(self):
        item = self.action("task?id=T-1")["task"]
        return tuple(item[name] for name in ("key", "title", "dri", "state"))

    def history(self):
        items = self.action("task-activity?id=T-1")["items"]
        return [tuple(event[name] for name in ("id", "action", "actor", "note")) for event in items]

    def await_status(self, process, path, status):
        deadline = monotonic() + TIMEOUT
        last = None
        while process.poll() is None and monotonic() < deadline:
            try:
                last, _, _ = self.exchange(path)
                if last == status:
                    return
            except OSError:
                pass
            sleep(0.1)
        raise AssertionError(f"{path} expected HTTP {status}, last HTTP {last}, Waitress exit {process.poll()}.")

    def assert_outage(self, process):
        self.await_status(process, "/healthz", 200)
        for path in ("/readyz", "/api/v1/raft/task?id=T-1"):
            response = self.read(path, 503)
            expect(response["code"] == "POSTGRES_UNAVAILABLE", f"{path} lacked a PostgreSQL recovery response.")


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=15).strip()


def await_postgres(dsn):
    dsn = make_conninfo(dsn, connect_timeout=1)
    deadline = monotonic() + TIMEOUT
    while True:
        try:
            with closing(Postgres(dsn)) as db:
                db.execute("SELECT 1").fetchone()
            return
        except PostgresUnavailable:
            if monotonic() >= deadline:
                raise
            sleep(0.1)


@contextmanager
def database_off(container, dsn):
    try:
        docker("stop", "--timeout", "4", container)
        yield
    finally:
        docker("start", container)
        await_postgres(dsn)


@contextmanager
def restart_schema(database):
    # A connection created during fixture setup cannot survive the restart.
    schema = "restart_" + uuid4().hex
    with closing(Postgres(database)) as db:
        db.execute(f"CREATE SCHEMA {schema}")
    try:
        yield make_conninfo(database, options=f"-c search_path={schema}")
    finally:
        with closing(Postgres(database)) as db:
            db.execute(f"DROP SCHEMA {schema} CASCADE")


def await_jobs(condition, message):
    deadline = monotonic() + TIMEOUT
    while not condition():
        expect(monotonic() < deadline, message)
        sleep(0.05)


def restart_jobs(scratch, dsn, outage):
    """Run actual scheduler transactions on two hosts across a session reset."""
    import tasks_service
    from taskboard_server import job_host
    from tasks_storage import ScheduleBoard

    tasks_service.prepare_postgres(dsn, "https://fixture.example/tasks/", SERVER,
                                   initial_project=("T", "Restart fixture"))
    hosts = []
    receipts = []
    tick = job_host.tick

    def record(ledger, *args, **kwargs):
        tick(ledger, *args, **kwargs)
        receipts.append(ledger.plan.name)

    for name in ("first", "second"):
        ledger = ScheduleBoard(scratch / name, dsn)
        host = job_host.Host(scratch / (name + ".status"), ledger, SERVER, "fixture", [], None, {"schedule"}, None)
        # Advance one half-minute slot each second, with a one-second wait.
        host.clock = lambda: 1798500029 + int(monotonic()) * 30
        hosts.append(host)
    first, second = hosts
    with patch.object(job_host, "tick", record), first.running():
        await_jobs(lambda: receipts and first.health() == "running", "First scheduler never committed.")
        with outage:
            await_jobs(lambda: first.health() == "standby", "First host retained ownership during outage.")
        with second.running():
            receipts.clear()
            await_jobs(lambda: len(receipts) >= 4, "No scheduler after restart.")
            expect(len(set(receipts)) == 1, f"Two schedulers committed after restart: {receipts}")
            owner, standby = (first, second) if receipts[0] == "first" else (second, first)
            expect(owner.health() == "running" and standby.health() == "standby", "Unexpected scheduler health.")
            owner.stop.set()
            await_jobs(lambda: owner.health() == "stopped" and standby.health() == "running"
                       and receipts[-1] == standby.ledger.plan.name, "Standby never committed after handoff.")
    print("PostgreSQL two-host scheduler restart and handoff passed.")


def restart_direct(scratch, dsn, outage):
    """Replace a direct service with a planned scheduler. Only delivery is stubbed."""
    from concurrent.futures import Future
    from taskboard_server import due_work, job_host, managed_ready_service as service, scheduled_work
    from tasks_storage import ScheduleBoard

    config = scratch / "direct"
    (scratch / "SHA256SUMS").write_text("fixture\n")
    scope = dict(project=None, recipient=SERVER, client="app", secret=str(scratch / "unused"),
                 state=str(scratch / "journal"), goals=True, batches=True)
    config.write_text(json.dumps(dict(ledger="postgres", server=SERVER, slug="fixture",
                                      board_wide=True, scopes=[scope])))
    config.chmod(0o600)
    planned = job_host.Host(scratch / "planned.status", ScheduleBoard(scratch / "planned", dsn),
                            SERVER, "fixture", [], None, {"schedule"}, None)
    planned.clock = lambda: 1798500029 + int(monotonic()) * 30
    receipts = []
    tick = due_work.tick
    result = Future()

    def record(ledger, *args, **kwargs):
        tick(ledger, *args, **kwargs)
        receipts.append(ledger.plan.name)

    def delivery(ledger, server, slug, enrolled, stop, *args, **kwargs):
        try:
            await_jobs(lambda: receipts and receipts[0] == "direct", "Direct scheduler never committed.")
            with outage:
                sleep(1.5)
            receipts.clear()
            with planned.running():
                await_jobs(lambda: receipts.count("planned") >= 3, "Planned scheduler never committed.")
                expect(set(receipts) == {"planned"}, f"Stale direct scheduler committed: {receipts}")
                expect(stop.is_set() and planned.health() == "running", "Direct service did not stand down.")
            result.set_result(True)
        except BaseException as error:
            result.set_exception(error)
        finally:
            stop.set()

    with (patch.dict(os.environ, TASKS_POSTGRES_DSN=dsn),
          patch.object(service, "_verify_raft_server", return_value=None),
          patch.object(service, "_run_scope", delivery),
          patch.object(due_work, "tick", record), patch.object(job_host, "tick", record),
          patch.object(scheduled_work, "ScheduledWork", partial(scheduled_work.ScheduledWork, clock=planned.clock))):
        code = service.command(["--config", str(config), "--status", str(scratch / "direct.status"),
                                "--scheduled-work"], release=scratch)
    result.result(timeout=TIMEOUT)
    expect(code == 1, "Direct service must report lost ownership.")
    print("PostgreSQL direct service to planned scheduler restart passed.")


def run(container, database, predecessor, candidate):
    connection = conninfo_to_dict(database)
    ports = json.loads(docker("inspect", "--format", "{{json .HostConfig.PortBindings}}", container))
    binding = {"HostIp": "127.0.0.1", "HostPort": connection.get("port")}
    expect(connection.get("host") == "127.0.0.1" and binding in ports.get("5432/tcp", []),
           "The disposable PostgreSQL container needs a fixed published loopback port.")
    started = monotonic()
    with ExitStack() as stack:
        scratch = Path(stack.enter_context(TemporaryDirectory(prefix="taskboard-postgres-restart-")))
        dsn = stack.enter_context(restart_schema(database))
        provider = stack.enter_context(fixture_provider())
        port = free_port()
        board = Board(port)
        environment = {
            **{name: value for name, value in os.environ.items() if not name.startswith("TASKS_")},
            "TASKS_POSTGRES_DSN": dsn,
            "TASKS_PUBLIC_URL": f"https://127.0.0.1:{port}{BASE}",
            "TASKS_PORTAL_UPSTREAM_TOKEN": PORTAL_FIXTURE,
            "TASKS_RAFT_API_ORIGIN": provider,
            "TASKS_RAFT_SERVER_ID": SERVER,
            "TASKS_RAFT_CLIENT_ID": CLIENT,
            "TASKS_RAFT_CLIENT_SECRET": "synthetic-fixture-only",
            "TASKS_RAFT_SESSION_DIR": str(scratch / "sessions"),
        }
        (scratch / "board.toml").write_text('[initial_project]\nprefix = "T"\ntitle = "Restart fixture"\n')
        with waitress_server(predecessor, scratch, "predecessor", environment, port) as old:
            board.await_status(old, "/healthz", 200)
            board.sign_in()
            board.action("create-task", data={"title": "Fictional restart ticket", "step": "Verify recovery."})
            board.action("record-activity", data={"id": "T-1", "note": "Activity before PostgreSQL restart."})
            actor = board.action("context")["actor"]["id"]
            ticket, history = board.ticket(), board.history()

        with ExitStack() as serving:
            with database_off(container, dsn):
                process = serving.enter_context(waitress_server(candidate, scratch, "candidate", environment, port))
                board.assert_outage(process)
            board.await_status(process, "/readyz", 200)
            expect(board.ticket() == ticket and board.history() == history, "Cold recovery changed the prior ticket.")

            with database_off(container, dsn):
                board.assert_outage(process)
            board.await_status(process, "/readyz", 200)
            expect(board.action("context")["actor"]["id"] == actor, "Warm recovery lost the signed principal.")
            expect(board.ticket() == ticket and board.history() == history, "Warm recovery changed the prior ticket.")

            note = "One signed receipt after PostgreSQL restart."
            receipt = board.action("record-activity", data={"id": "T-1", "note": note})
            expect(receipt["receipt"].startswith("T-1"), "The signed write did not return the ticket receipt.")
            after = board.history()
            expect([entry for entry in after if entry[-1] == note] == [after[0]] and
                   after[0][2] == actor and after[1:] == history,
                   "The signed write must add one attributed Activity entry and retain prior history.")
            expect(process.poll() is None, "Waitress exited after PostgreSQL recovery.")
        with restart_schema(database) as jobs_dsn:
            restart_jobs(scratch, jobs_dsn, database_off(container, jobs_dsn))
            restart_direct(scratch, jobs_dsn, database_off(container, jobs_dsn))
    print(f"PostgreSQL cold and warm restart replay passed in {monotonic() - started:.3f} seconds.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--predecessor", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, default=ROOT, help="Use an exact historical checkout for red replay.")
    parser.add_argument("--container", required=True)
    args = parser.parse_args()
    run(args.container, os.environ["TASKBOARD_TEST_POSTGRES_DSN"], args.predecessor.resolve(), args.candidate.resolve())


if __name__ == "__main__":
    main()
