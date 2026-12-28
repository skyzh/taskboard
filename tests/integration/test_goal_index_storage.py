"""Verify ledger indexes on both ledger engines and before snapshot preparation."""

from contextlib import closing
import sqlite3
from unittest.mock import patch

from taskboard_server import migrate
from tasks_projects import resolve
import tasks_ring1 as ring1
from tasks_storage import write
from tasks_storage_import import import_snapshot
from test_review_import_storage import seed
import test_tasks_service as fixture


EXTENSION = "extension_notifications_recipient"
PROJECT = "goal_outcomes_project"
COMPLETION = "goal_outcome_runs_completion"
NOTICE = "notification_log_recipient"
WAKE = "wake_log_recipient"
READY_MATCH = "inbox_wake_members_ready_match"
GOAL_MATCH = "inbox_wake_members_goal_match"
HISTORY = "inbox_wake_members_recipient_history"
RECEIPT = "inbox_wake_members_receipt"
STAGE = "knowledge_stage_source"
RECURRING = "knowledge_recurring_stage_source"
MAINTENANCE = "knowledge_maintenance_dri"
ALIAS = "task_project_aliases_task"
FIFO = "project_resource_queue_fifo"
GOAL_WATCH = "goal_watches_watcher"
PROVIDER = "provider_collection_active"
EXPIRY = "reports_presence_expiry"
SCOPE = "reports_presence_project"
PUBLICATION = "knowledge_publication_order"
INDEXES = (
    EXTENSION,
    PUBLICATION, EXPIRY, SCOPE, PROVIDER, GOAL_WATCH, PROJECT, COMPLETION, NOTICE, WAKE, STAGE, RECURRING,
    MAINTENANCE, ALIAS, FIFO, RECEIPT, HISTORY, READY_MATCH, GOAL_MATCH,
)


