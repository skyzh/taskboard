"""Rehearse the release controller with a disposable ledger and port selector."""

from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import json
import os
import sqlite3
from subprocess import CalledProcessError, CompletedProcess, TimeoutExpired
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from notification_worker import checked_worker, exec_notification_worker
from operator_deploy import checked_main_receipt, mounted_verifier, read_main_state, receive_checked_main
from publish_receipt import publish_outcome, release_event
from release_plan import (
    MountedCheckFailed, ReleaseLayout, ReleaseRejected, file_hash, run_release, switch_current, write_json,
)
from release_slots import ReleaseSlots
from stage_transfer import stage_transfer


PRIOR_PORT = 4397
CANDIDATE_PORT = 4398


class ReleaseSlotsTest(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        root = Path(workspace.name).resolve()
        self.layout = ReleaseLayout(
            root / "current", root / "releases", root / "tasks.sqlite3", root / "backups", root / "lock",
        )
        self.layout.releases.mkdir()
        self.layout.backups.mkdir()
        self.base = self.make_artifact(root / "base", "prior")
        self.previous = self.layout.releases / self.base
        (root / "base").rename(self.previous)
        self.layout.current.symlink_to(self.previous)
        self.artifact = root / "artifact"
        self.digest = self.make_artifact(self.artifact, "candidate")
        self.candidate = self.layout.releases / self.digest
        self.journal = root / "job.activation"
        self.entry = {
            "ticket": "T-1149",
            "author": "Fixture author",
            "base": self.base,
            "candidate": self.digest,
            "checks": [{"candidate": self.digest, "outcome": "pass"}],
            "review": {"candidate": self.digest, "outcome": "pass", "reviewer": "Fixture reviewer"},
            "execution": {"checks": ["fixture"]},
        }
        with closing(sqlite3.connect(self.layout.database)) as db, db:
            db.execute("CREATE TABLE changes (note TEXT NOT NULL)")
            db.execute("INSERT INTO changes VALUES ('Original fixture row')")
        self.selector = root / "selected"
        self.selector.write_text(f"{PRIOR_PORT}\n", encoding="ascii")
        admission = root / "portal-admission"
        admission.write_text("synthetic-admission\n", encoding="ascii")
        self.units = {PRIOR_PORT: "fixture-a.service", CANDIDATE_PORT: "fixture-b.service"}
        self.settings = {
            "selector": str(self.selector), "environment_file": str(root / "serving.env"),
            "admission_file": str(admission), "python": sys.executable, "mount_path": "/tasks",
            "units": {str(port): unit for port, unit in self.units.items()},
        }
        self.processes = {self.units[PRIOR_PORT]: self.previous}
        self.events = []
        self.unhealthy_slot = None
        self.slots = ReleaseSlots(self.settings, self.layout.database, run=self.systemd)
        http = patch.object(self.slots, "_check_http", side_effect=self.direct_check)
        self.addCleanup(http.stop)
        http.start()
        pair = patch("release_slots.verify_rollback_ledger", autospec=True)
        self.addCleanup(pair.stop)
        self.pair_check = pair.start()

    @staticmethod
    def make_artifact(directory, contents):
        directory.mkdir()
        app = directory / "tasks"
        app.write_text(contents)
        index = directory / "web/dist/index.html"
        index.parent.mkdir(parents=True)
        index.write_bytes(b'<html><title>Taskboard</title><link rel="icon" href="assets/brand.png">'
                          b'<script src="assets/client.js"></script></html>')
        manifest = directory / "SHA256SUMS"
        manifest.write_text(f"{file_hash(app)}  tasks\n{file_hash(index)}  web/dist/index.html\n", encoding="ascii")
        return file_hash(manifest)

    def systemd(self, command, **_options):
        if command[0] == "systemd-run":
            unit = next(argument.split("=", 1)[1] for argument in command if str(argument).startswith("--unit="))
            port = int(command[-1])
            release = self.candidate if port == CANDIDATE_PORT else self.previous
            self.assertEqual(unit, self.units[port])
            self.assertIn(f"--property=WorkingDirectory={release}", command)
            self.assertIn(f"--property=EnvironmentFile={self.settings['environment_file']}", command)
            self.assertTrue({
                "--property=Restart=on-failure", "--property=RestartSec=5s",
                "--property=StartLimitIntervalSec=2min", "--property=StartLimitBurst=5",
                "--property=StartLimitAction=none", "--property=TimeoutStopSec=15s",
            }.issubset(command))
            launcher = command.index(release / "tasks")
            self.assertEqual(command[launcher + 1:], [
                "--db", self.layout.database, "serve", "--portal-reader", "--websocket-revisions",
                "--host", "127.0.0.1", "--port", str(port),
            ])
            self.assertEqual(json.loads(self.journal.read_text())["slots"], [PRIOR_PORT, CANDIDATE_PORT])
            self.events.append(("start", port, self.slots.selected(), self.layout.current.resolve()))
            self.processes[unit] = release
            return CompletedProcess(command, 0, stdout="")
        self.assertEqual(command[:3], ["systemctl", "--user", "show"])
        directory = self.processes.get(command[3])
        if "--property=LoadState" in command:
            output = "loaded\n" if directory else "not-found\n"
        elif "--property=ActiveState" in command and "--value" in command:
            output = "active\n" if directory else "inactive\n"
        else:
            pid = 124 if command[3] == self.units[CANDIDATE_PORT] else 123
            output = f"WorkingDirectory={directory}\nMainPID={pid}\nActiveState=active\n" if directory else ""
        return CompletedProcess(command, 0, stdout=output)

    def direct_check(self, port, credential):
        self.assertEqual(credential, "synthetic-admission")
        self.events.append(("direct", port, self.slots.selected(), self.layout.current.resolve()))
        if port == self.unhealthy_slot:
            raise MountedCheckFailed([{"name": "slot", "reason": "http_403"}])

    def smoke(self, digest):
        self.events.append(("mounted", digest, self.slots.selected(), self.layout.current.resolve()))
        return True

    def release(self, smoke=None):
        def restart():
            self.fail("The slot controller must leave the serving process running.")

        return run_release(
            self.layout, self.artifact, self.entry, restart, smoke or self.smoke, self.journal, slots=self.slots,
        )

    def migration_fixture(self):
        # Earlier migration-only rehearsal uses a simulated manager without a managed process.
        self.enterContext(patch("managed_start.require_enrollment"))
        with closing(sqlite3.connect(self.layout.database)) as db, db:
            db.execute("CREATE TABLE taskboard_schema_revision(version_num TEXT)")
            db.execute("INSERT INTO taskboard_schema_revision VALUES ('old')")
        for name in ("tools/checkout.py", "tools/migrate_database.py"):
            path = self.artifact / name
            path.parent.mkdir(exist_ok=True)
            path.write_text("# fixture")
            with (self.artifact / "SHA256SUMS").open("a") as manifest:
                manifest.write(f"{file_hash(path)}  {name}\n")
        self.digest = file_hash(self.artifact / "SHA256SUMS")
        self.candidate = self.layout.releases / self.digest
        for item in (self.entry, self.entry["review"], self.entry["checks"][0]):
            item["candidate"] = self.digest
        self.slots.development_fix_forward = True
        self.slots.writer_fence = Mock()
        for method in ("rehearse", "require_exclusive", "verify_backup", "reconcile_and_open", "eligible", "closed_probe", "resume"):
            getattr(self.slots.writer_fence, method).return_value = True
        self.slots.writer_fence.exclude.return_value = {}
        self.upgrades = 0

        def staged(slots, directory, *args, env=None):
            if args == ("head",):
                return {"head": "new"}
            self.assertEqual(args, ("--db", self.layout.database, "--portal-reader", "--app-from", "old", "app-upgrade"))
            self.assertEqual(self.slots.selected(), PRIOR_PORT)
            self.assertFalse(any(event[0] == "start" for event in self.events))
            slots.writer_fence.verify_backup.assert_called()
            slots.writer_fence.require_exclusive.assert_called()
            self.upgrades += 1
            with closing(sqlite3.connect(self.layout.database)) as db, db:
                db.execute("UPDATE taskboard_schema_revision SET version_num='new'")
            raise RuntimeError("lost commit acknowledgement")

        stub = patch("release_plan.staged_schema", side_effect=staged)
        self.addCleanup(stub.stop)
        stub.start()

    def test_outer_migration_rejection_keeps_journal_recoverable_without_config_hash(self):
        self.migration_fixture()
        root = self.journal.parent
        config = {"queue": str(root / "queue"), "queue_ticket": "T-1149"}
        commit = "a" * 40
        archive = root / "fixture.tar"
        stage_transfer(self.artifact, self.digest, archive)
        receipt = checked_main_receipt(config, commit)
        self.journal = receipt.with_suffix(".activation")
        verify = Mock(return_value=[{"schema_version": 1, "status": "pass",
                                    "manifest_sha256": self.digest, "checks": [{"status": "pass"}]}])

        def submit():
            with archive.open("rb") as source:
                return receive_checked_main(config, self.layout, commit, self.digest, self.base, source,
                                            verify, self.fail, self.smoke, slots=self.slots)

        with patch("release_plan.activate_upgrade", side_effect=ReleaseRejected("after journal")):
            with self.assertRaisesRegex(ReleaseRejected, "after journal"):
                submit()
        self.assertFalse(receipt.exists())
        marker = json.loads(self.journal.read_bytes())
        self.assertNotIn("operator_config_sha256", marker["execution"])
        self.assertIn("upgrade", marker)
        with self.assertRaisesRegex(RuntimeError, "writer exclusion"):
            submit()
        self.assertFalse(receipt.exists())
        self.assertEqual(self.upgrades, 1)
        runner = self.candidate / "tools/checkout.py"
        original = runner.read_bytes()
        runner.write_bytes(b"changed")
        with self.assertRaises(ReleaseRejected):
            submit()
        self.assertFalse(receipt.exists())
        self.assertEqual(self.slots.selected(), PRIOR_PORT)
        runner.write_bytes(original)
        result = submit()
        self.assertEqual(result["status"], "released")
        self.assertEqual(submit(), result)
        self.assertEqual(self.upgrades, 1)
        self.assertEqual(self.slots.selected(), CANDIDATE_PORT)

    def test_committed_before_selection_resumes_forward_only(self):
        self.migration_fixture()
        with self.assertRaisesRegex(RuntimeError, "writer exclusion"):
            self.release()
        self.assertEqual(self.slots.selected(), PRIOR_PORT)
        with self.assertRaisesRegex(ValueError, "migration journal"):
            self.slots.restore_selected(self.layout)
        self.slots.writer_fence.reconcile_and_open.assert_not_called()
        result = self.release()
        self.assertEqual(result["active"], self.digest)
        self.assertEqual(self.upgrades, 1)
        self.pair_check.assert_not_called()
        self.assertEqual(self.slots.selected(), CANDIDATE_PORT)
        self.slots.writer_fence.reconcile_and_open.assert_called_once()
        from operator_deploy import check_schema_receipt
        check_schema_receipt(self.layout, result)
        with closing(sqlite3.connect(self.layout.database)) as db, db:
            db.execute("UPDATE taskboard_schema_revision SET version_num='old'")
        with self.assertRaisesRegex(ValueError, "no longer matches"):
            check_schema_receipt(self.layout, result)

    def test_exclusion_required_before_backup_or_upgrade(self):
        self.migration_fixture()
        self.slots.writer_fence = None
        with self.assertRaisesRegex(ValueError, "exclusion"):
            self.release()
        self.assertFalse(self.journal.exists())
        self.assertEqual(list(self.layout.backups.iterdir()), [])
        self.assertEqual(self.upgrades, 0)

    def test_exclusion_lost_before_commit(self):
        self.migration_fixture()
        self.slots.writer_fence.require_exclusive.side_effect = [True, RuntimeError("queued writer")]
        with self.assertRaises(RuntimeError):
            self.release()
        self.assertEqual(self.upgrades, 0)
        self.assertEqual(self.slots.selected(), PRIOR_PORT)
        self.slots.writer_fence.reconcile_and_open.assert_not_called()

    def test_unexpected_committed_revision_blocks_recovery(self):
        self.migration_fixture()
        with self.assertRaises(RuntimeError):
            self.release()
        with closing(sqlite3.connect(self.layout.database)) as db, db:
            db.execute("UPDATE taskboard_schema_revision SET version_num='unknown'")
        with self.assertRaises(RuntimeError):
            self.release()
        self.assertEqual(self.upgrades, 1)
        self.assertEqual(self.slots.selected(), PRIOR_PORT)
        self.slots.writer_fence.reconcile_and_open.assert_not_called()

    def test_unverified_rehearsal_stops_before_exclusion(self):
        self.migration_fixture()
        self.slots.writer_fence.rehearse.return_value = False
        with self.assertRaisesRegex(ValueError, "confirm"):
            self.release()
        self.slots.writer_fence.exclude.assert_not_called()
        self.assertFalse(self.journal.exists())

    def test_post_commit_launch_failure_stays_fenced(self):
        self.migration_fixture()
        with self.assertRaises(RuntimeError):
            self.release()
        with patch.object(self.slots.writer_fence, "closed_probe", side_effect=RuntimeError("probe failed")):
            with self.assertRaises(RuntimeError):
                self.release()
        self.assertEqual(self.upgrades, 1)
        self.assertEqual(self.slots.selected(), PRIOR_PORT)
        self.slots.writer_fence.reconcile_and_open.assert_not_called()

    def test_mounted_branding_is_bound_to_each_selected_slot_including_rollback(self):
        package = self.layout.current.parent / "checks"
        pin = self.make_artifact(package, "checks")
        # The deployed environment file can already contain the candidate values.
        Path(self.settings["environment_file"]).write_text('TASKS_SITE_NAME="New & Current"\n')
        environments = {123: b"TASKS_SECRET=fixture-only\0",
                        124: b"TASKS_SITE_NAME=New & Current\0TASKS_SITE_CREDIT=both\0"}
        original = self.slots.startup_branding
        seen = []

        def slot_environment(release):
            return original(release, environments.__getitem__)

        title = (b'<title>New &amp; Current</title><meta name="tasks-site-name" content="New &amp; Current">'
                 b'<meta name="tasks-site-credit" content="both">')

        def check(command, **options):
            expected = command[command.index("--manifest-sha256") + 1]
            release = self.layout.current.resolve()
            document = (release / "web/dist/index.html").read_bytes()
            if expected == self.digest:
                rendered = document.replace(b"<title>Taskboard</title>", title)
                self.assertEqual(command[command.index("--branded-index-sha256") + 1], sha256(rendered).hexdigest())
                failure = {"name": "bundle:assets/client.js", "status": "fail", "reason": "body_sha256_mismatch"}
            else:
                self.assertNotIn("--branded-index-sha256", command)
                failure = None
            self.assertNotIn("fixture-only", str(command))
            seen.append((expected, self.slots.selected()))
            return CompletedProcess(command, int(failure is not None), json.dumps({
                "schema_version": 1, "manifest_sha256": expected, "status": "fail" if failure else "pass",
                "checks": [failure] if failure else [],
            }))

        with patch.object(self.slots, "startup_branding", side_effect=slot_environment):
            verify = mounted_verifier(self.layout, package, pin, sys.executable,
                                      "https://fixture.example.test/tasks/", ["Avery=" + pin], check, slots=self.slots)
            result = self.release(verify)
        self.assertEqual((result["status"], result["active"]), ("rolled_back", self.base))
        self.assertIsNone(result["rollback_failure"])
        self.assertEqual(seen, [(self.digest, CANDIDATE_PORT), (self.base, PRIOR_PORT)])

    def test_branded_rollback_uses_the_retained_icon_at_a_reused_path(self):
        package = self.layout.current.parent / "checks"
        pin = self.make_artifact(package, "checks")
        icon_path = self.layout.current.parent / "shared.png"
        icon_bytes = {}
        for port, color in ((PRIOR_PORT, "red"), (CANDIDATE_PORT, "blue")):
            encoded = BytesIO()
            Image.new("RGB", (16, 16), color).save(encoded, format="PNG")
            icon_bytes[port] = encoded.getvalue()
            icon_path.write_bytes(icon_bytes[port])
        startup = b"TASKS_SITE_ICON_FILE=" + os.fsencode(icon_path) + b"\0TASKS_SITE_CREDIT=footer\0"
        original = self.slots.startup_branding
        seen = []

        def icon_connection(host, port, *, timeout):
            self.assertEqual((host, timeout), ("127.0.0.1", 2))
            connection = Mock()
            response = connection.getresponse.return_value
            response.status = 200
            response.headers.get_content_type.return_value = "image/png"
            response.read.return_value = icon_bytes[port]
            return connection

        def check(command, **options):
            expected = command[command.index("--manifest-sha256") + 1]
            port = self.slots.selected()
            source = (self.layout.current / "web/dist/index.html").read_bytes()
            icon_digest = sha256(icon_bytes[port]).hexdigest()
            document = source.replace(
                b'<title>Taskboard</title>',
                b'<title>Taskboard</title><meta name="tasks-site-name" content="Taskboard">'
                b'<meta name="tasks-site-credit" content="footer">',
            ).replace(
                b'<link rel="icon" href="assets/brand.png">',
                f'<link rel="icon" type="image/png" href="/tasks/site-icon?v={icon_digest}">'.encode(),
            )
            self.assertEqual(command[command.index("--branded-index-sha256") + 1], sha256(document).hexdigest())
            self.assertNotIn(str(icon_path), str(command))
            seen.append((expected, port))
            failed = port == CANDIDATE_PORT
            return CompletedProcess(command, int(failed), json.dumps({
                "schema_version": 1, "manifest_sha256": expected, "status": "fail" if failed else "pass",
                "checks": ([{"name": "bundle:assets/client.js", "status": "fail", "reason": "body_sha256_mismatch"}]
                           if failed else []),
            }))

        with (patch.object(self.slots, "startup_branding",
                           side_effect=lambda release: original(release, lambda _: startup)),
              patch("release_slots.HTTPConnection", side_effect=icon_connection) as connections):
            verify = mounted_verifier(self.layout, package, pin, sys.executable,
                                      "https://fixture.example.test/tasks/", ["Avery=" + pin], check, slots=self.slots)
            result = self.release(verify)
        self.assertEqual((result["status"], result["active"]), ("rolled_back", self.base))
        self.assertIsNone(result["rollback_failure"])
        self.assertEqual(seen, [(self.digest, CANDIDATE_PORT), (self.base, PRIOR_PORT)])
        self.assertEqual(connections.call_count, 2)
        self.assertEqual(icon_path.read_bytes(), icon_bytes[CANDIDATE_PORT])

    def test_mounted_branding_rejects_invalid_startup_mode(self):
        package = self.layout.current.parent / "checks"
        pin = self.make_artifact(package, "checks")
        run = Mock()
        verify = mounted_verifier(self.layout, package, pin, sys.executable,
                                  "https://fixture.example.test/tasks/", ["Avery=" + pin], run, slots=self.slots)
        original = self.slots.startup_branding
        with patch.object(self.slots, "startup_branding",
                          side_effect=lambda release: original(release, lambda _: b"TASKS_SITE_CREDIT=bad\0")):
            with self.assertRaises(MountedCheckFailed) as failure:
                verify(self.base)
        self.assertEqual(failure.exception.checks, [{"name": "branding", "reason": "invalid_startup_branding"}])
        run.assert_not_called()

    def test_notification_worker_uses_the_configured_slot_interpreter_and_pointer(self):
        launcher = Mock()
        scope_config = self.layout.current.parent / "configured-scopes.json"
        status = self.layout.current.parent / "worker-status.json"
        python = "/fixture/ssd/bin/python"
        config = {"python": "/fixture/launcher/bin/python", "slots": {"python": python}}
        exec_notification_worker(config, self.layout, scope_config, status, exec_worker=launcher)
        launcher.assert_called_once_with(python, [
            python, "-B", str(self.layout.current / "tasks_managed_ready.py"), "run-service",
            "--config", str(scope_config), "--status", str(status),
        ])

    def test_scheduled_work_uses_the_serving_ledger_and_only_explicit_stats_transfer(self):
        root = self.layout.current.parent
        scopes, status = root / "scopes", root / "status"
        scope = {"board_wide": True, "ledger": str(self.layout.database)}
        write_json(scopes, scope)
        worker = {"unit": "worker.service", "scope_config": str(scopes), "status": str(status), "scheduled_work": True}
        config = {"notification_worker": worker, "slots": self.settings}
        launch = Mock()
        transfer = [str(root / "assignment"), str(self.layout.lock)]

        def command():
            launch.reset_mock()
            exec_notification_worker(config, self.layout, scopes, status, exec_worker=launch)
            return launch.call_args.args[1][8:]

        self.assertEqual(command(), ["--scheduled-work"])
        with patch.dict(worker, scheduled_work=False):
            self.assertEqual(command(), [])
        with patch.dict(worker, stats_transfer=transfer):
            self.assertEqual(command(), ["--scheduled-work", "--shared-stats", "--stats-transfer", *transfer])
        for changes in ({"scheduled_work": "yes"}, {"scheduled_work": False, "stats_transfer": transfer},
                        {"stats_transfer": ["relative", transfer[1]]}, {"stats_transfer": transfer[::-1]},
                        {"stats_transfer": [transfer[0]]}, {"status": str(root / "other")}):
            with self.subTest(changes=changes), patch.dict(worker, changes), self.assertRaises(ValueError):
                command()
            launch.assert_not_called()
        for changes in ({"board_wide": False}, {"ledger": str(self.selector)}):
            write_json(scopes, {**scope, **changes})
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "serving ledger"):
                command()
            launch.assert_not_called()

    def test_scheduled_worker_rollback_checks_full_tick_without_waiting_for_a_stats_write(self):
        root = self.layout.current.parent
        scopes, status = root / "scopes", root / "status"
        write_json(scopes, {"board_wide": True, "scopes": [{"recipient": "fixture"}]})
        schedule = ("--scheduled-work", "--shared-stats", "--stats-transfer", str(root / "policy"), str(self.layout.lock))
        restarts = []

        def restart():
            current = self.layout.current.resolve()
            restarts.append(current)
            full = {"status": "failed" if current == self.candidate else "completed",
                    "slot": datetime.now(timezone.utc).isoformat()}
            write_json(status, {"manifest": current.name, "pid": 321, "enrolled": 1, "active": 1,
                                "scopes": [{"recipient": "fixture", "scope": "board", "status": "running"}],
                                "scheduled_work": {"full": full, "deferrals": {"status": "starting"}},
                                "stats": {"status": "starting"}})

        smoke = checked_worker(self.smoke, "worker.service", status, scopes, restart, schedule=schedule,
                               run=Mock(return_value=CompletedProcess([], 0, stdout="321")), pause=lambda _: None)
        result = self.release(smoke=smoke)
        self.assertEqual((result["status"], result["active"]), ("rolled_back", self.base))
        self.assertIsNone(result["rollback_failure"])
        self.assertEqual(restarts, [self.candidate, self.previous])

    def test_notification_launch_copies_only_the_verified_selected_slot_credential(self):
        config = {"slots": self.settings,
                  "notification_slot_credential": {"client_env": "FIXTURE_CLIENT", "secret_env": "FIXTURE_VALUE"}}
        read_environment = Mock(return_value=b"UNRELATED=ignore\0FIXTURE_CLIENT=dummy-client\0FIXTURE_VALUE=dummy=value\0")
        calls = []

        def exec_worker(executable, command):
            client, fd = command[-2:]
            self.assertEqual((executable, command[-3], client), (sys.executable, "--slot-credential", "dummy-client"))
            self.assertNotIn("dummy=value", command)
            self.assertTrue(os.get_inheritable(int(fd)))
            calls.append(os.read(int(fd), 100))

        options = dict(exec_worker=exec_worker, run=self.systemd, read_environment=read_environment)
        exec_notification_worker(config, self.layout, "scope.json", "status.json", **options)
        self.assertEqual(calls, [b"dummy=value\n"])
        read_environment.assert_called_once_with(123)

        read_environment.return_value = b"FIXTURE_CLIENT=dummy-client\0"
        with self.assertRaisesRegex(ValueError, "credential is missing"):
            exec_notification_worker(config, self.layout, "scope.json", "status.json", **options)

        read_environment.reset_mock()
        self.processes[self.units[PRIOR_PORT]] = self.candidate
        with self.assertRaises(MountedCheckFailed):
            exec_notification_worker(config, self.layout, "scope.json", "status.json", **options)
        read_environment.assert_not_called()
        self.assertEqual(calls, [b"dummy=value\n"])

    def test_worker_only_restore_verifies_the_pin_and_uses_the_selected_web_binding(self):
        worker = self.layout.current.parent / "private-recovery" / "retained-worker"
        worker.mkdir(parents=True)
        entrypoint = worker / "tasks_managed_ready.py"
        entrypoint.write_text("# Retained worker fixture\n", encoding="ascii")
        manifest_file = worker / "SHA256SUMS"
        manifest_file.write_text(f"{file_hash(entrypoint)}  {entrypoint.name}\n", encoding="ascii")
        manifest = file_hash(manifest_file)
        commit = "a" * 40
        metadata = worker.parent / "active-release.json"
        write_json(metadata, {"manifest": manifest, "commit": commit, "built_at": "2030-04-01T00:00:00Z",
                              "deployed_at": "2030-04-01T00:01:00Z"})
        config = {"slots": self.settings,
                  "notification_slot_credential": {"client_env": "FIXTURE_CLIENT", "secret_env": "FIXTURE_VALUE"}}
        read_environment = Mock(return_value=b"FIXTURE_CLIENT=dummy-client\0FIXTURE_VALUE=dummy-secret\0")

        def launched(executable, command):
            self.assertEqual(executable, sys.executable)
            self.assertEqual(command[2:9], [str(entrypoint), "run-service", "--config", "scope.json",
                                           "--status", "status.json", "--slot-credential"])
            self.assertEqual(command[-2], "dummy-client")
            self.assertEqual(os.read(int(command[-1]), 100), b"dummy-secret\n")

        launch = Mock(side_effect=launched)
        options = dict(exec_worker=launch, run=self.systemd, read_environment=read_environment)
        exec_notification_worker(config, self.layout, "scope.json", "status.json",
                                 worker_pin=(worker, manifest, commit), **options)
        read_environment.assert_called_once_with(123)
        launch.assert_called_once()
        self.assertEqual((self.layout.current.resolve(), self.slots.selected()), (self.previous, PRIOR_PORT))

        read_environment.reset_mock()
        launch.reset_mock()
        for directory, digest, revision, message in (
            (worker, "0" * 64, commit, "manifest does not match"),
            (worker, manifest, "b" * 40, "metadata does not match"),
            (worker.relative_to(worker.parent), manifest, commit, "absolute worker release"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ReleaseRejected, message):
                exec_notification_worker(config, self.layout, "scope.json", "status.json",
                                         worker_pin=(directory, digest, revision), **options)
        entrypoint.write_text("# Changed fixture\n", encoding="ascii")
        with self.assertRaisesRegex(ReleaseRejected, "Artifact verification failed"):
            exec_notification_worker(config, self.layout, "scope.json", "status.json",
                                     worker_pin=(worker, manifest, commit), **options)
        read_environment.assert_not_called()
        launch.assert_not_called()

    def test_checked_worker_restart_runs_after_mount_and_restores_prior_on_failure(self):
        status = self.layout.current.parent / "notification-status.json"
        unit = "fixture-notifications.service"
        restarts = []
        shared = status.with_name("scope.sqlite")
        shared.write_text("durable sender cursor", encoding="ascii")

        scope_config = status.with_name("worker-config.json")
        active = {"project": "T", "recipient": "fixture"}
        opted_out = {"project": "TINYLLM", "recipient": "other"}
        write_json(scope_config, {"scopes": [active, opted_out]})
        scope_config.chmod(0o600)

        def write_status(digest, missing_scope=False):
            scopes = [{**opted_out, "status": "subscription_stopped"}]
            if not missing_scope:
                scopes.append({**active, "status": "running"})
            write_json(status, {"manifest": digest, "pid": 321, "enrolled": len(scopes),
                                "active": int(not missing_scope), "scopes": scopes})
            status.chmod(0o600)

        write_status(self.base)

        def restart():
            current = self.layout.current.resolve()
            restarts.append(current)
            self.assertEqual(self.events[-1][0], "mounted")
            self.assertEqual(self.events[-1][-1], current)
            write_status(current.name, missing_scope=current == self.candidate)

        def run(command, **kwargs):
            self.assertEqual(command, ["systemctl", "--user", "show", "--value", "--property=MainPID", unit])
            return CompletedProcess(command, 0, stdout="321\n")

        smoke = checked_worker(self.smoke, unit, status, scope_config, restart, run=run, pause=lambda _: None)
        result = self.release(smoke=smoke)
        self.assertEqual(result["status"], "rolled_back")
        self.assertEqual((self.layout.current.resolve(), self.slots.selected()), (self.previous, PRIOR_PORT))
        self.assertEqual(restarts, [self.candidate, self.previous])
        self.assertEqual(shared.read_text(), "durable sender cursor")
        self.assertEqual(json.loads(status.read_text())["manifest"], self.base)

    def test_candidate_is_pinned_and_healthy_before_routing_changes(self):
        result = self.release()
        self.assertEqual((result["status"], result["active"]), ("released", self.digest))
        self.assertEqual(self.events, [
            ("direct", PRIOR_PORT, PRIOR_PORT, self.previous),
            ("start", CANDIDATE_PORT, PRIOR_PORT, self.previous),
            ("direct", CANDIDATE_PORT, PRIOR_PORT, self.previous),
            ("mounted", self.digest, CANDIDATE_PORT, self.candidate),
        ])
        self.pair_check.assert_called_once_with(Path(sys.executable), self.previous, self.candidate)
        self.assertEqual(self.selector.read_text(encoding="ascii"), f"{CANDIDATE_PORT}\n")

    def test_candidate_ready_after_twenty_six_seconds_can_activate(self):
        probes = 0

        def delayed_check(port, credential):
            nonlocal probes
            self.direct_check(port, credential)
            if port == CANDIDATE_PORT:
                probes += 1
                if probes <= 26:
                    raise ConnectionRefusedError()

        self.slots.pause = Mock()
        self.slots._check_http.side_effect = delayed_check
        result = self.release()

        self.assertEqual((result["status"], result["active"]), ("released", self.digest))
        self.assertEqual((probes, self.slots.pause.call_count), (27, 26))
        self.assertEqual([event[1] for event in self.events if event[0] == "start"], [CANDIDATE_PORT])
        self.assertTrue(all(event[2] == PRIOR_PORT for event in self.events if event[0] == "direct"))
        self.assertEqual((self.slots.selected(), self.layout.current.resolve()), (CANDIDATE_PORT, self.candidate))

    def test_candidate_startup_exhaustion_stays_on_prior_slot(self):
        def unavailable(port, credential):
            self.direct_check(port, credential)
            if port == CANDIDATE_PORT:
                raise ConnectionRefusedError()

        self.slots.pause = Mock()
        self.slots._check_http.side_effect = unavailable
        result = self.release()

        self.assertEqual((result["status"], result["reason_code"]), ("rejected", "candidate_slot_unavailable"))
        self.assertEqual(result["failed_checks"], [{"name": "slot", "reason": "loopback_unavailable"}])
        self.assertEqual(self.slots.pause.call_count, 31)
        self.assertEqual(len([event for event in self.events if event[:2] == ("direct", CANDIDATE_PORT)]), 32)
        self.assertEqual((self.slots.selected(), self.layout.current.resolve()), (PRIOR_PORT, self.previous))

    def test_existing_slot_still_uses_original_probe_window(self):
        self.slots.pause = Mock()
        self.slots._check_http.side_effect = ConnectionRefusedError()
        with self.assertRaises(MountedCheckFailed):
            self.slots.verify(PRIOR_PORT, self.previous)
        self.assertEqual(self.slots._check_http.call_count, 8)
        self.assertEqual(self.slots.pause.call_count, 7)

    def test_failed_candidate_health_keeps_prior_slot_and_current_link(self):
        self.unhealthy_slot = CANDIDATE_PORT
        self.slots.pause = Mock()
        result = self.release()
        self.slots.pause.assert_not_called()
        self.assertEqual(
            (result["status"], result["reason_code"], result["active"]),
            ("rejected", "candidate_slot_unavailable", self.base),
        )
        self.assertEqual(result["failed_checks"], [{"name": "slot", "reason": "http_403"}])
        self.assertEqual((self.slots.selected(), self.layout.current.resolve()), (PRIOR_PORT, self.previous))
        self.assertEqual(self.events[-1], ("direct", CANDIDATE_PORT, PRIOR_PORT, self.previous))

    def test_checked_retry_preserves_original_slot_journal_and_rolls_back_independently(self):
        root = self.journal.parent
        config = {"queue": str(root / "queue"), "queue_ticket": "T-1149"}
        commit = "a" * 40
        archive = root / "fixture.tar"
        stage_transfer(self.artifact, self.digest, archive)
        original = checked_main_receipt(config, commit)

        def run(arguments, **options):
            if arguments[:3] == ["systemctl", "--user", "stop"]:
                self.processes.pop(arguments[3], None)
                return CompletedProcess(arguments, 0, stdout="")
            return self.systemd(arguments, **options)

        self.slots.run = run
        verified = Mock(return_value=[{
            "schema_version": 1, "status": "pass", "manifest_sha256": self.digest,
            "checks": [{"status": "pass"}],
        }])
        preflight = Mock()

        def submit(attempt=None, healthy=self.smoke):
            self.journal = checked_main_receipt(config, commit, attempt).with_suffix(".activation")
            with archive.open("rb") as source:
                return receive_checked_main(
                    config, self.layout, commit, self.digest, self.base, source, verified, self.fail, healthy,
                    slots=self.slots, attempt=attempt, preflight=preflight if attempt else None,
                )

        self.unhealthy_slot = CANDIDATE_PORT
        rejected = submit()
        self.assertEqual((rejected["status"], rejected["reason_code"]), ("rejected", "candidate_slot_unavailable"))
        original_bytes = original.read_bytes()
        journal_bytes = original.with_suffix(".activation").read_bytes()
        self.assertEqual(submit(), rejected)
        self.unhealthy_slot = None
        rolled = submit("1" * 32, lambda digest: digest == self.base)
        self.assertEqual((rolled["status"], rolled["active"]), ("rolled_back", self.base))
        self.assertEqual((self.slots.selected(), self.layout.current.resolve()), (PRIOR_PORT, self.previous))
        self.assertEqual(rolled["retry_of"], rejected["release_id"])
        events = list(self.events)
        self.assertEqual(submit("1" * 32), rolled)
        self.assertEqual(self.events, events)
        interrupted_id = "2" * 32
        next_id = "3" * 32
        with patch.object(self.slots, "select", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                submit(interrupted_id)
        self.assertEqual(self.events[-1], ("direct", CANDIDATE_PORT, PRIOR_PORT, self.previous))
        unfinished = checked_main_receipt(config, commit, interrupted_id)
        unfinished_journal = unfinished.with_suffix(".activation")
        unfinished_bytes = unfinished_journal.read_bytes()
        events = list(self.events)
        self.assertFalse(unfinished.exists())
        with self.assertRaisesRegex(ReleaseRejected, unfinished_journal.name):
            read_main_state(config, self.layout, commit, attempt=next_id)
        with self.assertRaisesRegex(ReleaseRejected, unfinished_journal.name):
            submit(next_id)
        self.assertEqual(submit("1" * 32), rolled)
        self.assertEqual(read_main_state(config, self.layout, commit, attempt="1" * 32)["outcome"], rolled)
        self.assertEqual(self.events, events)
        self.assertFalse(checked_main_receipt(config, commit, next_id).exists())
        self.assertEqual(unfinished_journal.read_bytes(), unfinished_bytes)
        self.assertEqual((self.slots.selected(), self.layout.current.resolve()), (PRIOR_PORT, self.previous))

        reconciled = submit(interrupted_id)
        self.assertEqual((reconciled["status"], reconciled["reason_code"]), ("rejected", "activation_interrupted"))
        self.assertEqual(unfinished_journal.read_bytes(), unfinished_bytes)
        released = submit(next_id)
        self.assertEqual((released["status"], released["active"]), ("released", self.digest))
        self.assertEqual((self.slots.selected(), self.layout.current.resolve()), (CANDIDATE_PORT, self.candidate))
        self.assertEqual(preflight.call_count, 4)
        self.assertEqual(verified.call_count, 4)
        self.assertEqual(original.read_bytes(), original_bytes)
        self.assertEqual(original.with_suffix(".activation").read_bytes(), journal_bytes)

    def check_command_failure(self, stage, error, expected):
        command = "systemctl" if stage == "stop" else "systemd-run"
        if stage == "stop":
            self.processes[self.units[CANDIDATE_PORT]] = self.previous

        def run(arguments, **options):
            if arguments[0] == command and (stage == "launch" or arguments[2] == "stop"):
                raise error
            return self.systemd(arguments, **options)

        self.slots.run = Mock(side_effect=run)
        result = self.release()
        self.assertEqual(
            (result["status"], result["reason_code"], result["active"]),
            ("rejected", "candidate_slot_unavailable", self.base),
        )
        self.assertEqual(result["slot_failure"], {"stage": stage, **expected})
        self.assertNotIn("fixture-private", json.dumps(result))
        self.assertEqual((self.slots.selected(), self.layout.current.resolve()), (PRIOR_PORT, self.previous))
        self.assertEqual(self.events, [("direct", PRIOR_PORT, PRIOR_PORT, self.previous)])
        self.assertEqual(self.slots.run.call_args.kwargs, {
            "check": True, "capture_output": True, "text": True, "timeout": 45,
        })
        self.assertNotIn("slot_failure", release_event(result))
        invoke = Mock(side_effect=[{"actor": {"id": "fixture"}}, {"items": [], "next_cursor": None}, {}])
        publish_outcome(invoke, result)
        activity = json.loads(invoke.call_args.args[1]["details"])
        self.assertNotIn("slot_failure", activity)
        self.assertNotIn("fixture-private", json.dumps(activity))

    def test_candidate_stop_failure_records_safe_exit_status(self):
        self.check_command_failure(
            "stop", CalledProcessError(5, ["fixture-private-command"], "fixture-private-output"),
            {"reason": "nonzero_exit", "returncode": 5},
        )

    def test_candidate_launch_failure_records_safe_exit_status(self):
        self.check_command_failure(
            "launch", CalledProcessError(203, ["fixture-private-command"], stderr="fixture-private-stderr"),
            {"reason": "nonzero_exit", "returncode": 203},
        )

    def test_candidate_launch_timeout_records_safe_reason(self):
        self.check_command_failure(
            "launch", TimeoutExpired(["fixture-private-command"], 45, stderr="fixture-private-stderr"),
            {"reason": "timeout"},
        )

    def test_candidate_launch_execution_error_records_safe_reason(self):
        self.check_command_failure(
            "launch", FileNotFoundError("fixture-private-path"), {"reason": "execution_error"},
        )

    def test_development_preselection_failure_preserves_serving_slot(self):
        self.slots.development_fix_forward = True
        self.unhealthy_slot = CANDIDATE_PORT
        self.assertEqual(self.release()["status"], "rejected")
        self.assertEqual((self.slots.selected(), self.layout.current.resolve()), (PRIOR_PORT, self.previous))
        with self.assertRaises(ValueError):
            ReleaseSlots(dict(self.settings, development_fix_forward="false"), self.layout.database)

    def test_development_interruption_between_selector_and_link(self):
        self.slots.development_fix_forward = True
        with patch("release_plan.switch_current", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.release()
        self.assertEqual((self.slots.selected(), self.layout.current.resolve()), (CANDIDATE_PORT, self.previous))
        self.slots.development_fix_forward = False
        with self.assertRaisesRegex(ValueError, "fix-forward"):
            self.release()
        self.slots.development_fix_forward = True
        result = self.release(lambda digest: False)
        self.assertEqual((result["status"], result["active"]), ("fix_forward", self.digest))
        self.assertEqual((self.slots.selected(), self.layout.current.resolve()), (CANDIDATE_PORT, self.candidate))

    def test_development_failed_mount_then_checked_correction_keeps_writes(self):
        self.slots.development_fix_forward = True
        root = self.journal.parent
        config = {"queue": str(root / "queue"), "queue_ticket": "T-1149"}

        def submit(commit, artifact, digest, base, probe):
            self.journal = checked_main_receipt(config, commit).with_suffix(".activation")
            archive = root / commit
            stage_transfer(artifact, digest, archive)
            checks = [{"schema_version": 1, "status": "pass", "manifest_sha256": digest,
                       "checks": [{"status": "pass"}]}]
            with archive.open("rb") as source:
                return receive_checked_main(config, self.layout, commit, digest, base, source,
                                            Mock(return_value=checks), self.fail, probe, slots=self.slots)

        def fail_mount(digest):
            self.assertEqual(digest, self.digest)
            with closing(sqlite3.connect(self.layout.database)) as db, db:
                db.execute("INSERT INTO changes VALUES ('During service')")
            return False

        result = submit("a" * 40, self.artifact, self.digest, self.base, fail_mount)
        self.assertEqual((result["status"], result["active"]), ("fix_forward", self.digest))
        self.assertEqual((self.slots.selected(), self.layout.current.resolve()), (CANDIDATE_PORT, self.candidate))
        with closing(sqlite3.connect(self.layout.backups / result["backup"])) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM changes").fetchone(), (1,))
        repair = root / "repair"
        fixed = self.make_artifact(repair, "corrected")

        def run(command, **options):
            if command[:3] == ["systemctl", "--user", "stop"]:
                self.assertEqual(command[3], self.units[PRIOR_PORT])
                self.processes.pop(command[3])
                return CompletedProcess(command, 0, stdout="")
            if command[0] == "systemd-run":
                self.assertEqual(self.slots.selected(), CANDIDATE_PORT)
                self.assertIn(f"--property=WorkingDirectory={self.layout.releases / fixed}", command)
                self.processes[self.units[PRIOR_PORT]] = self.layout.releases / fixed
                return CompletedProcess(command, 0, stdout="")
            return self.systemd(command, **options)

        self.slots.run = run
        result = submit("b" * 40, repair, fixed, self.digest, self.smoke)
        self.assertEqual((result["status"], result["active"]), ("released", fixed))
        self.assertEqual((self.slots.selected(), self.layout.current.resolve()), (PRIOR_PORT, self.layout.releases / fixed))
        with closing(sqlite3.connect(self.layout.database)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM changes").fetchone(), (2,))

    def test_incompatible_ledger_pair_keeps_candidate_stopped(self):
        self.pair_check.side_effect = ValueError("The prior release cannot read the upgraded fixture ledger.")
        result = self.release()
        self.assertEqual((result["status"], result["active"]), ("rejected", self.base))
        self.assertEqual(self.events, [("direct", PRIOR_PORT, PRIOR_PORT, self.previous)])
        self.assertEqual(set(self.processes), {self.units[PRIOR_PORT]})
        self.assertEqual((self.slots.selected(), self.layout.current.resolve()), (PRIOR_PORT, self.previous))

    def test_failed_mounted_smoke_rolls_back_both_pointers_and_keeps_new_write(self):
        def smoke(digest):
            self.smoke(digest)
            if digest == self.digest:
                with closing(sqlite3.connect(self.layout.database)) as db, db:
                    db.execute("INSERT INTO changes VALUES ('Committed while the candidate served')")
                return False
            return True

        result = self.release(smoke)
        self.assertEqual((result["status"], result["active"]), ("rolled_back", self.base))
        self.assertEqual(self.events[-2:], [
            ("direct", PRIOR_PORT, CANDIDATE_PORT, self.candidate),
            ("mounted", self.base, PRIOR_PORT, self.previous),
        ])
        with closing(sqlite3.connect(self.layout.database)) as db:
            self.assertEqual(db.execute("SELECT note FROM changes ORDER BY rowid").fetchall(), [
                ("Original fixture row",), ("Committed while the candidate served",),
            ])
        with closing(sqlite3.connect(self.layout.backups / result["backup"])) as db:
            self.assertEqual(db.execute("SELECT note FROM changes").fetchall(), [("Original fixture row",)])

    def test_torn_pointer_updates_return_to_prior_without_relaunching_candidate(self):
        for selector_changed_first in (True, False):
            with self.subTest(selector_changed_first=selector_changed_first):
                write_json(self.journal, {
                    "candidate": self.digest, "base": self.base, "previous": self.previous.name,
                    "backup": "fixture.sqlite3", "execution": self.entry["execution"],
                    "slots": [PRIOR_PORT, CANDIDATE_PORT],
                })
                if not self.candidate.exists():
                    self.make_artifact(self.candidate, "candidate")
                if selector_changed_first:
                    self.slots.select(CANDIDATE_PORT)
                else:
                    switch_current(self.layout.current, self.candidate)
                self.events.clear()
                result = self.release()
                self.assertEqual(
                    (result["status"], result["reason_code"], result["active"]),
                    ("rolled_back", "activation_interrupted", self.base),
                )
                self.assertEqual([event[0] for event in self.events], ["direct", "mounted"])
                self.assertEqual((self.slots.selected(), self.layout.current.resolve()), (PRIOR_PORT, self.previous))
        self.pair_check.assert_not_called()

    def test_boot_launches_combined_worker_after_slot_restore(self):
        self.release()
        self.processes.clear()
        self.slots.restore_selected(self.layout)
        root = self.layout.current.parent
        scopes, status = root / "scopes", root / "status"
        write_json(scopes, {"board_wide": True, "ledger": str(self.layout.database)})
        transfer = [str(root / "assignment"), str(self.layout.lock)]
        worker = {"unit": "worker.service", "scope_config": str(scopes), "status": str(status),
                  "scheduled_work": True, "stats_transfer": transfer}
        config = {"slots": self.settings, "notification_worker": worker,
                  "notification_slot_credential": {"client_env": "FIXTURE_CLIENT", "secret_env": "FIXTURE_VALUE"}}
        launch = Mock()
        environment = Mock(return_value=b"FIXTURE_CLIENT=fixture-client\0FIXTURE_VALUE=fixture-value\0")
        exec_notification_worker(config, self.layout, scopes, status, exec_worker=launch,
                                 run=self.systemd, read_environment=environment)
        command = launch.call_args.args[1]
        self.assertEqual(Path(command[2]).parent.resolve(), self.candidate)
        self.assertEqual(command[8:-1], ["--scheduled-work", "--shared-stats", "--stats-transfer", *transfer,
                                        "--slot-credential", "fixture-client"])
        self.assertNotIn("fixture-value", command)

    def test_boot_restores_selected_release_even_after_interrupted_pointer_update(self):
        self.release()
        switch_current(self.layout.current, self.previous)
        self.processes.clear()
        self.events.clear()
        self.pair_check.reset_mock()

        self.slots.restore_selected(self.layout)

        self.assertEqual(self.processes, {self.units[CANDIDATE_PORT]: self.candidate})
        self.assertEqual(self.events, [
            ("start", CANDIDATE_PORT, CANDIDATE_PORT, self.previous),
            ("direct", CANDIDATE_PORT, CANDIDATE_PORT, self.previous),
        ])
        result = self.release()
        self.assertEqual((result["status"], result["active"]), ("released", self.digest))
        self.assertEqual(self.layout.current.resolve(), self.candidate)
        self.assertEqual(self.events[-2:], [
            ("direct", CANDIDATE_PORT, CANDIDATE_PORT, self.previous),
            ("mounted", self.digest, CANDIDATE_PORT, self.candidate),
        ])
        self.pair_check.assert_not_called()

    def test_failed_candidate_recovery_after_boot_relaunches_prior_slot_before_selecting_it(self):
        self.release()
        self.processes.clear()
        self.slots.restore_selected(self.layout)
        self.events.clear()
        self.pair_check.reset_mock()

        result = self.release(lambda digest: self.smoke(digest) and digest == self.base)

        self.assertEqual((result["status"], result["active"]), ("rolled_back", self.base))
        self.assertEqual((self.slots.selected(), self.layout.current.resolve()), (PRIOR_PORT, self.previous))
        self.assertEqual(self.events[-3:], [
            ("start", PRIOR_PORT, CANDIDATE_PORT, self.candidate),
            ("direct", PRIOR_PORT, CANDIDATE_PORT, self.candidate),
            ("mounted", self.base, PRIOR_PORT, self.previous),
        ])
        self.pair_check.assert_not_called()


if __name__ == "__main__":
    unittest.main()
