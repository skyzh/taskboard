"""Run the standalone selection CLI against disposable operator files."""

from contextlib import closing, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import sqlite3
from unittest import TestCase
from unittest.mock import Mock, patch

import select_fallback as action
from local_queue import queue_lock
from release_compatibility import SCHEMA
from release_plan import ReleaseRejected, file_hash, release_lock, write_json
from tasks_release_info import release_info
from test_release_plan import release_board
import test_release_slots as fixture


AT = "2026-12-15T00:00:00+00:00"


class FallbackTest(TestCase):
    def setUp(self):
        case = fixture.ReleaseSlotsTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.case = case
        self.layout = case.layout
        root = self.layout.current.parent
        self.records = root / "hosted-deployments"
        self.records.mkdir()
        self.results = root / "results"
        self.results.mkdir()
        self.config = dict(operator_uid=os.getuid(), ci_state=str(root), queue=str(root),
                           ledger=str(self.layout.database), releases=str(self.layout.releases),
                           backups=str(self.layout.backups), current=str(self.layout.current), lock=str(self.layout.lock),
                           mount="https://example.invalid/tasks", slots=case.settings)
        self.path = root / "config"
        self.args = ["--config", str(self.path)]
        base = "0" * 64
        for name, letter, port, pid in (("fallback", "a", 4397, 123), ("source", "b", 4398, 124)):
            commit = letter * 40
            directory = root / name
            case.make_artifact(directory, name)
            (directory / "tools").mkdir()
            tools = Path(__file__).resolve().parents[1]
            with (directory / "SHA256SUMS").open("a") as manifest:
                for script in ("checkout.py", "migrate_database.py"):
                    path = directory / "tools" / script
                    shutil.copyfile(tools / script, path)
                    manifest.write(f"{file_hash(path)}  tools/{script}\n")
                for component in ("client", "server"):
                    package = Path("packages") / component / "src"
                    for source in sorted((tools.parent / package).rglob("*.py")):
                        relative = source.relative_to(tools.parent)
                        path = directory / relative
                        path.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(source, path)
                        manifest.write(f"{file_hash(path)}  {relative}\n")
            digest = file_hash(directory / "SHA256SUMS")
            release = self.layout.releases / digest
            directory.rename(release)
            setattr(self, name, release)
            unit = case.units[port]
            case.processes[unit] = release
            case.slots._record_release(port, release)
            self.args.extend(["--" + name, commit, digest, str(port), unit, str(pid)])
            evidence = {"build": dict(commit=commit, candidate=digest, built_at=AT),
                        "compatibility": dict(schema=SCHEMA, status="pass", candidate=digest, base=base)}
            outcome = dict(commit=commit, candidate=digest, base=base, active=digest,
                           status="released", release_id="release-main-" + commit, at=AT)
            write_json(self.records / f"{commit}.json", evidence)
            write_json(self.results / f"release-main-{commit}.json", outcome)
            base = digest
        case.slots.select(4398)
        action.switch_current(self.layout.current, self.source)
        action.save_running_release(self.layout, evidence, outcome)
        self.enterContext(patch.object(action, "ReleaseSlots", return_value=case.slots))
        self.enterContext(patch.object(action, "HTTPConnection", side_effect=self.connection))
        self.enterContext(patch.object(action, "routed", side_effect=self.route))
        self.layout.database.unlink()
        self.board, _ = release_board(self, self.layout.database)
        self.failure = None

    def connection(self, host, port, timeout):
        connection = Mock()
        response = connection.getresponse.return_value
        response.status = 503 if self.case.unhealthy_slot == port else 200
        response.read.return_value = json.dumps({"status": "ok", "revision": "d" * 64})
        return connection

    def route(self, mount, endpoint):
        active = self.case.processes[self.case.units[self.case.slots.selected()]]
        if active == self.fallback and self.failure == endpoint:
            raise OSError("synthetic mount failure")
        if endpoint == "/api/v1/release":
            return release_info(active)
        if endpoint == "/api/v1/revision":
            return {"revision": "c" * 64}
        return {"status": "ok"}

    def invoke(self, status="failed"):
        write_json(self.path, self.config)
        with redirect_stdout(StringIO()) as output:
            code = action.main(self.args)
        result = json.loads(output.getvalue())
        self.assertEqual(result["status"], status, result)
        self.assertEqual(code, int(status != "selected"))
        return result

    def unchanged(self):
        self.assertEqual(self.case.slots.selected(), 4398)
        self.assertEqual(self.layout.current.resolve(), self.source)
        self.assertEqual(release_info(self.source)["commit"], "b" * 40)

    def test_retains_signed_watch_and_write_during_selection(self):
        board = self.board
        from tasks_extensions import configuration
        app = board.app(portal_reader=True, project_extensions=configuration(
            '{"T":{"github-events":{"repository":"example/board"}}}'))
        owner, _ = board.login(app, "Avery")

        def add(title):
            board.action(owner, "create-task", {"title": title, "step": "Read."})

        add("Before")
        board.action(owner, "link-reference", {"id": "T-1", "url": "https://github.com/example/board/pull/1",
                                              "label": "Watch", "release_condition": "eligible",
                                              "release_action": "notify"})
        with closing(board.connect()) as db:
            def rows():
                return [tuple(row) for row in db.execute("SELECT * FROM github_release_watches")]
            watches = rows()
            self.assertEqual(len(watches), 1)

            def switch(path, target):
                add("During")
                original(path, target)

            original = action.switch_current
            with patch.object(action, "switch_current", side_effect=switch):
                state = self.invoke("selected")["observed"]
            self.assertEqual(state["release"]["commit"], "a" * 40)
            self.assertEqual(state["metadata"]["manifest"], self.fallback.name)
            self.assertEqual(rows(), watches)
            self.assertEqual(db.execute("SELECT title FROM tasks WHERE id=2").fetchone()[0], "During")
            self.assertEqual(db.execute("SELECT version_num FROM taskboard_schema_revision").fetchone()[0],
                             "0020_release_watches")
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.invoke()
        self.assertEqual(self.case.slots.selected(), 4397)

    def test_locks_pending_activation_and_held_writer(self):
        for lock in (queue_lock(self.records), release_lock(self.layout)):
            with lock:
                self.invoke("refused")
                self.unchanged()
        journal = self.results / ("release-main-" + "d" * 40 + ".activation")
        write_json(journal, {})
        self.invoke()
        self.unchanged()
        journal.unlink()
        db = self.enterContext(closing(sqlite3.connect(self.layout.database)))
        db.execute("BEGIN IMMEDIATE")
        self.assertEqual(self.invoke()["stage"], "writer")
        self.unchanged()

    def test_stale_source_stopped_or_unhealthy_standby_and_wrong_pin(self):
        self.args[-1] = "125"
        self.invoke()
        self.unchanged()
        self.args[-1] = "124"
        unit = self.case.units[4397]
        self.case.processes.pop(unit)
        self.invoke()
        self.unchanged()
        self.case.processes[unit] = self.fallback
        self.case.unhealthy_slot = 4397
        self.invoke()
        self.unchanged()
        self.case.unhealthy_slot = None
        self.case.slots._record_release(4397, self.source)
        self.invoke()
        self.unchanged()

    def test_rejects_reporting_and_wrong_schema(self):
        self.config["release_observations"] = True
        self.invoke()
        self.unchanged()
        self.config.pop("release_observations")
        with closing(sqlite3.connect(self.layout.database)) as db, db:
            db.execute("UPDATE taskboard_schema_revision SET version_num='0019_attention_wait_links'")
        self.invoke()
        self.unchanged()

    def test_each_hosted_matrix_must_pass_for_its_candidate_and_base(self):
        for letter in ("a", "b"):
            path = self.records / (letter * 40 + ".json")
            evidence = json.loads(path.read_text())
            for change in (None, {"status": "failed"}, {"candidate": "f" * 64}, {"base": "e" * 64}):
                with self.subTest(slot=letter, change=change):
                    record = {"build": evidence["build"]}
                    if change is not None:
                        record["compatibility"] = {**evidence["compatibility"], **change}
                    write_json(path, record)
                    self.assertEqual(self.invoke()["stage"], "receipts_and_ledger")
                    self.unchanged()
            write_json(path, evidence)

    def test_release_checks_ignore_the_callers_pythonpath(self):
        root = self.path.parent
        (root / "sitecustomize.py").write_text("raise SystemExit('unexpected caller path')\n")
        with patch.dict(os.environ, PYTHONPATH=str(root)):
            self.invoke("selected")

    def test_stale_receipt_and_wrong_unit(self):
        self.args[6] = "wrong.service"
        self.invoke()
        self.unchanged()
        self.args[6] = self.case.units[4397]
        path = self.records / ("a" * 40 + ".json")
        write_json(path, {"build": {"commit": "b" * 40}})
        self.invoke()
        self.unchanged()

    def test_rejects_modified_file(self):
        (self.fallback / "tasks").write_text("changed")
        self.assertEqual(self.invoke()["error"], "ReleaseRejected")
        self.unchanged()

    def test_pointer_and_metadata_failures_show_distinct_partial_state(self):
        for step, current in (("switch_current", self.source), ("save_running_release", self.fallback)):
            self.case.slots.select(4398)
            with patch.object(action, step, side_effect=OSError):
                state = self.invoke("partial")["observed"]
            self.assertEqual(state["selector"], 4397)
            self.assertEqual(state["current"], str(current))
            self.assertEqual(state["metadata"]["manifest"], self.source.name)
            self.assertIsNone(state["release"]["commit"])
            self.assertTrue(state["revision"] and state["health"])

    def test_final_health_failure_still_reads_identity_and_both_pids(self):
        self.failure = "/healthz"
        state = self.invoke("partial")["observed"]
        self.assertEqual(state["selector"], 4397)
        self.assertIsNone(state["health"])
        self.assertEqual(state["release"]["commit"], "a" * 40)
        self.assertTrue(state["revision"])
        self.assertEqual([state["slots"][str(p)]["pid"] for p in (4397, 4398)], [123, 124])

    def test_only_configured_ports_receive_probes(self):
        self.args[5] = "12345"
        with patch.object(action, "HTTPConnection") as probe:
            self.invoke("refused")
            probe.assert_not_called()
        self.unchanged()

    def test_publication_holds_both_locks_and_stale_routed_release_is_partial(self):
        original = action.save_running_release

        def publish(*args):
            for lock in (queue_lock(self.records), release_lock(self.layout)):
                with self.assertRaises(ReleaseRejected), lock:
                    self.fail("publication without lock")
            original(*args)

        self.failure = "/api/v1/release"
        with patch.object(action, "save_running_release", side_effect=publish):
            result = self.invoke("partial")
        self.assertEqual(result["stage"], "verify")
        self.assertIsNone(result["observed"]["release"])
        self.assertTrue(result["observed"]["health"])

    def test_worker_must_match_before_and_after_without_restart(self):
        root = self.path.parent
        self.config["notification_worker"] = dict(unit="worker.service", status=str(root / "status"),
                                                  scope_config=str(root / "scopes"))
        scopes = [{"project": "T", "recipient": "demo", "status": "idle"}]
        write_json(root / "scopes", dict(scopes=scopes))
        write_json(root / "status", dict(pid=99, commit="b"*40, manifest=self.source.name,
                                         scopes=scopes, enrolled=1, active=1))
        with patch.object(action, "worker_matches", return_value=False):
            self.invoke()
            self.unchanged()
        original = action.subprocess.run

        def run(command, **kwargs):
            if command[0] == "systemctl":
                self.assertEqual(command[2], "show")
                return Mock(stdout="99")
            return original(command, **kwargs)

        with patch.object(action.subprocess, "run", side_effect=run):
            state = self.invoke("partial")["observed"]
            self.assertFalse(state["worker"])
            self.assertEqual(state["selector"], 4397)
