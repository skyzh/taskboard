"""Exercise watcher storage on disposable ledgers without delivering cues."""

from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch

from taskboard_server.migrations import cue_storage as storage
from tasks_storage import SCHEMA_REVISION_TABLE, postgres_ddl, write
from tasks_storage_import import import_snapshot
import test_tasks_service as fixture


class CueStorageTest(fixture.BackendTestCase):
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

    def test_older_event_and_reassigned_owner_survive(self):
        client, owner = self.board.login(self.app, "Avery")
        other, successor = self.board.login(self.app, "Blake")
        action = self.board.action
        now = "2030-04-01T19:00:00Z"
        expiry = "2030-04-01T19:10:00Z"
        with patch("tasks_core.timestamp", return_value=now):
            action(client, "create-task", dict(title="Fixture", step="Inspect pause."))
            action(client, "advance-task", dict(id="T-1", transition="start", note="Inspect."))
            with closing(self.board.connect()) as db:
                event = db.execute("SELECT MAX(id) FROM events WHERE task_id=1").fetchone()[0]
            pause = dict(id="T-1", kind="stalled", minutes="10", reason="Café — check later.")
            ack = dict(id="T-1", event=str(event))
            action(other, "set-cue-pause", pause, status=403)
            action(client, "set-cue-pause", pause)
            action(client, "acknowledge-stalled-cue", ack)
            mine = action(client, "my-cue-pauses")
            self.assertEqual(mine["items"][0]["until"], expiry)
            self.assertEqual(mine["acknowledged_stalled"], {"T-1": event})
            with patch("tasks_ring1.visible", return_value=False):
                hidden = action(client, "my-cue-pauses")
                self.assertEqual((hidden["items"], hidden["acknowledged_stalled"]), ([], {}))
        with patch("tasks_core.timestamp", return_value=expiry):
            action(client, "acknowledge-stalled-cue", ack)
            self.assertEqual(action(client, "my-cue-pauses")["items"], [])
        action(client, "advance-task", dict(id="T-1", transition="done", note="Newer event."))
        with closing(self.board.connect()) as db, write(db):
            self.assertGreater(db.execute("SELECT MAX(id) FROM events WHERE task_id=1").fetchone()[0], event)
            db.execute("UPDATE tasks SET dri=? WHERE id=1", (successor,))
        with patch("tasks_core.timestamp", return_value=now):
            for viewer in (client, other):
                hidden = action(viewer, "my-cue-pauses")
                self.assertEqual((hidden["items"], hidden["acknowledged_stalled"]), ([], {}))
        for mode in ("upgrade", "upgrade", "check"):
            self.start(schema_operation=mode)
        with closing(self.board.connect()) as db:
            self.assertEqual(tuple(db.execute("SELECT * FROM cue_pauses").fetchone()),
                             (1, owner, "stalled", pause["reason"], expiry))
            self.assertEqual(tuple(db.execute("SELECT * FROM stalled_cue_acknowledgments").fetchone()),
                             (1, owner, event, now))

    def test_refuse_cross_ticket_acknowledgment_even_with_valid_foreign_keys(self):
        client, _ = self.board.login(self.app, "Avery")
        for title in ("First", "Second"):
            self.board.action(client, "create-task", dict(title=title, step="Inspect."))
        self.change("""INSERT INTO stalled_cue_acknowledgments
                       SELECT 1, 'former', MIN(id), '2026-01-01T00:00:00Z' FROM events WHERE task_id=2""")
        for mode in ("check", "check-upgrade", "upgrade"):
            with self.assertRaisesRegex(ValueError, "Invalid stalled_cue_acknowledgments"):
                self.start(schema_operation=mode)

    def test_history_boundaries_and_rollback(self):
        from taskboard_server.migrate import AGENT_API_USAGE, RECURRING_REVIEW_TICKETS, WATCHED_FYI

        self.change("DROP TABLE stalled_cue_acknowledgments", "DROP INDEX events_task_current",
                    f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = '{WATCHED_FYI}'")
        with self.assertRaisesRegex(ValueError, "Missing stalled_cue_acknowledgments"):
            self.start(schema_operation="upgrade")
        self.change("DROP TABLE watched_fyi_receipts", "DROP TABLE watched_fyi_preferences",
                    f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = '{AGENT_API_USAGE}'")
        self.start(schema_operation="upgrade")
        self.change("DROP TABLE cue_pauses")
        with self.assertRaisesRegex(ValueError, "Missing cue_pauses"):
            self.start()
        self.change("DROP TABLE stalled_cue_acknowledgments", "DROP INDEX events_task_current",
                    "DROP TABLE watched_fyi_receipts", "DROP TABLE watched_fyi_preferences",
                    f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = '{AGENT_API_USAGE}'")
        with self.assertRaisesRegex(ValueError, "Missing cue_pauses"):
            self.start(schema_operation="upgrade")
        self.change("DROP TABLE agent_api_usage",
                    f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = '{RECURRING_REVIEW_TICKETS}'")

        def interrupt(connection, missing):
            install(connection, missing)
            raise RuntimeError("interrupted")

        install = storage.install
        with patch.object(storage, "install", interrupt), self.assertRaisesRegex(RuntimeError, "interrupted"):
            self.start(schema_operation="upgrade")
        with patch.object(storage, "install", wraps=install) as retry:
            self.start(schema_operation="upgrade")
            self.assertEqual(retry.call_args.args[1], list(storage.TABLES))
        self.start(schema_operation="check")

    def test_reject_weak_layouts(self):
        for name, ddl in storage.TABLES.items():
            if self.postgres_dsn:
                ddl = postgres_ddl(ddl)
            for clause in (" REFERENCES tasks (id)", "PRIMARY KEY (task_id, owner",
                           " CHECK (kind IN ('stalled', 'goal'))", " REFERENCES events (id)"):
                if clause not in ddl:
                    continue
                with self.subTest(name=name, clause=clause):
                    replacement = "PRIMARY KEY (owner, task_id" if clause.startswith("PRIMARY") else ""
                    self.change(f"DROP TABLE {name}", ddl.replace(clause, replacement))
                    with self.assertRaisesRegex(ValueError, f"Invalid {name}"):
                        self.start(schema_operation="upgrade")
            self.change(f"DROP TABLE {name}", ddl)


class CueSnapshotTest(unittest.TestCase):
    def test_supported_upgrade_allows_commit_with_an_active_reader(self):
        from taskboard_server.migrate import AGENT_API_USAGE

        board = fixture.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        client, _ = board.login(board.app(), "Avery")
        board.action(client, "create-task", dict(title="Fixture", step="Check the journal."))
        with closing(sqlite3.connect(board.database)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
            db.executescript(f"""
                INSERT INTO cue_pauses VALUES (1, 'former', 'goal', 'Expired', '2024-01-01T00:00:00Z');
                DROP TABLE stalled_cue_acknowledgments;
                DROP INDEX events_task_current;
                DROP TABLE watched_fyi_receipts;
                DROP TABLE watched_fyi_preferences;
                UPDATE {SCHEMA_REVISION_TABLE} SET version_num = '{AGENT_API_USAGE}';
            """)
        board.provider = fixture.FixtureRaft()
        board.app()
        with closing(sqlite3.connect(board.database)) as reader, closing(sqlite3.connect(board.database, timeout=1)) as writer:
            reader.execute("BEGIN")
            self.assertEqual(reader.execute("SELECT reason FROM cue_pauses").fetchone(), ("Expired",))
            with writer:
                writer.execute("UPDATE cue_pauses SET reason='Updated'")
            self.assertEqual(reader.execute("SELECT reason FROM cue_pauses").fetchone(), ("Expired",))
            reader.rollback()
            self.assertEqual(reader.execute("SELECT reason FROM cue_pauses").fetchone(), ("Updated",))
            self.assertEqual(reader.execute("PRAGMA journal_mode").fetchone(), ("wal",))

    def test_no_wal_or_destination_for_damaged_storage(self):
        board = fixture.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        client, _ = board.login(board.app(), "Avery")
        for title in ("First", "Second"):
            board.action(client, "create-task", dict(title=title, step="Inspect."))
        with closing(sqlite3.connect(board.database)) as db:
            db.execute("PRAGMA journal_mode=DELETE")
            snapshot = board.database.read_bytes()
        for damage in (
            "DROP TABLE cue_pauses",
            "DROP TABLE stalled_cue_acknowledgments",
            "DROP TABLE cue_pauses; DROP TABLE stalled_cue_acknowledgments",
            "INSERT INTO cue_pauses VALUES (1,'old','goal','reason','2026-02-29T00:00:00Z')",
            "PRAGMA ignore_check_constraints=ON; INSERT INTO cue_pauses VALUES (1,'old','other','r','2026-01-01T00:00:00Z')",
            "INSERT INTO stalled_cue_acknowledgments SELECT 1,'old',MIN(id),'2026-01-01T00:00:00Z' FROM events WHERE task_id=2",
            "INSERT INTO stalled_cue_acknowledgments SELECT 1,'old',MIN(id),'bad' FROM events WHERE task_id=1",
        ):
            with self.subTest(damage=damage):
                board.database.write_bytes(snapshot)
                with closing(sqlite3.connect(board.database)) as db:
                    db.executescript(damage)
                original = board.database.read_bytes()
                for mode in ("auto", "upgrade", "check", "check-upgrade"):
                    board.provider = fixture.FixtureRaft()
                    with self.assertRaisesRegex(ValueError, "cue_pauses|stalled_cue_acknowledgments"):
                        board.app(**({} if mode == "auto" else {"schema_operation": mode}))
                    self.assertTrue(board.database.read_bytes() == original)
                with patch("tasks_storage_import.prepare_postgres") as prepare:
                    with self.assertRaisesRegex(ValueError, "cue_pauses|stalled_cue_acknowledgments"):
                        import_snapshot(board.database, "unused")
                    prepare.assert_not_called()
                self.assertTrue(board.database.read_bytes() == original)
