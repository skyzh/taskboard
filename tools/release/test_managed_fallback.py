"""Rehearse a web fallback while the original managed sender stays running."""

from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
import sqlite3
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID

from local_queue import queue_lock
from notification_worker import exec_notification_worker
from release_plan import file_hash, release_lock, rollback, write_json
import fallback_worker as worker
import select_fallback as action
import test_select_fallback as fixture


def file_identity(path):
    info = path.lstat()
    return [os.major(info.st_dev), os.minor(info.st_dev), info.st_ino]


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
        with closing(sqlite3.connect(case.layout.database)) as db, db:
            db.execute("INSERT OR IGNORE INTO board_settings VALUES ('raft_server_id', ?)", (str(UUID(int=100)),))
            settings["server"], = db.execute("SELECT value FROM board_settings WHERE key='raft_server_id'").fetchone()
        case.plan["approved_roster"] = []
        for i in range(17):
            self.enroll(settings, i)
        write_json(case.scopes, settings)
        schedule = Path(str(case.layout.database) + ".schedule")
        schedule.with_suffix(".schedule.lock").touch(mode=0o600)
        major, minor, inode = file_identity(schedule.with_suffix(".schedule.lock"))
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

    def enroll(self, settings, i):
        case = self.case
        row = settings["scopes"][i]
        recipient = str(UUID(int=i + 1))
        row.update(secret=None, recipient=recipient)
        case.snapshot["scopes"][i]["recipient"] = recipient
        owner = f"fictional-{i}" if i == 0 else "raft:agent:" + recipient
        identity = settings["server"], recipient, owner
        with closing(sqlite3.connect(case.layout.database)) as db, db:
            db.execute("INSERT INTO board_principals(server_id, kind, subject, ledger_key) VALUES (?, 'agent', ?, ?)",
                       identity)
        path = Path(row["state"])
        path.touch(mode=0o600)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE sender(singleton INTEGER PRIMARY KEY, server TEXT, recipient TEXT, owner TEXT)")
            db.execute("INSERT INTO sender VALUES (1, ?, ?, ?)", identity)
        lock = path.with_suffix(".lock")
        lock.chmod(0o600)
        case.plan["approved_roster"].append(dict(server=settings["server"], recipient=recipient, owner=owner,
                                                 journal=file_identity(path), lock=file_identity(lock)))

    def add_eighteenth(self):
        case = self.case
        settings = json.loads(case.scopes.read_text())
        state = case.path.parent / "journal-17"
        state.with_suffix(".lock").touch(mode=0o600)
        major, minor, inode = file_identity(state.with_suffix(".lock"))
        case.locks.append(f"18: FLOCK ADVISORY WRITE 99 {major:x}:{minor:x}:{inode} 0 EOF")
        settings["scopes"].append(dict(settings["scopes"][-1], state=str(state)))
        case.snapshot["scopes"].append(case.snapshot["scopes"][-1].copy())
        self.enroll(settings, 17)
        write_json(case.scopes, settings)
        case.plan.update(enrolled=18, scope_sha256=file_hash(case.scopes))
        case.snapshot.update(enrolled=18, active=18)
        write_json(case.plan_path, case.plan)
        write_json(case.status, case.snapshot)

    def capture_process(self):
        case = self.case

        def capture(python, command):
            case.process.return_value = Path(python).resolve(), [*map(os.fsencode, command), b""]

        # Model an already running legacy sender. A new start must be refused.
        with self.assertRaisesRegex(ValueError, "legacy"):
            exec_notification_worker(case.config, case.layout, case.scopes, case.status, exec_worker=capture)
        with patch("managed_start.require_enrollment"):
            exec_notification_worker(case.config, case.layout, case.scopes, case.status, exec_worker=capture,
                                     run=case.case.systemd,
                                     read_environment=lambda pid: b"FIXTURE_CLIENT=fixture-client\0FIXTURE_VALUE=dummy\0")

    def test_select_and_recover_preserve_running_sender(self):
        self.check_recovery(17)

    def test_eighteen_select_and_recover_preserve_running_sender(self):
        self.add_eighteenth()
        self.check_recovery(18)

    def test_legacy_owner_reassigned_during_web_rollback(self):
        self.check_recovery(17, reassign=True)

    def assert_bindings(self, originals, *, reassigned=False):
        case = self.case
        settings = json.loads(case.scopes.read_text())
        server = settings["server"]
        self.assertEqual(len(settings["scopes"]), len(originals))
        self.assertEqual(case.props["MainPID"], "99")
        held = {line.split(": ", 1)[1] for line in case.locks}
        with closing(sqlite3.connect(case.layout.database)) as ledger:
            for i, (path, journal, lock) in enumerate(originals):
                recipient = str(UUID(int=i + 1))
                owner = "fictional-0" if i == 0 else "raft:agent:" + recipient
                scope = settings["scopes"][i]
                self.assertEqual((scope["recipient"], scope["state"]), (recipient, str(path)))
                self.assertEqual(file_identity(path), journal)
                self.assertEqual(file_identity(path.with_suffix(".lock")), lock)
                major, minor, inode = lock
                self.assertIn(f"FLOCK ADVISORY WRITE 99 {major:x}:{minor:x}:{inode} 0 EOF", held)
                with closing(sqlite3.connect(path)) as db:
                    self.assertEqual(db.execute("SELECT singleton, server, recipient, owner FROM sender").fetchall(),
                                     [(1, server, recipient, owner)])
                rows = ledger.execute(
                    "SELECT ledger_key FROM board_principals WHERE server_id=? AND kind='agent' AND subject=?",
                    (server, recipient)).fetchall()
                self.assertEqual(rows, [("reassigned" if reassigned and i == 0 else owner,)])

    def check_recovery(self, count, *, reassign=False):
        case = self.case
        originals = []
        for i in range(count):
            path = case.path.parent / f"journal-{i}"
            originals.append((path, file_identity(path), file_identity(path.with_suffix(".lock"))))
        self.assert_bindings(originals)
        plan, status = case.plan_path.read_bytes(), case.status.read_bytes()
        write_json(case.path, case.config)
        i = case.args.index("--source") + 1
        source = action.Pin.parse(case.args[i:i + 5])
        managed = worker.managed_evidence(case.config, case.layout, case.plan, case.path, source)
        self.assertEqual(managed.journals, tuple(tuple(journal) for _, journal, _ in originals))
        schedule = Path(str(case.layout.database) + ".schedule.lock")
        locks = tuple(tuple(lock) for _, _, lock in originals)
        self.assertEqual(managed.locks, locks + (tuple(file_identity(schedule)),))
        result = case.invoke("selected")
        self.assertIs(result["observed"]["worker"], True)
        self.assertEqual(result["observed"]["release"]["commit"], "a" * 40)
        self.assertNotIn("fictional-", json.dumps(result))
        self.assert_bindings(originals)

        def health(base):
            if reassign:
                with closing(sqlite3.connect(case.layout.database)) as db, db:
                    db.execute("UPDATE board_principals SET ledger_key='reassigned' "
                               "WHERE kind='agent' AND subject=?", (str(UUID(int=1)),))
            self.assert_bindings(originals, reassigned=reassign)
            return case.case.smoke(base)

        # Recover the frontend from the checked source receipt without restarting the sender.
        with queue_lock(case.records), release_lock(case.layout):
            evidence = json.loads((case.records / ("b" * 40 + ".json")).read_text())
            outcome = json.loads((case.results / ("release-main-" + "b" * 40 + ".json")).read_text())
            self.assertEqual(rollback(case.layout, case.source, case.source.name, self.fail, health,
                                      slots=case.case.slots, prior_port=4398), (True, None))
            action.save_running_release(case.layout, evidence, outcome)
        self.assertIn(("mounted", case.source.name, 4398, case.source), case.case.events)
        case.unchanged()
        self.assertEqual(case.plan_path.read_bytes(), plan)
        self.assertEqual(case.status.read_bytes(), status)
        self.assert_bindings(originals, reassigned=reassign)
        # Web recovery alone does not establish that the sender is still current.
        self.assertIs(worker.worker_matches(case.config, case.layout, case.plan, managed=managed), not reassign)

    def refuse(self):
        case = self.case
        result = case.invoke()
        self.assertEqual(result["stage"], "source")
        self.assertNotIn("fictional-", json.dumps(result))
        case.unchanged()

    def test_missing_or_incorrect_approved_bindings(self):
        case = self.case
        roster = case.plan["approved_roster"]
        write_json(case.plan_path, {k: v for k, v in case.plan.items() if k != "approved_roster"})
        self.refuse()
        for replacement in (roster[:-1], roster + [roster[0]], [roster[1], *roster[1:]]):
            write_json(case.plan_path, dict(case.plan, approved_roster=replacement))
            self.refuse()
        for field in ("server", "recipient", "owner", "journal", "lock"):
            with self.subTest(field=field):
                wrong = roster[1][field] if field in ("journal", "lock") else "different"
                with patch.dict(roster[0], {field: wrong}):
                    write_json(case.plan_path, case.plan)
                    self.refuse()

    def test_unchanged_count_and_updated_scope_digest_cannot_substitute_a_recipient(self):
        self.add_eighteenth()
        case = self.case
        settings = json.loads(case.scopes.read_text())
        substitute = str(UUID(int=999))
        settings["scopes"][-1]["recipient"] = case.snapshot["scopes"][-1]["recipient"] = substitute
        write_json(case.scopes, settings)
        write_json(case.status, case.snapshot)
        write_json(case.plan_path, dict(case.plan, scope_sha256=file_hash(case.scopes)))
        self.refuse()

    def test_stale_ledger_owner_and_missing_principal(self):
        case = self.case
        subject = case.plan["approved_roster"][0]["recipient"]
        with closing(sqlite3.connect(case.layout.database)) as db:
            for statement in ("UPDATE board_principals SET ledger_key='reassigned'", "DELETE FROM board_principals"):
                with db:
                    db.execute(statement + " WHERE kind='agent' AND subject=?", (subject,))
                self.refuse()

    def test_missing_or_stale_journal_binding(self):
        with closing(sqlite3.connect(self.case.path.parent / "journal-0")) as db:
            for field in ("server", "recipient", "owner"):
                with self.subTest(field=field):
                    with db:
                        db.execute(f"UPDATE sender SET {field}='changed'")
                    self.refuse()
                    with db:
                        db.execute(f"UPDATE sender SET {field}=?", (self.case.plan["approved_roster"][0][field],))
            with db:
                db.execute("DELETE FROM sender")
            self.refuse()

    def test_owner_drift_in_same_journal_after_switch_is_partial(self):
        case = self.case
        original = action.switch_current

        def change_owner(*args):
            original(*args)
            with closing(sqlite3.connect(case.path.parent / "journal-0")) as db, db:
                db.execute("UPDATE sender SET owner='changed'")

        with patch.object(action, "switch_current", side_effect=change_owner):
            result = case.invoke("partial")
        self.assertFalse(result["observed"]["worker"])
        self.assertEqual(case.case.slots.selected(), 4397)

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
