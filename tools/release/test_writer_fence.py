"""Private rehearsal. No service manager, network, real sender or operator settings."""
from contextlib import closing
from pathlib import Path
import shutil
import os
import json
import fixture_generation as generation
import managed_start
from uuid import uuid4
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch

import release_plan as plan
import test_release_slots as fixture
from operator_deploy import wire_writer_fence
from writer_fence import Admission, WriterFence, digest, publish


class Host:
    """Only the host facts are simulated. The leases and SQLite files are real."""
    covered = True
    drained = True
    sender = True
    environment = {"TASKS_PUBLIC_URL": "https://example.test/tasks"}

    missing = None

    def coverage(self, route):
        return self.covered if route != self.missing else None

    def rehearse(self, previous, directory, upgrade):
        self.expected = (previous.name, directory.name, upgrade)
        return True

    def approved(self, marker):
        return self.expected == (marker["base"], marker["candidate"], marker["upgrade"])

    ready = True

    def target_ready(self, marker, key):
        return (self.ready and key == digest(self.target)
                and json.loads((self.rendered / "slots.json").read_bytes())["writer_generation"] == key
                and all(f"--writer-generation {key} " in (self.rendered / f"taskboard-{name}.service").read_text()
                        for name in generation.UNITS if name != "notifications" or "job_plan" not in self.target)
                and ("job_plan" not in self.target or not (self.rendered / "taskboard-notifications.service").exists()))

    def activate_target(self, marker, key):
        return self.target_ready(marker, key)

    def bindings(self, marker):
        if hasattr(self, "target"):
            return self.source, self.target
        return marker["base"], marker["candidate"]

    def suppress_and_drain(self, marker):
        self.active = digest(marker)
        return self.drained

    def excluded(self, key):
        return self.covered and self.active == key

    def serving_environment(self, marker):
        return dict(self.environment)

    def approved_environment_digest(self, marker):
        return digest(self.environment)

    def sender_ready_paused(self, marker):
        return self.sender


class SyntheticFence(WriterFence):
    """The string-only SQL fixtures contain neither an application nor a launcher."""
    def eligible(self, marker, directory, env):
        return self.require_exclusive()

    def closed_probe(self, marker, directory, env):
        return self.require_exclusive()

    def resume(self, marker, directory, healthy):
        result = healthy(marker["candidate"])
        if self.slots._release_file(marker["slots"][1]).read_text().strip() != marker["candidate"]:
            raise ValueError("Pin drift")
        return result


