"""Shared Ready and merge outboxes serialize competing workers and survive restart."""

from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
import subprocess
import sys
from threading import Barrier

from tools.checkout import ROOT
import test_tasks_service as fixture
from signal_ledger import fixture_ledger, transition
from taskboard_server import merge_signal, ready_signal
from tasks_storage import write


URL = "https://example.test/tasks"


class SignalFixture(fixture.BackendTestCase):
    """Replay legacy file commands on SQLite and the board outbox on PostgreSQL."""

    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.folder = self.board.scratch
        self.operator = self.enterContext(self.board.operator_args())
        if self.postgres_dsn:
            from tasks_service import prepare_postgres

            prepare_postgres(self.board.postgres_dsn, None, None, initial_project=("T", "Taskboard"))
            self.db = self.enterContext(closing(self.board.connect()))
        else:
            self.db = fixture_ledger(self, self.board.database)

    def storage_args(self, outbox):
        return [*self.operator, "--shared-outbox"] if self.postgres_dsn else [*self.operator, "--state", str(outbox)]

    def ledger_snapshot(self):
        if not self.postgres_dsn:
            return self.board.database.read_bytes()
        # The shared outbox writes its own tables. The underlying work and event history must stay intact.
        return ([tuple(row) for row in self.db.execute("SELECT * FROM tasks ORDER BY id")],
                [tuple(row) for row in self.db.execute("SELECT * FROM events ORDER BY id")])


class SharedSignalTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.owner = self.board.login(self.board.app(), "Avery")[1]

    def call(self, module, command, event=None, receipt="private", publish=False, url=URL):
        args = Namespace(command=command, owner=self.owner, board_url=url, record_project_log=publish,
                         event_id=event, receipt=receipt)
        with closing(self.board.connect()) as db:
            result = module.execute_shared(db, args)
            self.assertFalse(db.in_transaction)
            return result

    def race(self, function):
        gate = Barrier(2)

        def run(index):
            gate.wait(timeout=10)
            try:
                return function(index)
            except ValueError as error:
                if "different delivery receipt" not in str(error):
                    raise
                return None

        with ThreadPoolExecutor(max_workers=2) as workers:
            return list(workers.map(run, range(2)))

    def seed(self, merge=False):
        for number in (1, 2):
            self.board.seed_ticket(f"Change {number}", dri=self.owner, step="Verify.")
            if merge:
                with closing(self.board.connect()) as db:
                    for action in ("submit", "review", "merged"):
                        detail = {"schema": "taskboard-merge/v1", "action": action,
                                  "candidate": "a" * 40, "target": "main"}
                        if action == "merged":
                            detail["squash"] = "b" * 40
                        transition(db, "log", number, "Fixture.", by="Casey" if action == "review" else self.owner,
                                   details=json.dumps(detail))

    def verify(self, module):
        first, second = self.call(module, "pending")["pending"]
        event = first["event_id"]
        self.assertLess(event, second["event_id"])
        with self.assertRaisesRegex(ValueError, "scope differs"):
            self.call(module, "pending", url=URL + "-other")
        results = self.race(lambda i: self.call(module, "ack", event, f"private-{i}"))
        self.assertCountEqual(results, [None, {"acknowledged_event": event}])
        winner = "private-0" if results[0] else "private-1"
        result = self.call(module, "ack", event, winner, publish=True)
        self.assertEqual(result["project_log"]["status"], "synced")
        with self.assertRaisesRegex(ValueError, "another event"):
            self.call(module, "ack", second["event_id"], winner)
        self.assertEqual(self.call(module, "pending")["pending"], [second])
        observation = self.call(module, "export-log", event)
        self.assertEqual(set(observation["observations"]), {"send_confirmed"})
        self.assertNotIn(winner, json.dumps(observation))

    def test_ready(self):
        self.call(ready_signal, "init")
        self.seed()
        scans = self.race(lambda i: self.call(ready_signal, "scan")["queued"])
        self.assertCountEqual(list(map(len, scans)), [0, 2])
        self.verify(ready_signal)

    def test_merge(self):
        self.call(merge_signal, "init")
        self.seed(merge=True)
        self.verify(merge_signal)

    def test_import(self):
        self.seed(merge=True)
        with closing(self.board.connect()) as db, write(db):
            for module in (ready_signal, merge_signal):
                with closing(sqlite3.connect(":memory:")) as source:
                    source.row_factory = sqlite3.Row
                    for statement in module.SCHEMA:
                        source.execute(statement)
                    options = dict(ledger_path="original", board_url=URL)
                    if module is ready_signal:
                        row = db.execute("SELECT id, at FROM events WHERE task_id = 1 AND state = 'ready' ORDER BY id LIMIT 1").fetchone()
                        source.execute("INSERT INTO scope VALUES (1, 'original', ?, ?, ?)", (self.owner, URL, row[0]))
                        source.execute("INSERT INTO signals VALUES (?, 1, ?, 'sent', ?)", (*row, row[1]))
                        options["owner"] = self.owner
                    else:
                        row = merge_signal.merged_rows(db, 0).fetchone()
                        source.execute("INSERT INTO scope VALUES (1, 'original', ?, 0)", (URL,))
                        source.execute("INSERT INTO deliveries VALUES (1, ?, ?, ?, 'sent', ?)",
                                       (row["squash"], row["event_id"], self.owner, row["merged_at"]))
                    source.execute("PRAGMA query_only=ON")
                    self.assertEqual(module.import_outbox(db, source, **options), 1)
                    with self.assertRaisesRegex(ValueError, "already initialized"):
                        module.import_outbox(db, source, **options)
        self.assertEqual(self.call(ready_signal, "pending")["pending"], [])
        self.assertEqual([notice["task_id"] for notice in self.call(merge_signal, "pending")["pending"]], ["T-2"])

    def test_operator_can_reopen_the_board_without_a_state_file(self):
        with self.board.operator_args() as operator:
            for kind in ("ready", "merge"):
                command = [sys.executable, "-B", str(ROOT / f"tasks_{kind}_signal.py"), *operator,
                           "--shared-outbox", "--board-url", URL]
                if kind == "ready":
                    command.extend(["--owner", self.owner])
                for action in ("init", "pending"):
                    result = subprocess.run([*command, action], cwd=self.board.scratch, text=True,
                                            capture_output=True, timeout=15)
                    self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["pending"], [])
