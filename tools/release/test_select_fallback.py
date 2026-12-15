"""Run the standalone selection CLI against disposable operator files."""

from contextlib import closing, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import sqlite3
from unittest import TestCase
from unittest.mock import Mock, patch

import fallback_worker as worker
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
        self.set_up_worker(root)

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
        pid_index = self.args.index("--source") + 5
        self.args[pid_index] = "125"
        self.invoke()
        self.unchanged()
        self.args[pid_index] = "124"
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

    def set_up_worker(self, root):
        directory = root / "independent" / "worker"
        directory.mkdir(parents=True)
        script = directory / "tasks_managed_ready.py"
        script.write_text("# synthetic worker")
        sums = directory / "SHA256SUMS"
        sums.write_text(f"{file_hash(script)}  {script.name}\n")
        digest, commit = file_hash(sums), "d" * 40
        write_json(directory.parent / "active-release.json",
                   dict(manifest=digest, commit=commit, built_at=AT, deployed_at=AT))
        self.worker_receipt = self.results / f"release-main-{commit}.json"
        write_json(self.worker_receipt, dict(commit=commit, candidate=digest, active=digest, status="released",
                                             release_id=self.worker_receipt.stem, at=AT))
        from test_tasks_service import BASE, ORIGIN, SERVER
        from taskboard_server import managed_ready, inbox_batch, ready_backlog_state

        scopes, rows, self.locks = [], [], []
        with closing(sqlite3.connect(self.layout.database)) as db, db:
            db.executemany("INSERT OR REPLACE INTO board_settings VALUES (?, ?)",
                           [("live_url", ORIGIN + BASE), ("raft_server_id", SERVER)])
        for number in range(17):
            recipient = f"fictional-{number}"
            state = root / f"journal-{number}"
            owner = f"owner-{number}"
            with closing(sqlite3.connect(self.layout.database)) as db, db:
                db.execute("INSERT INTO board_principals(server_id, kind, subject, ledger_key) VALUES (?, 'agent', ?, ?)",
                           (SERVER, recipient, owner))
                db.execute("""INSERT INTO agent_delivery_runtime
                              (owner, enrollment_revision, revision, mode, state, observed_at)
                              VALUES (?, 0, ?, 'raft_app', 'running', ?)""",
                           (owner, commit, datetime.now(timezone.utc).isoformat()))
            with closing(sqlite3.connect(state)) as journal, journal:
                journal.execute(managed_ready._SCHEMA)
                journal.execute(inbox_batch._SCHEMA)
                journal.execute(inbox_batch._SCHEMA.replace("inbox_batch", "inbox_recovery_pending", 1))
                journal.execute(ready_backlog_state._SCHEMA)
                journal.execute("""INSERT INTO sender
                    (singleton, ledger, board, server, recipient, owner, app, subscription, through_event)
                    VALUES (1, ?, ?, ?, ?, ?, 'fixture-client', 0, 0)""",
                    (str(self.layout.database), ORIGIN + BASE, SERVER, recipient, owner))
            state.with_suffix(".lock").touch()
            major, minor, inode = worker.lock_key(state)
            self.locks.append(f"{number}: FLOCK ADVISORY WRITE 99 {major:x}:{minor:x}:{inode} 0 EOF")
            scopes.append(dict(recipient=recipient, state=str(state), client="fixture-client", secret="fixture-file"))
            rows.append(dict(recipient=recipient, scope="board", pending=False, status="idle" if number < 15 else "awaiting_idle",
                             observed_at=datetime.now(timezone.utc).isoformat()))
        self.scopes = root / "scopes"
        self.status = root / "status"
        write_json(self.scopes, dict(board_wide=True, server=SERVER, ledger=str(self.layout.database), scopes=scopes))
        self.snapshot = dict(pid=99, commit=commit, manifest=digest, enrolled=17, active=17, scopes=rows)
        write_json(self.status, self.snapshot)
        self.plan = dict(unit="fixture.service", pid=99, start_us=12345, invocation_id="1" * 32,
                         directory=str(directory), manifest=digest, commit=commit, enrolled=17,
                         status=str(self.status), scope_config=str(self.scopes), scope_sha256=file_hash(self.scopes),
                         max_status_seconds=60, max_scope_seconds=90, max_runtime_seconds=60)
        self.plan_path = root / "worker-plan"
        write_json(self.plan_path, self.plan)
        self.args.extend(["--worker-plan", str(self.plan_path)])
        self.props = dict(ActiveState="active", MainPID="99", ExecMainStartTimestampMonotonic="12345",
                          InvocationID="1" * 32, NeedDaemonReload="no",
                          ExecStart=f"{{ argv[]=python operator --notification-worker-pin {directory} {digest} {commit} ; }}")
        self.enterContext(patch.object(worker, "service", return_value=self.props))
        command = [self.case.settings["python"], "-B", script, "run-service", "--config", self.scopes, "--status", self.status]
        self.process = self.enterContext(patch.object(worker, "process", return_value=(
            Path(self.case.settings["python"]).resolve(), [*map(os.fsencode, command), b""])))
        self.enterContext(patch.object(worker, "lock_table", side_effect=lambda: "\n".join(self.locks)))

    def test_accepted_is_healthy_only_with_settled_journals_and_fresh_runtime(self):
        now = datetime.now(timezone.utc)
        rows = self.snapshot["scopes"]
        for row in rows:
            row.update(status="idle", observed_at=(now - timedelta(seconds=30)).isoformat())
        rows[0]["status"] = "accepted"
        self.plan.update(max_status_seconds=5, max_scope_seconds=30, max_runtime_seconds=60)
        write_json(self.plan_path, self.plan)
        write_json(self.status, self.snapshot)
        os.utime(self.status, (now.timestamp() - 5,) * 2)
        with closing(sqlite3.connect(self.layout.database)) as db, db:
            db.execute("UPDATE agent_delivery_runtime SET observed_at = ?", ((now - timedelta(seconds=60)).isoformat(),))
        with patch.object(worker, "datetime", wraps=datetime) as clock:
            clock.now.return_value = now
            self.assertTrue(self.invoke("selected")["observed"]["worker"])

    def test_runtime_must_cover_every_enrolled_owner(self):
        def matches():
            return worker.worker_matches(self.config, self.layout, self.plan)

        for limit in (None, False, 0, -1):
            with patch.dict(self.plan, max_runtime_seconds=limit):
                self.assertFalse(matches())
        with closing(sqlite3.connect(self.layout.database)) as db:
            for change in ("observed_at='2001-01-01T00:00:00Z'", "observed_at='2099-01-01T00:00:00Z'",
                           "state='stopped'", "revision='wrong'", "mode='off'", "enrollment_revision=1"):
                with self.subTest(change=change), db:
                    db.execute(f"UPDATE agent_delivery_runtime SET {change} WHERE owner='owner-16'")
                self.assertFalse(matches())
                with db:
                    db.execute("""UPDATE agent_delivery_runtime SET observed_at=?, state='running', revision=?,
                                  mode='raft_app', enrollment_revision=0 WHERE owner='owner-16'""",
                               (datetime.now(timezone.utc).isoformat(), self.plan["commit"]))
            with db:
                db.execute("INSERT INTO goal_wake_receipts VALUES ('owner-16','fixture',1,'pending',1,0,0,0,'now')")
            self.assertFalse(matches())
            with db:
                db.execute("DELETE FROM goal_wake_receipts")
                db.execute("DELETE FROM agent_delivery_runtime WHERE owner='owner-16'")
            self.invoke()
            self.unchanged()

    def test_duplicate_runtime_blocks_even_if_only_one_row_is_healthy(self):
        # Simulate a damaged copy without the normal owner primary key.
        with closing(sqlite3.connect(self.layout.database)) as db:
            with db:
                db.execute("CREATE TABLE damaged AS SELECT * FROM agent_delivery_runtime")
                db.execute("DROP TABLE agent_delivery_runtime")
                db.execute("ALTER TABLE damaged RENAME TO agent_delivery_runtime")
                duplicate = db.execute("""INSERT INTO agent_delivery_runtime
                    SELECT * FROM agent_delivery_runtime WHERE owner='owner-16'""").lastrowid
            self.assertFalse(worker.worker_matches(self.config, self.layout, self.plan))
            with db:
                db.execute("UPDATE agent_delivery_runtime SET revision='old' WHERE rowid=?", (duplicate,))
            self.invoke()
            self.unchanged()

    def test_unresolved_journal_blocks_even_with_idle_snapshot(self):
        path = json.loads(self.scopes.read_text())["scopes"][0]["state"]
        with closing(sqlite3.connect(path)) as db:
            for table in ("inbox_batch", "inbox_recovery_pending"):
                with db:
                    db.execute(f"""INSERT INTO {table} (singleton,event_key,document,members,ledger_tip,first_attempt)
                                   VALUES (1,'event',X'00','[]',0,0)""")
                self.assertFalse(worker.worker_matches(self.config, self.layout, self.plan))
                with db:
                    db.execute(f"DELETE FROM {table}")
            with db:
                db.execute("INSERT INTO ready_backlog_episodes VALUES ('T',1,1,X'00',0,0)")
            self.assertFalse(worker.worker_matches(self.config, self.layout, self.plan))
            with db:
                db.execute("UPDATE ready_backlog_episodes SET accepted=1")
            self.assertTrue(worker.worker_matches(self.config, self.layout, self.plan))
            with db:
                db.execute("UPDATE sender SET owner='owner-1'")
            self.assertFalse(worker.worker_matches(self.config, self.layout, self.plan))
            with db:
                db.execute("UPDATE sender SET owner='owner-0', attempt_event=4")
            self.invoke()
            self.unchanged()
        Path(path).unlink()
        self.assertIsNone(self.invoke()["observed"]["worker"])
        self.unchanged()
        self.assertFalse(Path(path).exists())

    def test_late_attempt_requires_independent_reconciliation(self):
        original = worker.settled_journal
        first = json.loads(self.scopes.read_text())["scopes"][0]["state"]

        def late_attempt(scope, binding):
            settled = original(scope, binding)
            if scope["state"] == first and self.case.slots.selected() == 4397:
                with closing(sqlite3.connect(first)) as db, db:
                    db.execute("UPDATE sender SET attempt_event=123")
            return settled

        with patch.object(worker, "settled_journal", side_effect=late_attempt):
            self.assertTrue(self.invoke("selected")["observed"]["worker"])
        with closing(sqlite3.connect(first)) as db:
            self.assertEqual(db.execute("SELECT attempt_event FROM sender").fetchone(), (123,))
        self.assertFalse(worker.worker_matches(self.config, self.layout, self.plan))

    def test_new_attempt_after_switch_is_partial(self):
        original = action.switch_current

        def submit(*args):
            original(*args)
            path = json.loads(self.scopes.read_text())["scopes"][0]["state"]
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE sender SET attempt_event=1")

        with patch.object(action, "switch_current", side_effect=submit):
            state = self.invoke("partial")["observed"]
        self.assertIs(state["worker"], False)
        self.assertEqual(state["selector"], 4397)
        self.assertEqual(state["metadata"]["manifest"], self.fallback.name)

    def test_third_pin_unchanged_and_checked_under_both_locks(self):
        observations = []

        def check(*args):
            for lock in (queue_lock(self.records), release_lock(self.layout)):
                with self.assertRaises(ReleaseRejected), lock:
                    self.fail("worker observation outside lock")
            observations.append(self.case.slots.selected())
            return worker.worker_matches(*args)

        with patch.object(action, "worker_matches", side_effect=check):
            result = self.invoke("selected")
        self.assertEqual(observations, [4398, 4397])
        self.assertIs(result["observed"]["worker"], True)
        self.assertNotIn("fictional-", json.dumps(result))
        self.assertEqual(json.loads(self.status.read_text()), self.snapshot)
        self.assertEqual(json.loads(self.plan_path.read_text()), self.plan)

    def test_process_and_status_must_match_independent_pin(self):
        def matches():
            return worker.worker_matches(self.config, self.layout, self.plan)

        self.assertTrue(matches())
        for change in (dict(MainPID="777"), dict(ExecMainStartTimestampMonotonic="12346"),
                       dict(NeedDaemonReload="yes"), dict(InvocationID="2"*32), dict(ActiveState="failed"),
                       dict(ExecStart=self.props["ExecStart"].replace("d"*40, "e"*40))):
            with self.subTest(change=change), patch.dict(self.props, change):
                self.assertFalse(matches())
        for change in (dict(pid=98), dict(commit="a"*40), dict(manifest=self.source.name),
                       dict(active=16), dict(enrolled=16)):
            write_json(self.status, {**self.snapshot, **change})
            self.assertFalse(matches())
        rows = self.snapshot["scopes"]
        write_json(self.status, {**self.snapshot, "scopes": rows[1:]})
        self.assertFalse(matches())
        write_json(self.status, {**self.snapshot, "scopes": [rows[1], *rows[1:]]})
        with self.assertRaises(ValueError):
            matches()
        for change in (dict(recipient="unexpected"), dict(scope="project"), dict(status="state_locked"),
                       dict(observed_at=AT.replace("2026", "2001"))):
            write_json(self.status, {**self.snapshot, "scopes": [{**rows[0], **change}, *rows[1:]]})
            with self.subTest(change=change):
                self.assertFalse(matches())
        write_json(self.status, self.snapshot)
        os.utime(self.status, (1, 1))
        self.assertIsNone(self.invoke()["observed"]["worker"])
        self.unchanged()

    def test_missing_plan_receipt_and_tampered_manifest_refuse_selection(self):
        self.plan_path.unlink()
        self.invoke()
        self.unchanged()
        write_json(self.plan_path, self.plan)
        receipt = json.loads(self.worker_receipt.read_text())
        self.worker_receipt.unlink()
        self.invoke()
        self.unchanged()
        write_json(self.worker_receipt, receipt)
        (Path(self.plan["directory"]) / "tasks_managed_ready.py").write_text("changed")
        self.invoke()
        self.unchanged()

    def test_missing_or_duplicate_lock_and_other_holder(self):
        original = self.locks[0]
        for replacement in ("", self.locks[1], original.replace("WRITE 99", "WRITE 199"),
                            original.replace("FLOCK", "POSIX")):
            self.locks[0] = replacement
            self.assertFalse(worker.worker_matches(self.config, self.layout, self.plan))
        self.locks[0] = original
        config = json.loads(self.scopes.read_text())
        config["scopes"][0]["state"] = config["scopes"][1]["state"]
        write_json(self.scopes, config)
        write_json(self.plan_path, {**self.plan, "scope_sha256": file_hash(self.scopes)})
        self.invoke()
        self.unchanged()

    def test_missing_status_wrong_executable_and_command(self):
        exe, command = self.process.return_value
        for observed in ((self.path, command), (exe, command[:2] + [b"/wrong/script"] + command[3:])):
            self.process.return_value = observed
            self.assertFalse(worker.worker_matches(self.config, self.layout, self.plan))
        self.process.return_value = exe, command
        self.status.unlink()
        self.assertIsNone(self.invoke()["observed"]["worker"])
        self.unchanged()

    def test_stale_worker_blocks_before_switch(self):
        self.props["ExecMainStartTimestampMonotonic"] = "12346"
        self.assertIs(self.invoke()["observed"]["worker"], False)
        self.unchanged()

    def test_post_switch_drift(self):
        original = action.switch_current

        def drift(*args):
            original(*args)
            self.props["ExecMainStartTimestampMonotonic"] = "12346"

        with patch.object(action, "switch_current", side_effect=drift):
            state = self.invoke("partial")["observed"]
        self.assertFalse(state["worker"])
        self.assertEqual(state["selector"], 4397)
        self.assertEqual(state["metadata"]["manifest"], self.fallback.name)

    def test_partial_exit_rechecks_worker_without_restart(self):
        def interrupt(*args):
            self.locks.pop()
            raise OSError("interrupted")

        with patch.object(action, "switch_current", side_effect=interrupt):
            state = self.invoke("partial")["observed"]
        self.assertFalse(state["worker"])
        self.assertEqual(state["selector"], 4397)
        self.assertEqual(state["current"], str(self.source))

    def test_stale_status_during_failed_publication_keeps_independent_readback(self):
        def interrupt(*args):
            os.utime(self.status, (1, 1))
            raise OSError("publication failed")

        with patch.object(action, "save_running_release", side_effect=interrupt):
            result = self.invoke("partial")
        state = result["observed"]
        self.assertEqual(result["stage"], "metadata")
        self.assertEqual(state["selector"], 4397)
        self.assertEqual(state["current"], str(self.fallback))
        self.assertEqual(state["metadata"]["manifest"], self.source.name)
        self.assertIsNone(state["worker"])
        self.assertTrue(state["health"] and state["revision"])

    def test_waiting_for_another_process_lock_is_not_ownership(self):
        held = self.locks[0]
        self.locks[0] = held.replace("WRITE 99", "WRITE 199")
        self.locks.append(held.replace(": FLOCK", ": -> FLOCK"))
        self.assertIs(self.invoke()["observed"]["worker"], False)
        self.unchanged()

    def test_overriding_worker_arguments_block_selection(self):
        exe, command = self.process.return_value
        extra = [b"--config", b"/private/override", b"--status", b"/private/alternate"]
        self.process.return_value = exe, command[:-1] + extra + [b""]
        result = self.invoke()
        self.assertIs(result["observed"]["worker"], False)
        self.assertNotIn("/private/override", json.dumps(result))
        self.unchanged()

    def test_only_the_configured_slot_credential_suffix_is_allowed(self):
        exe, command = self.process.return_value
        suffix = [b"--slot-credential", b"fixture-client", b"9"]
        python = self.case.settings["python"]
        for extra in ([b""], [b"--shared-stats"], [b"--status", b"other"], suffix):
            self.process.return_value = exe, command[:-1] + extra + [b""]
            self.assertFalse(worker.identity_matches(self.plan, python, set()))
        scopes = json.loads(self.scopes.read_text())
        scopes["scopes"][0]["secret"] = None
        write_json(self.scopes, scopes)
        write_json(self.plan_path, {**self.plan, "scope_sha256": file_hash(self.scopes)})
        for extra in ([], suffix[:-1], suffix * 2, suffix + [b"--config", b"other"],
                      [suffix[0], b"other", b"9"], *[suffix[:-1] + [fd] for fd in (b"2", b"03", b"2147483648", b"x")]):
            self.process.return_value = exe, command[:-1] + extra + [b""]
            self.assertFalse(worker.identity_matches(self.plan, python, {"fixture-client"}))
        self.process.return_value = exe, command[:-1] + suffix + [b""]
        result = self.invoke("selected")
        self.assertNotIn("fixture-client", json.dumps(result))

    def test_worker_override_during_failed_publication_reports_partial(self):
        def interrupt(*args):
            exe, command = self.process.return_value
            self.process.return_value = exe, command[:-1] + [b"--status", b"private-override", b""]
            raise OSError("publication failed")

        with patch.object(action, "save_running_release", side_effect=interrupt):
            result = self.invoke("partial")
        self.assertNotIn("private-override", json.dumps(result))
        state = result["observed"]
        self.assertIs(state["worker"], False)
        self.assertEqual(state["selector"], 4397)
        self.assertEqual(state["current"], str(self.fallback))
        self.assertEqual(state["metadata"]["manifest"], self.source.name)
        self.assertTrue(state["health"] and state["revision"])
