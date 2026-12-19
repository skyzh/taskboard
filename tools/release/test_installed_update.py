"""Checked-main rehearsal with real directories and a simulated user manager."""

from pathlib import Path
import json
from subprocess import CalledProcessError, CompletedProcess
import unittest
from unittest.mock import Mock, patch

import operator_files
import operator_units
import os
from local_queue import queue_lock
from notification_worker import checked_worker
from operator_deploy import checked_main_receipt, run_config
from release_plan import ReleaseRejected, file_hash, release_lock, write_json
from stage_transfer import stage_transfer
import test_release_slots as fixture


WORKER = "taskboard-notifications.service"
DEPLOY = "taskboard-deploy.service"
COMMIT = "b" * 40


class InstalledUpdateTest(unittest.TestCase):
    def setUp(self):
        s = self.slots = fixture.ReleaseSlotsTest()
        self.addCleanup(s.doCleanups)
        s.setUp()
        root = s.layout.current.parent
        self.operator, self.units = root / "operator", root / "user"
        self.units.mkdir()
        self.scopes, self.status = root / "scopes", root / "status"
        self.roster = [{"recipient": str(i), "project": None, "scope": "board", "status": "idle"} for i in range(17)]
        claims = root / ".taskboard-stats/directory-scans.sqlite"
        claims.parent.mkdir()
        claims.write_text("consumed")
        self.journals = [(claims, claims.stat().st_ino)]
        for i in range(17):
            for suffix in ("", ".lock"):
                state = root / f"sender-{i}{suffix}"
                state.write_text("preserve")
                self.journals.append((state, state.stat().st_ino))
            self.roster[i]["state"] = str(root / f"sender-{i}")
        write_json(self.scopes, {"board_wide": True, "ledger": str(s.layout.database), "scopes": self.roster})
        self.checks = root / "checks"
        self.config = {
            "operator_uid": os.getuid(), "mount": "/tasks", "unit": "web.service", "suites": [],
            "slots": s.settings, "current": str(s.layout.current), "releases": str(s.layout.releases),
            "ledger": str(s.layout.database), "backups": str(s.layout.backups), "lock": str(s.layout.lock),
            "queue": str(root / "queue"), "checks_package": str(self.checks),
            "checks_manifest": s.make_artifact(self.checks, "checks"),
            "notification_worker": {"unit": WORKER, "scope_config": str(self.scopes), "status": str(self.status)},
            "operator_update": {"directory": str(self.operator), "unit_directory": str(self.units),
                                "units": [DEPLOY, WORKER]},
        }
        for base, value in ((self.operator, "old"), (s.artifact, "new")):
            directory = base / "tools/release"
            directory.mkdir(parents=True)
            for name in ("operator_deploy.py", "deploy_hosted.py"):
                (directory / name).write_text(value)
        self.original = self.operator.stat().st_ino
        self.launcher = self.operator / "tools/release/operator_deploy.py"
        source = s.artifact / "tools/release/systemd"
        source.mkdir()
        for unit in (DEPLOY, WORKER):
            (self.units / unit).write_text("old")
            (source / unit).write_text("new")
        manifest = s.artifact / "SHA256SUMS"
        manifest.write_text("".join(f"{file_hash(p)}  {p.relative_to(s.artifact)}\n"
                                    for p in sorted(s.artifact.rglob("*")) if p.is_file() and p != manifest))
        s.digest = file_hash(manifest)
        s.candidate = s.layout.releases / s.digest
        self.archive = root / "archive"
        stage_transfer(s.artifact, s.digest, self.archive)
        s.journal = checked_main_receipt(self.config, COMMIT).with_suffix(".activation")
        self.restarts, self.reloads = [], []
        self.fail_reload = self.fail_worker = False
        self.set_status(s.base)

    def set_status(self, digest):
        write_json(self.status, {"pid": 99, "manifest": digest, "enrolled": 17, "active": 17, "scopes": self.roster})

    def command(self, args, **kwargs):
        if args[-1] == "--property=LoadState,NeedDaemonReload,FragmentPath":
            text = f"LoadState=loaded\nNeedDaemonReload=no\nFragmentPath={self.units / args[3]}"
            return CompletedProcess(args, 0, stdout=text)
        if args[:3] == ["systemctl", "--user", "daemon-reload"]:
            self.reloads.append((self.units / DEPLOY).read_text())
            if self.fail_reload and len(self.reloads) == 1:
                raise CalledProcessError(1, args)
        elif args[:3] == ["systemctl", "--user", "show"]:
            text = "--run-notification-worker" if "--property=ExecStart" in args else "99"
            return CompletedProcess(args, 0, stdout=text)
        else:
            self.assertEqual(args[-1], "--help")
            self.assertEqual(Path(args[-2]).read_text(), "new")

    def restart(self):
        digest = self.slots.layout.current.resolve().name
        self.restarts.append((digest, self.launcher.read_text(), (self.units / WORKER).read_text()))
        self.set_status("wrong" if self.fail_worker and digest == self.slots.digest else digest)

    def deploy(self, *, hosted=True):
        s = self.slots
        checks = Mock(return_value=[{"schema_version": 1, "status": "pass", "manifest_sha256": s.digest,
                                     "checks": [{"status": "pass"}]}])
        with (
            self.archive.open("rb") as source,
            patch("operator_deploy.__file__", str(self.launcher)),
            patch("operator_deploy.ReleaseSlots", return_value=s.slots),
            patch("operator_deploy.fixture_verifier", return_value=checks),
            patch("operator_deploy.mounted_verifier", return_value=s.smoke),
            patch("operator_deploy.service_restart", return_value=self.restart),
            patch("operator_deploy.checked_worker",
                  side_effect=lambda *args, **kw: checked_worker(*args, **kw, pause=lambda _: None)),
        ):
            return run_config(self.config, self.fail, run=self.command, checked_main=COMMIT, candidate=s.digest,
                              base=s.base, source=source, update_installed=hosted)

    def test_updated_worker_agrees_with_web_and_receipt_replay_is_inert(self):
        result = self.deploy()
        self.assertEqual(result["status"], "released", result)
        self.assertEqual(result["installed_update"], {"worker": "managed", "operator": True,
                                                       "units": True, "manifest": self.slots.digest})
        self.assertEqual(self.deploy(), result)
        self.assertEqual(self.restarts, [(self.slots.digest, "new", "new")])
        self.assertEqual(self.reloads, ["new"])
        self.assertTrue(all(path.stat().st_ino == inode for path, inode in self.journals))

    def assert_restored(self):
        s = self.slots
        self.assertEqual((s.slots.selected(), s.layout.current.resolve()), (fixture.PRIOR_PORT, s.previous))
        self.assertEqual(self.operator.stat().st_ino, self.original)
        self.assertEqual(self.launcher.read_text(), "old")
        self.assertEqual((self.units / WORKER).read_text(), "old")
        self.assertEqual(self.reloads, ["new", "old"])
        self.assertEqual(json.loads(self.status.read_text())["manifest"], s.base)

    def test_reload_failure_reverses_files_before_accepting_prior_health(self):
        self.fail_reload = True
        self.assertEqual(self.deploy()["status"], "rolled_back")
        self.assert_restored()
        self.assertFalse(self.restarts)

    def test_development_worker_failure_keeps_verified_tools_and_selected_application(self):
        self.slots.slots.development_fix_forward = True
        self.fail_worker = True
        result = self.deploy()
        self.assertEqual((result["status"], result["active"]), ("fix_forward", self.slots.digest))
        self.assertEqual(self.restarts, [(self.slots.digest, "new", "new")])
        self.assertEqual(self.launcher.read_text(), "new")
        self.assertIsNone(operator_files.pending(self.operator))
        self.assertIsNone(operator_units.pending(self.units))
        self.assertEqual(self.deploy(), result)

    def test_worker_failure_reverses_units_and_tools_before_prior_restart(self):
        self.fail_worker = True
        self.assertEqual(self.deploy()["status"], "rolled_back")
        self.assert_restored()
        self.assertEqual(self.restarts, [(self.slots.digest, "new", "new"), (self.slots.base, "old", "old")])

    def test_independent_pin_unchanged_and_checked_on_both_sides(self):
        self.config.pop("notification_worker")
        plan = self.units.parent / "plan"
        write_json(plan, {"unit": WORKER, "enrolled": 17})
        self.config["release_observation_worker"] = {"plan": str(plan), "sha256": file_hash(plan)}
        with patch("fallback_worker.worker_matches", return_value=True) as matches:
            result = self.deploy()
        self.assertEqual(matches.call_count, 2)
        self.assertEqual(result["installed_update"]["worker"], "pinned")
        self.assertEqual((self.units / WORKER).read_text(), "old")
        self.assertFalse(self.restarts)

    def test_competing_locks_prevent_changes(self):
        queue = Path(self.config["queue"])
        queue.mkdir()
        with queue_lock(queue), self.assertRaises(ReleaseRejected):
            self.deploy()
        with release_lock(self.slots.layout):
            self.assertEqual(self.deploy()["status"], "rejected")
        self.assertFalse(self.reloads or self.restarts)
        self.assertEqual(self.operator.stat().st_ino, self.original)

    def test_interrupted_worker_restart_resumes_same_exchange(self):
        with patch.object(self, "restart", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.deploy()
        switched = self.operator.stat().st_ino
        self.assertNotEqual(switched, self.original)
        with patch.dict(self.config, {"mount": "/other"}), self.assertRaises(ReleaseRejected):
            self.deploy(hosted=False)
        result = self.deploy(hosted=False)
        self.assertEqual(result["status"], "released", result)
        self.assertIsNone(operator_files.pending(self.operator))
        self.assertIsNone(operator_units.pending(self.units))
        self.assertEqual(self.operator.stat().st_ino, switched)
        self.assertEqual(self.restarts, [(self.slots.digest, "new", "new")])

    def test_pinned_worker_drift_reverses_exchange(self):
        self.config.pop("notification_worker")
        plan = self.units.parent / "plan"
        write_json(plan, {"unit": WORKER, "enrolled": 17})
        self.config["release_observation_worker"] = {"plan": str(plan), "sha256": file_hash(plan)}
        with patch("fallback_worker.worker_matches", side_effect=[True, False, True]) as matches:
            result = self.deploy()
        self.assertEqual(result["status"], "rolled_back", result)
        self.assertEqual(matches.call_count, 3)
        self.assert_restored()
        self.assertFalse(self.restarts)

    def test_unrecorded_pin_blocks_managed_restart(self):
        with patch.object(self, "command", return_value=CompletedProcess(
            [], 0, stdout="--notification-worker-pin --run-notification-worker"
        )):
            self.assertEqual(self.deploy()["status"], "rejected")
        self.assertFalse(self.reloads or self.restarts)
        self.assertEqual(self.operator.stat().st_ino, self.original)

    def test_fresh_transfer_cannot_enable_installed_updates(self):
        result = self.deploy(hosted=False)
        self.assertEqual(result["status"], "released", result)
        self.assertNotIn("installed_update", result)
        self.assertEqual(self.operator.stat().st_ino, self.original)
        self.assertFalse(self.reloads)

    def test_manual_recovery_reverses_failed_worker(self):
        with patch.object(self, "restart", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.deploy()
        self.fail_worker = True
        result = self.deploy(hosted=False)
        self.assertEqual(result["status"], "rolled_back", result)
        self.assertEqual(self.reloads, ["new", "new", "old"])
        self.assertEqual(self.operator.stat().st_ino, self.original)
        self.assertEqual((self.units / WORKER).read_text(), "old")
        self.assertEqual(self.restarts[-1], (self.slots.base, "old", "old"))
