"""Rehearse a web fallback while the original managed sender stays running."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
from unittest import TestCase
from unittest.mock import patch

from local_queue import queue_lock
from notification_worker import exec_notification_worker
from release_plan import file_hash, release_lock, rollback, write_json
import fallback_worker as worker
import select_fallback as action
import test_select_fallback as fixture


class ManagedFallbackTest(TestCase):
    def setUp(self):
        case = self.case = fixture.FallbackTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.config["notification_worker"] = {
            **{key: case.plan[key] for key in ("unit", "scope_config", "status")},
            "scheduled_work": True,
            "stats_transfer": [str(case.path.parent / "assignment"), str(case.layout.lock)],
        }
        case.config["notification_slot_credential"] = {"client_env": "FIXTURE_CLIENT", "secret_env": "FIXTURE_VALUE"}
        settings = json.loads(case.scopes.read_text())
        for row in settings["scopes"]:
            row["secret"] = None
            path = Path(row["state"])
            path.touch(mode=0o600)
            path.with_suffix(".lock").chmod(0o600)
        write_json(case.scopes, settings)
        schedule = Path(str(case.layout.database) + ".schedule")
        schedule.with_suffix(".schedule.lock").touch(mode=0o600)
        major, minor, inode = worker.lock_key(schedule)
        case.locks.append(f"17: FLOCK ADVISORY WRITE 99 {major:x}:{minor:x}:{inode} 0 EOF")
        case.plan.update(managed=True, directory=str(case.source), commit="b" * 40, manifest=case.source.name,
                         scope_sha256=file_hash(case.scopes))
        write_json(case.plan_path, case.plan)
        full = {"status": "completed", "slot": datetime.now(timezone.utc).isoformat()}
        case.snapshot.update(commit=case.plan["commit"], manifest=case.source.name, stats={},
                             scheduled_work={"full": full, "deferrals": {"status": "completed"}})
        write_json(case.status, case.snapshot)
        operator = Path(action.__file__).with_name("operator_deploy.py").resolve()
        launch = shlex.join(["/usr/bin/python3", "-B", str(operator), "--config", str(case.path),
                             "--run-notification-worker", str(case.scopes), str(case.status)])
        case.props["ExecStart"] = f"{{ argv[]={launch} ; }}"

        self.capture_process()

    def capture_process(self):
        case = self.case

        def capture(python, command):
            case.process.return_value = Path(python).resolve(), [*map(os.fsencode, command), b""]

        exec_notification_worker(case.config, case.layout, case.scopes, case.status, exec_worker=capture,
                                 run=case.case.systemd,
                                 read_environment=lambda pid: b"FIXTURE_CLIENT=fixture-client\0FIXTURE_VALUE=dummy\0")

    def test_select_and_recover_preserve_running_sender(self):
        case = self.case
        plan, status = case.plan_path.read_bytes(), case.status.read_bytes()
        write_json(case.path, case.config)
        i = case.args.index("--source") + 1
        source = action.Pin.parse(case.args[i:i + 5])
        managed = worker.managed_evidence(case.config, case.layout, case.plan, case.path, source)
        result = case.invoke("selected")
        self.assertIs(result["observed"]["worker"], True)
        self.assertEqual(result["observed"]["release"]["commit"], "a" * 40)
        self.assertNotIn("fictional-", json.dumps(result))
        # Recover the frontend from the checked source receipt without restarting the sender.
        with queue_lock(case.records), release_lock(case.layout):
            evidence = json.loads((case.records / ("b" * 40 + ".json")).read_text())
            outcome = json.loads((case.results / ("release-main-" + "b" * 40 + ".json")).read_text())
            self.assertEqual(rollback(case.layout, case.source, case.source.name, self.fail, case.case.smoke,
                                      slots=case.case.slots, prior_port=4398), (True, None))
            action.save_running_release(case.layout, evidence, outcome)
        case.unchanged()
        self.assertEqual(case.plan_path.read_bytes(), plan)
        self.assertEqual(case.status.read_bytes(), status)
        self.assertTrue(worker.worker_matches(case.config, case.layout, case.plan, managed=managed))

    def test_delivery_only_does_not_require_scheduler(self):
        case = self.case
        del case.config["notification_worker"]["stats_transfer"]
        del case.config["notification_worker"]["scheduled_work"]
        del case.snapshot["stats"], case.snapshot["scheduled_work"]
        case.locks.pop()
        write_json(case.status, case.snapshot)
        self.capture_process()
        case.invoke("selected")

    def test_missing_schedule_lock_or_journal_refuses_switch(self):
        case = self.case
        lock = case.locks.pop()
        case.invoke()
        case.unchanged()
        case.locks.append(lock)
        (case.path.parent / "journal-0").unlink()
        case.invoke()
        case.unchanged()

    def test_replaced_journal_after_switch_is_partial(self):
        case = self.case
        original = action.switch_current
        state = case.path.parent / "journal-0"

        def replace(*args):
            original(*args)
            state.rename(state.with_suffix(".old"))
            state.touch(mode=0o600)

        with patch.object(action, "switch_current", side_effect=replace):
            result = case.invoke("partial")
        self.assertFalse(result["observed"]["worker"])
        self.assertTrue(state.exists())

    def test_replacement_after_switch_is_partial(self):
        case = self.case
        original = action.switch_current

        def replace(*args):
            original(*args)
            case.props["InvocationID"] = "2" * 32

        with patch.object(action, "switch_current", side_effect=replace):
            result = case.invoke("partial")
        self.assertFalse(result["observed"]["worker"])
        self.assertEqual(case.props["InvocationID"], "2" * 32)
        self.assertEqual(case.case.slots.selected(), 4397)

    def test_unmarked_wrong_release_or_independent_config_refuses_switch(self):
        case = self.case
        unmarked = dict(case.plan)
        del unmarked["managed"]
        for plan in (unmarked, {**case.plan, "commit": "a" * 40}):
            with self.subTest(commit=plan["commit"]):
                write_json(case.plan_path, plan)
                case.invoke()
                case.unchanged()
        write_json(case.plan_path, case.plan)
        case.config["release_observation_worker"] = {"plan": str(case.plan_path), "sha256": file_hash(case.plan_path)}
        case.invoke()
        case.unchanged()

    def test_stale_scope_tick_refuses_switch(self):
        case = self.case
        case.snapshot["scopes"][-1]["observed_at"] = "2001-01-01T00:00:00Z"
        write_json(case.status, case.snapshot)
        case.invoke()
        case.unchanged()

    def test_mixed_launcher_and_mismatched_process_fail_before_switch(self):
        case = self.case
        launch = case.props["ExecStart"]
        legacy = f"--notification-worker-pin {case.source} {case.source.name} {case.plan['commit']}"
        for change in (launch.replace(" ;", f" {legacy} ;"),
                       launch.replace(str(case.path), str(case.plan_path)),
                       launch.replace(str(case.scopes), str(case.status))):
            with self.subTest(command=change), patch.dict(case.props, ExecStart=change):
                case.invoke()
                case.unchanged()
        case.process.return_value[1][2] = os.fsencode(case.source / "tasks_managed_ready.py")
        case.invoke()
        case.unchanged()
