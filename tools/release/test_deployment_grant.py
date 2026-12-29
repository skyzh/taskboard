"""Offline checked-main trials using real locks and disposable deployment records."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from types import SimpleNamespace
from pathlib import Path
import sqlite3
import subprocess
import sys
from unittest import TestCase
from unittest.mock import patch

import deployment_trial as trial
import release_observation as observation
import notification_worker as notification
from operator_deploy import checked_main_receipt
from taskboard_server.managed_ready_service import _Publisher
import fallback_worker as worker
from local_queue import queue_lock
from release_plan import ReleaseRejected, file_hash, release_lock, write_json
import test_managed_fallback as managed
import test_select_fallback as independent


class DeploymentGrantTest(TestCase):
    def prepare(self, mode, count):
        fixture = managed.ManagedFallbackTest() if mode else independent.FallbackTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        c = self.c = fixture.case if mode else fixture
        commit = "b" * 40
        repo = "example/board"
        c.config["github"] = {"repo": repo}
        if mode and count == 18:
            fixture.add_eighteenth()
        scope = json.loads(c.scopes.read_text())
        if not mode and count == 18:
            state = c.path.parent / "journal-17"
            state.touch(mode=0o600)
            state.with_suffix(".lock").touch(mode=0o600)
            major, minor, inode = worker.lock_key(state)
            c.locks.append(f"19: FLOCK ADVISORY WRITE 99 {major:x}:{minor:x}:{inode} 0 EOF")
            scope["scopes"].append(dict(scope["scopes"][0], recipient="extra", state=str(state)))
            c.snapshot["scopes"].append(dict(c.snapshot["scopes"][0], recipient="extra"))
            c.snapshot.update(enrolled=count, active=count)
            write_json(c.scopes, scope)
            write_json(c.status, c.snapshot)
            c.plan.update(enrolled=count, scope_sha256=file_hash(c.scopes))
            write_json(c.plan_path, c.plan)
        if not mode:
            c.config["release_observation_worker"] = {"plan": str(c.plan_path), "sha256": file_hash(c.plan_path)}
        checked = c.records / (commit + ".json")
        evidence = json.loads(checked.read_text())
        evidence["github"] = dict(repo=repo, commit=commit, workflow_run_id=11, check_suite_id=22,
                                  checks={"check": {"run_id": 33}}, main_tip=commit)
        write_json(checked, evidence)
        self.grant = dict(repo=repo, commit=commit, attempt="11:22:33", task_id=1, source_id=2, generation=3,
                          grant_id="e" * 32, scope_sha256=file_hash(c.scopes),
                          recipients=[r["recipient"] for r in scope["scopes"]],
                          starts_at="2026-12-14T23:59:59Z",
                          expires_at=(datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat().replace("+00:00", "Z"))
        if mode:
            self.grant["approved_roster"] = c.plan["approved_roster"]
        self.publisher = self.enterContext(closing(_Publisher())) if mode else None
        self.bind()
        self.mount = self.enterContext(patch.object(trial, "read_mount_status", return_value=(
            {"commit": commit, "deployed_at": independent.AT}, {"status": "ok"})))
        self.project = self.enterContext(patch.object(trial, "project"))

    def bind(self):
        c = self.c
        grant = c.path.parent / "trial.json"
        write_json(grant, self.grant)
        c.config["deployment_trial"] = {"path": str(grant), "sha256": file_hash(grant)}
        write_json(c.path, c.config)

    def publish(self):
        c = self.c
        self.publisher.publish(c.status, json.loads(c.status.read_text()))
        info = os.fstat(self.publisher.held.fileno())
        key = f"{os.major(info.st_dev):x}:{os.minor(info.st_dev):x}:{info.st_ino}"
        c.locks[19:] = [f"20: FLOCK ADVISORY WRITE 99 {key} 0 EOF"]

    def capture(self):
        c = self.c
        candidate = c.plan["manifest"]
        receipt = checked_main_receipt(c.config, self.grant["commit"])
        pending = receipt.with_suffix(".future")
        receipt.rename(pending)
        try:
            self.publish()
            handoff = trial.Handoff(c.config, c.path, self.grant, candidate)
            if not handoff.capture(candidate, 99, lambda status: True):
                raise ValueError("No snapshot.")
            return handoff
        finally:
            pending.rename(receipt)

    def observe(self):
        c = self.c
        handoff = self.capture() if self.publisher else None
        with queue_lock(c.records) as queue:
            trial.observe_trial(c.config, c.path, c.layout, c.records, "b" * 40, queue, handoff=handoff)

    def test_candidate_startup_waits_for_publication_and_pins_the_first_snapshot(self):
        self.prepare(True, 18)
        c = self.c
        receipt = checked_main_receipt(c.config, self.grant["commit"])
        receipt.unlink()
        c.status.unlink()
        candidate = c.plan["manifest"]
        handoff = trial.Handoff(c.config, c.path, self.grant, candidate)
        unit = c.config["notification_worker"]["unit"]
        calls = []

        def publish(seconds):
            calls.append(seconds)
            write_json(c.status, c.snapshot)
            self.publish()

        ready = notification.checked_worker(
            lambda _: True, unit, c.status, c.scopes, lambda: calls.append("restart"),
            schedule=notification.schedule_args(c.config, c.layout), candidate_check=handoff.capture,
            run=lambda *a, **kw: SimpleNamespace(stdout="99"), pause=publish,
        )
        self.assertTrue(ready(candidate))
        self.assertEqual(calls, ["restart", 1])
        self.assertEqual(handoff.first.invocation_id, c.props["InvocationID"])
        with self.assertRaisesRegex(ValueError, "Repeated"):
            handoff.capture(candidate, 99, lambda _: True)
        first = self.publisher.held
        self.publish()
        self.assertTrue(first.closed)
        self.assertFalse(self.publisher.held.closed)

    def test_managed_capture_requires_complete_roster_and_respects_optional_pin(self):
        self.prepare(True, 17)
        with self.assertRaisesRegex(ValueError, "Wrong rotation"):
            self.capture()
        self.doCleanups()
        self.prepare(True, 18)
        props = self.c.props
        pin = dict(pid=int(props["MainPID"]), start_us=int(props["ExecMainStartTimestampMonotonic"]),
                   invocation_id=props["InvocationID"])
        invalid = [None, [], {}, "worker", dict(pin, pid=True), dict(pin, pid=float(pin["pid"])),
                   dict(pin, start_us=float(pin["start_us"])), dict(pin, pid=100),
                   dict(pin, start_us=pin["start_us"] + 1), dict(pin, invocation_id="2" * 32)]
        invalid.extend({k: v for k, v in pin.items() if k != missing} for missing in pin)
        for value in invalid:
            with self.subTest(value=value):
                self.grant["worker_identity"] = value
                self.bind()
                with self.assertRaisesRegex(ValueError, "approved worker identity"):
                    self.observe()
                self.project.assert_not_called()
        self.grant["worker_identity"] = pin
        self.bind()
        self.observe()
        self.project.assert_called_once()

    def test_supersession_and_replacement_before_proof_never_project(self):
        self.prepare(True, 18)
        c = self.c
        handoff = self.capture()
        with queue_lock(c.records) as queue:
            def observe(active):
                trial.observe_trial(c.config, c.path, c.layout, c.records, active, queue, handoff=handoff)

            observe("c" * 40)
            self.assertFalse(handoff.spent)
            c.props["InvocationID"] = "2" * 32
            with self.assertRaisesRegex(ValueError, "originally approved worker"):
                observe(self.grant["commit"])
            with self.assertRaisesRegex(ValueError, "spent"):
                observe(self.grant["commit"])
        self.project.assert_not_called()

    def test_proof_time_survives_delayed_projection_and_later_restart(self):
        self.prepare(True, 18)
        self.observe()
        config, layout, records, item = self.project.call_args.args
        proof = item["observed_at"]
        self.c.props["InvocationID"] = "2" * 32
        staged = []

        def inspect(command, **kwargs):
            staged.append(json.loads(Path(command[-1]).read_text())["observed_at"])

        later = datetime.fromisoformat(proof) + timedelta(seconds=10)
        with (patch.dict(os.environ, TASKS_PROJECT_EXTENSIONS="offline"),
              patch.object(observation, "datetime", wraps=datetime) as clock,
              patch.object(observation.subprocess, "run", side_effect=inspect)):
            clock.now.return_value = later
            observation.project(config, layout, records, item)
            without_time = {k: v for k, v in item.items() if k != "observed_at"}
            for bad in (without_time, dict(item, observed_at="invalid"),
                        dict(item, observed_at="2000-01-01T00:00:00Z"),
                        dict(item, observed_at=(later + timedelta(seconds=1)).isoformat())):
                with self.assertRaises(ValueError):
                    observation.project(config, layout, records, bad)
            observation.project(config, layout, records, {k: v for k, v in item.items() if k != "trial"})
        self.assertEqual(staged, [proof, later.isoformat().replace("+00:00", "Z")])

    def test_verified_rosters_and_locks(self):
        for mode in (True, False):
            for count in ((18,) if mode else (17, 18)):
                with self.subTest(managed=mode, count=count):
                    self.prepare(mode, count)

                    def check(config, layout, records, item, *, locks):
                        self.assertEqual(len(locks), 2)
                        for lock in (queue_lock(records), release_lock(layout)):
                            with self.assertRaises(ReleaseRejected), lock:
                                self.fail("operation outside a lock")
                        self.assertEqual((item["condition"], item["ancestors"]), ("deployed", []))
                        self.assertNotIn("fictional", json.dumps(item))

                    self.project.side_effect = check
                    self.observe()
                    self.project.assert_called_once()
                    self.doCleanups()

    def test_missing_tick_substitution_and_stopped_sender(self):
        for mode in (True, False):
            self.prepare(mode, 18)
            c = self.c
            for changes in (dict(observed_at=independent.AT),
                            dict(status="enrollment_off"), dict(status="running")):
                with patch.dict(c.snapshot["scopes"][-1], changes), self.assertRaises(ValueError):
                    write_json(c.status, c.snapshot)
                    self.observe()
            self.project.assert_not_called()
            write_json(c.status, c.snapshot)
            self.observe()
            self.project.assert_called_once()
            self.doCleanups()

    def test_pre_activation_membership_changes_invalidate_even_after_restoration(self):
        for mode in (True, False):
            for name in ("scopes", "status"):
                self.prepare(mode, 18 if mode else 17)
                c = self.c
                path = getattr(c, name)
                before = path.read_bytes()
                changed = json.loads(before)
                changed["scopes"][0]["recipient"] = "substitute"
                write_json(path, changed)
                with queue_lock(c.records) as queue, self.assertRaises(ValueError):
                    trial.observe_trial(c.config, c.path, c.layout, c.records, "a" * 40, queue)
                path.write_bytes(before)
                with self.assertRaises(ValueError):
                    self.observe()
                self.project.assert_not_called()
                self.doCleanups()

    def test_failed_sender_check_cannot_hide_roster_drift(self):
        for mode in (True, False):
            for name in ("scopes", "status"):
                self.prepare(mode, 18)
                path = getattr(self.c, name)
                before = path.read_bytes()
                changed = json.loads(before)
                changed["scopes"][0]["recipient"] = "substitute"

                def substitute(_):
                    write_json(path, changed)
                    return self.mount.return_value

                self.mount.side_effect = substitute
                with self.assertRaises(ValueError):
                    self.observe()
                self.mount.side_effect = None
                path.write_bytes(before)
                with self.assertRaises(ValueError):
                    self.observe()
                self.project.assert_not_called()
                self.doCleanups()

    def test_restore_before_final_read_still_requires_new_grant(self):
        original = worker.worker_matches
        for mode in (True, False):
            for count in ((18,) if mode else (17, 18)):
                with self.subTest(managed=mode, count=count):
                    self.prepare(mode, count)
                    status = self.c.status
                    before = status.read_bytes()
                    changed = json.loads(before)
                    changed["scopes"][0]["recipient"] = "substitute"

                    def substitute(_):
                        write_json(status, changed)
                        return self.mount.return_value

                    def restore(*args, **kwargs):
                        try:
                            return original(*args, **kwargs)
                        finally:
                            status.write_bytes(before)

                    self.mount.side_effect = substitute
                    with patch.object(worker, "worker_matches", side_effect=restore) as verify:
                        with self.assertRaises(ValueError):
                            self.observe()
                        verify.assert_called_once()
                    self.mount.side_effect = None
                    self.assertEqual(status.read_bytes(), before)
                    with self.assertRaises(ValueError):
                        self.observe()
                    self.project.assert_not_called()
                    self.grant.update(grant_id="f" * 32)
                    self.bind()
                    self.observe()
                    self.project.assert_called_once()
                self.doCleanups()

    def test_managed_owner_drift_requires_fresh_grant(self):
        self.prepare(True, 18)
        with closing(sqlite3.connect(self.c.path.parent / "journal-0")) as db:
            with db:
                db.execute("UPDATE sender SET owner='reassigned'")
            with self.assertRaises(ValueError):
                self.observe()
            with db:
                db.execute("UPDATE sender SET owner='fictional-0'")
        with self.assertRaises(ValueError):
            self.observe()
        self.project.assert_not_called()
        self.grant.update(grant_id="f" * 32)
        self.bind()
        self.observe()
        self.project.assert_called_once()

    def test_drift_requires_fresh_grant(self):
        self.prepare(True, 18)
        c = self.c
        old = c.scopes.read_bytes()
        original = worker.worker_matches

        def change(*args, **kwargs):
            result = original(*args, **kwargs)
            updated = json.loads(old)
            updated["scopes"][0]["recipient"] = "replacement"
            write_json(c.scopes, updated)
            return result

        with patch.object(worker, "worker_matches", side_effect=change), self.assertRaises(ValueError):
            self.observe()
        c.scopes.write_bytes(old)
        with self.assertRaises(ValueError):
            self.observe()
        self.project.assert_not_called()
        self.grant.update(grant_id="f" * 32)
        self.bind()
        self.observe()
        self.project.assert_called_once()

    def test_stale_or_revoked_config_expiry_and_unrelated_pending(self):
        self.prepare(False, 17)
        c = self.c
        write_json(c.path, {})
        with self.assertRaises(ValueError):
            self.observe()
        self.bind()
        self.mount.side_effect = lambda _: (write_json(c.path, {}) or self.mount.return_value)
        with self.assertRaises(ValueError):
            self.observe()
        self.bind()
        pending = c.records / "pending-deployment-observation.json"
        write_json(pending, {"other": True})
        with self.assertRaises(ValueError):
            self.observe()
        self.assertEqual(json.loads(pending.read_text()), {"other": True})
        pending.unlink()
        self.grant["expires_at"] = independent.AT
        self.bind()
        with self.assertRaises(ValueError):
            self.observe()
        self.project.assert_not_called()

    def test_trial_receipt_read_in_isolated_operator_process(self):
        self.prepare(False, 17)
        result = subprocess.run(
            [sys.executable, "-E", "-B", "-c",
             "import json, sys, deployment_trial as trial; "
             "from types import SimpleNamespace; from pathlib import Path; "
             "layout = SimpleNamespace(database=Path(sys.argv[1])); "
             "print(trial._recorded(layout, json.load(sys.stdin)))", str(self.c.layout.database)],
            cwd=Path(__file__).resolve().parent, input=json.dumps(self.grant), text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "False")

    def test_reconciliation_uses_the_selected_board_and_exact_grant(self):
        self.prepare(False, 17)
        with patch("release_storage.deployment_recorded", return_value=True) as recorded:
            self.observe()
        commit = self.grant["commit"]
        recorded.assert_called_once_with(self.c.layout, 1, 2, f"release:3:deployed:{commit}:release-main-{commit}")
        self.mount.assert_not_called()
        self.project.assert_not_called()

    def test_unavailable_receipt_stops_before_projection(self):
        self.prepare(False, 17)
        with patch("release_storage.deployment_recorded", side_effect=ValueError("Unavailable receipt.")), \
                self.assertRaisesRegex(ValueError, "Unavailable receipt"):
            self.observe()
        self.mount.assert_not_called()
        self.project.assert_not_called()

    def test_interrupted_receipt_never_reissues(self):
        self.prepare(True, 18)

        def interrupt(*args, **kwargs):
            with closing(sqlite3.connect(self.c.layout.database)) as db, db:
                db.execute("INSERT INTO extension_deliveries VALUES (1,2,?)",
                           ("release:3:deployed:" + "b"*40 + ":release-main-" + "b"*40,))
            raise InterruptedError()

        self.project.side_effect = interrupt
        with self.assertRaises(InterruptedError):
            self.observe()
        self.observe()
        self.project.assert_called_once()

    def test_wrong_attempt_unhealthy_or_wrong_mount(self):
        self.prepare(True, 18)
        served, health = self.mount.return_value
        for record, change in ((served, {"commit": "d"*40}), (health, {"status": "failed"}),
                               (self.grant, {"attempt": "11:22:44"})):
            with patch.dict(record, change), self.assertRaises(ValueError):
                self.bind()
                self.observe()
        self.project.assert_not_called()