class FenceTest(unittest.TestCase):
    def setUp(self):
        f = self.f = fixture.ReleaseSlotsTest()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.host = Host()
        f.slots.development_fix_forward = True
        self.gate = Admission(f.layout)
        self.gate.lock.touch()
        publish(self.gate.state, {"open": f.base})
        self.install()
        self.db = f.layout.database

    def install(self):
        f = self.f
        if getattr(self, "synthetic", False):
            f.slots.writer_fence = SyntheticFence(f.layout, f.slots, self.host)
        else:
            wire_writer_fence(f.layout, f.slots, self.host, "fixture", False)

    def prepare(self, real=False, server=None, *, current=False):
        self.synthetic = not real
        self.install()
        f = self.f
        if real:
            self.enterContext(patch.dict(os.environ, {managed_start.MODE: "1"}))
            self.enterContext(patch("managed_start.excluded", return_value=True))
            import tasks_service
            import test_tasks_service
            self.host.environment = dict(self.host.environment,
                                         TASKS_REQUIRE_CURRENT_SCHEMA="1", TASKS_PORTAL_UPSTREAM_TOKEN=test_tasks_service.PORTAL_FIXTURE)
            self.db.unlink()
            if server:
                tasks_service.create_app(self.db, public_url="https://example.test/tasks/", portal_reader=True,
                    schema_operation="upgrade", app_from="fresh",
                    portal_upstream_token=test_tasks_service.PORTAL_FIXTURE, initial_project=("T", "Example"),
                    raft_config=dict(api_origin="https://api.raft.build", server_id=server, client_id="fixture", client_secret="fixture"))
            else:
                tasks_service.prepare(self.db, "https://example.test/tasks/", None, initial_project=("T", "Example"))
            if not current:
                with closing(sqlite3.connect(self.db)) as db, db:
                    db.execute("DROP TABLE requester_reviews")
                    db.execute("DROP INDEX events_summary_owner")
                    db.execute("DROP TABLE ticket_create_receipts")
                    db.execute("UPDATE taskboard_schema_revision SET version_num='0024_request_tags'")
            root = Path(__file__).resolve().parents[2]
            for rel in ["tools/checkout.py", "tools/migrate_database.py"]:
                (f.artifact / "tools").mkdir(exist_ok=True)
                shutil.copyfile(root / rel, f.artifact / rel)
            for name in ("tasks", "tasks_managed_ready.py"):
                shutil.copyfile(root / name, f.artifact / name)
            for rel in ["packages/server/src", "packages/client/src", "packages/cli/src", "web/dist"]:
                shutil.copytree(root / rel, f.artifact / rel, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("CREATE TABLE taskboard_schema_revision(version_num TEXT)")
                db.execute("INSERT INTO taskboard_schema_revision VALUES ('old')")
            tools = f.artifact / "tools"
            tools.mkdir()
            (tools / "checkout.py").touch()
            (tools / "migrate_database.py").write_text("""
import sqlite3,sys
if sys.argv[1:] == ['head']:
    print('{"head":"new"}')
else:
    with sqlite3.connect(sys.argv[2]) as db:
        db.execute("UPDATE taskboard_schema_revision SET version_num='new'")
        db.execute("INSERT INTO changes VALUES ('upgraded')")
    print('{}')
""")
        manifest = f.artifact / "SHA256SUMS"
        manifest.write_text("".join(f"{plan.file_hash(p)}  {p.relative_to(f.artifact)}\n"
                                    for p in sorted(f.artifact.rglob("*")) if p.is_file() and p != manifest))
        f.digest = plan.file_hash(manifest)
        f.candidate = f.layout.releases / f.digest
        for item in (f.entry, f.entry["review"], f.entry["checks"][0]):
            item["candidate"] = f.digest

        if real:
            self.host.scope = self.db.parent / "scope.json"
            publish(self.host.scope, dict(ledger=str(self.db), board_wide=True, server=server or str(uuid4()), slug="fixture",
                    scopes=[dict(recipient=str(uuid4()), project=None, client="fixture", state=str(self.db.parent / "state"),
                                 secret=str(self.db.parent / "unused"), goals=False, batches=False)]))
            common = dict(database=str(self.db), ledger=managed_start.identity(self.db.stat()),
                          lease=managed_start.identity(self.gate.lock.stat()), scope=plan.file_hash(self.host.scope),
                          launcher=plan.file_hash(Path(managed_start.__file__)))
            self.host.source = dict(common, epoch="before",
                                    schema="0030_legacy_create_receipts" if current else "0024_request_tags",
                                    roles={"4397": str(f.previous), "sender": str(f.previous)})
            self.host.target = dict(common, epoch="after", schema="0030_legacy_create_receipts",
                                    roles={"4398": str(f.candidate), "sender": str(f.candidate)})
            self.host.rendered = self.db.parent / digest(self.host.target)
            generation.render(self.host.rendered, digest(self.host.target), f.settings)
            publish(self.gate.state, {"open": self.host.source})
            self.f.slots.generation = digest(self.host.source)
            self.install()

    def blocked(self):
        for key in (self.f.base, self.f.digest):
            with self.assertRaises(RuntimeError), Admission(self.f.layout).writer(key):
                self.fail()

    def test_operator_must_precede_upgrade(self):
        with self.assertRaises(ValueError):
            wire_writer_fence(self.f.layout, self.f.slots, self.host, "fixture", True)
        self.prepare()
        self.host.covered = False
        with self.assertRaises(ValueError):
            self.f.release()
        self.assertFalse(self.f.journal.exists())

    def test_active_writer_and_restart(self):
        self.prepare()
        with self.gate.writer(self.f.base):
            with self.assertRaises(RuntimeError):
                self.f.release()
            self.blocked()
        self.assertEqual(plan.committed_schema(self.db)[1], "old")
        self.install()
        self.assertEqual(self.f.release()["status"], "released")
        with self.gate.writer(self.f.digest):
            pass
        with self.assertRaises(RuntimeError), self.gate.writer(self.f.base):
            self.fail()

    def test_persistent_closure_without_controller(self):
        self.prepare()
        self.host.drained = False
        with self.assertRaises(RuntimeError):
            self.f.release()
        code = """from pathlib import Path
from types import SimpleNamespace
from writer_fence import Admission
import sys
try:
    with Admission(SimpleNamespace(database=Path(sys.argv[1]))).writer(sys.argv[2]): pass
except RuntimeError:
    sys.exit(0)
sys.exit(1)"""
        subprocess.run([sys.executable, "-B", "-c", code, self.db, self.f.base],
                       cwd=Path(__file__).parent, check=True)
        # Simulate loss of the controller's hold. The independent closed record remains.
        plan.schema_hold(self.f.layout).unlink()
        self.blocked()

    def test_missing_generation_or_render_rejected_before_ddl(self):
        self.prepare(real=True)
        self.f.slots.generation = None
        with self.assertRaises(RuntimeError):
            self.f.release()
        self.assertEqual(plan.committed_schema(self.db)[1], "0024_request_tags")
        self.f.slots.generation = digest(self.host.source)
        unit = self.host.rendered / "taskboard-slot-restore.service"
        unit.write_text("stale")
        with self.assertRaises(RuntimeError):
            self.f.release()
        self.assertEqual(plan.committed_schema(self.db)[1], "0024_request_tags")
        self.assertFalse(any(e[0] == "start" for e in self.f.events))

    def test_closed_probe_failure_then_real_reopen(self):
        from test_fixture_generation import CHILD
        from notification_worker import exec_notification_worker
        from unittest.mock import Mock
        self.prepare(real=True)
        f = self.f
        probe = f.slots.writer_fence.closed_probe
        seen = []

        def fail_after_check(marker, directory, env):
            self.assertTrue(probe(marker, directory, env))
            self.assertTrue(self.gate.hold.exists())
            for role in ("4398", "sender"):
                with self.assertRaises(ValueError), managed_start.admitted(
                        self.db, digest(self.host.target), role, directory, self.host.scope):
                    self.fail()
            seen.append("closed")
            return False

        with patch.object(f.slots.writer_fence, "closed_probe", fail_after_check), self.assertRaises(RuntimeError):
            f.release()
        self.assertEqual(seen, ["closed"])
        self.assertEqual(plan.committed_schema(self.db)[1], "0030_legacy_create_receipts")
        self.assertTrue(self.gate.hold.exists())
        self.assertEqual(f.slots.selected(), fixture.PRIOR_PORT)
        self.assertFalse(any(e[0] == "start" for e in f.events))
        self.install()

        def run(args, success):
            self.assertFalse(self.gate.hold.exists())
            self.assertEqual(self.gate.read(), {"open": self.host.target})
            result = subprocess.run([sys.executable, "-I", "-B", "-c", CHILD, *args],
                                    cwd=f.candidate, env=self.host.environment, text=True,
                                    capture_output=True, timeout=25)
            self.assertEqual(result.returncode, 0, result.stderr[-500:])
            self.assertIn("leased", result.stdout)
            self.assertIn(success, result.stdout)
            seen.append(success)

        def dispatch(args, **options):
            if args[0] == "systemd-run":
                run(args[args.index("-B")+1:], "app-checked")
            return f.systemd(args, **options)

        def normal_health(candidate):
            launch = Mock()
            exec_notification_worker({"slots": dict(f.settings, writer_generation=f.slots.generation)},
                                     f.layout, self.host.scope, self.db.parent / "status", exec_worker=launch)
            run(launch.call_args.args[1][2:], "sender-0030_legacy_create_receipts")
            return f.smoke(candidate)

        f.slots.run = dispatch
        original = plan.staged_schema
        def forbid_repeat(*args, **kwargs):
            self.assertNotIn("app-upgrade", args)
            return original(*args, **kwargs)
        with patch.object(plan, "staged_schema", forbid_repeat):
            self.assertEqual(f.release(smoke=normal_health)["status"], "released")
        self.assertEqual(seen, ["closed", "app-checked", "sender-0030_legacy_create_receipts"])

    def test_same_revision_selection_recovery_keeps_verified_snapshot(self):
        self.prepare(real=True, current=True)
        f = self.f
        with patch.object(plan, "switch_current", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            f.release()
        self.assertEqual(f.slots.selected(), fixture.CANDIDATE_PORT)
        self.blocked()
        with patch.object(plan, "save_ledger_backup", side_effect=AssertionError):
            self.assertEqual(f.release()["status"], "released")
        self.assertEqual(self.gate.read(), {"open": self.host.target})

    def test_same_revision_rejects_ineligible_target_before_selection(self):
        self.prepare(real=True, current=True)
        self.host.ready = False
        with self.assertRaises(RuntimeError):
            self.f.release()
        self.assertEqual(self.f.slots.selected(), fixture.PRIOR_PORT)
        self.blocked()

    def test_structured_binding_through_real_upgrade(self):
        self.prepare(real=True)
        old, new = self.host.source, self.host.target
        self.assertEqual(self.f.release()["status"], "released")
        with self.gate.writer(new):
            self.assertEqual(plan.committed_schema(self.db)[1], new["schema"])
        with self.assertRaises(RuntimeError), self.gate.writer(old):
            self.fail()

    def test_lost_ack_real_ledger_and_staged_runner(self):
        self.prepare(real=True)
        calls = []
        original = plan.staged_schema
        def interrupt(*a, **kw):
            result = original(*a, **kw)
            if "app-upgrade" in a:
                calls.append(result["applied_revision"])
                raise RuntimeError("lost acknowledgement")
            return result
        with patch.object(plan, "staged_schema", interrupt):
            with self.assertRaises(RuntimeError):
                self.f.release()
            self.assertEqual(calls, ["0030_legacy_create_receipts"])
            self.blocked()
            self.assertEqual(self.f.slots.selected(), fixture.PRIOR_PORT)
            with self.assertRaises((ValueError, RuntimeError)):
                self.f.slots.restore_selected(self.f.layout)
            self.install()
            self.assertEqual(self.f.release()["status"], "released")
            self.assertEqual(len(calls), 1)
        with self.gate.writer(self.host.target):
            self.assertEqual(plan.committed_schema(self.db)[1], calls[0])

    def test_changed_manifest_before_reopen(self):
        self.prepare()
        original = self.f.slots.writer_fence.closed_probe

        def change_manifest(*args):
            result = original(*args)
            (self.f.candidate / "SHA256SUMS").write_text("changed")
            return result

        self.f.slots.writer_fence.closed_probe = change_manifest
        with self.assertRaises(RuntimeError):
            self.f.release()
        self.blocked()

    def test_paused_sender_required_on_retry(self):
        self.prepare()
        self.host.sender = False
        self.install()
        with self.assertRaises(RuntimeError):
            self.f.release()
        self.blocked()
        self.host.sender = True
        self.install()
        self.assertEqual(self.f.release()["status"], "released")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM changes WHERE note='upgraded'").fetchone(), (1,))

    def test_ungated_direct_writer_bypasses_lease(self):
        self.prepare()
        with closing(sqlite3.connect(self.db)) as prior:
            prior.execute("SELECT count(*) FROM changes").fetchone()
            self.host.drained = False
            with self.assertRaises(RuntimeError):
                self.f.release()
            self.blocked()
            with prior:
                prior.execute("INSERT INTO changes VALUES ('already open')")
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT INTO changes VALUES ('new direct')")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM changes").fetchone(), (3,))
        self.assertEqual(plan.committed_schema(self.db)[1], "old")

    def test_backup_drift(self):
        self.prepare()
        original = plan.save_ledger_backup
        def drift(database, path):
            original(database, path)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("DELETE FROM changes")
        with patch.object(plan, "save_ledger_backup", drift), self.assertRaises(RuntimeError):
            self.f.release()
        self.blocked()
        self.assertEqual(plan.committed_schema(self.db)[1], "old")

    def test_missing_route_refuses_before_migration(self):
        self.prepare()
        for route in ("manager-retry", "boot-restore", "old-open-handles", "direct-and-queued",
                      "sender-and-ticks", "slot-pair", "integrations"):
            with self.subTest(route=route):
                self.host.missing = route
                with self.assertRaises(ValueError):
                    self.f.release()
                self.assertFalse(self.f.journal.exists())
                self.assertEqual(plan.committed_schema(self.db)[1], "old")
                self.assertFalse(self.f.events and any(e[0] == "start" for e in self.f.events))

    def test_recheck_before_ddl(self):
        self.prepare()
        original = self.f.slots.writer_fence.verify_backup
        def lose(*args):
            result = original(*args)
            self.host.missing = "manager-retry"
            return result
        with patch.object(self.f.slots.writer_fence, "verify_backup", lose), self.assertRaises(RuntimeError):
            self.f.release()
        self.blocked()
        self.assertEqual(plan.committed_schema(self.db)[1], "old")

    def test_environment_drift(self):
        self.prepare()
        with patch.object(self.host, "serving_environment", return_value={}), self.assertRaises(RuntimeError):
            self.f.release()
        self.blocked()
        self.assertEqual(plan.committed_schema(self.db)[1], "old")

    def test_health_failure_and_restart(self):
        self.prepare()
        with self.assertRaises(RuntimeError):
            self.f.release(smoke=lambda _: False)
        self.blocked()
        self.install()
        self.host.missing = "boot-restore"
        with self.assertRaises(RuntimeError):
            self.f.release()
        self.blocked()
        self.host.missing = None
        self.assertEqual(self.f.release()["status"], "released")

    def test_interruption_after_reopen_before_hold_clear(self):
        self.prepare()
        original = self.f.slots.writer_fence.reconcile_and_open
        def lost(marker):
            self.assertTrue(original(marker))
            self.blocked()
            raise RuntimeError("interrupted before hold removal")
        with patch.object(self.f.slots.writer_fence, "reconcile_and_open", lost), self.assertRaises(RuntimeError):
            self.f.release()
        self.install()
        self.blocked()
        self.assertEqual(self.f.release()["status"], "released")
        with self.gate.writer(self.f.digest):
            pass

    def test_wrong_candidate_pin(self):
        self.prepare()
        def drift(_):
            self.f.slots._release_file(fixture.CANDIDATE_PORT).write_text(self.f.base + "\n")
            return True
        with self.assertRaises(RuntimeError):
            self.f.release(smoke=drift)
        self.blocked()

    def test_operator_health_does_not_start_scheduler_while_closed(self):
        import operator_deploy as operator
        from contextlib import ExitStack
        from unittest.mock import Mock
        f = self.f
        config = dict(slots=f.settings, unit="fixture.service", mount="/fixture",
                      checks_package="fixture", checks_manifest=f.base, suites=[],
                      notification_worker=dict(unit="sender.service", status="fixture", scope_config="fixture"))
        mounted = Mock(return_value=True)
        normal = Mock(return_value=True)
        def receive(*args, slots, bind_health, **options):
            health, _ = bind_health(False)
            self.assertTrue(health(f.base))
            normal.assert_called_once_with(f.base)
            slots.writer_fence.closed = {"closed": "pending"}
            self.assertTrue(health(f.digest))
            mounted.assert_called_once_with(f.digest)
            self.assertEqual(normal.call_count, 1)
        with ExitStack() as stack:
            for name, value in dict(require_operator=None, deployment_layout=f.layout,
                                    ReleaseSlots=f.slots, fixture_verifier=None, mounted_verifier=mounted,
                                    schedule_args=(), checked_worker=normal).items():
                stack.enter_context(patch.object(operator, name, return_value=value))
            stack.enter_context(patch.object(operator, "receive_checked_main", receive))
            operator.run_config(config, None, checked_main="fixture", writer_host=self.host)
