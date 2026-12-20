"""Exercise local watcher reports on disposable ledgers."""

from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch

from taskboard_server.migrations import watcher_health as storage
from tasks_storage import SCHEMA_REVISION_TABLE, postgres_ddl, write
import test_tasks_service as fixture


class WatcherHealthStorageTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.app = self.start()

    def start(self, **options):
        self.board.provider = fixture.FixtureRaft()
        return self.board.app(portal_reader=True, **options)

    def change(self, *statements):
        with closing(self.board.connect()) as db, write(db):
            for statement in statements:
                db.execute(statement)

    def previous(self):
        from taskboard_server.migrate import AGENT_API_USAGE

        self.change("DROP TABLE stalled_cue_acknowledgments",
                    "DROP TABLE watched_fyi_receipts", "DROP TABLE watched_fyi_preferences",
                    "DROP INDEX events_task_current",
                    f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = '{AGENT_API_USAGE}'")

    def test_preserve_stale_and_fresh_reports(self):
        board = self.board
        avery, owner = board.login(self.app, "Avery")
        blake, other = board.login(self.app, "Blake")
        sam, _ = board.login(self.app, "Sam")
        for client in (avery, blake):
            board.action(client, "create-task", dict(title="Fixture", step="Check report."))
        action = "report-watcher-health"
        running = dict(state="running", stalled="true", goals="false")
        board.action(sam, action, running, status=403)
        start, later = "2026-11-27T07:00:00Z", "2026-11-27T07:25:00Z"
        with patch("tasks_core.timestamp", return_value=start):
            board.action(avery, action, running)
            board.action(blake, action, running)
        with patch("tasks_core.timestamp", return_value=later):
            board.action(blake, action, dict(state="exited", stalled="false", goals="true", revision="b" * 40))
            rows = board.call(avery, "/api/v1/reports/watchers").json["items"]
            self.assertEqual([row["watcher"]["stale"] for row in rows], [True, False])
        self.previous()
        for mode in ("upgrade", "upgrade", "check"):
            self.start(schema_operation=mode)
            with closing(board.connect()) as db:
                self.assertCountEqual([tuple(row) for row in db.execute("SELECT * FROM watcher_health")], [
                    ("T", owner, None, "running", 1, 0, start),
                    ("T", other, "b" * 40, "exited", 0, 1, later),
                ])

    def test_missing_table_boundary_rollback_and_first_start(self):
        from taskboard_server.migrate import RECURRING_REVIEW_TICKETS

        _, owner = self.board.login(self.app, "Avery")
        self.change("DROP TABLE watcher_health")
        with self.assertRaisesRegex(ValueError, "Missing watcher_health"):
            self.start()
        self.previous()
        if not self.postgres_dsn:
            with closing(sqlite3.connect(self.board.database)) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
            before = self.board.database.read_bytes()
        with self.assertRaisesRegex(ValueError, "Missing watcher_health"):
            self.start(schema_operation="upgrade")
        if not self.postgres_dsn:
            self.assertTrue(before == self.board.database.read_bytes())
        self.change("DROP TABLE cue_pauses", "DROP TABLE agent_api_usage",
                    f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = '{RECURRING_REVIEW_TICKETS}'")
        install = storage.install

        def interrupt(connection):
            install(connection)
            raise RuntimeError("after health")

        with patch.object(storage, "install", interrupt), self.assertRaisesRegex(RuntimeError, "after health"):
            self.start(schema_operation="upgrade")
        if not self.postgres_dsn:
            with closing(sqlite3.connect(self.board.database)) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
        with patch.object(storage, "install", wraps=install) as retry:
            self.start()
            retry.assert_called_once()
        self.start(schema_operation="check")
        if not self.postgres_dsn:
            with closing(sqlite3.connect(self.board.database)) as reader, closing(sqlite3.connect(self.board.database, timeout=1)) as writer:
                self.assertEqual(reader.execute("PRAGMA journal_mode").fetchone(), ("wal",))
                reader.execute("BEGIN")
                self.assertEqual(reader.execute("SELECT count(*) FROM watcher_health").fetchone(), (0,))
                with writer:
                    writer.execute("INSERT INTO watcher_health VALUES ('T', ?, NULL, 'running', 0, 1, '2026-02-01T00:00:00Z')",
                                   (owner,))
                self.assertEqual(reader.execute("SELECT count(*) FROM watcher_health").fetchone(), (0,))
                reader.rollback()
                self.assertEqual(reader.execute("SELECT count(*) FROM watcher_health").fetchone(), (1,))

    def test_ambiguous_unstamped_server_cannot_recreate_health(self):
        self.change("DROP TABLE watcher_health", f"DROP TABLE {SCHEMA_REVISION_TABLE}")
        with self.assertRaisesRegex(ValueError, "Missing watcher_health"):
            self.start(schema_operation="upgrade")

    def test_reject_malformed_revision_and_time(self):
        client, _ = self.board.login(self.app, "Avery")
        self.board.action(client, "create-task", dict(title="Sample", step="Inspect."))
        self.board.action(client, "report-watcher-health", dict(state="running", stalled="false", goals="true"))
        for damage in ("revision='invalid'", "revision=NULL, reported_at='invalid'"):
            self.change("UPDATE watcher_health SET " + damage)
            with self.assertRaisesRegex(ValueError, "Invalid watcher_health"):
                self.start(schema_operation="upgrade")

    def test_reject_weak_layouts(self):
        ddl = postgres_ddl(storage.SCHEMA) if self.postgres_dsn else storage.SCHEMA
        for clause, replacement in (
            ("PRIMARY KEY (project, owner)", "PRIMARY KEY (owner, project)"),
            (" REFERENCES projects (prefix)", ""), (" REFERENCES board_principals (ledger_key)", ""),
            ("revision TEXT", "revision TEXT NOT NULL"), (" CHECK (state IN ('running', 'exited'))", ""),
            (" CHECK (stalled IN (0, 1))", ""), (" CHECK (goals IN (0, 1))", ""),
        ):
            with self.subTest(clause=clause):
                self.change("DROP TABLE watcher_health", ddl.replace(clause, replacement))
                with self.assertRaisesRegex(ValueError, "Invalid watcher_health"):
                    self.start(schema_operation="upgrade")


class ClosedWatcherTest(unittest.TestCase):
    def test_invalid_observations_leave_closed_database_unchanged(self):
        board = fixture.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        client, _ = board.login(board.app(), "Avery")
        board.action(client, "create-task", dict(title="Sample", step="Inspect."))
        board.action(client, "report-watcher-health", dict(state="running", stalled="true", goals="false"))
        with closing(sqlite3.connect(board.database)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
        snapshot = board.database.read_bytes()
        for damage in ("project='MISSING'", "owner='missing'", "revision='deadbeef'", "state='idle'",
                       "reported_at='2026-02-29T00:00:00Z'", "goals=-1", "stalled=2"):
            with self.subTest(damage=damage):
                board.database.write_bytes(snapshot)
                with closing(sqlite3.connect(board.database)) as db, db:
                    db.execute("PRAGMA foreign_keys=OFF")
                    db.execute("PRAGMA ignore_check_constraints=ON")
                    db.execute("UPDATE watcher_health SET " + damage)
                before = board.database.read_bytes()
                for mode in ("auto", "check", "check-upgrade", "upgrade"):
                    board.provider = fixture.FixtureRaft()
                    with self.assertRaisesRegex(ValueError, "watcher_health"):
                        board.app(**({} if mode == "auto" else {"schema_operation": mode}))
                    self.assertTrue(before == board.database.read_bytes())
