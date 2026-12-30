"""Exercise the optional server's actual mounted WebSocket transport."""

from tools.checkout import ROOT
from signal_ledger import add_ticket
from tasks_storage import Postgres, open_sqlite
from postgres_fixture import disposable_schema

from contextlib import closing
import http.client
from importlib.util import find_spec
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import Mock, patch


ORIGIN = "https://board.example.test"
PORTAL = b"test-portal"


@unittest.skipUnless(find_spec("flask_sock") and find_spec("gunicorn"), "install the websocket extra")
class RevisionWebSocketTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def launch(self, placement=None):
        state = TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.database = Path(state.name) / "tasks.sqlite3"
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            self.port = reserved.getsockname()[1]
        config = Path(state.name) / "server.toml"
        config.write_text("[initial_project]\nprefix = 'T'\ntitle = 'Taskboard'\n", encoding="utf-8")
        env = {key: value for key, value in os.environ.items() if not key.startswith("TASKS_")}
        env.update(TASKS_PUBLIC_URL=ORIGIN + "/tasks", TASKS_PORTAL_UPSTREAM_TOKEN=PORTAL.decode())
        ledger = ["--db", str(self.database)]
        if self.postgres_dsn:
            self.postgres_dsn = disposable_schema(self.postgres_dsn, self.addCleanup)
            env["TASKS_POSTGRES_DSN"] = self.postgres_dsn
            ledger = ["--postgres"]
        if placement:
            import tasks_service
            server = "12345678-1234-4123-8123-123456789abc"
            prepare = tasks_service.prepare_postgres if self.postgres_dsn else tasks_service.prepare
            prepare(self.postgres_dsn or self.database, ORIGIN + "/tasks/", server,
                    initial_project=("T", "Taskboard"))
            plan = Path(state.name) / "jobs.json"
            plan.write_text(json.dumps({
                "server": server, "slug": "example", "ledger": "postgres" if self.postgres_dsn else str(self.database),
                "default": placement, "jobs": {"schedule": "default"},
            }))
            plan.chmod(0o600)
            env.update(TASKS_JOB_PLAN=str(plan), TASKS_RAFT_SERVER_ID=server,
                       TASKS_RAFT_CLIENT_ID="fixture", TASKS_RAFT_CLIENT_SECRET="fixture",
                       TASKS_RAFT_SESSION_DIR=str(Path(state.name) / "sessions"))
            if placement == "watcher":
                watcher = subprocess.Popen(
                    [sys.executable, "-B", str(ROOT / "tasks_managed_ready.py"), "run-jobs", "--plan", str(plan)],
                    cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                )
                self.addCleanup(self.stop_server, watcher)
        self.process = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "tasks"), *ledger, "serve",
             "--config", str(config), "--portal-reader", "--websocket-revisions", "--port", str(self.port)],
            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        )
        self.addCleanup(self.stop_server, self.process)
        self.wait_for_health()

        if placement:
            # The scheduler publishes status once a second, independently of HTTP readiness.
            status = plan.with_name(plan.name + "." + placement + ".status")
            deadline = monotonic() + 5
            while monotonic() < deadline and self.process.poll() is None:
                if status.exists() and json.loads(status.read_text())["scheduled_work"]["full"]["status"] == "completed":
                    return
                sleep(.1)
            self.fail(f"The {placement} scheduler did not report a completed run after HTTP readiness.")

    def wait_for_health(self):
        deadline = monotonic() + 10
        while self.process.poll() is None:
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            try:
                if self.get("healthz", timeout=min(2, remaining))["status"] == "ok" and monotonic() < deadline:
                    return
            except (ConnectionRefusedError, TimeoutError):
                pass
            sleep(max(0, min(.05, deadline - monotonic())))
        self.fail("The optional WebSocket server did not start.")

    def test_startup_recovers_after_health_timeout(self):
        self.process = Mock()
        self.process.poll.return_value = None
        with patch.object(self, "get", side_effect=[TimeoutError(), {"status": "ok"}]) as get:
            self.wait_for_health()
        self.assertEqual(get.call_count, 2)
        get.assert_called_with("healthz", timeout=2)

    def test_health_timeouts_share_one_startup_deadline(self):
        self.process = Mock()
        self.process.poll.return_value = None
        elapsed = 0
        timeouts = []

        def advance(seconds):
            nonlocal elapsed
            elapsed += seconds

        def timeout_read(path, *, timeout):
            timeouts.append(timeout)
            advance(timeout)
            raise TimeoutError

        with (patch(__name__ + ".monotonic", lambda: elapsed),
              patch(__name__ + ".sleep", advance),
              patch.object(self, "get", timeout_read),
              self.assertRaisesRegex(AssertionError, "did not start")):
            self.wait_for_health()
        self.assertEqual(elapsed, 10)
        self.assertEqual(len(timeouts), 5)
        self.assertAlmostEqual(timeouts[-1], 1.8)

    def stop_server(self, process):
        if process.poll() is None:
            process.terminate()
        try:
            _, errors = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            self.fail("The optional WebSocket server did not stop gracefully.")
        self.assertEqual(process.returncode, 0, errors)

    def get(self, path, *, timeout=2):
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)) as connection:
            connection.request("GET", "/tasks/" + path, headers={"X-Portal-Upstream-Token": PORTAL})
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            return json.loads(response.read())

    def open_socket(self, *, origin=ORIGIN, portal=PORTAL):
        from wsproto import ConnectionType, WSConnection
        from wsproto.events import Request

        transport = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        self.addCleanup(transport.close)
        client = WSConnection(ConnectionType.CLIENT)
        headers = [(b"origin", origin.encode())]
        if portal is not None:
            headers.append((b"x-portal-upstream-token", portal))
        transport.sendall(client.send(Request(host="board.example.test", target="/tasks/api/v1/revisions",
                                              extra_headers=headers)))

        def receive():
            while frame := transport.recv(4096):
                client.receive_data(frame)
                yield from client.events()

        return transport, receive()

    def test_updates_with_scheduler(self):
        source = self.postgres_dsn
        self.launch("server")
        self.check_updates()

        if self.postgres_dsn:
            self.doCleanups()
            self.postgres_dsn = source
            self.launch("watcher")
            self.check_updates()

    def test_publishes_only_the_revision_and_reconnects_to_latest_state(self):
        self.launch()
        self.check_updates()

    def check_updates(self):
        from wsproto.events import AcceptConnection, TextMessage

        self.assertTrue(self.get("api/v1/session")["websocket_revisions"])
        transport, events = self.open_socket()
        self.assertIsInstance(next(events), AcceptConnection)
        base = next(events)
        self.assertIsInstance(base, TextMessage)
        self.assertEqual(json.loads(base.data), self.get("api/v1/revision"))
        with closing(Postgres(self.postgres_dsn) if self.postgres_dsn else open_sqlite(self.database)) as db:
            add_ticket(db, "Check the sample", "Fixture", "Verify it.")
        changed = next(events)
        self.assertIsInstance(changed, TextMessage)
        self.assertEqual(set(json.loads(changed.data)), {"revision"})
        self.assertNotEqual(base.data, changed.data)
        self.assertEqual(json.loads(changed.data), self.get("api/v1/revision"))
        transport.close()
        _, reconnected = self.open_socket()
        self.assertIsInstance(next(reconnected), AcceptConnection)
        self.assertEqual(next(reconnected).data, changed.data)

    def test_portal_admission_and_origin_are_checked_before_upgrade(self):
        self.launch()
        from wsproto.events import RejectConnection

        for options in ({"portal": None}, {"origin": "https://other.example.test"}):
            with self.subTest(options=options):
                transport, events = self.open_socket(**options)
                with transport:
                    denied = next(events)
                    self.assertIsInstance(denied, RejectConnection)
                    self.assertEqual(denied.status_code, 403)
