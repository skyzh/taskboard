"""Private 0029 integration using real checkout commands, no external traffic."""
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

import fixture_generation as gen
import test_release_slots as fixtures
import test_tasks_service
import tasks_service
from managed_start import command
from release_plan import committed_schema, file_hash
from release_slots import ReleaseSlots
from writer_fence import Admission, publish

ROOT = Path(__file__).resolve().parents[2]
HEAD = "0030_legacy_create_receipts"

# Only replace the external identity call and the long-running serving loop.
CHILD = """
from pathlib import Path
import os, signal, sys
sys.path.insert(0, str(Path(sys.argv[1]).parent))
import managed_start
from writer_fence import Admission
from types import SimpleNamespace
db = Path(sys.argv[2])
gate = Admission(SimpleNamespace(database=db))
def observe(event, args):
    if event == 'socket.connect':
        os._exit(81)
    if event == 'sqlite3.connect' and str(db) in str(args[0]):
        try:
            gate.drained()
        except BlockingIOError:
            print('leased', flush=True)
        else:
            os._exit(82)
sys.addaudithook(observe)
import builtins
original = builtins.__import__
def intercept(name, *a, **kw):
    module = original(name, *a, **kw)
    if name == 'tasks_revision_socket' and hasattr(module, 'serve_revision_socket'):
        def check(app, listener, *, check_policy, **kw):
            check_policy()
            assert app.extensions['current_schema_check'] is check_policy
            print('app-checked', flush=True)
        module.serve_revision_socket = check
    if name == 'taskboard_server.managed_ready_service' and hasattr(module, 'command'):
        service = sys.modules[name]
        service._verify_raft_server = lambda *a, **kw: None
        from contextlib import contextmanager
        real = service.sender_board
        @contextmanager
        def opened(*a, **kw):
            with real(*a, **kw) as lease:
                conn, _ = lease
                head = conn.execute('SELECT version_num FROM taskboard_schema_revision').fetchone()[0]
                print('sender-' + head, flush=True)
                os.kill(os.getpid(), signal.SIGTERM)
                yield lease
        service.sender_board = opened
    return module
builtins.__import__ = intercept
raise SystemExit(managed_start.start(*sys.argv[2:]))
"""


class FixtureGeneration(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"TASKS_REQUIRE_CURRENT_SCHEMA": "1"}))
        f = fixtures.ReleaseSlotsTest()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.layout = f.layout
        self.db = f.layout.database
        self.db.unlink()
        tasks_service.prepare(self.db, "https://example.test/tasks/", None, initial_project=("T", "Example"))
        self.assertEqual(committed_schema(self.db)[1], HEAD)
        self.gate = Admission(f.layout)
        self.scope = self.db.parent / "scope.json"
        publish(self.scope, dict(ledger=str(self.db), board_wide=True, server=str(uuid4()), slug="fixture",
                                 scopes=[dict(recipient=str(uuid4()), project=None, client="fixture",
                                              state=str(self.db.parent / "state"), secret=str(self.db.parent / "unused"),
                                              goals=False, batches=False)]))
        root = self.db.parent / "build"
        for name in ("tools/checkout.py", "tools/migrate_database.py", "tasks", "tasks_managed_ready.py"):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, root / name)
        for name in ("packages/server/src", "packages/client/src", "packages/cli/src", "web/dist"):
            shutil.copytree(ROOT / name, root / name, ignore=shutil.ignore_patterns("__pycache__"))
        files = sorted(p for p in root.rglob("*") if p.is_file())
        manifest = root / "SHA256SUMS"
        manifest.write_text("".join(f"{file_hash(p)}  {p.relative_to(root)}\n" for p in files))
        self.release = root.rename(f.layout.releases / file_hash(manifest))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = str(sock.getsockname()[1])
        self.settings = dict(f.settings, units={self.port: "a.service", "4398": "b.service"})
        self.slots = ReleaseSlots(self.settings, self.db)
        self.roles = dict.fromkeys([self.port, "4398", "sender"], self.release)
        self.directory = self.stage()

    def stage(self):
        return gen.stage(self.layout, self.slots, self.scope, self.roles, self.settings)

    def admit(self, directory):
        with patch("managed_start.excluded", return_value=True):
            return gen.open_fixture(self.layout, directory)

    def launch(self, role, accepted=True):
        args = (["tasks_managed_ready.py", "run-service", "--config", str(self.scope),
                 "--status", str(self.db.parent / "status")] if role == "sender" else
                ["tasks", "--db", str(self.db), "serve", "--portal-reader", "--websocket-revisions",
                 "--host", "127.0.0.1", "--port", role])
        result = subprocess.run([sys.executable, "-I", "-B", "-c", CHILD,
                                 *command(self.db, self.directory.name, role), self.release / args[0], *args[1:]],
                                cwd=self.release, env=dict(HOME=str(self.db.parent), TASKS_REQUIRE_CURRENT_SCHEMA="1",
                                TASKS_PUBLIC_URL="https://example.test/tasks/",
                                TASKS_PORTAL_UPSTREAM_TOKEN=test_tasks_service.PORTAL_FIXTURE),
                                capture_output=True, text=True, timeout=20)
        if accepted:
            self.assertEqual(result.returncode, 0, result.stderr[-1200:])
            self.assertIn("leased", result.stdout)
            self.assertIn("sender-" + HEAD if role == "sender" else "app-checked", result.stdout)
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Managed ledger revision changed", result.stderr)
        self.assertTrue(self.gate.drained())

    def test_sender_checks_before_scheduled_work_or_delivery(self):
        from taskboard_server import managed_ready_service as service
        service.require_sender_schema(self.db)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE taskboard_schema_revision SET version_num='0027_requester_reviews'")
        with (patch.object(service, "serve") as serve, patch("taskboard_server.scheduled_work.ownership") as own,
              patch.object(service, "require_sender_schema", wraps=service.require_sender_schema) as verify):
            with self.assertRaises(SystemExit) as error:
                service.command(["--config", str(self.scope), "--status", str(self.db.parent / "status"),
                                 "--scheduled-work"])
            self.assertEqual(error.exception.code, 1)
            verify.assert_called_once_with(self.db)
            own.assert_not_called()
            serve.assert_not_called()
        self.assertEqual(committed_schema(self.db)[1], "0027_requester_reviews")

    def test_real_entrypoints_and_stale_ledger(self):
        self.admit(self.directory)
        self.launch(self.port)
        self.launch("sender")
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE taskboard_schema_revision SET version_num='0027_requester_reviews'")
        self.launch(self.port, False)
        self.launch("sender", False)
        self.assertEqual(committed_schema(self.db)[1], "0027_requester_reviews")

    def test_missing_host_drift_and_rotation(self):
        with self.assertRaisesRegex(ValueError, "Old launch"):
            gen.open_fixture(self.layout, self.directory)
        self.assertFalse(self.gate.state.exists())
        self.admit(self.directory)
        with self.gate.writer(self.gate.read()["open"]):
            publish(self.gate.state, {"closed": "rotation"})
            with self.assertRaises(BlockingIOError):
                self.stage()
        with self.assertRaises(FileExistsError):
            self.admit(self.directory)
        next_dir = self.stage()
        self.assertNotEqual(next_dir.name, self.directory.name)
        unit = next_dir / "taskboard-notifications.service"
        unit.write_text(unit.read_text().replace(next_dir.name, self.directory.name))
        with self.assertRaisesRegex(ValueError, "unit changed"):
            self.admit(next_dir)
        self.assertEqual(self.gate.read(), {"closed": "rotation"})
        self.admit(self.stage())
