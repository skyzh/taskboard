"""Disposable CI model of the operator's post-snapshot checks. Never imported by deployment."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
from time import perf_counter
import unittest
from unittest.mock import patch

import managed_start
import release_plan
import test_writer_fence
import writer_fence


class Cutover(unittest.TestCase):
    def test_current_schema(self):
        self.compare(before=True)
        self.compare(before=False)

    def compare(self, before):
        case = test_writer_fence.FenceTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.prepare(real=True, current=True)
        f = case.f
        fence = f.slots.writer_fence
        linux = os.environ.get("TASKS_DISPOSABLE_SYSTEMD") == "1"
        controls = Controls(case) if linux else None
        with closing(sqlite3.connect(case.db)) as db, db:
            db.execute("CREATE TABLE padding AS SELECT zeroblob(?) AS data", ((186 if linux else 2) << 20,))
        scans = []
        fingerprint = writer_fence.fingerprint
        verify = fence.verify_backup
        select = f.slots.select
        excluded = case.host.excluded
        start = None
        checks = routes = 0

        def scan(path):
            t = perf_counter()
            value = fingerprint(path)
            scans.append(round(perf_counter() - t, 4))
            return value

        def exclusive(key):
            nonlocal checks
            if start is not None:
                checks += 1
                if controls:
                    controls.exclusion(before)
            return excluded(key)

        def route(*args):
            nonlocal routes
            if start is not None:
                routes += 1
                if controls:
                    controls.sweep(before)
            return True

        def snapshot(database, backup):
            nonlocal start
            start = perf_counter()
            self.assertTrue(verify(database, backup))
            if before:
                # Replay the installed adapter's redundant pre-DDL pass on equal revisions.
                import json
                marker = json.loads(f.journal.read_bytes())
                self.assertTrue(fence.require_exclusive())
                self.assertTrue(fence.eligible(marker, f.candidate, case.host.environment))
            return True

        def selection(port):
            nonlocal start
            select(port)
            elapsed = perf_counter() - start
            start = None
            calls = controls.calls if controls else 0
            print(f"Synthetic cutover before={before} bytes={case.db.stat().st_size} "
                  f"verification_start_to_selection_s={elapsed:.4f} fingerprints_s={scans} "
                  f"exclusions={checks} routes={routes} systemctl={calls}", flush=True)
            self.assertEqual((checks, routes), (10, 14) if before else (7, 7))
            if controls:
                self.assertEqual(calls, 620 if before else 105)

        with (patch.object(writer_fence, "fingerprint", scan),
              patch.object(case.host, "excluded", exclusive),
              patch.object(managed_start, "excluded", route),
              patch.object(fence, "verify_backup", snapshot),
              patch.object(f.slots, "select", selection),
              patch.object(release_plan, "staged_schema", wraps=release_plan.staged_schema) as staged):
            self.assertEqual(f.release()["status"], "released")
            self.assertFalse(any("app-upgrade" in c.args for c in staged.call_args_list))
        self.assertEqual(len(scans), 2)
        self.assertIsNone(start)
        self.assertEqual(case.gate.read(), {"open": case.host.target})
        case.doCleanups()


class Controls:
    """Model command volume with real, uniquely named user units on a disposable runner."""
    calls = 0

    def __init__(self, case):
        from disposable_manager import DisposableManager, ctl, group, populated, run, wait_for
        manager = DisposableManager(case, case.db)
        self.ctl = ctl
        self.units = [manager.prefix + f"-idle{i}.service" for i in range(4)]
        directory = Path(os.environ["XDG_RUNTIME_DIR"]) / "systemd/user"
        directory.mkdir(parents=True, exist_ok=True)
        case.addCleanup(ctl, "daemon-reload")
        for unit in self.units:
            path = directory / unit
            with path.open("x") as stream:
                case.addCleanup(path.unlink)
                stream.write("[Service]\nExecStart=/usr/bin/true\n")
        ctl("daemon-reload")
        transient = manager.units[0]
        run("systemd-run", "--user", "--collect", "--property=Type=exec", "--unit=" + transient,
            "/usr/bin/sleep", "120")
        path = group(transient)
        pair = [transient, self.units[0]]
        self.compare(pair, active=True)
        ctl("stop", transient)
        wait_for(lambda: not manager.loaded(transient) and not populated(path), "fixture still running")
        self.compare(pair, active=False)

    def compare(self, pair, active):
        state = self.ctl("show", *pair, "--all", "-pActiveState", "-pId", "-pMainPID")
        print(f"Synthetic pair active={active} {state.strip()!r}", flush=True)
        remaining = set(pair)
        for block in state.strip().split("\n\n"):
            fields = block.splitlines()
            record = dict(field.split("=", 1) for field in fields)
            unit = record["Id"]
            remaining.remove(unit)
            expected = {"Id": unit}
            for prop in ("ActiveState", "MainPID"):
                expected[prop] = self.ctl("show", unit, "-p" + prop, "--value").strip()
            running = active and unit == pair[0]
            if (len(fields) != 3 or record != expected
                    or record["ActiveState"] not in (("active",) if running else ("inactive", "failed"))
                    or (int(record["MainPID"]) <= 0 if running else record["MainPID"] != "0")):
                raise AssertionError((record, expected))
        if remaining:
            raise AssertionError("Incomplete unit response")

    def query(self, *args):
        self.calls += 1
        self.ctl(*args)

    def show(self, before, units, *properties):
        if before:
            for unit in units:
                for prop in properties:
                    self.query("show", unit, "-p" + prop, "--value")
        else:
            self.query("show", *units, "--all", "-pId", *("-p" + prop for prop in properties))

    def sweep(self, before):
        props = ("NeedDaemonReload", "RefuseManualStart", "Restart")
        self.show(before, self.units, *props)
        for index in (0, 2):
            self.show(before, [self.units[index]], *props)
            self.show(before, [self.units[index + 1]], props[0])

    def exclusion(self, before):
        self.sweep(before)
        for _ in range(3):
            self.show(before, self.units[:2], "ActiveState", "MainPID")
        self.query("list-jobs", "--no-legend")
        self.query("show", self.units[1], "-pActiveState", "--value")
