"""Offline only. Run the checked shim and pin the first Gunicorn worker after fork."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import test_decision_answer_launch as fixture
from release_plan import release_lock, rollback


class DeadlineTest(unittest.TestCase):
    def test_missing_kernel_binding(self):
        with patch.object(fixture.report_launch, "signal", object()):
            with self.assertRaises(ValueError):
                fixture.report_launch.bind_deadline(fixture.report_deadline())

    def exercise(self, case):
        report = fixture.ReportsLaunchTest()
        self.addCleanup(report.doCleanups)
        report.setUp()
        f, h = report.f, report.harness
        app = f.artifact / "tasks"
        ready = h.root / ("replacement" if case == "early" else "armed")
        script = app.read_text()
        app.write_text(script[:script.index("    probe.arm")] +
                       f"    root, case = Path({str(h.root)!r}), {case!r}\n" + WORKERS +
                       script.split("    probe.stop()")[1])
        manifest = f.artifact / "SHA256SUMS"
        manifest.write_text("".join(f"{fixture.file_hash(f.artifact / name)}  {name}\n"
                                    for name in ("tasks", fixture.SHIM, fixture.report_launch.SHIM)))
        f.digest = fixture.file_hash(manifest)
        f.candidate = f.layout.releases / f.digest
        for item in (f.entry, f.entry["checks"][0], f.entry["review"]):
            item["candidate"] = f.digest
        grant = f.slots.report = replace(report.grant, candidate=f.digest, expires_at=fixture.report_deadline(3))
        start = monotonic()
        end = start + (datetime.fromisoformat(grant.expires_at) - datetime.now(timezone.utc)).total_seconds()
        gate, armed = Event(), Event()
        phases = {}
        def mark(key):
            phases[key] = round((monotonic() - end) * 1000)

        def stall(key):
            mark(key)
            if not gate.wait(6):
                raise TimeoutError(key)
            mark(key + "_end")

        def probe(port, credential):
            if port == fixture.CANDIDATE:
                while not ready.exists() and monotonic() < end:
                    sleep(.005)
                self.assertTrue(ready.exists())
                armed.set()
                if case in ("readiness", "both", "early"):
                    stall("readiness")
                    raise RuntimeError("deadline")
            f.direct_check(port, credential)

        def recover():
            stall("recovery")
            if case == "recovery":
                with release_lock(f.layout):
                    self.assertEqual(f.slots.selected(), fixture.CANDIDATE)
                    self.assertEqual(f.layout.current.resolve(), f.candidate)
                    ok, why = rollback(f.layout, f.previous, grant.base, None, f.smoke,
                                       slots=f.slots, prior_port=fixture.PRIOR)
                    self.assertTrue(ok, why)
            f.slots.verify_report_fallback(fixture.CANDIDATE, f.previous)

        if case == "both":
            # Run the claim broker in a disposable process that exits before the stall.
            def broker(listener, first, current, grant, records, candidate, **options):
                options["before_claim"]()
                self.assertEqual(current(), first)
                script = """
import json, os, socket, sys
from pathlib import Path
import decision_answer_launch as launch
from report_launch import ReportLaunch
fd, records, invocation, pid, data = sys.argv[1:]
first = invocation, int(pid)
grant = ReportLaunch(**json.loads(data))
if not hasattr(socket, "SO_PEERCRED"):
    launch.peer_identity = lambda _: (first[1], os.getuid())
with socket.socket(fileno=int(fd)) as listener:
    listener.settimeout(3)
    print(launch.accept_claim(listener, first, lambda: first, grant, Path(records), grant.candidate))
