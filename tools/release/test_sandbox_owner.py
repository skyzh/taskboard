"""Disposable user-systemd CI only. Synthetic identities and no outbound traffic."""

from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4


COUNT = 18


def child(launcher, assignment, state, status_inode, database, generation, role, entry, *args):
    """Replace the external context response and the long-running HTTP loop only."""
    def offline(event, arguments):
        if event in ("socket.connect", "socket.getaddrinfo"):
            os._exit(81)

    assert os.getuid() != 0
    sys.addaudithook(offline)
    sys.path[:0] = [str(Path(launcher).parent), str(Path(entry).parent)]
    import managed_start
    from tools.checkout import add_packages
    add_packages("client", "cli", "server")
    import tasks_revision_socket
    from taskboard_server import sender_presence

    assert Path(managed_start.__file__) == Path(launcher)
    assert json.loads(Path(assignment).read_bytes()) == {"owner": "fixture"}
    for path in (launcher, assignment, os.environ["TASKBOARD_RAFT_AGENT_CREDENTIAL_FILE"]):
        assert os.statvfs(path).f_flag & os.ST_RDONLY
    Path(state, "started").touch()
    server = os.environ["TASKS_RAFT_SERVER_ID"]

    def context(route, key):
        assert route == "context" and key == "sk_agent_synthetic"
        return {"server": {"id": server, "slug": "fixture"}, "agent": {"id": "fixture-agent"}}

    def observe(app, listener, *, check_policy, jobs, **kwargs):
        check_policy()
        plan = Path(os.environ["TASKS_JOB_PLAN"])
        scopes = json.loads(plan.read_bytes())["scope_config"]
        assert all(os.statvfs(path).f_flag & os.ST_RDONLY for path in (plan, scopes))
        with jobs.running():
            deadline = time.monotonic() + 40
            report = {}
            while time.monotonic() < deadline:
                if jobs.status.exists():
                    report = json.loads(jobs.status.read_bytes())
                    if (report["active"] == report["enrolled"] == COUNT
                            and report["scheduled_work"]["full"]["status"] == "completed"
                            and all(row["status"] == "idle" and not row["pending"] for row in report["scopes"])):
                        assert report["manifest"] == Path(entry).parent.name
                        assert report["pid"] == os.getpid()
                        assert jobs.status == plan.with_name(plan.name + ".server.status")
                        assert jobs.status.parent.stat().st_ino == int(status_inode)
                        print("delivery idle", flush=True)
                        return
                time.sleep(.1)
            raise AssertionError(report)

    with patch.object(sender_presence, "_get", context), patch.object(tasks_revision_socket, "serve_revision_socket", observe):
        return managed_start.start(database, generation, role, entry, *args)


