"""Exercise source identity, attachment and delivery preservation on both engines."""

from argparse import Namespace
from contextlib import closing
import sqlite3
from unittest.mock import patch

from taskboard_server import migrate
from tasks_core import change_subscription
from tasks_projects import register
from tasks_ring1 import mark_private
from tasks_storage import SCHEMA_REVISION_TABLE, write
from tasks_storage_import import import_snapshot
import test_tasks_service as fixtures
import watches


def populate(db):
    db.execute("""INSERT INTO sources VALUES
        (11, 'github', 'Legacy', 'https://github.com/Example/tasks/pull/7/', NULL),
        (15, 'github', 'alias', 'https://github.com/example/tasks/pull/7', NULL),
        (30, 'jira', 'Legacy', 'https://example.test/private', 'detached'),
        (42, 'tasknote', 'private-key', '/private/example.txt', 'private-digest')""")
    db.execute("INSERT INTO task_sources VALUES (1,11),(1,42),(2,11),(2,15)")
    db.execute("""INSERT INTO source_deliveries VALUES
        (11,'github:opened:1'),(11,'second'),(15,'second'),(30,'detached')""")
    db.execute("""INSERT INTO intake_errors VALUES
        (11,'timeline','timeline failure','2026-12-01T00:00:03Z'),
        (11,'reviews','review failure','2026-12-01T00:00:02Z'),
        (15,'timeline','restricted failure','2026-12-01T00:00:01Z'),
        (30,'status','detached failure','2026-12-01T00:00:04Z')""")
    db.execute("""INSERT INTO github_release_watches (task_id,source_id,condition,action,generation)
                  SELECT 1,11,'deployed','notify',min(id) FROM events""")


def graph(db):
    return {table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY 1,2")]
            for table in ("sources", "task_sources", "source_deliveries", "github_release_watches", "intake_errors")}


class SourceStorageTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.app = self.start()
        self.owner, principal = self.board.login(self.app, "Avery")
        with closing(self.board.connect()) as db, write(db):
            register(db, "LAB", "Restricted project", principal)
        for project in ("T", "LAB"):
            self.board.action(self.owner, "create-task", {"project": project, "title": project, "step": "Read."})
        with closing(self.board.connect()) as db, write(db):
            mark_private(db, "LAB", [principal])
            populate(db)
            if self.postgres_dsn:
                db.execute("SELECT setval(pg_get_serial_sequence('sources','id'), 42, true)")
            self.before = graph(db)

    def start(self, **options):
        self.board.provider = fixtures.FixtureRaft()
        return self.board.app(portal_reader=True, **options)

    def change(self, *statements):
        with closing(self.board.connect()) as db, write(db):
            for statement in statements:
                db.execute(statement)

    def refused(self, table):
        if not self.postgres_dsn:
            with closing(sqlite3.connect(self.board.database)) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
            before = self.board.database.read_bytes()
            with patch("tasks_storage_import.prepare_postgres") as prepare:
                with self.assertRaisesRegex(ValueError, table):
                    import_snapshot(self.board.database, "unused")
                prepare.assert_not_called()
        for options in ({}, {"schema_operation": "upgrade"}, {"schema_operation": "check"},
                        {"schema_operation": "check-upgrade"}, {"schema_startup": "validate-only"}):
            with self.subTest(options=options, table=table), patch.object(migrate, "bootstrap_writer") as writer:
                with self.assertRaisesRegex(ValueError, table):
                    self.start(**options)
                writer.assert_not_called()
        if not self.postgres_dsn:
            self.assertTrue(self.board.database.read_bytes() == before)

    def test_populated_restart_and_visibility(self):
        for _ in range(2):
            self.start(schema_operation="upgrade")
            app = self.start()
            with closing(self.board.connect()) as db:
                self.assertEqual(graph(db), self.before)
        public = app.test_client()
        owner, _ = self.board.login(app, "Avery")
        path = "/api/v1/tasks/"
        for client in (public, owner):
            response = self.board.call(client, path + "T-1")
            self.assertIn("GitHub · Legacy", [link["label"] for link in response.json["sources"]])
            for private in (b"private-key", b"private-digest", b"example.txt", b"github:opened:1", b"failure"):
                self.assertNotIn(private, response.data)
        self.board.call(public, path + "LAB-1", status=404)
        self.board.call(owner, path + "LAB-1")
        payload = {"id": "T-1", "github_url": "https://github.com/example/tasks/pull/7"}
        self.board.action(public, "link-github", payload, status=401)
        self.board.action(owner, "link-github", payload)
        with closing(self.board.connect()) as db:
            self.assertEqual(graph(db), self.before)

    def test_detach_relink_and_archived_fanout(self):
        url = "https://github.com/Example/tasks/pull/7/"
        detail = self.board.call(self.owner, "/api/v1/tasks/T-1").json
        key = next(item["removal_key"] for item in detail["sources"] if item["url"] == url)
        self.board.action(self.owner, "remove-ticket-link", {"id": "T-1", "removal_key": key})
        self.start()
        with closing(self.board.connect()) as db, write(db):
            detached = graph(db)
            self.assertEqual(detached["github_release_watches"], [])
            self.assertEqual(detached["sources"], self.before["sources"])
            self.assertEqual(detached["source_deliveries"], self.before["source_deliveries"])
            self.assertIn((2, 11), detached["task_sources"])
            self.assertEqual(watches.link_source(db, 1, "github", "Legacy", url), 11)
            self.assertFalse(watches.accept_delivery(db, 11, "second"))
            db.execute("INSERT INTO knowledge_archive_state SELECT 2,1,max(id),NULL FROM events WHERE task_id=2")
            args = Namespace(command="source-event", kind="github", key="Legacy", delivery="late", note="Later")
            change_subscription(db, args, [])
            change_subscription(db, args, [])
            self.assertEqual([r[0] for r in db.execute("SELECT task_id FROM events WHERE action='source-event'")], [1])

    def test_receipt_rollback_and_retry(self):
        with closing(self.board.connect()) as db:
            with self.assertRaisesRegex(RuntimeError, "interrupt"), write(db):
                self.assertTrue(watches.accept_delivery(db, 11, "new"))
                raise RuntimeError("interrupt")
            self.assertEqual(graph(db), self.before)
            with write(db):
                self.assertTrue(watches.accept_delivery(db, 11, "new"))
                self.assertFalse(watches.accept_delivery(db, 11, "new"))
                self.assertTrue(watches.accept_delivery(db, 15, "new"))
                self.assertFalse(watches.accept_delivery(db, 30, "detached"))

    def missing(self, table):
        self.change(f"DELETE FROM {SCHEMA_REVISION_TABLE}")
        if self.postgres_dsn:
            self.change(f"ALTER TABLE {table} RENAME TO saved_table")
        else:
            with closing(sqlite3.connect(self.board.database)) as db:
                db.execute("PRAGMA foreign_keys=OFF")
                db.execute(f"DROP TABLE {table}")
        self.refused(table)

    def test_missing_unstamped_intake(self):
        self.missing("intake_errors")

    def test_invalid_intake_key(self):
        self.change("CREATE UNIQUE INDEX accidental ON intake_errors (error)")
        self.refused("intake_errors")

    def test_wrong_intake_layout(self):
        self.change("ALTER TABLE intake_errors RENAME COLUMN stage TO phase")
        self.refused("intake_errors")

    def test_intake_rechecked_under_lock(self):
        original = migrate.prepare_connection

        def changed(connection, **options):
            original(connection, **options)
            connection.exec_driver_sql("ALTER TABLE intake_errors RENAME COLUMN stage TO phase")

        with patch.object(migrate, "prepare_connection", changed), self.assertRaisesRegex(ValueError, "intake_errors"):
            self.start()
        self.start(schema_operation="check")
        with closing(self.board.connect()) as db:
            self.assertEqual(graph(db), self.before)

    def test_private_intake_pages(self):
        app = self.start(schema_startup="validate-only")
        owner, _ = self.board.login(app, "Avery")
        other, _ = self.board.login(app, "Blake")
        self.board.call(app.test_client(), "/api/v1/my-activity", status=401)
        self.assertFalse(self.board.action(other, "my-activity")["source_errors"])
        self.board.action(other, "watch-task", {"id": "T-1"})
        with closing(self.board.connect()) as db, write(db):
            for note in ("First", "Second"):
                fixtures.record(db, 1, "source-event", "GitHub", "ready", note, None, [])
        for client in (owner, other):
            page = self.board.action(client, "my-activity", query_string={"project": "T", "limit": 1})
            self.assertEqual([row["error"] for row in page["source_errors"]], ["timeline failure", "review failure"])
            self.assertTrue(page["next_cursor"])
            more = self.board.action(client, "my-activity", query_string={
                "project": "T", "limit": 1, "before": page["next_cursor"]})
            self.assertEqual(more["source_errors"], page["source_errors"])
        self.assertEqual(len(self.board.action(other, "my-activity")["source_errors"]), 2)

    def test_missing_unstamped_sources(self):
        self.missing("sources")

    def test_missing_unstamped_links(self):
        self.missing("task_sources")

    def test_missing_unstamped_receipts(self):
        self.missing("source_deliveries")

    def test_missing_all(self):
        self.change(f"DELETE FROM {SCHEMA_REVISION_TABLE}")
        for name in ("source_deliveries", "task_sources", "sources"):
            self.change(f"ALTER TABLE {name} RENAME TO saved_{name}")
        with self.assertRaisesRegex(ValueError, "Missing sources"):
            self.start()

    def test_bad_receipt_shape(self):
        self.change("ALTER TABLE source_deliveries DROP CONSTRAINT source_deliveries_pkey"
                    if self.postgres_dsn else "UPDATE source_deliveries SET delivery_key=x'80' WHERE source_id=30")
        self.refused("source_deliveries")

    def test_wrong_source_kind(self):
        self.change("UPDATE sources SET kind='unreadable' WHERE id=11")
        self.refused("sources")

    def test_wrong_file_path(self):
        self.change("UPDATE sources SET target='relative.txt' WHERE id=42")
        self.refused("sources")

    def test_view_cannot_replace_history(self):
        self.change("ALTER TABLE source_deliveries RENAME TO former",
                    "CREATE VIEW source_deliveries AS SELECT * FROM former")
        with self.assertRaisesRegex(ValueError, "source_deliveries"):
            self.start()

    def test_conflicting_unique_key(self):
        for table, column in (("source_deliveries", "delivery_key"), ("task_sources", "source_id"),
                              ("sources", "target")):
            predicate = "id=30" if table == "sources" else "source_id=30"
            self.change(f"CREATE UNIQUE INDEX accidental ON {table} ({column}) WHERE {predicate}")
            self.refused(table)
            self.change("DROP INDEX accidental")

    def test_recheck_under_lock(self):
        original = migrate.prepare_connection

        def changed(connection, **options):
            original(connection, **options)
            connection.exec_driver_sql("ALTER TABLE sources DROP COLUMN digest")

        with patch.object(migrate, "prepare_connection", changed), patch.object(migrate, "bootstrap_writer") as writer:
            with self.assertRaisesRegex(ValueError, "sources"):
                self.start()
            writer.assert_not_called()
        self.start(schema_operation="check")
        with closing(self.board.connect()) as db:
            self.assertEqual(graph(db), self.before)

    def test_intact_unstamped_history(self):
        self.change(f"DELETE FROM {SCHEMA_REVISION_TABLE}", "INSERT INTO board_settings VALUES ('custom','retain')")
        self.start()
        with closing(self.board.connect()) as db:
            self.assertEqual(graph(db), self.before)
            self.assertEqual(db.execute("SELECT value FROM board_settings WHERE key='custom'").fetchone()[0], "retain")

    def test_invalid_receipt_parent(self):
        if self.postgres_dsn:
            self.change("ALTER TABLE source_deliveries DROP CONSTRAINT source_deliveries_source_id_fkey",
                        "UPDATE source_deliveries SET source_id=999 WHERE source_id=30",
                        "ALTER TABLE source_deliveries ADD FOREIGN KEY (source_id) REFERENCES sources(id) NOT VALID")
        else:
            with closing(sqlite3.connect(self.board.database)) as db, db:
                db.execute("PRAGMA foreign_keys=OFF")
                db.execute("UPDATE source_deliveries SET source_id=999 WHERE source_id=30")
        self.refused("source_deliveries")

    def test_invalid_delivery_text_or_collation(self):
        if self.postgres_dsn:
            self.change("""ALTER TABLE source_deliveries ALTER COLUMN delivery_key TYPE TEXT COLLATE "C" """)
        else:
            self.change("UPDATE source_deliveries SET delivery_key=CAST(x'80' AS TEXT) WHERE source_id=30")
        self.refused("source_deliveries")

    def test_intake_refresh_scope(self):
        from tasks_github import RefreshDeferred

        if self.postgres_dsn:
            self.board.action(self.owner, "fetch-github", {"id": "T-1"}, status=503)
            with closing(self.board.connect()) as db:
                self.assertEqual(graph(db), self.before)
            return

        app = self.start(github=object())
        owner, _ = self.board.login(app, "Avery")

        def refresh(result, status=200):
            with patch("tasks_github.ingest_linked_github", side_effect=[result]):
                self.board.action(owner, "fetch-github", {"id": "T-1"}, status=status)

        def errors():
            with closing(self.board.connect()) as db:
                return graph(db)["intake_errors"]

        before = errors()
        refresh(RefreshDeferred("budget"), 503)
        self.assertEqual(errors(), before)
        failure = {"source_key": "Legacy", "stage": "timeline", "error": "partial"}
        refresh({"items": [], "errors": [failure, dict(failure, error="latest"),
                                        dict(failure, source_key=None)]})
        after = errors()
        self.assertEqual(after[0][:3], (11, "timeline", "latest"))
        self.assertEqual(after[1:], before[2:])
        refresh({"items": [{"source_key": "Legacy"}], "errors": []})
        self.assertEqual(errors(), before[2:])
        page = self.board.action(owner, "my-activity", query_string={"project": "T"})
        self.assertEqual(page["source_errors"], [])
