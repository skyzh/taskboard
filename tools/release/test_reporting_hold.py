"""Exercise reporting cutover on disposable slot, ledger and queue fixtures."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from unittest import TestCase
from unittest.mock import patch, Mock

import deploy_hosted
import operator_deploy
import release_plan
import reporting_hold
import test_select_fallback as fixture
import test_operator_files as files
from local_queue import drain_queue, queue_lock
from release_plan import write_json
from stage_transfer import stage_transfer


class HoldTest(TestCase):
    def setUp(self):
        c = self.c = fixture.FallbackTest()
        self.addCleanup(c.doCleanups)
        c.setUp()
        self.layout = c.layout
        queue = self.layout.current.parent / "spool"
        queue.mkdir()
        c.results.rename(queue / "results")
        c.results = queue / "results"
        c.config["queue"] = str(queue)
        c.config["github"] = {"repo": "example/board"}
        self.queue = queue
        c.case.entry["base"] = c.source.name
        self.pair = []
        for name in ("--source", "--fallback"):
            start = c.args.index(name) + 1
            self.pair.append(reporting_hold.Pin.parse(c.args[start:start+5]))
        self.enterContext(patch.object(reporting_hold, "ReleaseSlots", return_value=c.case.slots))
        self.deadline = datetime.now(timezone.utc) + timedelta(minutes=5)

    def arm(self):
        return reporting_hold.control(self.c.config, "arm", pair=self.pair, expires=self.deadline)["digest"]

    def test_hold_before_recovery_or_rotation(self):
        self.arm()
        c = self.c
        journal = c.results / "job.activation"
        for recovery in (False, True):
            if recovery:
                write_json(journal, {})
            with self.assertRaisesRegex(ValueError, "Reporting hold"):
                release_plan.run_release(self.layout, c.case.artifact, c.case.entry, self.fail,
                                         self.fail, journal, slots=c.case.slots)
        self.assertFalse(any(self.layout.backups.iterdir()))
        c.unchanged()

    def test_drain_restart_expiry_and_attended_cancel(self):
        c = self.c
        job = self.queue / "pending.json"
        write_json(job, {})
        with self.assertRaisesRegex(ValueError, "Drain"):
            self.arm()
        job.unlink()
        with queue_lock(self.queue), self.assertRaises(release_plan.ReleaseRejected):
            self.arm()
        digest = self.arm()
        with self.assertRaisesRegex(ValueError, "independently"):
            reporting_hold.control(c.config, "cancel", expected="stale")
        # An unregistered slot must fail before the reporting hold is consulted.
        with self.assertRaisesRegex(release_plan.ReleaseRejected, "legacy command"):
            c.case.slots.restore_selected(self.layout)
        # Exercise the reporting hold independently after simulated admission.
        with patch("managed_start.require_enrollment"):
            c.case.slots.restore_selected(self.layout)
        with patch.object(release_plan, "datetime", wraps=datetime) as clock:
            clock.now.return_value = self.deadline
            with self.assertRaisesRegex(ValueError, "expired"):
                deploy_hosted.deploy_once(c.config, tip=self.fail, read=self.fail, newest_checked_main=True)
        self.assertEqual(reporting_hold.control(c.config, "status")["digest"], digest)
        self.assertEqual(c.invoke("refused")["stage"], "configuration_or_lock")
        c.unchanged()
        reporting_hold.control(c.config, "cancel", expected=digest)
        c.invoke("selected")

    def test_fresh_process_after_operator_refresh(self):
        digest = self.arm()
        op = files.OperatorFilesTest()
        self.addCleanup(op.doCleanups)
        op.setUp()
        for module in ("release_plan.py", "reporting_hold.py", "release_storage.py"):
            op.put(op.release, Path("tools/release") / module, Path(__file__).with_name(module).read_text())
        op.digest = op.manifest()
        self.assertTrue(op.install())
        self.assertTrue(files.package.finish(op.operator))
        installed = op.operator / "tools/release"
        self.assertTrue((installed / "reporting_hold.py").is_file())
        result = subprocess.run([sys.executable, "-E", "-B", "-c",
                                 "from release_plan import check_activation, Path; import sys; "
                                 "from types import SimpleNamespace; "
                                 "check_activation(SimpleNamespace(database=Path(sys.argv[1])))",
                                 self.layout.database], cwd=installed, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Reporting hold active", result.stderr)
        with patch.object(reporting_hold, "datetime", wraps=datetime) as clock:
            clock.now.return_value = self.deadline
            state = reporting_hold.control(self.c.config, "status")
        self.assertEqual((state["status"], state["digest"]), ("expired-held", digest))
        self.c.unchanged()

    def test_stale_pair_or_inventory_cannot_clear_hold(self):
        c = self.c
        digest = self.arm()
        c.case.slots._record_release(self.pair[1].port, c.source)
        with self.assertRaisesRegex(ValueError, "selector"):
            reporting_hold.control(c.config, "status")
        with patch("managed_start.require_enrollment"), self.assertRaisesRegex(ValueError, "Reporting hold"):
            c.case.slots.restore_selected(self.layout)
        c.case.slots._record_release(self.pair[1].port, c.fallback)
        with closing(sqlite3.connect(self.layout.database)) as db, db:
            db.execute("INSERT INTO board_settings VALUES ('reporting-lines:hidden', '{}')")
        with self.assertRaisesRegex(ValueError, "inventory changed"):
            reporting_hold.control(c.config, "cancel", expected=digest)
        with self.assertRaisesRegex(ValueError, "Reporting hold"):
            release_plan.check_activation(self.layout)

    def test_snapshot_uses_existing_transaction_and_validates_hidden_maps(self):
        old = {"reporting-lines:hidden": "{}", "reporting-lines:T": "{}"}
        expected = sha256(json.dumps(old, sort_keys=True).encode()).hexdigest()
        with closing(sqlite3.connect(self.layout.database)) as db:
            db.executemany("INSERT INTO board_settings VALUES (?,?)", old.items())
            self.assertEqual(reporting_hold.inventory_on(db), expected)
            self.assertEqual(reporting_hold.reporting_snapshot(db), {"inventory": expected, "converted": False})
            self.assertTrue(db.in_transaction)
            db.execute("DELETE FROM board_settings WHERE key LIKE 'reporting-lines:%'")
            db.execute("INSERT INTO board_settings VALUES ('reporting-lines-before-cutover',?)", (json.dumps(old),))
            with self.assertRaisesRegex(ValueError, "original"):
                reporting_hold.reporting_snapshot(db)
            db.execute("INSERT INTO board_settings VALUES ('reporting-lines','{}')")
            self.assertEqual(reporting_hold.inventory_on(db, converted=True), expected)
            self.assertEqual(reporting_hold.reporting_snapshot(db), {"inventory": expected, "converted": True})
            self.assertTrue(db.in_transaction)
            db.rollback()

    def test_status_asks_for_one_snapshot_and_inventory_retains_the_explicit_mode(self):
        import release_storage

        digest = self.arm()
        with patch.object(release_storage, "reporting_state", wraps=release_storage.reporting_state) as read:
            state = reporting_hold.control(self.c.config, "status")
            read.assert_called_once_with(self.layout, None)
            self.assertEqual((state["digest"], state["converted"]), (digest, False))
            self.assertEqual(reporting_hold.inventory(self.layout), state["inventory"])
            read.assert_called_with(self.layout, False)

    def test_conversion_and_rollback(self):
        c = self.c
        with closing(sqlite3.connect(self.layout.database)) as db, db:
            db.execute("INSERT INTO board_settings VALUES ('reporting-lines:T', '{}')")
        digest = self.arm()
        with self.assertRaisesRegex(ValueError, "completed"):
            reporting_hold.control(c.config, "release", expected=digest)
        with closing(sqlite3.connect(self.layout.database)) as db, db:
            db.execute("DELETE FROM board_settings WHERE key='reporting-lines:T'")
            db.execute("INSERT INTO board_settings VALUES ('reporting-lines-before-cutover', ?)",
                       (json.dumps({"reporting-lines:T": "{}"}),))
            db.execute("INSERT INTO board_settings VALUES ('reporting-lines', '{}')")
        with patch("managed_start.require_enrollment"), self.assertRaisesRegex(ValueError, "Reporting hold"):
            c.case.slots.restore_selected(self.layout)
        with self.assertRaisesRegex(ValueError, "original"):
            reporting_hold.control(c.config, "cancel", expected=digest)
        self.assertTrue(reporting_hold.control(c.config, "status")["converted"])
        with closing(sqlite3.connect(self.layout.database)) as db, db:
            db.execute("DELETE FROM board_settings WHERE key IN ('reporting-lines','reporting-lines-before-cutover')")
            db.execute("INSERT INTO board_settings VALUES ('reporting-lines:T', '{}')")
        reporting_hold.control(c.config, "cancel", expected=digest)
        self.assertEqual(reporting_hold.control(c.config, "status"), {"status": "inactive"})
        c.unchanged()

    def test_release_requires_matching_manager(self):
        c = self.c
        old = {"reporting-lines:archived": json.dumps({"a": "m"})}
        with closing(sqlite3.connect(self.layout.database)) as db, db:
            db.executemany("INSERT INTO board_principals(server_id,kind,subject,ledger_key) VALUES ('s',?,?,?)",
                           [("agent", "a", "a"), ("human", "m", "m")])
            db.executemany("INSERT INTO board_settings VALUES (?,?)", old.items())
        digest = self.arm()
        with closing(sqlite3.connect(self.layout.database)) as db, db:
            db.execute("DELETE FROM board_settings WHERE key='reporting-lines:archived'")
            db.execute("INSERT INTO board_settings VALUES ('reporting-lines-before-cutover',?)", (json.dumps(old),))
            db.execute("INSERT INTO board_settings VALUES ('reporting-lines','{}')")
        with self.assertRaisesRegex(ValueError, "assignments differ"):
            reporting_hold.control(c.config, "release", expected=digest)
        with closing(sqlite3.connect(self.layout.database)) as db, db:
            db.execute("UPDATE board_settings SET value=? WHERE key='reporting-lines'", (old["reporting-lines:archived"],))
        reporting_hold.control(c.config, "release", expected=digest)
        release_plan.check_activation(self.layout)
        c.unchanged()

    def test_queued_job_crossing_hold_stays_pending(self):
        c = self.c
        self.arm()
        artifact = c.case.artifact.parent / c.case.digest
        c.case.artifact.rename(artifact)
        job = self.queue / "late.json"
        write_json(job, c.case.entry)
        checks = [{"schema_version": 1, "status": "pass", "manifest_sha256": c.case.digest,
                   "checks": [{"status": "pass"}]}]
        with self.assertRaisesRegex(ValueError, "Reporting hold"):
            drain_queue(self.queue, self.layout, artifact.parent, Mock(return_value=checks),
                        self.fail, self.fail, self.fail, apply=operator_deploy.apply_app)
        self.assertTrue(job.exists())
        self.assertFalse((c.results / job.name).exists())
        c.unchanged()

    def test_retry_and_installed_update_cannot_rotate(self):
        c = self.c
        self.arm()
        archive = self.queue / "transfer.tar"
        stage_transfer(c.case.artifact, c.case.digest, archive)
        verify = Mock(return_value=[{"schema_version": 1, "status": "pass", "manifest_sha256": c.case.digest,
                                     "checks": [{"status": "pass"}]}])
        for attempt, commit in ((None, "c"*40), ("e"*32, "d"*40)):
            if attempt:
                write_json(operator_deploy.checked_main_receipt(c.config, commit), {
                    "status": "rejected", "commit": commit, "candidate": c.case.digest,
                    "base": c.source.name, "release_id": "release-main-" + commit})
            installed = Mock()
            with archive.open("rb") as stream, self.assertRaisesRegex(ValueError, "Reporting hold"):
                operator_deploy.receive_checked_main(
                    c.config, self.layout, commit, c.case.digest, c.source.name, stream, verify, self.fail,
                    self.fail, slots=c.case.slots, attempt=attempt, preflight=Mock(),
                    bind_health=None if attempt else lambda _: (self.fail, installed), update_installed=not attempt)
            installed.prepare.assert_not_called()
            self.assertFalse(operator_deploy.checked_main_receipt(c.config, commit, attempt).exists())
        c.unchanged()