class SandboxOwner(unittest.TestCase):
    def enroll(self, fixture, server, state):
        import tasks_profiles
        import tasks_storage
        from raft_auth import Identity
        from taskboard_server import inbox_batch, managed_ready, personal_agents, sender_journal, worker_import
        from taskboard_server.scheduled_work import ownership
        from test_sender_journal import envelope

        rows = []
        with ownership(fixture.db, "process"), closing(tasks_storage.open_sqlite(fixture.db)) as db:
            with tasks_storage.write(db):
                # The portal fixture starts without the fixed-server Raft features.
                db.execute(personal_agents.SCHEMA)
                db.execute(personal_agents.CLI_SCHEMA)
                db.execute("INSERT INTO board_settings VALUES ('raft_server_id', ?)", (server,))
            for index in range(COUNT):
                name = f"fixture{index}"
                identity = Identity(server, str(uuid4()), "agent", name, name, None)
                with tasks_storage.write(db):
                    tasks_profiles.signed_in(db, identity)
                scope = managed_ready.SenderScope(str(fixture.db), identity, "fixture", None, True)
                path = state / (name + ".sqlite3")
                managed_ready.initialize(path, db, scope, sampled=True)
                event = envelope(name)
                with closing(tasks_storage.open_sqlite(path)) as source, tasks_storage.write(source):
                    source.execute(inbox_batch._HISTORY)
                    source.execute("INSERT INTO inbox_batch_history VALUES (?, ?, ?, 'accepted', 'at')",
                                   (name, event["document"], event["members"]))
                self.assertEqual(worker_import.import_worker(db, path, "sender", scope=scope), 1)
                self.assertEqual(worker_import.import_worker(db, path, "sender", scope=scope), 0)
                self.assertFalse(sender_journal.for_scope(db, scope).prepare(event))
                rows.append(dict(recipient=identity.subject, project=None, client="fixture",
                                 state=str(path), secret=None, goals=True, batches=True))
        return rows

    def test_managed_start_and_imported_delivery(self):
        if os.environ.get("TASKS_DISPOSABLE_SYSTEMD") != "1" or os.getuid() == 0:
            self.fail("Requires the disposable unprivileged CI user manager")
        import tasks_storage
        import test_fixture_generation as fixtures
        from launcher_mounts import launcher_mounts
        from release_plan import file_hash
        from writer_fence import digest, publish

        home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=Path.home())))
        runtime, status, state = (home / name for name in ("runtime", "status", "sender"))
        for directory in (runtime, status, state):
            directory.mkdir(mode=0o700)
        f = fixtures.FixtureGeneration()
        self.addCleanup(f.doCleanups)
        with patch.object(tempfile, "tempdir", str(home)):
            f.setUp()
        server = str(uuid4())
        rows = self.enroll(f, server, state)
        profile, assignment, scopes = (home / name for name in ("profile.json", "stats.json", "scopes.json"))
        publish(profile, dict(schemaVersion=1, serverUrl="https://api.raft.build", serverId=server,
                              agentId="fixture-agent", apiKey="sk_agent_synthetic", scopes=["read"]))
        publish(assignment, dict(owner="fixture"))
        publish(scopes, dict(ledger=str(f.db), board_wide=True, server=server, slug="fixture", scopes=rows))
        binding = json.loads((f.directory / "binding.json").read_bytes())
        # A user manager can silently ignore mount restrictions on hosted Ubuntu.
        # Ask PID 1 to mount the sandbox, always dropping to the runner before exec.
        command = ["sudo", "-n", "systemd-run", f"--uid={os.getuid()}", f"--gid={os.getgid()}", "--collect", "--wait", "--pipe", "--quiet",
                   "--property=RuntimeMaxSec=65", "--property=PrivateUsers=yes", "--property=PrivateTmp=yes",
                   "--property=ProtectSystem=strict", "--property=NoNewPrivileges=yes", "--working-directory=/"]
        def launch(*args):
            return subprocess.run([*command, "--unit=sre512-" + uuid4().hex, *args], capture_output=True,
                                  text=True, timeout=80)

        readonly = [scopes, profile, assignment, f.release]
        for python in (Path(sys.prefix), Path(sys.base_prefix)):
            if python.is_relative_to(Path.home()):
                readonly.append(python)
        fixed = ["--property=ProtectHome=tmpfs",
                 *(f"--property=BindReadOnlyPaths={path}" for path in readonly),
                 *(f"--property=BindPaths={path}" for path in (f.db.parent, state))]

        previous = None
        for slot, port in enumerate((f.port, "4398")):
            operator = runtime / "continuous" / f"operator-{slot}"
            release_tools = operator / "tools" / "release"
            release_tools.mkdir(parents=True)
            for name in ("managed_start.py", "release_storage.py", "release_plan.py", "writer_fence.py", Path(__file__).name):
                shutil.copyfile(Path(__file__).with_name(name), release_tools / name)
            launcher = release_tools / "managed_start.py"
            plan = runtime / f"jobs-{slot}.json"
            publish(plan, dict(default="server", ledger=str(f.db), scope_config=str(scopes), server=server,
                               slug="fixture", jobs=dict(schedule="server", delivery="server")))
            (status / operator.relative_to(runtime)).mkdir(parents=True)
            (status / plan.name).touch()
            self.assertEqual(file_hash(launcher), binding["launcher"])
            binding.update(roles={port: str(f.release)}, scope=file_hash(scopes),
                           job_plan=str(plan), job_plan_hash=file_hash(plan))
            self.assertTrue(f.gate.drained())
            publish(f.gate.state, {"open": binding})
            mounts = [f"--property={line}" for line in launcher_mounts(operator, plan, status)]
            if previous is None:
                denied = launch("--property=ProtectHome=yes", "/usr/bin/python3", "-IB", launcher)
                self.assertNotEqual(denied.returncode, 0)
                self.assertIn(str(launcher), denied.stderr)
                self.assertIn("[Errno 13]", denied.stderr)
            else:
                stale = launch(*fixed, *previous, "/usr/bin/python3", "-IB", launcher)
                self.assertNotEqual(stale.returncode, 0)
                self.assertIn(str(launcher), stale.stderr)
                self.assertIn("[Errno 2]", stale.stderr)
                # Updating only the operator still exposes an empty writable plan target.
                partial = launch(*fixed, *mounts[:-1], previous[-1], "/usr/bin/python3", "-IB", "-c",
                                 "import os, sys; p=sys.argv[1]; assert not os.stat(p).st_size; "
                                 "assert not os.statvfs(p).f_flag & os.ST_RDONLY", plan)
                self.assertEqual(partial.returncode, 0, partial.stderr)
            previous = mounts
            for attempt in range(2):
                (state / "started").unlink(missing_ok=True)
                result = launch(*fixed, *mounts,
                                "/usr/bin/env", "-i", f"HOME={home}", "TASKS_REQUIRE_CURRENT_SCHEMA=1",
                                "TASKS_PUBLIC_URL=https://example.test/tasks/", "TASKS_RAFT_CLIENT_ID=fixture",
                                "TASKS_RAFT_CLIENT_SECRET=fixture", f"TASKS_RAFT_SERVER_ID={server}",
                                f"TASKS_PORTAL_UPSTREAM_TOKEN={fixtures.test_tasks_service.PORTAL_FIXTURE}",
                                f"TASKBOARD_RAFT_AGENT_CREDENTIAL_FILE={profile}",
                                sys.executable, "-IB", release_tools / Path(__file__).name,
                                launcher, assignment, state, str(status.stat().st_ino), f.db, digest(binding), port, f.release / "tasks",
                                "--db", f.db, "serve", "--portal-reader", "--websocket-revisions",
                                "--host", "127.0.0.1", "--port", port)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("delivery idle", result.stdout)
                self.assertTrue((state / "started").exists())
                self.assertTrue(f.gate.drained())
        with closing(tasks_storage.open_sqlite(f.db, write_existing=False)) as db:
            db.row_factory = None
            self.assertEqual(db.execute("SELECT count(*), sum(imported) FROM worker_imports").fetchone(), (COUNT, COUNT))
            self.assertEqual(db.execute("SELECT count(*), count(slot) FROM sender_journal").fetchone(), (COUNT, 0))


if __name__ == "__main__":
    raise SystemExit(child(*sys.argv[1:]))
