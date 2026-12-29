"""Exercise one offline release with two synthetic usage readers."""
from contextlib import contextmanager
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import signal
import socket
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import retained_launch as guard
from retained_slots import RetainedSlots
from release_plan import ReleaseRejected, write_json
import tasks_revision_socket
import test_release_slots
import test_retained_startup


class Interrupted(BaseException):
    pass


class Operator(unittest.TestCase):
    def setUp(self):
        h = self.h = test_release_slots.ReleaseSlotsTest()
        f = self.f = test_retained_startup.RetainedStartupTest()
        for fixture in (h, f):
            fixture.setUp()
            self.addCleanup(fixture.doCleanups)
        f.files = [path.resolve() for path in f.files]
        self.readers, expected = f.readers()
        self.before = f.snapshot()
        self.enterContext(patch("tasks_service.prepare", side_effect=AssertionError("preparation")))
        path = h.selector.parent / "approval"
        record = dict(stores=list(map(str, f.files)), binding=f.binding, generation=17, port=4398,
                      manifest=h.digest, prior=h.base, release=str(h.candidate), selector=str(h.selector),
                      unit=h.units[4398], policy=dict(json.loads(f.policy.read_bytes()), **expected))
        path.write_text(json.dumps(record))
        path.chmod(0o600)
        self.digest = sha256(path.read_bytes()).hexdigest()
        self.enterContext(patch.multiple(guard, APPROVAL=(17, self.digest, path), PRIOR=h.base))
        h.settings["development_fix_forward"] = True
        self.s = h.slots = RetainedSlots(h.settings, f.files[0], run=self.systemd, pause=lambda _: None)
        self.enterContext(patch.object(self.s, "_check_http", h.direct_check))
        self.starts = 0
        self.worker = 125
        self.enterContext(patch.dict(os.environ, INVOCATION_ID="a" * 32))
        if self._testMethodName == "test_worker_death":
            return
        self.enterContext(patch("retained_launch.stamp", lambda pid: [pid, 1]))
        self.enterContext(patch("retained_launch.boot_id", lambda: "boot"))
        self.enterContext(patch("retained_launch.children_of", lambda pid: [str(self.worker)]))
        self.enterContext(patch("retained_launch.process_ids", lambda: (124, self.worker)))

    def systemd(self, command, **kwargs):
        h = self.h
        if command[0] == "systemd-run":
            self.assertEqual(command[-2:], [Path(guard.__file__).resolve(), self.digest])
            self.assertNotIn(self.f.binding, str(command))
            self.start()
            h.processes[h.units[4398]] = h.candidate
            return
        if command[2] == "stop":
            self.assertEqual(command[3], h.units[4398])
            h.processes.pop(command[3])
            return
        if "--property=InvocationID" in command:
            return SimpleNamespace(stdout="a" * 32)
        if command[-2:] == ["--property=WorkingDirectory", "--value"]:
            return SimpleNamespace(stdout=str(h.processes.get(command[3], "")))
        return h.systemd(command, **kwargs)

    def app(self, ledger, host, port, **opts):
        self.assertEqual((ledger, host, port), (self.f.files[0], "127.0.0.1", 4398))
        self.assertTrue(opts["portal_reader"] and opts["websocket_revisions"])
        return self.f.board.app(**self.f.options, **self.readers, validate_retained=opts["validate_retained"],
                                retained_policy=opts["retained_policy"], schema_startup="validate-only")

    def start(self):
        def serve(*args, **opts):
            app = self.app(*args, **opts)
            app.extensions["retained_policy_check"]()
            with patch.object(Path, "cwd", return_value=self.h.candidate):
                opts["retained_worker_validated"]()
            self.starts += 1
        guard.run(self.h.candidate, self.digest, serve)

    @unittest.skipUnless(sys.platform == "linux", "requires disposable Linux")
    def test_worker_death(self):
        h = self.h
        h.artifact.rename(h.candidate)
        write_json(guard.state("pending"), guard.pin(self.s.binding()))
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        address = listener.getsockname()
        events = h.selector.parent / "events"

        def event(name):
            with events.open("a") as stream:
                print(name, os.getpid(), file=stream)

        @contextmanager
        def running():
            event("jobs")
            yield

        def request():
            connection = HTTPConnection(*address, timeout=3)
            try:
                connection.request("GET", "/healthz")
                connection.getresponse().read()
            finally:
                connection.close()

        def serve(*args, **opts):
            app = self.app(*args, **opts)
            (h.selector.parent / "policy-location").write_text(str(opts["retained_policy"]))
            original = app.wsgi_app

            def observe(environ, start_response):
                event("request")
                return original(environ, start_response)

            def validate():
                try:
                    app.extensions["retained_policy_check"]()
                except ValueError:
                    event("refused")
                    raise

            def validated():
                opts["retained_worker_validated"]()
                event("proof")

            app.wsgi_app = observe
            # Only the master may unwind the temporary policy context.
            owner = os.getpid()
            try:
                tasks_revision_socket.serve_revision_socket(
                    app, listener, jobs=SimpleNamespace(running=running),
                    check_policy=validate, retained_worker_validated=validated,
                )
            except SystemExit as error:
                if os.getpid() != owner:
                    os._exit(error.code if isinstance(error.code, int) else 1)
                raise

        master = os.fork()
        if master == 0:
            try:
                os.chdir(h.candidate)
                guard.run(h.candidate, self.digest, serve)
            except SystemExit as error:
                os._exit(error.code if isinstance(error.code, int) else 1)
            except BaseException:
                import traceback
                traceback.print_exc()
                os._exit(1)
            os._exit(0)
        listener.close()

        def fresh(previous):
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                try:
                    receipt = guard.proof(self.s, h.candidate)
                    if receipt != previous:
                        return receipt
                except (ReleaseRejected, FileNotFoundError, ProcessLookupError):
                    pass
                time.sleep(0.05)
            self.fail("No current worker proof")

        try:
            with patch.object(self.s, "pinned_pid", return_value=master):
                first = fresh(None)
                request()
                worker = first[-1][0]
                self.assertEqual(guard.children_of(master), [str(worker)])
                os.kill(worker, signal.SIGKILL)
                second = fresh(first)
                request()
                self.assertNotEqual(first[-1], second[-1])
                self.assertEqual(first[:-1], second[:-1])
                write_json(guard.state("worker"), first)
                with self.assertRaises(ReleaseRejected):
                    guard.proof(self.s, h.candidate)
                write_json(guard.state("worker"), second)
                self.assertEqual(guard.proof(self.s, h.candidate), second)
                # Change the synthetic policy, leaving the three stores untouched.
                policy_file = Path((h.selector.parent / "policy-location").read_text())
                policy_file.write_text("{}")
                worker = second[-1][0]
                self.assertEqual(guard.children_of(master), [str(worker)])
                os.kill(worker, signal.SIGKILL)
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline and "refused" not in events.read_text():
                    time.sleep(0.05)
                with self.assertRaises((OSError, HTTPException)):
                    request()
                lines = events.read_text().splitlines()
                actions = [line.split()[0] for line in lines]
                self.assertEqual(actions[:6], ["proof", "jobs", "request"] * 2)
                self.assertGreater(len(actions), 6)
                self.assertEqual(set(actions[6:]), {"refused"})
                self.assertEqual(json.loads(guard.state("worker").read_bytes()), second)
        finally:
            os.kill(master, signal.SIGTERM)
            os.waitpid(master, 0)
            self.assertFalse(Path(f"/proc/{master}").exists())
            if events.exists():
                for pid in {line.split()[1] for line in events.read_text().splitlines()}:
                    self.assertFalse(Path(f"/proc/{pid}").exists())
            location = h.selector.parent / "policy-location"
            if location.exists():
                self.assertFalse(Path(location.read_text()).exists())
            self.assertEqual(self.f.snapshot(), self.before)

    @unittest.skipUnless(sys.platform == "linux", "requires disposable Linux")
    def test_selection_process_exit(self):
        h = self.h
        h.artifact.rename(h.candidate)
        marker = dict(candidate=h.digest, base=h.base, previous=h.base,
                      slots=[4397, 4398], development_fix_forward=True)
        marker["retained"] = self.s.bind_journal(marker)
        write_json(h.journal, marker)
        write_json(guard.state("pending"), marker["retained"])
        self.s._record_release(4398, h.candidate)
        h.processes[h.units[4398]] = h.candidate
        self.start()
        controller = os.fork()
        if controller == 0:
            try:
                with patch.object(self.s, "promote", side_effect=lambda: os._exit(71)):
                    self.s.select(4398)
            finally:
                os._exit(72)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(controller, 0)[1]), 71)
        self.assertEqual(self.s.selected(), 4398)
        self.assertTrue(guard.state("pending").exists())
        h.processes[h.units[4398]] = h.candidate
        self.s.reconcile(json.loads(h.journal.read_bytes()), h.previous)
        self.assertFalse(guard.state("pending").exists())
        self.assertEqual(h.processes[h.units[4397]], h.previous)
        self.assertTrue(guard.state("selected").exists())
        self.assertEqual(self.f.snapshot(), self.before)
