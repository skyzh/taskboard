"""Run the installed-style CLI on a private tree without a manager or external requests."""
from contextlib import closing
from fcntl import LOCK_EX, LOCK_NB, flock
import json
import os
from pathlib import Path
import shlex
import sqlite3
import subprocess
import sys
import unittest

import fixture_generation as gen
from local_queue import queue_lock
from release_plan import release_lock, ReleaseRejected
import test_fixture_generation as fixtures
from writer_fence import publish


class OperatorBoundary(unittest.TestCase):
    def setUp(self):
        f = self.fixture = fixtures.FixtureGeneration()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.home = f.db.parent
        op = self.home / ".local/share/taskboard/operator"
        op.parent.mkdir(parents=True)
        op.symlink_to(Path(__file__).resolve().parents[2])
        config = self.home / ".config/taskboard/deploy.json"
        config.parent.mkdir(parents=True)
        (config.parent / "notifications.json").symlink_to(f.scope)
        publish(config, dict(operator_uid=os.getuid(), ledger=str(f.db),
                             slots=json.loads((f.directory / "slots.json").read_text())))

    def test_rendered_commands_stop_without_coverage(self):
        f = self.fixture
        for role in (*gen.UNITS, "attended", "notifications"):
            name = "deploy" if role == "attended" else role
            unit = (f.directory / f"taskboard-{name}.service").read_text()
            line, = [x for x in unit.splitlines() if x.startswith("ExecStart=")]
            env = dict(HOME=str(self.home))
            for setting in unit.splitlines():
                if setting.startswith("Environment=TASKS_REQUIRE_CURRENT_SCHEMA="):
                    env.update([setting.removeprefix("Environment=").split("=", 1)])
            argv = shlex.split(line.removeprefix("ExecStart=").replace("%h", str(self.home)).replace("%t", str(self.home)))
            argv[0] = sys.executable
            if role == "attended":
                self.assertEqual(argv.pop(), "--newest-checked-main")
                argv.append("--trust-protected-merge")
            for drift in (False, True):
                command = list(argv)
                if drift:
                    command[command.index("--writer-generation")+1] = "0"*64
                result = subprocess.run(command, env=env, cwd=self.home, capture_output=True,
                                        stdin=subprocess.DEVNULL, text=True, timeout=10)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("Pin the reviewed" if drift else "Old launch paths", result.stderr)
            self.assertFalse(f.gate.hold.exists())
            self.assertFalse((self.home / "taskboard-notifications/status.json").exists())

    def test_release_locks_do_not_drain_the_existing_sqlite_owner(self):
        f = self.fixture
        hosted, queue = self.home / "hosted", self.home / "queue"
        hosted.mkdir()
        queue.mkdir()
        with closing(sqlite3.connect(f.db, timeout=0)) as owner:
            owner.execute("SELECT 1 FROM tasks").fetchone()
            publish(f.gate.state, {"closed": "fixture"})
            with queue_lock(hosted), queue_lock(queue), release_lock(f.layout):
                for lock in (queue_lock(hosted), queue_lock(queue), release_lock(f.layout)):
                    with self.assertRaises(ReleaseRejected), lock:
                        self.fail()
                self.assertTrue(f.gate.drained())
                # Use the same SQLite process lock path as T-6103, held even
                # longer than its admission read, to check legacy participation.
                lock_path = f.db.with_name(f.db.name + ".process.lock")
                with lock_path.open("ab") as first, lock_path.open("ab") as second:
                    flock(first, LOCK_EX | LOCK_NB)
                    with self.assertRaises(BlockingIOError):
                        flock(second, LOCK_EX | LOCK_NB)
                    owner.execute("BEGIN IMMEDIATE")
                    self.assertTrue(owner.in_transaction)
                    owner.rollback()


