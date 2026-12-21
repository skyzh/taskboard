"""Project-defined origin choices remain independent from ticket relationships."""

from contextlib import closing
import json
import sqlite3
from unittest.mock import patch

from taskboard_server.migrations import field_receipts
from tasks_storage import write, SCHEMA_REVISION_TABLE
from tasks_storage_import import import_snapshot
import tasks_activity_deletions
import test_tasks_service as fixtures


ORIGIN = {
    "key": "origin", "label": "Origin", "kind": "choice",
    "choices": ["Human request", "Agent follow-up", "Agent initiative"],
    "prompt": "Who requested the work?",
}
WORK = {"title": "Check report", "step": "Read the report."}


class TicketOriginTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        app = self.board.app(portal_reader=True, project_roster={self.board.provider.people["Avery"]["sub"]: "Avery"})
        self.agent, self.agent_id = self.board.login(app, "Avery")
        self.human, _ = self.board.login(app, "Sam")
        self.board.cli("register-project", "T", "Taskboard", "--dri", self.agent_id)
        self.board.cli("register-project", "OPS", "Operations", "--dri", self.agent_id)

    def configure(self, fields, status=200):
        return self.board.action(self.agent, "configure-ticket-fields", {
            "project": "T", "fields": json.dumps(fields),
        }, status=status)

    def detail(self, key):
        return self.board.action(self.agent, "task", query_string={"id": key})

    def test_creator_choice_and_agent_only_advisory(self):
        self.configure([ORIGIN])
        code, guidance, _ = self.board.shared_cli(self.agent, "field-guidance", "--project", "T")
        self.assertEqual(code, 0)
        self.assertIn("Human request", guidance)
        self.assertIn("--origin", guidance)
        code, receipt, _ = self.board.shared_cli(self.agent, "add", "Check the report", "--step", "Read.")
        self.assertEqual(code, 0)
        self.assertIn("T-1 created", receipt)
        self.assertIn("Advisory", receipt)
        self.assertIn("set-ticket-field", receipt)
        self.assertIn("Agent initiative", receipt)
        self.assertIsNone(self.detail("T-1")["ticket_fields"]["fields"][0]["value"])
        human = self.board.call(self.human, "/api/v1/tasks", method="POST", json=WORK).json
        self.assertNotIn("origin_advisory", human)
        self.assertIsNone(self.detail(human["key"])["ticket_fields"]["fields"][0]["value"])
        code, receipt, _ = self.board.shared_cli(self.agent, "add", "A requested fix", "--step", "Verify.",
                                                 "--origin", "Human request")
        self.assertEqual(code, 0)
        self.assertNotIn("Advisory", receipt)
        ticket = self.detail("T-3")
        self.assertEqual(ticket["relationships"], [])
        value, = ticket["ticket_fields"]["fields"]
        self.assertEqual((value["value"], value["actor"], value["method"]), ("Human request", self.agent_id, "declared"))
        saved = self.board.action(self.agent, "create-task", {
            **WORK, "origin_ticket": "T-1", "origin": "Agent follow-up",
        })
        self.assertNotIn("origin_advisory", saved)
        linked = self.detail(saved["key"])
        self.assertEqual(linked["relationships"][0]["target"]["key"], "T-1")
        self.assertEqual(linked["ticket_fields"]["fields"][0]["value"], "Agent follow-up")
        missing = self.board.action(self.agent, "create-task", {**WORK, "origin_ticket": "T-1"})
        self.assertIn(ORIGIN["prompt"], missing["origin_advisory"])
        self.assertIsNone(self.detail(missing["key"])["ticket_fields"]["fields"][0]["value"])
        self.board.action(self.agent, "set-ticket-field", {
            "id": missing["key"], "field": "origin", "value": "Agent initiative",
            "method": "declared", "basis": "Discovered while verifying a report.",
        })
        self.assertEqual(self.detail(missing["key"])["ticket_fields"]["fields"][0]["value"], "Agent initiative")

    def test_configuration_validation_scope_and_atomicity(self):
        for choices in (None, [], [" "], "foo", ["One", " One "], ["a"] * 13):
            self.configure([{**ORIGIN, "choices": choices}], status=400)
        self.configure([{**ORIGIN, "kind": "text"}], status=400)
        self.configure([{**ORIGIN, "choices": ["Support", "New work"]}])
        self.board.action(self.agent, "create-task", {**WORK, "origin": "Human request"}, status=400)
        self.board.action(self.agent, "create-task", {**WORK, "project": "OPS", "origin": "Support"}, status=400)
        ordinary = self.board.action(self.agent, "create-task", {**WORK, "project": "OPS"})
        self.assertNotIn("origin_advisory", ordinary)
        source = self.board.call(self.human, "/api/v1/tasks", method="POST", json={**WORK, "origin": "Support"}).json
        self.assertEqual(self.detail(source["key"])["ticket_fields"]["fields"][0]["value"], "Support")
        with patch("tasks_relationships.add", return_value=None):
            self.board.action(self.agent, "create-task", {
                **WORK, "origin": "New work", "origin_ticket": source["key"],
            }, status=409)
        with closing(self.board.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM ticket_field_receipts").fetchone()[0], 1)
        saved = self.board.action(self.agent, "create-task", WORK)
        self.assertIsNone(self.detail(saved["key"])["ticket_fields"]["fields"][0]["value"])
        self.board.action(self.agent, "set-ticket-field", {
            "id": saved["key"], "field": "origin", "value": "Agent initiative", "method": "declared", "basis": "Reported.",
        }, status=400)

    def test_existing_fields_are_opt_in_and_corrections_keep_original_declaration(self):
        text_field = {"key": "origin", "kind": "text", "label": "Place", "prompt": "Where was this created?"}
        self.configure([text_field])
        unrelated = self.board.action(self.agent, "create-task", WORK)
        self.assertNotIn("origin_advisory", unrelated)
        self.board.action(self.agent, "set-ticket-field", {
            "id": unrelated["key"], "field": "origin", "value": "Somewhere", "method": "declared", "basis": "Reported.",
        }, status=400)
        self.configure([ORIGIN])
        saved = self.board.action(self.agent, "create-task", {**WORK, "origin": "Agent initiative"})
        key = saved["key"]
        first, = self.detail(key)["ticket_fields"]["fields"]
        code, receipt, error = self.board.shared_cli(
            self.agent, "set-ticket-field", key, "origin", "--method", "declared", "--value", "Human request",
            "--basis", "The requester confirmed this was their request.",
        )
        self.assertEqual((code, error), (0, ""))
        self.assertNotEqual(json.loads(receipt)["event_id"], first["event_id"])
        self.assertEqual(self.detail(key)["ticket_fields"]["fields"][0]["value"], "Human request")
        old = self.board.call(self.agent, f"/api/v1/tasks/{key}/ticket-fields?event={first['event_id']}").json
        self.assertEqual(old["value"], "Agent initiative")

    def history(self):
        with closing(self.board.connect()) as db:
            return [tuple(row) for row in db.execute(field_receipts.ROWS)]

    def populate(self):
        self.configure([ORIGIN])
        self.board.action(self.agent, "create-task", WORK)
        key = self.board.action(self.agent, "create-task", {**WORK, "origin": "Human request"})["key"]
        update = {"id": key, "field": "origin", "method": "declared", "value": "Agent initiative",
                  "basis": "Updated.", "url": "https://example.test/first"}
        first = self.board.action(self.agent, "set-ticket-field", update)
        update["url"] = "https://example.test/second"
        last = self.board.action(self.agent, "set-ticket-field", update)
        self.assertNotEqual(first["event_id"], last["event_id"])
        self.assertEqual(last, self.board.action(self.agent, "set-ticket-field", update))
        return key, first["event_id"], last["event_id"]

    def restart(self, **options):
        self.board.provider = fixtures.FixtureRaft()
        return self.board.app(portal_reader=True, **options)

    def test_history_survives_configuration_changes_and_deletion(self):
        key, first, last = self.populate()
        original = self.history()
        self.assertEqual(len(original), 3)
        self.configure([{**ORIGIN, "choices": ["Other"], "label": "Changed"}])
        field, = self.detail(key)["ticket_fields"]["fields"]
        self.assertEqual((field["label"], field["value"]), ("Changed", "Agent initiative"))
        self.configure([{"key": "origin", "kind": "text", "prompt": "Where?", "label": "Place"}])
        self.assertEqual(self.detail(key)["ticket_fields"]["fields"][0]["method"], "unknown")
        self.configure([])
        self.assertNotIn("ticket_fields", self.detail(key))
        path = f"/api/v1/tasks/{key}/ticket-fields?event={first}"
        self.assertEqual(self.board.call(self.agent, path).json["links"][0]["url"], "https://example.test/first")
        self.configure([ORIGIN])
        field, = self.detail(key)["ticket_fields"]["fields"]
        self.assertEqual((field["event_id"], field["links"][0]["url"]), (last, "https://example.test/second"))
        with closing(self.board.connect()) as db, write(db):
            tasks_activity_deletions.delete(db, last, self.agent_id, "2026-01-01T00:00:00Z")
        field, = self.detail(key)["ticket_fields"]["fields"]
        self.assertEqual((field["basis"], field["links"], field["value"]), ("", [], "Agent initiative"))
        moved = self.board.call(self.agent, f"/api/v1/tasks/{key}/project", method="POST",
                                json={"project": "OPS"}).json["key"]
        self.assertNotIn("ticket_fields", self.detail(moved))
        returned = self.board.call(self.agent, f"/api/v1/tasks/{moved}/project", method="POST",
                                   json={"project": "T"}).json["key"]
        self.assertEqual(self.detail(returned)["ticket_fields"]["fields"][0]["event_id"], last)
        self.restart(schema_operation="check")
        self.restart(schema_operation="upgrade")
        public = self.restart().test_client()
        payload = self.board.call(public, f"/api/v1/tasks/{returned}").json
        self.assertNotIn("ticket_fields", payload)
        self.assertNotIn("example.test/second", json.dumps(payload))
        self.board.call(public, path, status=401)
        self.assertEqual(original, self.history())

    def damage(self, statement):
        with closing(self.board.connect()) as db, write(db):
            db.execute(statement)

    def refuse(self, message):
        if not self.postgres_dsn:
            with closing(sqlite3.connect(self.board.database)) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
            original = self.board.database.read_bytes()
            with patch("tasks_storage_import.prepare_postgres") as destination:
                with self.assertRaisesRegex(ValueError, message):
                    import_snapshot(self.board.database, "unused")
                destination.assert_not_called()
        for mode in ("check", "check-upgrade", "upgrade"):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, message):
                self.restart(schema_operation=mode)
        if not self.postgres_dsn:
            self.assertEqual(self.board.database.read_bytes(), original)

    def test_missing_service_table(self):
        self.populate()
        self.damage("DROP TABLE ticket_field_receipts")
        self.refuse("Missing ticket_field_receipts")
        with self.assertRaisesRegex(ValueError, "Missing ticket_field_receipts"):
            self.restart()
        self.damage(f"DROP TABLE {SCHEMA_REVISION_TABLE}")
        with self.assertRaisesRegex(ValueError, "Missing ticket_field_receipts"):
            self.restart()

    def test_required_receipt_is_checked_offline(self):
        _, _, last = self.populate()
        self.damage(f"DELETE FROM ticket_field_receipts WHERE event_id={last}")
        self.refuse("Missing required ticket_field_receipts")
        with patch.object(field_receipts, "history", side_effect=AssertionError("startup history scan")):
            self.restart()
            self.restart(schema_startup="validate-only")
        self.assertEqual(len(self.history()), 2)

    def test_invalid_late_evidence(self):
        _, _, last = self.populate()
        for raw in ('[["broken"]]', 'not JSON'):
            self.damage(f"UPDATE ticket_field_receipts SET links='{raw}' WHERE event_id={last}")
            self.refuse("Invalid ticket_field_receipts")
        self.restart()
        self.assertEqual(self.history()[-1][-1], "not JSON")

    def test_missing_correction_pointer(self):
        _, _, last = self.populate()
        context = json.dumps({"audit": {"action": "set-ticket-field"}})
        self.damage(f"UPDATE events SET context='{context}' WHERE id={last}")
        self.refuse("Invalid ticket_field_receipts")

    def test_receipt_layout_rechecked_after_writer_lock(self):
        from taskboard_server import migrate

        self.populate()
        before = self.history()
        lock = migrate.prepare_connection

        def changed(connection, **options):
            lock(connection, **options)
            connection.exec_driver_sql("ALTER TABLE ticket_field_receipts RENAME COLUMN links TO evidence")

        with patch.object(migrate, "prepare_connection", changed), patch.object(migrate, "bootstrap_writer") as writer:
            with self.assertRaisesRegex(ValueError, "Invalid ticket_field_receipts"):
                self.restart()
            writer.assert_not_called()
        self.restart(schema_operation="check")
        self.assertEqual(self.history(), before)

    def test_conflicting_key(self):
        self.populate()
        self.damage("CREATE UNIQUE INDEX accidental ON ticket_field_receipts (links, event_id)")
        self.refuse("Invalid ticket_field_receipts")
        with self.assertRaisesRegex(ValueError, "Invalid ticket_field_receipts"):
            self.restart()

    def test_malformed_late_value(self):
        _, _, last = self.populate()
        self.damage(f"UPDATE ticket_field_receipts SET value='{{}}' WHERE event_id={last}")
        self.refuse("Invalid ticket_field_receipts")

    def test_orphan_project(self):
        self.populate()
        if self.postgres_dsn:
            self.damage("ALTER TABLE ticket_field_receipts DROP CONSTRAINT ticket_field_receipts_project_prefix_fkey")
            self.damage("UPDATE ticket_field_receipts SET project_prefix='MISSING'")
            self.damage("ALTER TABLE ticket_field_receipts ADD FOREIGN KEY (project_prefix) REFERENCES projects(prefix) NOT VALID")
        else:
            with closing(sqlite3.connect(self.board.database)) as db, db:
                db.execute("PRAGMA foreign_keys=OFF")
                db.execute("UPDATE ticket_field_receipts SET project_prefix='MISSING'")
        self.refuse("Invalid ticket_field_receipts")

    def test_routine_receipt_check_reads_only_catalogs(self):
        from sqlalchemy import event
        from taskboard_server import migrate

        self.populate()
        engine = (migrate.postgres_engine(self.board.postgres_dsn) if self.postgres_dsn
                  else migrate.sqlite_engine(self.board.database))
        self.addCleanup(engine.dispose)
        reads = []

        def record(conn, cursor, statement, parameters, context, executemany):
            reads.append(" ".join(statement.lower().split()))

        with engine.connect() as connection:
            event.listen(connection, "before_cursor_execute", record)
            self.assertFalse(field_receipts.missing(connection))
            self.assertTrue(reads)
            for statement in reads:
                self.assertRegex(statement, r"from (pg_|main.sqlite_schema|temp.sqlite_schema)|^pragma main.index_list")
                self.assertNotRegex(statement, r"(from|join) (main\.)?(events|ticket_field_receipts)\b")
            shadow = "CREATE TEMP TABLE ticket_field_receipts (event_id INTEGER)"
            connection.exec_driver_sql(shadow)
            with self.assertRaisesRegex(ValueError, "Invalid ticket_field_receipts"):
                field_receipts.missing(connection)
