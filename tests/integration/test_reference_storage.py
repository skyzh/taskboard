"""Shared reference storage failures must not re-expose inferred ticket links."""

from contextlib import closing
import sqlite3
from unittest.mock import patch

from taskboard_server import migrate
import tasks_knowledge_relationships as knowledge
from tasks_storage import SCHEMA_REVISION_TABLE, has_table, read, write
from tasks_storage_import import import_snapshot
import test_tasks_service as fixtures
import watches


class ReferenceStorageTest(fixtures.BackendTestCase):
    pasted = "https://stamp.build/github/example/tasks/pull/12"
    explicit = "https://example.test/keep"

    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.app = self.start()
        self.owner, self.actor = self.board.login(self.app, "Avery")
        self.public = self.app.test_client()
        self.brief = f"Read T-2 and {self.pasted}."
        for title in ("Sample", "Target"):
            self.act("create-task", {"title": title, "step": "Read.", "brief": self.brief})
        self.act("link-reference", {"id": "T-1", "url": self.explicit, "label": "Keep", "icon": "raft"})

    def act(self, name, payload, **options):
        return self.board.action(self.owner, name, payload, **options)

    def start(self, **options):
        self.board.provider = fixtures.FixtureRaft()
        return self.board.app(portal_reader=True, **options)

    def change(self, *statements):
        with closing(self.board.connect()) as db, write(db):
            for statement in statements:
                db.execute(statement)

    def state(self):
        tables = ("task_references", "task_link_exclusions", "sources", "task_sources", "task_watches",
                  "board_settings", "github_release_watches", "events", "audit_events")
        with closing(self.board.connect()) as db:
            return {name: [tuple(row) for row in db.execute("SELECT * FROM " + name + " ORDER BY 1,2")]
                    for name in tables if has_table(db, name)}

    def detail(self, client):
        return self.board.call(client, "/api/v1/tasks/T-1").json

    def remove(self, section, field, value):
        key = next(row["removal_key"] for row in self.detail(self.owner)[section] if row[field] == value)
        self.act("remove-ticket-link", {"id": "T-1", "removal_key": key})

    def blocked(self):
        before = self.state()
        result = self.act("link-reference", {"id": "T-1", "label": "New",
                          "url": "https://github.com/example/tasks/pull/93"}, status=409)
        self.assertIn("operator review", result["error"])
        self.assertEqual(self.state(), before)

    def test_provider_only_with_intact_exclusions(self):
        self.remove("related_tasks", "key", "T-2")
        self.remove("sources", "url", self.pasted)
        github = "https://github.com/example/tasks/pull/7"
        self.act("link-github", {"id": "T-1", "github_url": github})
        self.change("DROP TABLE task_references")
        for reader in (self.owner, self.public):
            detail = self.detail(reader)
            self.assertEqual(detail["related_tasks"], [])
            self.assertEqual([(r["url"], r["generated"]) for r in detail["sources"]], [(github, True)])
        self.blocked()
        self.assertNotIn("task_references", self.state())

    def test_missing_or_unreadable_exclusions_suppress_only_inference(self):
        self.assertEqual([r["key"] for r in self.detail(self.public)["related_tasks"]], ["T-2"])
        self.remove("related_tasks", "key", "T-2")
        self.remove("sources", "url", self.pasted)
        self.change("ALTER TABLE task_link_exclusions RENAME TO saved_exclusions")
        for statement in (None, "CREATE TABLE task_link_exclusions (task_id INTEGER, kind TEXT)"):
            if statement:
                self.change(statement)
            for reader in (self.owner, self.public):
                detail = self.detail(reader)
                self.assertEqual(detail["related_tasks"], [])
                self.assertNotIn("inline_related_tasks", detail)
                self.assertEqual([(r["label"], r["icon"]) for r in detail["sources"]], [("Keep", "raft")])
            with closing(self.board.connect()) as db, read(db):
                base = fixtures.ORIGIN + fixtures.BASE
                record = dict(detail, brief=self.brief)
                self.assertEqual(knowledge.supporting_details(db, 1, record, base, None)["related"], [])
                entry = dict(id=1, brief=self.brief, note=None, event_id=1, current_action="create")
                self.assertEqual(knowledge.content_edges(db, [entry], base, None, public_reader=True), set())
                self.assertEqual(db.execute("SELECT COUNT(*) FROM task_references").fetchone()[0], 1)
            self.blocked()
        self.change("DROP TABLE task_link_exclusions", "ALTER TABLE saved_exclusions RENAME TO task_link_exclusions")
        self.act("link-reference", {"id": "T-1", "url": self.pasted, "label": "Restored"})
        self.assertEqual({r["url"] for r in self.detail(self.public)["sources"]}, {self.pasted, self.explicit})
        self.assertEqual(len(self.state()["task_link_exclusions"]), 2)

    def test_missing_before_writes(self):
        self.change(f"DELETE FROM {SCHEMA_REVISION_TABLE}")
        for table in ("task_link_exclusions", "task_references"):
            self.change(f"DROP TABLE {table}")
            if not self.postgres_dsn:
                with closing(sqlite3.connect(self.board.database)) as db:
                    self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
                before = self.board.database.read_bytes()
                with patch("tasks_storage_import.prepare_postgres") as prepare:
                    with self.assertRaisesRegex(ValueError, table):
                        import_snapshot(self.board.database, "unused")
                    prepare.assert_not_called()
            for mode in ({}, {"schema_operation": "upgrade"}, {"schema_operation": "check"},
                         {"schema_operation": "check-upgrade"}, {"schema_startup": "validate-only"}):
                with self.subTest(table=table, mode=mode), patch.object(migrate, "bootstrap_writer") as writer:
                    with self.assertRaisesRegex(ValueError, table):
                        self.start(**mode)
                    writer.assert_not_called()
            if not self.postgres_dsn:
                self.assertTrue(self.board.database.read_bytes() == before)
            if table == "task_link_exclusions":
                self.change(watches.LINK_EXCLUSIONS_SCHEMA)

    def test_recheck_after_lock(self):
        original = migrate.prepare_connection

        def changed(connection, **options):
            original(connection, **options)
            connection.exec_driver_sql("DROP TABLE task_link_exclusions")

        with patch.object(migrate, "prepare_connection", changed), patch.object(migrate, "bootstrap_writer") as writer:
            with self.assertRaisesRegex(ValueError, "Missing task_link_exclusions"):
                self.start()
            writer.assert_not_called()
        self.start(schema_operation="check")

    def test_empty_view_cannot_stand_in_for_lost_exclusions(self):
        self.remove("related_tasks", "key", "T-2")
        self.change("ALTER TABLE task_link_exclusions RENAME TO saved_exclusions",
                    "CREATE VIEW task_link_exclusions AS SELECT * FROM saved_exclusions WHERE 1=0")
        self.assertEqual(self.detail(self.public)["related_tasks"], [])
        self.blocked()

    def test_invalid_suppression_never_treated_as_empty(self):
        self.change("INSERT INTO task_link_exclusions VALUES (1, 'source', 'unreadable')")
        self.assertEqual([s["url"] for s in self.detail(self.public)["sources"]], [self.explicit])
        self.blocked()
        with self.assertRaisesRegex(ValueError, "task_link_exclusions"):
            self.start(schema_operation="upgrade")

    def test_partial_upgrade_preserves_links_and_unknown_kinds(self):
        from sqlalchemy.engine import Connection

        self.change("INSERT INTO task_link_exclusions VALUES (1, 'future', 'keep')",
                    "ALTER TABLE task_references DROP COLUMN icon")
        before = self.state()
        for mode in ("check", "check-upgrade"):
            with self.assertRaisesRegex(ValueError, r"task_references\.icon"):
                self.start(schema_operation=mode)
        execute = Connection.exec_driver_sql

        def interrupt(connection, statement, *args, **options):
            result = execute(connection, statement, *args, **options)
            if statement.startswith("ALTER TABLE task_references ADD COLUMN icon"):
                raise RuntimeError("after icon")
            return result

        with patch.object(Connection, "exec_driver_sql", interrupt), self.assertRaisesRegex(RuntimeError, "after icon"):
            self.start(schema_operation="upgrade")
        self.assertEqual(self.state(), before)
        for mode in ("upgrade", "upgrade", "check"):
            self.start(schema_operation=mode)
            saved = self.state()
            self.assertEqual(saved["task_references"], [(1, self.explicit, "Keep", None)])
            self.assertEqual(saved["task_link_exclusions"], [(1, "future", "keep")])

    def refuse_preparation(self):
        if not self.postgres_dsn:
            with closing(sqlite3.connect(self.board.database)) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
            before = self.board.database.read_bytes()
            with patch("tasks_storage_import.prepare_postgres") as prepare:
                with self.assertRaisesRegex(ValueError, "task_link_exclusions"):
                    import_snapshot(self.board.database, "unused")
                prepare.assert_not_called()
        with patch.object(migrate, "bootstrap_writer") as writer:
            with self.assertRaisesRegex(ValueError, "task_link_exclusions"):
                self.start(schema_operation="upgrade")
            writer.assert_not_called()
        if not self.postgres_dsn:
            self.assertTrue(self.board.database.read_bytes() == before)

    def test_malformed_source_cannot_restore_removed_links(self):
        self.remove("sources", "url", self.pasted)
        for reader in (self.public, self.owner):
            self.assertNotIn(self.pasted, [r["url"] for r in self.detail(reader)["sources"]])
        self.change("""UPDATE task_link_exclusions SET target='[null]' WHERE kind='source'""")
        for reader in (self.public, self.owner):
            detail = self.detail(reader)
            self.assertEqual([r["url"] for r in detail["sources"]], [self.explicit])
            self.assertEqual(detail["related_tasks"], [])
            with closing(self.board.connect()) as db, read(db):
                base = fixtures.ORIGIN + fixtures.BASE
                record = dict(detail, brief=self.brief)
                supporting = knowledge.supporting_details(db, 1, record, base, None)
                self.assertEqual(supporting["related"], [])
                self.assertNotIn(self.pasted, str(supporting))
                self.assertIn(self.explicit, str(supporting))
                entry = dict(id=1, brief=self.brief, note=None, event_id=1, current_action="create")
                self.assertEqual(knowledge.content_edges(db, [entry], base, None, public_reader=reader is self.public),
                                 set())
        self.blocked()
        self.refuse_preparation()

    def test_conflicting_unique_rolls_back_removal_without_audit(self):
        self.change("CREATE UNIQUE INDEX one_exclusion ON task_link_exclusions(task_id)")
        self.remove("related_tasks", "key", "T-2")
        for explicit in (False, True):
            if explicit:
                self.act("link-reference", {"id": "T-1", "url": self.pasted, "label": "Explicit"})
            key = next(r["removal_key"] for r in self.detail(self.owner)["sources"] if r["url"] == self.pasted)
            before = self.state()
            result = self.act("remove-ticket-link", {"id": "T-1", "removal_key": key}, status=409)
            self.assertIn("operator review", result["error"])
            self.assertEqual(before, self.state())
        self.refuse_preparation()
        self.change("DROP INDEX one_exclusion")
        self.remove("sources", "url", self.pasted)
        self.assertEqual(len(self.state()["task_link_exclusions"]), 2)
        for reader in (self.public, self.owner):
            self.assertNotIn(self.pasted, [r["url"] for r in self.detail(reader)["sources"]])

    def test_provider_writer_keys_round_trip(self):
        import json
        from tasks_core import source_exclusion

        channel = "11111111-1111-1111-1111-111111111111"
        message = "22222222-2222-2222-2222-222222222222"
        raft = f"https://app.raft.build/s/test/channel/{channel}?msg={message}"
        urls = ["https://github.com/Example/Tasks/issues/17/?x=1#here",
                "https://github.com/example/tasks/pull/2", self.pasted,
                "https://stamp.build/s/test/github/example/tasks/pull/12/approvals/abc/evidence/",
                raft, f"{raft}&thread={channel}%3A{message}#detail"]
        for url in urls:
            kind, target = source_exclusion(url)
            self.assertTrue(watches.valid_exclusion(kind, target))
            if url == raft:
                self.assertIsNone(json.loads(target)[3])
            self.act("link-reference", {"id": "T-1", "url": url, "label": "Sample"})
            self.remove("sources", "url", url)
            self.assertIn((1, kind, target), self.state()["task_link_exclusions"])
        for broken in ([None], ["not github", "", ""], ["stamp.build", "/wrong", "", ""],
                       ["app.raft.build", f"/s/test/channel/{channel}", message, "wrong", ""]):
            self.assertFalse(watches.valid_exclusion("source", json.dumps(broken)))
        self.assertEqual(len(self.state()["task_link_exclusions"]), len(urls))
        self.start(schema_operation="upgrade")
