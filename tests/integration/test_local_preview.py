"""Local preview serves a private, point-in-time SQLite backup."""

from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from signal_ledger import add_ticket, fixture_ledger
import tasks_profiles
import tasks_service


class LocalPreviewTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "ledger #1.sqlite3"
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()
        self.enterContext(patch("tempfile.tempdir", str(self.scratch)))

    def preview(self):
        app = tasks_service.create_app(self.path, public_url="http://127.0.0.1", local_readonly=True)
        self.addCleanup(app.extensions["local_preview"].cleanup)
        return app

    def seed(self, historical=True):
        writer = fixture_ledger(self, self.path, historical=historical)
        add_ticket(writer, "Preview", "Avery", "Original")
        return writer

    def test_mixed_and_versioned_ledgers_keep_rows_and_schema(self):
        for historical in (True, False):
            for mode in ("delete", "wal"):
                with self.subTest(historical=historical, mode=mode):
                    self.path = self.root / f"board #{historical}-{mode}.db"
                    db = self.seed(historical)
                    db.execute(tasks_profiles.SCHEMA)
                    db.execute(tasks_service.NOTIFICATION_PREFERENCES)
                    db.commit()
                    self.assertEqual(db.execute("PRAGMA journal_mode=" + mode).fetchone()[0], mode)
                    before = list(db.iterdump())
                    db.close()
                    original = self.path.read_bytes()
                    app = self.preview()
                    self.assertEqual(app.test_client().get("/api/v1/tasks/1").json["task"]["note"], "Original")
                    app.extensions["local_preview"].cleanup()
                    self.assertEqual(self.path.read_bytes(), original)
                    with closing(sqlite3.connect(self.path)) as source:
                        self.assertEqual(list(source.iterdump()), before)
                    self.assertEqual(list(self.scratch.iterdir()), [])

    def test_service_preview_does_not_recreate_missing_rollouts(self):
        writer = self.seed(historical=False)
        writer.execute("DROP TABLE ticket_rollouts")
        writer.commit()
        with self.assertRaisesRegex(ValueError, "ticket_rollouts"):
            self.preview()
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_service_preview_without_revision_still_rejects_missing_rollouts(self):
        writer = self.seed(historical=False)
        writer.execute("PRAGMA foreign_keys=OFF")
        for table in ("taskboard_schema_revision", "attention_requests", "ticket_rollouts"):
            writer.execute(f"DROP TABLE {table}")
        writer.commit()
        with self.assertRaisesRegex(ValueError, "ticket_rollouts"):
            self.preview()
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_partial_restore_with_rollout_history_is_not_a_cli_seed(self):
        writer = self.seed(historical=False)
        writer.execute("UPDATE events SET context = ?", ('{"audit":{"action":"set-rollout-status"}}',))
        writer.commit()
        writer.execute("PRAGMA foreign_keys=OFF")
        for table in ("ticket_rollouts", "taskboard_schema_revision", "agent_api_usage", "watched_fyi_receipts",
                      "watched_fyi_preferences", "attention_wait_links", "attention_requests"):
            writer.execute(f"DROP TABLE {table}")
        writer.commit()
        original = list(writer.iterdump())
        for attempt in (self.preview, lambda: tasks_service.prepare(self.path, None, None)):
            with self.assertRaisesRegex(ValueError, "ticket_rollouts"):
                attempt()
            self.assertEqual(list(writer.iterdump()), original)
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_committed_wal_visible_and_concurrent_commit_excluded(self):
        writer = self.seed()
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("UPDATE events SET note='Committed'")
        writer.execute("CREATE TABLE padding AS SELECT zeroblob(1048576) AS data")
        writer.commit()
        self.assertGreater(Path(f"{self.path}-wal").stat().st_size, 0)
        original = self.path.read_bytes()
        steps = []

        class Reader(sqlite3.Connection):
            def backup(self, target, *, pages, progress):
                def interleave(status, left, total):
                    if not steps and left:
                        writer.execute("UPDATE events SET note='Later'")
                        writer.commit()
                        steps.append(left)
                    progress(status, left, total)

                super().backup(target, pages=pages, progress=interleave)

        def open_reader(path, *, write_existing):
            self.assertFalse(write_existing)
            return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, factory=Reader)

        with patch.object(tasks_service.tasks_storage, "open_sqlite", open_reader):
            app = self.preview()
        self.assertTrue(steps)
        self.assertEqual(app.test_client().get("/api/v1/tasks/1").json["task"]["note"], "Committed")
        self.assertEqual(writer.execute("SELECT note FROM events").fetchone()[0], "Later")
        self.assertEqual(self.path.read_bytes(), original)

    def test_skeletal_profile_refused_and_cleaned(self):
        writer = self.seed()
        writer.execute("CREATE TABLE board_principals (ledger_key TEXT UNIQUE)")
        writer.execute(tasks_service.NOTIFICATION_PREFERENCES)
        writer.commit()
        before = list(writer.iterdump())
        with self.assertRaisesRegex(ValueError, "profile"):
            self.preview()
        self.assertEqual(list(writer.iterdump()), before)
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_invalid_input_never_prepared(self):
        with patch.object(tasks_service, "prepare") as prepare:
            with self.assertRaises(ValueError):
                self.preview()
            self.assertFalse(self.path.exists())
            for content in (b"", b"not a ledger"):
                self.path.write_bytes(content)
                with self.assertRaises((ValueError, sqlite3.DatabaseError)):
                    self.preview()
                self.assertEqual(self.path.read_bytes(), content)
            prepare.assert_not_called()
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_interrupted_preparation_cleans_private_copy(self):
        self.seed()
        original = self.path.read_bytes()
        with patch.object(tasks_service, "prepare", side_effect=KeyboardInterrupt) as prepare:
            with self.assertRaises(KeyboardInterrupt):
                self.preview()
        self.assertTrue(prepare.call_args.args[0].is_relative_to(self.scratch))
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_two_previews_have_independent_lifetimes(self):
        writer = self.seed()
        first = self.preview()
        writer.execute("UPDATE events SET note='Next'")
        writer.commit()
        second = self.preview()
        self.assertEqual(first.test_client().get("/api/v1/tasks/1").json["task"]["note"], "Original")
        first.extensions["local_preview"].cleanup()
        self.assertEqual(second.test_client().get("/api/v1/tasks/1").json["task"]["note"], "Next")
        second.extensions["local_preview"].cleanup()
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_cli_intake_preparation_and_preview_are_separate(self):
        from uuid import UUID
        from taskboard_server.migrations import source_storage

        writer = self.seed()
        tasks_service.bind_owner(self.path, str(UUID(int=17)), "agent", str(UUID(int=40)), "Avery")
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("UPDATE events SET note='Committed CLI note'")
        writer.commit()
        self.assertGreater(Path(f"{self.path}-wal").stat().st_size, 0)
        before = list(writer.iterdump())
        self.assertFalse(tasks_service.tasks_storage.has_table(writer, "intake_errors"))
        app = self.preview()
        self.assertEqual(app.test_client().get("/api/v1/tasks/1").json["task"]["note"], "Committed CLI note")
        with closing(sqlite3.connect(Path(app.extensions["local_preview"].name) / "preview.sqlite3")) as copy:
            self.assertEqual(copy.execute("SELECT count(*) FROM intake_errors").fetchone()[0], 0)
        app.extensions["local_preview"].cleanup()
        self.assertEqual(list(writer.iterdump()), before)

        install = source_storage.install_intake

        def interrupted(connection):
            install(connection)
            raise RuntimeError("after intake")

        with patch.object(source_storage, "install_intake", interrupted), self.assertRaisesRegex(RuntimeError, "after intake"):
            tasks_service.prepare(self.path, None, None)
        self.assertEqual(list(writer.iterdump()), before)
        writer.close()
        tasks_service.prepare(self.path, None, None, require_initial=True)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM intake_errors").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT note FROM events").fetchone()[0], "Committed CLI note")

    def test_plain_cli_can_install_intake_without_config(self):
        self.seed().close()
        tasks_service.prepare(self.path, None, None, require_initial=True)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM intake_errors").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT note FROM events").fetchone()[0], "Original")

    def test_release_watch_history_prevents_empty_intake_repair(self):
        from argparse import Namespace
        from importlib import import_module
        from sqlalchemy import create_engine, URL
        from taskboard_server import migrate
        import tasks_core
        from tasks_storage_import import import_snapshot

        writer = self.seed()
        tasks_core.save_task(writer, Namespace(
            command="link-source", id=1, by="Avery", kind="github", key="Example/Tasks#1",
            target="https://github.com/Example/Tasks/issues/1",
        ), [])
        writer.close()
        release = import_module("taskboard_server.migrations.versions.0020_release_watches")
        engine = create_engine(URL.create("sqlite", database=str(self.path)))
        with engine.begin() as connection, patch.object(release.op, "get_bind", return_value=connection):
            release.upgrade()
            connection.exec_driver_sql("""
                INSERT INTO github_release_watches (task_id, source_id, condition, action, generation)
                SELECT 1, 1, 'deployed', 'notify', min(id) FROM events
            """)
        engine.dispose()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
            before = list(db.iterdump())
        original = self.path.read_bytes()

        def unchanged():
            self.assertEqual(self.path.read_bytes(), original)
            with closing(sqlite3.connect(self.path)) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "delete")
                self.assertEqual(list(db.iterdump()), before)

        with patch.object(tasks_service, "prepare_ledger", wraps=tasks_service.prepare_ledger) as prepare:
            with patch.object(migrate, "prepare_connection", wraps=migrate.prepare_connection) as lock:
                with self.assertRaisesRegex(ValueError, "Missing intake_errors"):
                    tasks_service.prepare(self.path, None, None)
                lock.assert_not_called()
                unchanged()
                # Bypass the preflight to exercise the independent locked check.
                with patch.object(migrate, "enable_sqlite_wal"), self.assertRaisesRegex(ValueError, "Missing intake_errors"):
                    tasks_service.prepare(self.path, None, None)
                lock.assert_called_once()
            prepare.assert_not_called()
            unchanged()
        with patch("tasks_storage_import.prepare_postgres") as destination:
            with self.assertRaises(ValueError):
                import_snapshot(self.path, "unused")
            destination.assert_not_called()
        unchanged()

    def test_field_history_blocks_seed_before_wal_and_under_lock(self):
        from taskboard_server import migrate

        for conflict in ("settings", "log"):
            with self.subTest(conflict=conflict):
                self.path = self.root / f"{conflict}.db"
                writer = self.seed()
                if conflict == "settings":
                    writer.execute("INSERT INTO board_settings VALUES ('ticket-fields:T', '[]')")
                else:
                    writer.execute("UPDATE events SET action='log', context=?",
                                   ('{"audit":{"action":"set-ticket-field"}}',))
                writer.commit()
                writer.execute("PRAGMA journal_mode=DELETE")
                writer.close()
                before = self.path.read_bytes()
                with patch.object(migrate, "prepare_connection", wraps=migrate.prepare_connection) as lock:
                    with self.assertRaisesRegex(ValueError, "Missing ticket_field_receipts"):
                        tasks_service.prepare(self.path, None, None)
                    lock.assert_not_called()
                    with patch.object(migrate, "enable_sqlite_wal"), self.assertRaisesRegex(
                        ValueError, "Missing ticket_field_receipts"
                    ):
                        tasks_service.prepare(self.path, None, None)
                    lock.assert_called_once()
                self.assertEqual(self.path.read_bytes(), before)
                with self.assertRaisesRegex(ValueError, "Missing ticket_field_receipts"):
                    self.preview()
                self.assertEqual(self.path.read_bytes(), before)

    def test_field_installation_rolls_back_after_parent_creation(self):
        from taskboard_server.migrations import field_receipts

        writer = self.seed()
        before = list(writer.iterdump())
        install = field_receipts.install

        def interrupt(connection):
            install(connection)
            connection.exec_driver_sql("SELECT id FROM events LIMIT 1")
            connection.exec_driver_sql("SELECT prefix FROM projects LIMIT 1")
            raise RuntimeError("after field DDL")

        with patch.object(field_receipts, "install", interrupt), self.assertRaisesRegex(RuntimeError, "after field DDL"):
            tasks_service.prepare(self.path, None, None)
        self.assertEqual(list(writer.iterdump()), before)
        self.preview()
        self.assertEqual(list(writer.iterdump()), before)

    def test_edit_evidence_blocks_seed_before_wal_and_under_lock(self):
        import tasks_audit
        from taskboard_server import migrate

        writer = self.seed()
        writer.execute(tasks_audit.SCHEMA)
        writer.execute("""INSERT INTO audit_events(scope,actor,operation,record_type,record_id,at)
                          VALUES ('private','Avery','edit-fyi','attention_request','1','2030-01-01T00:00:00Z')""")
        writer.commit()
        writer.execute("PRAGMA journal_mode=DELETE")
        writer.close()
        before = self.path.read_bytes()
        with patch.object(migrate, "prepare_connection", wraps=migrate.prepare_connection) as lock:
            with self.assertRaisesRegex(ValueError, "Missing attention_fyi_revisions"):
                tasks_service.prepare(self.path, None, None)
            lock.assert_not_called()
            with patch.object(migrate, "enable_sqlite_wal"), self.assertRaisesRegex(
                ValueError, "Missing attention_fyi_revisions"
            ):
                tasks_service.prepare(self.path, None, None)
            lock.assert_called_once()
        self.assertEqual(self.path.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, "Missing attention_fyi_revisions"):
            self.preview()
        self.assertEqual(self.path.read_bytes(), before)

    def test_fyi_installation_rolls_back_after_parent_creation(self):
        from taskboard_server.migrations import fyi_history

        writer = self.seed()
        before = list(writer.iterdump())
        install = fyi_history.install

        def interrupt(connection):
            connection.exec_driver_sql("SELECT id FROM attention_requests LIMIT 1")
            install(connection)
            raise RuntimeError("after history DDL")

        with patch.object(fyi_history, "install", interrupt), self.assertRaisesRegex(RuntimeError, "after history DDL"):
            tasks_service.prepare(self.path, None, None)
        self.assertEqual(list(writer.iterdump()), before)
        self.preview()
        self.assertEqual(list(writer.iterdump()), before)

    def test_orphan_fyi_snapshot_blocks_explicit_check_and_import(self):
        from taskboard_server import migrate
        from tasks_storage_import import import_snapshot

        tasks_service.prepare(self.path, None, None)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute("""INSERT INTO attention_fyi_revisions(request_id,revision,reason,links,superseded_at)
                          VALUES (17,0,'Previous','[]','2031-03-21T10:00:00Z')""")
        engine = migrate.sqlite_engine(self.path)
        self.addCleanup(engine.dispose)
        with self.assertRaisesRegex(ValueError, "Invalid attention_fyi_revisions"):
            migrate.migrate(engine)
        with patch("tasks_storage_import.prepare_postgres") as destination:
            with self.assertRaises(ValueError):
                import_snapshot(self.path, "unused")
            destination.assert_not_called()
