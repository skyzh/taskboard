"""Private revision history and the limits of evidence from prior edits."""

from contextlib import closing
import sqlite3
from unittest.mock import patch

import test_tasks_service as fixture
from taskboard_server import migrate
from taskboard_server.migrations import fyi_history
from tasks_storage import SCHEMA_REVISION_TABLE, write
from tasks_storage_import import import_snapshot


class FyiHistoryTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.app = self.restart()
        self.sender, _ = self.board.login(self.app, "Avery")
        self.reader, self.recipient = self.board.login(self.app, "Quinn")
        self.board.action(self.sender, "create-task", {"title": "Report", "step": "Send results."})
        # Settle the existing Goal receipt cursor for the new task before
        # comparing all settings across FYI edits and service restarts.
        self.restart()
        self.first = {"id": "T-1", "recipient": self.recipient, "intent": "fyi", "reason": "Private original",
                      "url": "https://example.test/first", "tags": ["early"], "request_key": "private-one"}
        self.number = self.board.action(self.sender, "raise-attention", self.first)["id"]
        self.request = {"id": "T-1", "request_id": self.number}
        self.ack = f"/api/v1/notifications/requests/{self.number}/handled"

    def restart(self, **options):
        self.board.provider = fixture.FixtureRaft()
        return self.board.app(portal_reader=True, project_admin_subject=self.board.provider.people["Sam"]["sub"],
                              **options)

    def edit(self, revision):
        return self.board.action(self.sender, "edit-fyi", {
            **self.request, "expected_revision": revision, "reason": f"Private update {revision}",
            "url": "https://example.test/next", "tags": ["new"] if not revision else [],
        })

    def populate(self):
        with patch("tasks_core.timestamp", return_value="2031-03-21T10:00:00Z"):
            self.assertEqual(self.edit(0)["revision"], 1)
            self.assertEqual(self.edit(1)["revision"], 2)
            self.assertEqual(self.edit(0)["revision"], 1)
        self.assertEqual(self.board.action(self.sender, "raise-attention", self.first)["id"], self.number)

    def change(self, *statements):
        with closing(self.board.connect()) as db, write(db):
            for statement in statements:
                db.execute(statement)

    def rows(self):
        with closing(self.board.connect()) as db:
            return [[tuple(row) for row in db.execute(sql)] for sql in (
                "SELECT * FROM attention_requests ORDER BY id",
                "SELECT * FROM attention_fyi_revisions ORDER BY request_id,revision",
                fyi_history.EDITS + " ORDER BY id",
                "SELECT * FROM board_settings ORDER BY key",
            )]

    def refuse(self, message="Invalid attention_fyi_revisions"):
        if not self.postgres_dsn:
            with closing(sqlite3.connect(self.board.database)) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
            original = self.board.database.read_bytes()
            with patch("tasks_storage_import.prepare_postgres") as destination:
                with self.assertRaisesRegex(ValueError, message):
                    import_snapshot(self.board.database, "unused")
                destination.assert_not_called()
        for operation in ("check", "check-upgrade", "upgrade"):
            with self.subTest(operation=operation), self.assertRaisesRegex(ValueError, message):
                self.restart(schema_operation=operation)
        if not self.postgres_dsn:
            self.assertEqual(original, self.board.database.read_bytes())

    def test_exact_history(self):
        self.populate()
        before = self.rows()
        self.assertEqual(len(before[2]), 2)
        self.assertEqual(before[2][0][-1], before[2][1][-1])
        self.assertEqual([row[2] for row in before[1]], ["Private original", "Private update 0"])
        self.assertEqual([row[-1] for row in before[1]], ['["early"]', '["new"]'])
        self.assertEqual(before[1][1][3].count("example.test"), 2)
        for operation in ("check", "check-upgrade", "upgrade"):
            self.restart(schema_operation=operation)
        public = self.restart().test_client()
        self.assertNotIn("Private original", self.board.call(public, "/api/v1/tasks/T-1").get_data(as_text=True))
        self.board.call(public, f"/api/v1/tasks/T-1/requests/{self.number}/fyi-revisions", status=401)
        self.assertEqual(self.rows(), before)

    def test_restricted_history(self):
        admin, _ = self.board.login(self.app, "Sam")
        self.board.call(admin, "/api/v1/projects", method="POST", json={
            "prefix": "LAB", "title": "Restricted", "visibility": "ring1",
        })
        path = "/api/v1/projects/LAB/ring1"
        for person in (self.sender, self.reader):
            principal = self.board.call(person, "/api/v1/session").json["actor"]["id"]
            self.board.call(admin, path, method="PUT", json={"principal": principal, "allowed": True})
        self.board.action(self.sender, "create-task", {"project": "LAB", "title": "Report", "step": "Send."})
        self.board.action(self.sender, "edit-fyi", {
            **self.request, "expected_revision": 0, "reason": "Changed",
            "url": fixture.ORIGIN + fixture.BASE + "/#task-LAB-1",
        }, status=409)
        sent = self.board.action(self.sender, "raise-attention", {**self.first, "id": "LAB-1"})
        self.board.action(self.sender, "edit-fyi", {"id": "LAB-1", "request_id": sent["id"],
                                                     "expected_revision": 0, "reason": "Final"})
        history = f"/api/v1/tasks/LAB-1/requests/{sent['id']}/fyi-revisions"
        self.assertEqual(self.board.call(self.reader, history).json["items"][0]["reason"], "Private original")
        self.board.call(admin, path, method="PUT", json={"principal": self.recipient, "allowed": False})
        self.board.call(self.reader, history, status=404)
        self.board.call(self.app.test_client(), "/api/v1/tasks/LAB-1", status=404)

    def test_tail_loss_same_second(self):
        self.populate()
        self.change("DELETE FROM attention_fyi_revisions WHERE revision=1")
        self.refuse()
        self.restart(schema_startup="validate-only")
        self.restart()

    def test_unmatched_actor(self):
        self.populate()
        self.change("UPDATE audit_events SET actor='Another' WHERE operation='edit-fyi'")
        self.refuse()

    def test_unmatched_time(self):
        self.populate()
        self.change("UPDATE audit_events SET at='2032-01-01T00:00:00Z' WHERE operation='edit-fyi'")
        self.refuse()

    def test_gap_even_without_audits(self):
        self.populate()
        self.change("DELETE FROM audit_events WHERE operation='edit-fyi'",
                    "DELETE FROM attention_fyi_revisions WHERE revision=0")
        self.refuse()

    def test_unaudited_legacy(self):
        self.populate()
        self.change("DELETE FROM audit_events WHERE operation='edit-fyi'")
        before = self.rows()
        self.restart(schema_operation="upgrade")
        self.assertEqual(before, self.rows())

    def test_wrong_intent(self):
        self.populate()
        self.change("UPDATE attention_requests SET intent='ask'")
        self.refuse()

    def test_late_bad_link(self):
        self.populate()
        self.change("""UPDATE attention_fyi_revisions SET links='[["x","not a URL"]]' WHERE revision=1""")
        self.refuse()

    def test_late_bad_tags(self):
        self.populate()
        self.change("UPDATE attention_fyi_revisions SET tags='{}' WHERE revision=1")
        self.refuse()

    def test_extra_unique_index(self):
        self.change("CREATE UNIQUE INDEX wrong_key ON attention_fyi_revisions(request_id)")
        self.refuse()
        with self.assertRaisesRegex(ValueError, "Invalid attention_fyi_revisions"):
            self.restart()

    def test_missing_history_before_tags(self):
        self.populate()
        self.change("ALTER TABLE attention_requests DROP COLUMN tags",
                    "DROP TABLE attention_fyi_revisions",
                    f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num='0023_release_lookup'")
        self.refuse("Missing attention_fyi_revisions")
        with self.assertRaisesRegex(ValueError, "Missing attention_fyi_revisions"):
            self.restart()
        with patch.object(migrate, "enable_sqlite_wal"), self.assertRaisesRegex(ValueError, "Missing attention_fyi"):
            self.restart(schema_operation="upgrade")

    def test_missing_unstamped(self):
        self.populate()
        self.change("DROP TABLE attention_fyi_revisions", f"DROP TABLE {SCHEMA_REVISION_TABLE}")
        with self.assertRaisesRegex(ValueError, "Missing attention_fyi_revisions"):
            self.restart()

    def test_mixed_tags_before_upgrade(self):
        self.populate()
        self.change("ALTER TABLE attention_requests DROP COLUMN tags",
                    f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num='0023_release_lookup'")
        self.refuse()

    def test_wrong_request(self):
        self.populate()
        self.change("UPDATE audit_events SET record_id='99' WHERE operation='edit-fyi'")
        self.refuse()

    def test_invalid_unaudited_time(self):
        self.populate()
        self.change("DELETE FROM audit_events WHERE operation='edit-fyi'",
                    "UPDATE attention_fyi_revisions SET superseded_at='invalid' WHERE revision=1")
        self.refuse()

    def test_temporary_shadow(self):
        engine = (migrate.postgres_engine(self.board.postgres_dsn) if self.postgres_dsn
                  else migrate.sqlite_engine(self.board.database))
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE TEMP TABLE attention_fyi_revisions (revision BIGINT)")
            with self.assertRaisesRegex(ValueError, "Invalid attention_fyi_revisions"):
                fyi_history.missing(connection)

    def test_wrong_primary_key(self):
        import tasks_fyi

        ddl = tasks_fyi.SCHEMA.replace("PRIMARY KEY (request_id, revision)", "PRIMARY KEY (revision, request_id)")
        self.change("DROP TABLE attention_fyi_revisions", ddl,
                    "ALTER TABLE attention_fyi_revisions ADD COLUMN tags TEXT NOT NULL DEFAULT '[]'")
        self.refuse()

    def test_acknowledged_and_canceled_history(self):
        self.populate()
        self.board.call(self.reader, self.ack, method="POST", json={"expected_revision": 2})
        self.assertEqual(self.edit(0)["revision"], 1)
        sent = self.board.action(self.sender, "raise-attention", {**self.first, "request_key": "private-two"})
        request = {**self.request, "request_id": sent["id"]}
        self.board.action(self.sender, "edit-fyi", {**request, "expected_revision": 0, "reason": "Final"})
        self.board.action(self.sender, "cancel-attention", request)
        before = self.rows()
        self.assertEqual(len(before[1]), 3)
        self.restart(schema_operation="upgrade")
        self.assertEqual(self.rows(), before)

    def legacy_parent(self, *, revision=migrate.TASKNOTE_SNAPSHOTS, keep_question=False):
        self.change("DROP INDEX attention_request_key",
                    "ALTER TABLE attention_requests DROP COLUMN request_key",
                    "ALTER TABLE attention_requests DROP COLUMN intent",
                    f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num='{revision}'")
        if not keep_question:
            self.change("ALTER TABLE attention_requests DROP COLUMN question")

    def parent_state(self):
        with closing(self.board.connect()) as db:
            return (tuple(db.execute(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").fetchone()),
                    tuple(db.execute("SELECT * FROM attention_requests").fetchone()), self.rows()[1:])

    def refuse_legacy(self):
        before = self.parent_state()
        self.refuse()
        if not self.postgres_dsn:
            original = self.board.database.read_bytes()
            self.assertEqual(original[18:20], bytes([1, 1]))
        for operation in (None, "upgrade"):
            with self.subTest(operation=operation):
                with self.assertRaisesRegex(ValueError, "Invalid attention_fyi_revisions"):
                    self.restart(schema_operation=operation)
                with patch.object(migrate, "enable_sqlite_wal"), self.assertRaisesRegex(
                    ValueError, "Invalid attention_fyi_revisions"
                ):
                    self.restart(schema_operation=operation)
                self.assertEqual(self.parent_state(), before)
                if not self.postgres_dsn:
                    self.assertEqual(self.board.database.read_bytes(), original)
                    with closing(sqlite3.connect(self.board.database)) as db:
                        self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "delete")

    def second_request(self):
        sender, _ = self.board.login(self.restart(), "Avery")
        another = {**self.first, "request_key": "another", "reason": "Second report"}
        sent = self.board.action(sender, "raise-attention", another)
        self.assertNotEqual(sent["id"], self.number)
        self.assertEqual(self.board.action(sender, "raise-attention", another), sent)
        self.assertEqual(len(self.rows()[0]), 2)

    def test_pre_intent_unique_task_index(self):
        self.legacy_parent()
        self.change("CREATE UNIQUE INDEX legacy_only_one_request ON attention_requests(task_id)")
        self.refuse_legacy()

    def test_pre_intent_wrong_recipient_index(self):
        self.legacy_parent()
        self.change("DROP INDEX attention_recipient", "CREATE INDEX attention_recipient ON attention_requests(sender)")
        self.refuse_legacy()

    def test_pre_intent_reserved_recipient_elsewhere(self):
        self.legacy_parent()
        self.change("DROP INDEX attention_recipient", "CREATE INDEX attention_recipient ON tasks(id)")
        self.refuse_legacy()

    def test_pre_intent_reserved_key_elsewhere(self):
        self.legacy_parent()
        self.change("CREATE INDEX attention_request_key ON tasks(id)")
        self.refuse_legacy()

    def test_pre_intent_without_recipient_index(self):
        self.legacy_parent()
        self.change("DROP INDEX attention_recipient")
        self.restart(schema_operation="upgrade")
        self.second_request()

    def test_only_upgrade_can_adopt_populated_pre_intent_parent(self):
        self.legacy_parent()
        before = self.parent_state()
        for options in ({"schema_startup": "validate-only"}, {"schema_operation": "check"},
                        {"schema_operation": "check-upgrade"}):
            with self.assertRaises(ValueError):
                self.restart(**options)
        if not self.postgres_dsn:
            with patch("tasks_storage_import.prepare_postgres") as destination:
                with self.assertRaises(ValueError):
                    import_snapshot(self.board.database, "unused")
                destination.assert_not_called()

        validate = fyi_history.validate_history

        def interrupt(run, tagged, audited):
            validate(run, tagged, audited)
            self.assertEqual(run(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").scalar(),
                             migrate.ATTENTION_INDEXES)
            raise RuntimeError("after request adoption")

        with patch.object(fyi_history, "validate_history", interrupt), self.assertRaisesRegex(
            RuntimeError, "after request adoption"
        ):
            self.restart()
        self.assertEqual(self.parent_state(), before)
        self.restart()
        self.restart(schema_startup="validate-only")
        with closing(self.board.connect()) as db:
            row = db.execute("SELECT * FROM attention_requests").fetchone()
            self.assertEqual(tuple(row), before[1] + (None, None, None))
            self.assertIsNone(row["intent"])
        self.assertEqual(self.rows()[1:], before[2])
        self.second_request()

    def test_untagged_pre_intent_upgrade(self):
        self.legacy_parent()
        self.change("ALTER TABLE attention_requests DROP COLUMN tags",
                    "ALTER TABLE attention_fyi_revisions DROP COLUMN tags")
        before = self.parent_state()
        self.restart(schema_operation="upgrade")
        self.assertEqual(self.parent_state()[1], before[1] + (None, None, None, "[]"))
        self.assertEqual(self.rows()[1:], before[2])
        self.second_request()

    def test_later_missing_intent(self):
        self.legacy_parent(revision=migrate.ATTENTION_INDEXES)
        self.refuse_legacy()

    def test_ambiguous_pre_intent_layout(self):
        self.legacy_parent(keep_question=True)
        self.refuse_legacy()

    def test_pre_intent_snapshot_alone(self):
        self.edit(0)
        self.change("DELETE FROM audit_events WHERE operation='edit-fyi'")
        self.legacy_parent()
        self.refuse_legacy()

    def test_pre_intent_audit_alone(self):
        self.edit(0)
        self.change("DELETE FROM attention_fyi_revisions")
        self.legacy_parent()
        self.refuse_legacy()

    def test_pre_intent_mixed_tags(self):
        self.legacy_parent()
        self.change("ALTER TABLE attention_fyi_revisions DROP COLUMN tags")
        self.refuse_legacy()
