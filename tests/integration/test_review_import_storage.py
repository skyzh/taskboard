"""Preserve verified imports without revealing histories that cannot be resolved."""

from contextlib import closing
import json
import sqlite3
from unittest.mock import patch

from taskboard_server.migrate import AGENT_API_USAGE, RECURRING_REVIEW_TICKETS, WATCHED_FYI
from taskboard_server.migrations import review_imports
import tasks_core as ledger
import tasks_ring1 as ring1
from tasks_storage import SCHEMA_REVISION_TABLE, has_table, write
from tasks_storage_import import import_snapshot
from test_tasks_goal_outcomes import replay_recurring_review_import
import test_tasks_service as fixture


def seed(board, app):
    with board.operator_args() as args:
        return replay_recurring_review_import(board, board, app, board.connect, args)


class ReviewImportTest(fixture.BackendTestCase):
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

    def refused(self):
        for mode in ({}, {"schema_operation": "check"}, {"schema_operation": "check-upgrade"},
                     {"schema_operation": "upgrade"}):
            with patch("taskboard_server.migrate.bootstrap_writer") as writer, self.assertRaisesRegex(
                ValueError, "goal_recurring_review_imports"
            ):
                self.start(**mode)
            writer.assert_not_called()
        if not self.postgres_dsn:
            with closing(sqlite3.connect(self.board.database)) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone(), ("delete",))
            before = self.board.database.read_bytes()
            with patch("tasks_storage_import.prepare_postgres") as prepare, self.assertRaisesRegex(
                ValueError, "goal_recurring_review_imports"
            ):
                import_snapshot(self.board.database, "unused")
            prepare.assert_not_called()
            with self.assertRaisesRegex(ValueError, "goal_recurring_review_imports"):
                self.start(schema_operation="upgrade")
            self.assertTrue(before == self.board.database.read_bytes())

    def test_open_readers_hide_unverified_history_before_pagination(self):
        paths, source, event, native, imported, owner, peer, _ = seed(self.board, self.app)
        public = self.app.test_client()

        def hidden():
            for client in (public, owner, peer):
                for path in paths:
                    self.assertEqual(self.board.call(client, path, query_string={"limit": 1}).json,
                                     {"items": [native], "next_cursor": None})
                    self.assertEqual(self.board.call(client, path, query_string={"event_id": event}).json,
                                     {"items": [], "next_cursor": None})

        hidden()  # The source moved to another project.
        self.change(f"UPDATE tasks SET project_prefix='T', project_number={source} WHERE id={source}")
        self.assertEqual(self.board.call(public, paths[0]).json["items"], [imported, native])
        with closing(self.board.connect()) as db, write(db):
            row = db.execute("SELECT actor, context FROM events WHERE id = ?", (event,)).fetchone()
            ledger.record(db, source, "park", row["actor"], "parked", "Competing receipt.",
                          None, [], json.loads(row["context"]), at="2030-04-02T00:16:00Z")
        hidden()
        self.refused()
        self.change("DELETE FROM events WHERE note='Competing receipt.'")
        self.change(f"UPDATE events SET backfill=TRUE WHERE id={event}")
        hidden()
        self.refused()
        self.change(f"UPDATE events SET backfill=FALSE WHERE id={event}")
        self.change("INSERT INTO goal_outcome_runs (goal_id, key, action, completed_event_id) "
                    f"VALUES ('G-2', 'duplicate', 'review', {event})")
        hidden()
        self.refused()
        self.change("DELETE FROM goal_outcome_runs WHERE key='duplicate'",
                    "UPDATE goal_recurring_review_imports SET goal_id='G-2'")
        hidden()
        self.refused()
        self.change("DELETE FROM goal_recurring_review_imports")
        hidden()
        self.refused()
        self.change("DROP TABLE goal_recurring_review_imports")
        hidden()
        self.change(f"UPDATE tasks SET project_prefix='LAB', project_number=2 WHERE id={source}")
        hidden()
        self.refused()

    def test_review_issuance_window_and_exact_imported_run(self):
        paths, source, event, native, imported, owner, peer, _ = seed(self.board, self.app)
        self.change(f"UPDATE tasks SET project_prefix='T', project_number={source} WHERE id={source}")
        public = self.app.test_client()
        ready = f"UPDATE events SET at=? WHERE id=(SELECT ready_event_id FROM recurring_review_runs WHERE completed_event_id={event})"
        run = f"UPDATE goal_outcome_runs SET missed_at=? WHERE completed_event_id={event}"

        def set_times(issued, missed=None):
            with closing(self.board.connect()) as db, write(db):
                db.execute(ready, (issued,))
                db.execute(run, (missed,))

        # A completion after the deadline is valid. The issuance bounds are inclusive.
        for issued in ("2030-04-01T20:00:00+00:00", "2030-04-02T00:15:00.000Z"):
            set_times(issued)
            self.assertEqual(self.board.call(public, paths[0]).json["items"], [imported, native])
            self.start(schema_operation="check")
        for issued, missed in (
            ("2030-04-02T00:15:00.000001Z", None),
            ("2030-04-01T19:59:59.999999Z", None),
            ("2030-04-01T20:00:00Z", "2030-04-02T00:16:00Z"),
        ):
            with self.subTest(issued=issued, missed=missed):
                set_times(issued, missed)
                for client in (public, owner, peer):
                    for path in paths:
                        self.assertEqual(self.board.call(client, path, query_string={"limit": 1}).json,
                                         {"items": [native], "next_cursor": None})
                        self.assertEqual(self.board.call(client, path, query_string={"event_id": event}).json,
                                         {"items": [], "next_cursor": None})
                self.refused()

    def test_valid_moved_source_survives_upgrades_and_membership_stays_required(self):
        paths, source, _, native, imported, _, _, member = seed(self.board, self.app)
        for mode in ("check", "check-upgrade", "upgrade", "upgrade"):
            self.start(schema_operation=mode)
            app = self.start()
            self.assertEqual(self.board.call(app.test_client(), paths[0]).json["items"], [native])
        with closing(self.board.connect()) as db, write(db):
            db.execute(f"UPDATE tasks SET project_prefix='T', project_number={source} WHERE id={source}")
            ring1.mark_private(db, "T", [member])
        app = self.start()
        owner, _ = self.board.login(app, "Avery")
        peer, _ = self.board.login(app, "Blake")
        self.assertEqual(self.board.call(owner, paths[0]).json["items"], [imported, native])
        for client in (app.test_client(), peer):
            self.board.call(client, paths[0], status=404)

    def test_only_proven_earlier_layout_can_install_missing_table(self):
        self.start(schema_operation="upgrade")
        self.change("DROP TABLE goal_recurring_review_imports")
        self.refused()
        self.change("DROP INDEX events_task_current", f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num='{WATCHED_FYI}'")
        self.refused()
        self.change("DROP TABLE watched_fyi_receipts", "DROP TABLE watched_fyi_preferences",
                    f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num='{RECURRING_REVIEW_TICKETS}'")
        self.refused()
        self.change(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num='{AGENT_API_USAGE}'")
        install = review_imports.install

        def fail(connection):
            install(connection)
            raise RuntimeError("after mapping")

        with patch.object(review_imports, "install", fail), self.assertRaisesRegex(RuntimeError, "after mapping"):
            self.start(schema_operation="upgrade")
        with closing(self.board.connect()) as db:
            self.assertFalse(has_table(db, "goal_recurring_review_imports"))
            self.assertEqual(db.execute(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").fetchone()[0], AGENT_API_USAGE)
        self.start(schema_operation="upgrade")
        self.start(schema_operation="check")

    def test_weak_mapping_is_not_an_empty_table(self):
        self.change("DROP TABLE goal_recurring_review_imports", review_imports.SCHEMA.replace("PRIMARY KEY", ""))
        self.refused()