class GoalIndexTest(fixture.BackendTestCase):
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

    def definitions(self):
        if self.postgres_dsn:
            query = "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname=current_schema() AND indexname"
        else:
            query = "SELECT name, sql FROM sqlite_schema WHERE type='index' AND name"
        with closing(self.board.connect()) as db:
            placeholders = ", ".join("?" for _ in INDEXES)
            return {row[0]: row[1] for row in db.execute(f"{query} IN ({placeholders})", INDEXES)}

    def test_fresh_and_repaired_indexes_keep_populated_history(self):
        expected = self.definitions()
        self.assertTrue(expected[PROJECT].endswith("(project, goal_id)"))
        self.assertIn("(completed_event_id) WHERE completed_event_id IS NOT NULL",
                      expected[COMPLETION].replace("WHERE (completed_event_id IS NOT NULL)", "WHERE completed_event_id IS NOT NULL"))
        paths, source, _, native, imported, _, _, member = seed(self.board, self.app)
        self.change(f"UPDATE tasks SET project_prefix='T', project_number={source} WHERE id={source}")
        for names in ((PROJECT,), (COMPLETION,), (PROJECT, COMPLETION)):
            self.change(*(f"DROP INDEX {name}" for name in names))
            with self.assertRaisesRegex(ValueError, f"Missing {names[0]}"):
                self.start(schema_operation="check")
            self.start(schema_operation="check-upgrade")
            self.assertFalse(set(names) & self.definitions().keys())
            for mode in ("upgrade", "upgrade", "check"):
                self.start(schema_operation=mode)
                self.assertEqual(self.definitions(), expected)
        app = self.start()
        self.assertEqual(self.board.call(app.test_client(), paths[0]).json["items"], [imported, native])
        with closing(self.board.connect()) as db, write(db):
            ring1.mark_private(db, "T", [member])
        app = self.start()
        owner, _ = self.board.login(app, "Avery")
        peer, _ = self.board.login(app, "Blake")
        self.assertEqual(self.board.call(owner, paths[1]).json["items"], [imported, native])
        for client in (app.test_client(), peer):
            self.board.call(client, paths[1], status=404)

    def test_adopt_released_completion_definition_without_replacing_it(self):
        self.change(f"DROP INDEX {COMPLETION}", f"""CREATE INDEX IF NOT EXISTS {COMPLETION}
            ON goal_outcome_runs (completed_event_id)
            WHERE completed_event_id IS NOT NULL""")
        before = self.definitions()
        with patch.object(migrate, "install_ledger_indexes") as install:
            self.start(schema_operation="check")
            self.start(schema_operation="upgrade")
            install.assert_not_called()
        self.assertEqual(self.definitions(), before)

    def test_extension_recipient_lookup(self):
        self.check_upgrade((EXTENSION,), "(recipient, event_id)")
        self.check_unique_conflict(EXTENSION, "extension_notifications (recipient, event_id)")

    def test_recipient_indexes_are_preserved_or_installed_only_on_upgrade(self):
        self.check_upgrade((NOTICE, WAKE), "(recipient, source_event_id DESC)")

    def test_ready_and_goal_matching_indexes(self):
        self.check_upgrade((READY_MATCH,), "(recipient, source_event_id, cue_kind)")
        self.check_upgrade((GOAL_MATCH,), "(recipient, task_id, cue_key)")

    def test_recipient_history_lookup(self):
        keys = "(recipient, project, observed_at, id)"
        self.check_upgrade((HISTORY,), keys)
        self.check_unique_conflict(HISTORY, f"inbox_wake_members {keys}")

    def test_receipt_lookup_accepts_released_sql_and_repairs_absence(self):
        self.change(f"DROP INDEX {RECEIPT}", f"""CREATE INDEX IF NOT EXISTS {RECEIPT}
       ON inbox_wake_members (receipt_ref, recipient, source_event_id)""")
        with patch.object(migrate, "install_ledger_indexes") as install:
            self.start(schema_operation="upgrade")
            install.assert_not_called()
        self.change(f"DROP INDEX {RECEIPT}")
        with self.assertRaisesRegex(ValueError, RECEIPT):
            self.start(schema_startup="validate-only")
        self.assertNotIn(RECEIPT, self.definitions())
        self.start()
        self.check_upgrade((RECEIPT,), "(receipt_ref, recipient, source_event_id)")
        self.check_unique_conflict(RECEIPT, "inbox_wake_members (receipt_ref, recipient, source_event_id)")

    def test_knowledge_source_indexes_are_preserved_or_installed_only_on_upgrade(self):
        self.check_upgrade((STAGE, RECURRING), "(source_id)")

    def test_maintenance_index_is_preserved_or_installed_only_on_upgrade(self):
        self.check_upgrade((MAINTENANCE,), "(dri, task_id)")

    def test_project_alias_index_is_preserved_or_installed_only_on_upgrade(self):
        self.check_upgrade((ALIAS,), "(task_id)")

    def test_resource_queue_index_is_preserved_or_installed_only_on_upgrade(self):
        self.check_upgrade((FIFO,), "(project, resource_key, state, id)")

    def test_incomplete_goal_watches_stop_before_wal_writer_or_import(self):
        board = self.board
        owner, _ = board.login(self.app, "Avery")
        ticket = board.action(owner, "save-goal", {"kind": "standing", "summary": "Sample Goal"})["ticket"]
        with closing(board.connect()) as db, write(db):
            db.execute("INSERT INTO goal_watches VALUES (?, 'reader', 7, 'summary_and_inbox', 13, 0)",
                       (resolve(db, ticket),))
            db.execute("ALTER TABLE goal_watches DROP COLUMN summary_enabled")
        if not self.postgres_dsn:
            with closing(sqlite3.connect(board.database)) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
            before = board.database.read_bytes()
            with patch("tasks_storage_import.prepare_postgres") as prepare:
                with self.assertRaisesRegex(ValueError, "goal_watches.*summary_enabled"):
                    import_snapshot(board.database, "unused")
                prepare.assert_not_called()
        for options in ({}, {"schema_operation": "upgrade"}):
            with patch.object(migrate, "bootstrap_writer") as writer:
                with self.assertRaisesRegex(ValueError, "goal_watches.*summary_enabled"):
                    self.start(**options)
                writer.assert_not_called()
        if not self.postgres_dsn:
            self.assertTrue(before == board.database.read_bytes())

    def test_goal_watch_index_is_preserved_or_installed_only_on_upgrade(self):
        self.check_upgrade((GOAL_WATCH,), "(watcher, task_id)")

    def test_provider_index_is_preserved_or_installed_only_on_upgrade(self):
        self.check_upgrade((PROVIDER,), "(project, provider, state, deadline)")

    def test_presence_indexes_are_preserved_or_installed_only_on_upgrade(self):
        self.check_upgrade((EXPIRY,), "(expires_at)")
        self.check_upgrade((SCOPE,), "(project, expires_at, viewer)")

    def test_presence_indexes_allow_same_second_viewers_and_tabs(self):
        self.change(f"DROP INDEX {SCOPE}")
        self.check_unique_conflict(EXPIRY, "reports_presence (expires_at)")
        self.change(f"DROP INDEX {EXPIRY}", f"CREATE INDEX {SCOPE} ON reports_presence (project, expires_at, viewer)")
        self.check_unique_conflict(SCOPE, "reports_presence (project, expires_at, viewer)")

    def test_publication_index_is_preserved_or_installed_only_on_upgrade(self):
        self.check_upgrade((PUBLICATION,), "(active, published_at, public_id)")

    def test_publication_index_rejects_unique_prefix_and_full_key(self):
        self.check_unique_conflict(PUBLICATION, "knowledge_publications (active, published_at)")
        self.check_unique_conflict(PUBLICATION, "knowledge_publications (active, published_at, public_id)")

    def check_upgrade(self, names, keys):
        expected = self.definitions()
        for name in names:
            self.assertTrue(expected[name].endswith(keys))
        with patch.object(migrate, "install_ledger_indexes") as install:
            self.start(schema_operation="upgrade")
            install.assert_not_called()
        cases = [(name,) for name in names]
        if len(names) > 1:
            cases.append(names)
        for missing in cases:
            self.change(*(f"DROP INDEX {name}" for name in missing))
            with self.assertRaisesRegex(ValueError, f"Missing {missing[0]}"):
                self.start(schema_operation="check")
            self.start(schema_operation="check-upgrade")
            self.assertEqual(set(self.definitions()), set(INDEXES) - set(missing))
            engine = (migrate.postgres_engine(self.board.postgres_dsn) if self.postgres_dsn
                      else migrate.sqlite_engine(self.board.database))
            try:
                migrate.migrate(engine, apply=True)
            finally:
                engine.dispose()
            self.start(schema_operation="check")
            self.assertEqual(self.definitions(), expected)

    def test_failed_install_rolls_back_all_indexes(self):
        self.change(*(f"DROP INDEX {name}" for name in INDEXES))
        install = migrate.install_ledger_indexes

        def fail(connection, statements):
            install(connection, statements)
            self.assertEqual(migrate.missing_ledger_indexes(connection), [])
            raise RuntimeError("after index installation")

        with patch.object(migrate, "install_ledger_indexes", fail), self.assertRaisesRegex(RuntimeError, "after index"):
            self.start(schema_operation="upgrade")
        self.assertEqual(self.definitions(), {})
        self.start()
        self.assertEqual(set(self.definitions()), set(INDEXES))

    def test_conflicts_stop_before_writer_wal_or_destination(self):
        self.change(*(f"DROP INDEX {name}" for name in INDEXES))
        for name, definition in (
            (EXTENSION, "extension_notifications (event_id, recipient)"),
            (EXTENSION, "extension_notifications (recipient, event_id) WHERE event_id > 0"),
            (EXTENSION, "events (id)"),
            (PUBLICATION, "knowledge_publications (published_at, active, public_id)"),
            (PUBLICATION, "knowledge_publication_files (publication_id)"),
            (EXPIRY, "reports_presence (expires_at DESC)"),
            (SCOPE, "reports_presence (project, viewer, expires_at)"),
            (PROVIDER, "provider_collection_attempts (provider, project, state, deadline)"),
            (PROVIDER, "provider_collection_cursors (project, provider)"),
            (GOAL_WATCH, "goal_watches (task_id, watcher)"),
            (GOAL_WATCH, "task_watches (watcher, task_id)"),
            (FIFO, "project_resource_queue (project, state, resource_key, id)"),
            (FIFO, "project_resource_queue (project, resource_key, state, id DESC)"),
            (FIFO, "project_resource_queue (project, resource_key, state, id) WHERE state = 'waiting'"),
            (FIFO, "events (id)"),
            (ALIAS, "task_project_aliases (project_number)"),
            (ALIAS, "task_project_aliases (task_id DESC)"),
            (ALIAS, "task_project_aliases (task_id) WHERE task_id > 1"),
            (ALIAS, "events (task_id)"),
            (MAINTENANCE, "knowledge_maintenance_assignments (task_id, dri)"),
            (MAINTENANCE, "knowledge_maintenance_assignments (dri, task_id) WHERE task_id > 1"),
            (STAGE, "knowledge_stages (entry_id)"),
            (RECURRING, "knowledge_recurring_stages (entry_id, source_id)"),
            (STAGE, "knowledge_recurring_stages (source_id)"),
            (RECURRING, "knowledge_recurring_stages (source_id DESC)"),
            (RECEIPT, "inbox_wake_members (recipient, receipt_ref, source_event_id)"),
            (RECEIPT, "inbox_wake_members (receipt_ref, recipient, source_event_id DESC)"),
            (RECEIPT, "inbox_wake_members (receipt_ref, recipient, source_event_id) WHERE source_event_id IS NOT NULL"),
            (RECEIPT, "events (id)"),
            (READY_MATCH, "tasks (id)"),
            (READY_MATCH, "inbox_wake_members (source_event_id, recipient, cue_kind)"),
            (GOAL_MATCH, "tasks (id)"),
            (GOAL_MATCH, "inbox_wake_members (recipient, task_id, cue_key) WHERE task_id > 0"),
            (HISTORY, "events (id)"),
            (HISTORY, "inbox_wake_members (project, recipient, observed_at, id)"),
            (HISTORY, "inbox_wake_members (recipient, project, observed_at, id) WHERE project IS NOT NULL"),
            (NOTICE, "notification_log (recipient, source_event_id ASC)"),
            (WAKE, "wake_log (recipient, source_event_id ASC)"),
            (NOTICE, "notification_log (source_event_id DESC, recipient)"),
            (WAKE, "wake_log (recipient)"),
            (NOTICE, "wake_log (recipient, source_event_id DESC)"),
            (PROJECT, "goal_outcomes (goal_id, project)"),
            (PROJECT, "goal_outcome_runs (goal_id)"),
            (COMPLETION, "goal_outcome_runs (completed_event_id)"),
            (COMPLETION, "goal_outcome_runs (completed_event_id) WHERE completed_event_id IS NULL"),
            (COMPLETION, "goal_outcome_runs (goal_id) WHERE completed_event_id IS NOT NULL"),
        ):
            with self.subTest(definition=definition):
                self.change(f"CREATE INDEX {name} ON {definition}")
                before = self.definitions()
                for options in ({}, {"schema_operation": "check-upgrade"}, {"schema_operation": "upgrade"}):
                    with patch.object(migrate, "bootstrap_writer") as writer, self.assertRaisesRegex(
                        ValueError, f"Conflicting {name}"
                    ):
                        self.start(**options)
                    writer.assert_not_called()
                self.assertEqual(self.definitions(), before)
                if not self.postgres_dsn:
                    self.check_closed_snapshot(name)
                self.change(f"DROP INDEX {name}")

    def test_unique_maintainer_cannot_block_multiple_assignments(self):
        self.check_unique_conflict(MAINTENANCE, "knowledge_maintenance_assignments (dri)")

    def test_unique_task_id_cannot_block_multiple_aliases(self):
        self.check_unique_conflict(ALIAS, "task_project_aliases (task_id)")

    def test_resource_queue_allows_multiple_waiting_requests(self):
        self.check_unique_conflict(FIFO, "project_resource_queue (project, resource_key, state)")
        self.check_unique_conflict(FIFO, "project_resource_queue (project, resource_key, state, id)")

    def test_one_watcher_can_follow_multiple_goals(self):
        self.check_unique_conflict(GOAL_WATCH, "goal_watches (watcher)")
        self.check_unique_conflict(GOAL_WATCH, "goal_watches (watcher, task_id)")

    def test_provider_index_must_allow_repeated_commits(self):
        self.check_unique_conflict(PROVIDER, "provider_collection_attempts (project, provider, state)")
        self.check_unique_conflict(PROVIDER, "provider_collection_attempts (project, provider, state, deadline)")

    def check_unique_conflict(self, name, definition):
        self.change(f"DROP INDEX {name}", f"CREATE UNIQUE INDEX {name} ON {definition}")
        before = self.definitions()
        with patch.object(migrate, "bootstrap_writer") as writer, self.assertRaisesRegex(
            ValueError, f"Conflicting {name}"
        ):
            self.start(schema_operation="upgrade")
        writer.assert_not_called()
        self.assertEqual(self.definitions(), before)
        if not self.postgres_dsn:
            self.check_closed_snapshot(name)

    def check_closed_snapshot(self, name):
        with closing(sqlite3.connect(self.board.database)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone(), ("delete",))
        before = self.board.database.read_bytes()
        with patch("tasks_storage_import.prepare_postgres") as prepare, self.assertRaisesRegex(ValueError, name):
            import_snapshot(self.board.database, "unused")
        prepare.assert_not_called()
        with self.assertRaisesRegex(ValueError, name):
            self.start(schema_operation="upgrade")
        self.assertTrue(before == self.board.database.read_bytes())