class OwnerTransition(unittest.TestCase):
    def test_refused_drain_interrupted_upgrade_and_one_job_owner(self):
        import socket
        import time
        from unittest.mock import patch
        import managed_start
        import release_plan
        import test_writer_fence
        from writer_fence import OwnerDrain, digest

        case = test_writer_fence.FenceTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        from uuid import uuid4
        case.prepare(real=True, server=str(uuid4()))
        f, host, db = case.f, case.host, case.db
        root = db.parent
        manager = None
        if os.environ.get("TASKS_DISPOSABLE_SYSTEMD") == "1":
            from disposable_manager import DisposableManager
            manager = DisposableManager(self, db)
            suppress, excluded = host.suppress_and_drain, host.excluded
            host.suppress_and_drain = lambda marker: suppress(marker) and manager.suppress()
            host.excluded = lambda key: excluded(key) and manager.excluded()
        scope = json.loads(host.scope.read_bytes())
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        unit = f.slots.units.pop(4398)
        f.slots.units[port] = unit
        f.settings["units"][str(port)] = f.settings["units"].pop("4398")
        plan = root / "jobs.json"
        publish(plan, dict(default="server", ledger=str(db), scope_config=str(host.scope),
                           server=scope["server"], slug=scope["slug"], jobs=dict(schedule="server", delivery="server")))
        host.target.update(roles={str(port): str(f.candidate)}, job_plan=str(plan),
                           job_plan_hash=release_plan.file_hash(plan))
        host.rendered = root / digest(host.target)
        f.settings["development_fix_forward"] = True
        settings = gen.render(host.rendered, digest(host.target), f.settings, single_owner=True)
        self.assertFalse((host.rendered / "taskboard-notifications.service").exists())
        host.environment.update(TASKS_RAFT_SERVER_ID=scope["server"], TASKS_RAFT_CLIENT_ID="fixture",
                                TASKS_RAFT_CLIENT_SECRET="fixture", TASKS_JOB_PLAN=str(plan), HOME=str(root))
        # A real legacy writer does not participate in admission. First reject shutdown.
        prior = subprocess.Popen([sys.executable, "-I", "-B", "-c", """
import os, signal, sqlite3, sys
# Master exits on TERM. Its worker deliberately stays alive with the old ledger.
if os.fork():
    signal.pause()
    sys.exit(0)
db = sqlite3.connect(sys.argv[1])
db.execute('SELECT 1 FROM tasks').fetchone()
signal.signal(signal.SIGTERM, signal.SIG_IGN)
print('opened', flush=True)
input()
db.execute('BEGIN IMMEDIATE')
db.rollback()
signal.signal(signal.SIGTERM, signal.SIG_DFL)
print('writable', flush=True)
input()
db.close()
""", db], text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True)
        self.enterContext(prior)
        self.addCleanup(prior.kill)
        self.assertEqual(prior.stdout.readline().strip(), "opened")
        sender = subprocess.Popen([sys.executable, "-I", "-B", "-c", """
import signal, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute('SELECT 1 FROM tasks').fetchone()
print('sender', flush=True)
signal.pause()
""", db], stdout=subprocess.PIPE, text=True, start_new_session=True)
        self.enterContext(sender)
        self.addCleanup(sender.kill)
        self.assertEqual(sender.stdout.readline().strip(), "sender")

        def empty():
            if manager and not manager.groups_empty():
                return False
            for group in (prior.pid, sender.pid):
                try:
                    os.killpg(group, 0)
                except ProcessLookupError:
                    continue
                return False
            return True

        def cleanup():
            import signal
            try:
                os.killpg(prior.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

        self.addCleanup(cleanup)
        drain = OwnerDrain([prior, sender], groups_empty=empty, timeout=5)

        def deny_restart():
            if manager:
                manager.challenge()
            self.assertTrue(case.gate.hold.exists())
            with self.assertRaises(RuntimeError), case.gate.writer(host.source):
                self.fail("prior generation admitted during recovery")
            with self.assertRaises(RuntimeError), case.gate.writer(host.target):
                self.fail("candidate admitted before reconciliation")

        host.owner_drain = lambda marker: drain
        import operator_deploy as operator
        from stage_transfer import stage_transfer
        archive = root / "candidate.tar"
        stage_transfer(f.artifact, f.digest, archive)
        config = dict(operator_uid=os.getuid(), current=str(f.layout.current), releases=str(f.layout.releases),
                      ledger=str(db), backups=str(f.layout.backups), lock=str(f.layout.lock), queue=str(root / "queue"),
                      slots=settings, unit="fixture.service", checks_package="fixture", checks_manifest=f.base,
                      suites=[], mount="/fixture")
        self.assertNotIn("notification_worker", config)
        receipt = dict(schema_version=1, status="pass", manifest_sha256=f.digest, checks=[dict(status="pass")])
        self.enterContext(patch.object(operator, "fixture_verifier", return_value=lambda *_: [receipt]))
        self.enterContext(patch.object(operator, "mounted_verifier", return_value=f.smoke))
        no_sender = self.enterContext(patch.object(operator, "checked_worker", side_effect=AssertionError))
        self.enterContext(patch("release_slots.ReleaseSlots._check_http", side_effect=f.direct_check))
        host.owner_ready = lambda *args: False

        def release():
            with archive.open("rb") as source:
                return operator.run_config(config, None, checked_main="a"*40, candidate=f.digest, base=f.base,
                                           source=source, run=f.slots.run, writer_host=host)

        with self.assertRaises(RuntimeError):
            release()
        self.assertEqual(release_plan.committed_schema(db)[1], "0024_request_tags")
        self.assertTrue(case.gate.hold.exists())
        self.assertIsNotNone(prior.poll())
        self.assertIsNotNone(sender.poll())
        self.assertFalse(empty())
        self.assertFalse(drain.stopped())
        deny_restart()
        prior.stdin.write("probe\n")
        prior.stdin.flush()
        self.assertEqual(prior.stdout.readline().strip(), "writable")
        prior.stdin.write("exit\n")
        prior.stdin.flush()
        deadline = time.monotonic() + 5
        while not empty() and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertTrue(drain.stopped())
        original = release_plan.staged_schema
        migrations = []

        def interrupt(*args, **kw):
            if "app-upgrade" in args:
                self.assertTrue(drain.stopped())
                deny_restart()
                self.assertFalse(migrations)
                try:
                    migrations.append(original(*args, **kw))
                except subprocess.CalledProcessError as error:
                    raise ValueError(error.stderr[-500:]) from None
                raise RuntimeError("Lost migration acknowledgment")
            return original(*args, **kw)

        children = []
        log = self.enterContext((root / "child.log").open("w+"))

        def dispatch(command, **options):
            if command[0] != "systemd-run":
                return f.systemd(command, **options)
            self.assertTrue(drain.stopped())
            self.assertFalse(children)
            self.assertFalse(case.gate.hold.exists())
            args = command[command.index("-B")-1:]
            if manager:
                child = manager.start(self, args, f.candidate, host.environment, log)
            else:
                child = subprocess.Popen(args, cwd=f.candidate, env=host.environment, start_new_session=True,
                                         stdin=subprocess.DEVNULL, stdout=log, stderr=log)
                self.addCleanup(child.wait, timeout=15)
                self.addCleanup(child.terminate)
            children.append(child)
            f.processes[unit] = f.candidate
            return subprocess.CompletedProcess(command, 0)

        observed = []

        def owner_ready(marker, binding):
            deadline = time.monotonic() + 42
            status = plan.with_name(plan.name + ".server.status")
            while time.monotonic() < deadline and children[0].poll() is None:
                if status.exists():
                    report = json.loads(status.read_bytes())
                    if report["scheduled_work"].get("full", {}).get("status") == "completed":
                        self.assertEqual(report["manifest"], marker["candidate"])
                        self.assertEqual(report["enrolled"], 1)
                        observed.append(report["pid"])
                        self.assertGreater(report["pid"], 0)
                        self.assertNotEqual(report["pid"], prior.pid)
                        if manager:
                            self.assertTrue(manager.owns(report["pid"]))
                        else:
                            self.assertEqual(os.getpgid(report["pid"]), children[0].pid)
                        row, = report["scopes"]
                        self.assertEqual(row["reason"], "raft_identity_check_failed")
                        self.assertTrue(row["observed_at"])
                        with self.assertRaises(BlockingIOError):
                            release_plan.committed_schema(db)
                        return True
                time.sleep(.05)
            self.fail(str(report["scheduled_work"]) if status.exists() else "No owner status")

        host.owner_ready = owner_ready
        with patch.object(release_plan, "staged_schema", interrupt):
            with self.assertRaises(RuntimeError) as failure:
                release()
            self.assertTrue(drain.stopped())
            self.assertEqual(len(migrations), 1, str(failure.exception.__cause__))
            self.assertEqual(release_plan.committed_schema(db)[1], fixtures.HEAD)
            self.assertTrue(case.gate.hold.exists())
            self.assertFalse(children)
            deny_restart()
            f.slots.run = dispatch
            receipt_path = operator.checked_main_receipt(config, "a"*40)
            with patch.object(operator, "write_json", side_effect=KeyboardInterrupt) as save:
                with self.assertRaises(KeyboardInterrupt):
                    release()
                self.assertEqual(save.call_args.args[0], receipt_path)
            self.assertFalse(receipt_path.exists())
            self.assertTrue(receipt_path.with_suffix(".activation").exists())
            self.assertFalse(case.gate.hold.exists())
            self.assertEqual(f.slots.selected(), port)
            self.assertEqual(f.layout.current.resolve(), f.candidate)
            self.assertIsNone(children[0].poll())
            with patch.object(host, "owner_ready", return_value=False), self.assertRaises(ValueError):
                release()
            self.assertFalse(case.gate.hold.exists())
            self.assertFalse(receipt_path.exists())
            recovered = release()
            self.assertEqual(recovered["status"], "released")
            self.assertTrue(receipt_path.exists())
            self.assertEqual(observed, [observed[0]] * 2)
            self.assertIsNone(children[0].poll())
            self.assertEqual(f.slots.selected(), port)
            self.assertEqual(f.layout.current.resolve(), f.candidate)
            self.assertEqual(release(), recovered)
            saved = operator.run_config(config, None, checked_main="a"*40, read_state=True, writer_host=host)
            self.assertEqual(saved["outcome"], recovered)
            self.assertEqual(observed, [observed[0]] * 4)
            self.assertFalse(case.gate.hold.exists())
            no_sender.assert_not_called()
        self.assertEqual(len(children), 1)
        self.assertEqual(len(migrations), 1)
        with self.assertRaises(ValueError), managed_start.admitted(
                db, digest(host.target), "sender", f.candidate, host.scope):
            self.fail()


class StagedReadTest(unittest.TestCase):
    def test_signed_read_under_exclusion(self):
        import shutil
        from hashlib import sha256
        import test_tasks_service as fixture
        from taskboard_server.migrate import application_head

        board = fixture.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        board.login(board.app(), "Avery")
        database = board.database.resolve()
        before = database.read_bytes()
        info = database.stat()
        binding = dict(database=str(database), ledger=[info.st_dev, info.st_ino], schema=application_head())
        root = Path(__file__).resolve().parents[2]
        stage = database.parent / "stage"
        for component in ("client", "server"):
            rel = Path("packages") / component / "src"
            shutil.copytree(root / rel, stage / rel, ignore=shutil.ignore_patterns("__pycache__"))
        (stage / "tools").mkdir()
        shutil.copyfile(root / "tools/checkout.py", stage / "tools/checkout.py")
        manifest = "".join(f"{sha256(p.read_bytes()).hexdigest()}  {p.relative_to(stage)}\n"
                           for p in sorted(stage.rglob("*")) if p.is_file())
        (stage / "SHA256SUMS").write_text(manifest)
        stage = stage.rename(stage.with_name(sha256(manifest.encode()).hexdigest()))
        command = [sys.executable, "-I", "-B", "-c", """
import json, sys
from pathlib import Path
from unittest.mock import patch
root, stage = map(Path, sys.argv[1:3])
binding = json.loads(sys.argv[3])
sys.path[:0] = [str(root / "tools/release"), str(root), str(root / "tests/integration"),
                str(stage / "packages/server/src"), str(stage / "packages/client/src"), str(root / "packages/cli/src")]
import test_tasks_service as f
from staged_read import probe, ReleaseRejected
import unittest
case = unittest.TestCase()
def attempt(*, code="Avery", subject="Avery", target=binding, candidate=stage.name, closed=True):
    provider = f.FixtureRaft()
    with patch("raft_auth._send", provider), patch("socket.socket.bind", side_effect=AssertionError), patch("threading.Thread.start", side_effect=AssertionError):
        return probe(stage, target, closed, candidate=candidate, project="T", public_url=f.ORIGIN + f.BASE,
                     portal_token=f.PORTAL_FIXTURE, api_origin=f.RAFT_API_ORIGIN, server_id=f.SERVER,
                     client_id=f.CLIENT, client_secret="fixture", subject=provider.people[subject]["sub"],
                     issue_code=lambda: code)
if sys.argv[4] == "interrupt":
    case.assertIs(attempt(), True)
    import os
    os._exit(17)  # Disappear after verification, before acknowledging the host.
for invalid in [dict(code="Blake"), dict(code="Blake", subject="Blake"), dict(code="unknown"), dict(closed=False), dict(candidate="0"*64),
                dict(target=dict(binding, ledger=[0, 0])), dict(target=dict(binding, schema="old"))]:
    case.assertRaises(ReleaseRejected, attempt, **invalid)
case.assertIs(attempt(), True)
""", root, stage, json.dumps(binding)]
        self.assertEqual(subprocess.run([*command, "interrupt"]).returncode, 17)
        self.assertEqual(before, database.read_bytes())
        subprocess.run([*command, "retry"], check=True)
        self.assertEqual(before, database.read_bytes())