"""
                fd = listener.fileno()
                outcome = subprocess.run(
                    [sys.executable, "-B", "-c", script, str(fd), records, first[0], str(first[1]),
                     json.dumps(asdict(grant))], pass_fds=(fd,), cwd=Path(fixture.__file__).parent,
                    capture_output=True, check=True, text=True, timeout=5,
                )
                mark("broker_exit")
                return outcome.stdout.strip()
            self.enterContext(patch("release_slots.accept_claim", side_effect=broker))

        f.slots._check_http.side_effect = probe
        with ThreadPoolExecutor(max_workers=2) as pool:
            deployment = pool.submit(f.release)
            try:
                if not armed.wait(4):
                    self.fail(str(deployment.result(timeout=1)))
                master = h.process
                self.assertNotEqual(int(ready.read_text()), master.pid)
                if case not in ("readiness", "both", "early"):
                    self.assertEqual(deployment.result(timeout=3)["status"], "released")
                recovery = pool.submit(recover) if case in ("both", "recovery") else None
                if case == "cancel":
                    (h.root / "cancel").touch()
                exited = h.root / "reaped"
                while not exited.exists() and monotonic() < end:
                    sleep(.002)
                mark("exit")
                self.assertTrue(exited.exists())
                self.assertLess(phases["exit"], 0)
                replacement = h.root / "replacement"
                while not replacement.exists() and monotonic() < end + 1:
                    sleep(.005)
                self.assertNotEqual(int(replacement.read_text()), int(exited.read_text()))
                if case != "early":
                    self.assertEqual(ready.read_text(), exited.read_text())
                sleep(max(0, end + .03 - monotonic()))
                self.assertIsNone(master.poll())
                if case in ("cancel", "early"):
                    self.assertFalse((h.root / "test-kernel/expired").exists())
                if case == "early":
                    self.assertFalse((grant.directory(h.records) / "runtime-stage-sample.claim").exists())
                (h.root / "finish").touch()
                h.finish_child()
            finally:
                (h.root / "cancel").touch()
                (h.root / "finish").touch()
                gate.set()
            if recovery:
                recovery.result(timeout=2)
            if case in ("readiness", "both", "early"):
                self.assertEqual(deployment.result(timeout=2)["status"], "rejected")
        if case == "both":
            self.assertLess(phases["broker_exit"], phases["readiness"])
        for key in ("readiness", "recovery"):
            if case in (key, "both"):
                self.assertLess(phases[key], phases["exit"])
                self.assertGreater(phases[key + "_end"], 0)
        with self.assertRaises(FileExistsError):
            grant.claim(h.records, f.digest, ("b" * 32, 45))
        f.slots.report = f.slots.launch_result = None
        f.slots._check_http.side_effect = h.probe
        recovered = f.release()
        self.assertEqual(recovered["reason_code"], "activation_interrupted")
        self.assertEqual(recovered["active"], f.base)
        self.assertIsNone(recovered.get("rollback_failure"))
        self.assertEqual(f.slots.selected(), fixture.PRIOR)
        mark("fallback")
        f.journal.rename(h.root / "spent.activation")
        mark("journal")
        self.assertEqual(f.release()["status"], "released")
        self.assertEqual(h.executed.read_text(), "off")
        self.assertEqual(h.started[-1], (fixture.CANDIDATE, False))
        mark("ordinary")
        print(case, "ms relative to expiry", phases)

    def test_stalls_and_cancellation(self):
        for case in ("readiness", "recovery", "both", "cancel", "early"):
            with self.subTest(case=case):
                try:
                    self.exercise(case)
                finally:
                    self.doCleanups()


WORKERS = """
    import signal, socket, time
    from gunicorn.app.base import BaseApplication
    from gunicorn.arbiter import Arbiter
    from gunicorn.workers.gthread import ThreadWorker
    from tasks_revision_socket import serve_revision_socket
    from types import SimpleNamespace

    def publish_pid(name, pid):
        # Readers treat existence as readiness. Publish only a complete PID.
        pending = root / (name + ".tmp")
        pending.write_text(str(pid))
        pending.replace(root / name)

    def run_child(worker):
        if worker.age == 1:
            assert probe.timer is not None
            os.kill(os.getpid(), signal.SIGSTOP)
        else:
            assert probe.timer is None
            publish_pid("replacement", os.getpid())
            time.sleep(8)

    def run_master(application):
        arbiter = Arbiter(application)
        arbiter.pid = os.getpid()
        arbiter.LISTENERS = []
        if case == "early":
            def before_init(server, worker):
                if worker.age == 1:
                    os._exit(0)
            arbiter.cfg.set("post_fork", before_init)
        first = arbiter.spawn_worker()
        child = first
        try:
            pid, status = os.waitpid(first, os.WUNTRACED)
            if case != "early":
                assert os.WIFSTOPPED(status)
                publish_pid("armed", pid)
                limit = time.monotonic() + 6
                while True:
                    if (root / "test-kernel/expired").exists() or (root / "cancel").exists():
                        assert not (root / "test-kernel").exists() or int((root / "test-kernel/bound").read_text()) == first
                        os.kill(first, signal.SIGKILL)
                    got, status = os.waitpid(first, os.WNOHANG)
                    if got:
                        break
                    assert time.monotonic() < limit
                    time.sleep(.002)
                assert os.WIFSIGNALED(status) and os.WTERMSIG(status) == signal.SIGKILL
            else:
                assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0
            child = None
            publish_pid("reaped", first)
            arbiter.WORKERS.pop(first).tmp.close()
            child = arbiter.spawn_worker()
            limit = time.monotonic() + 6
            while not (root / "finish").exists():
                assert time.monotonic() < limit
                time.sleep(.005)
            assert os.waitpid(child, os.WNOHANG)[0] == 0
        finally:
            if child and child in arbiter.WORKERS:
                try:
                    if not os.waitpid(child, os.WNOHANG)[0]:
                        os.kill(child, signal.SIGKILL)
                        os.waitpid(child, 0)
                except ChildProcessError:
                    pass

    BaseApplication.run = run_master
    ThreadWorker.run = run_child
    serve_revision_socket(SimpleNamespace(logger=logging.getLogger(), extensions={}), socket.socket(), runtime_stage_probe=probe)
"""
