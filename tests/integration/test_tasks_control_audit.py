"""Exercise metadata-only history in historical ledgers and operator actions."""

from argparse import Namespace
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import os
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from selected_storage import prepared_postgres, snapshot
from tasks_storage import Postgres, write
from signal_ledger import add_ticket, fixture_ledger
from taskboard_cli import main as tasks_main
import tasks_core
import tasks_service


EARLIER = "2026-11-21T09:00:00Z"
LATER = "2026-11-21T10:00:00Z"


class ControlAuditTest(unittest.TestCase):
    postgres_dsn = None

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "fixture.sqlite3"
        if self.postgres_dsn:
            self.dsn, self.db = prepared_postgres(self)
            self.enterContext(patch.dict(os.environ, TASKS_POSTGRES_DSN=self.dsn))
        else:
            self.db = fixture_ledger(self, self.database)

    def seed(self):
        add_ticket(self.db, "Check a sample", "Avery", "Check sample.")

    def save(self, command, *, clock=EARLIER, **fields):
        with patch("tasks_core.timestamp", return_value=clock):
            tasks_core.save_task(self.db, Namespace(command=command, **fields), [])

    def command(self, *args, clock=EARLIER, status=0):
        argv = ["--postgres", *args] if self.postgres_dsn else ["--db", str(self.database), *args]
        output, errors = StringIO(), StringIO()
        with patch("tasks_core.timestamp", return_value=clock), redirect_stdout(output), redirect_stderr(errors):
            self.assertEqual(tasks_main(argv), status, errors.getvalue())
        if status:
            self.assertEqual(output.getvalue(), "")
        return errors.getvalue()

    def rows(self, sql):
        # Read committed state through a separate connection.
        with closing(Postgres(self.dsn) if self.postgres_dsn else sqlite3.connect(self.database)) as db:
            return [tuple(row) for row in db.execute(sql)]

    def ledger_snapshot(self):
        return snapshot(self.db) if self.postgres_dsn else self.database.read_bytes()

    def events(self):
        return self.rows("SELECT scope, actor, operation, record_type, record_id, at FROM audit_events ORDER BY id")

    def test_operator_commands_leave_missing_ledger_absent(self):
        self.database = self.database.with_name("missing.sqlite3")
        source = self.database.with_name("receipt.json")
        source.write_text("{}", encoding="utf-8")
        if self.postgres_dsn:
            before = self.ledger_snapshot()
            with patch.dict(os.environ, TASKS_POSTGRES_DSN=""):
                for args in (("register-project", "LAB", "Lab", "--dri", "Avery"),
                             ("release-event", str(source)), ("notification-event", str(source))):
                    self.assertIn("Set TASKS_POSTGRES_DSN", self.command(*args, status=1))
            self.assertEqual(self.ledger_snapshot(), before)
            return
        for args in (("register-project", "LAB", "Lab", "--dri", "Avery"),
                     ("release-event", str(source)), ("notification-event", str(source))):
            with self.subTest(args=args):
                self.assertIn("Select an initialized task ledger.", self.command(*args, status=1))
                self.assertFalse(self.database.exists())
        source.write_text("{", encoding="utf-8")
        self.assertIn("Expecting property name", self.command("release-event", str(source), status=1))
        self.assertIn("Select an initialized task ledger.", self.command("notification-event", str(source), status=1))
        self.assertFalse(self.database.exists())

    def test_operator_preserves_ledger_permission_errors(self):
        source = self.database.with_name("receipt.json")
        source.write_text("{}", encoding="utf-8")
        target = "tasks_storage.Postgres.connect" if self.postgres_dsn else "tasks_storage.open_sqlite"
        with patch(target, side_effect=PermissionError("Ledger access denied")):
            for args in (("register-project", "LAB", "Lab", "--dri", "Avery"),
                         ("release-event", str(source)), ("notification-event", str(source))):
                self.assertEqual(self.command(*args, status=1), "tasks: Ledger access denied\n")

    def test_operator_receipt_and_registration_schema_checks(self):
        with write(self.db):
            self.db.execute("ALTER TABLE task_steps RENAME TO saved_steps")
            self.db.execute("ALTER TABLE notification_log RENAME TO saved_notifications")
        before = self.ledger_snapshot()
        source = self.database.with_name("receipt.json")
        source.write_text("{}", encoding="utf-8")
        for args in (("register-project", "LAB", "Lab", "--dri", "Avery"), ("release-event", str(source)),
                     ("release-observation", str(source))):
            self.assertIn("incompatible checklist schema", self.command(*args, status=1))
        self.assertIn("before importing notifications", self.command("notification-event", str(source), status=1))
        self.assertEqual(self.ledger_snapshot(), before)

    def test_scheduler_rejects_a_missing_or_incompatible_checklist_without_writes(self):
        self.seed()
        with write(self.db):
            self.db.execute("ALTER TABLE task_steps RENAME TO saved_steps")
        for definition in (None, "task_id INTEGER, position INTEGER, label TEXT",
                           "task_id INTEGER, position INTEGER, label TEXT, checked INTEGER, version INTEGER, "
                           "PRIMARY KEY(task_id, position, version)"):
            with self.subTest(definition=definition):
                with write(self.db):
                    self.db.execute("DROP TABLE IF EXISTS task_steps")
                    if definition:
                        self.db.execute(f"CREATE TABLE task_steps ({definition})")
                before = self.ledger_snapshot()
                errors = self.command("recurring-tick", "--as-of", EARLIER, status=1)
                self.assertIn("missing or incompatible checklist schema", errors)
                self.assertEqual(self.ledger_snapshot(), before)

    def test_reference_audit_failure_rolls_back_the_reference_and_source(self):
        self.seed()
        if self.postgres_dsn:
            import psycopg
            self.db.execute("""
                ALTER TABLE events ADD CONSTRAINT fixture_audit_failure CHECK (
                    json_extract(context, '$.audit.action') IS DISTINCT FROM 'reference-add')
            """)
            failure = self.assertRaisesRegex(psycopg.errors.CheckViolation, "fixture_audit_failure")
        else:
            self.db.execute("""
                CREATE TRIGGER fail_reference_audit BEFORE INSERT ON events
                WHEN json_extract(NEW.context, '$.audit.action') = 'reference-add'
                BEGIN SELECT RAISE(ABORT, 'Fixture audit failure'); END
            """)
            failure = self.assertRaisesRegex(sqlite3.IntegrityError, "Fixture audit failure")
        with failure:
            self.save("link-reference", id=1, by="Avery", label="Fixture source",
                      url="https://github.com/example/tasks/pull/2")
        for table in ("task_references", "task_sources", "sources"):
            self.assertEqual(self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
        self.assertEqual([row[0] for row in self.db.execute("SELECT action FROM events")], ["add"])

    def test_operator_source_delivery_is_idempotent_per_linked_source(self):
        self.seed()
        add_ticket(self.db, "Second ticket", "Morgan", "Verify.")
        for number, owner, kind, key in ((1, "Avery", "github", "example/release#12"), (2, "Morgan", "jira", "DEMO-4")):
            self.save("link-source", id=number, by=owner, kind=kind, key=key, target=f"https://example.org/{number}")
            self.save("watch", id=number, by=owner)
            for _ in range(2):
                self.command("source-event", kind, key, "delivery-4", f"{key} changed.")
        rows = self.db.execute("""
            SELECT watcher, note FROM events JOIN task_watches USING (task_id)
            WHERE action = 'source-event' ORDER BY task_id
        """)
        self.assertEqual([tuple(row) for row in rows], [("Avery", "example/release#12 changed."), ("Morgan", "DEMO-4 changed.")])

    def test_watches_record_actual_private_changes_only(self):
        self.seed()
        self.save("watch", id=1, by="Blake")
        self.save("watch", id=1, by="Blake", clock=LATER)
        self.save("unwatch", id=1, by="Blake", clock=LATER)
        self.save("unwatch", id=1, by="Blake", clock=LATER)

        self.assertEqual(self.events(), [
            ("private", "Blake", "watch", "task_watch", "T-1", EARLIER),
            ("private", "Blake", "unwatch", "task_watch", "T-1", LATER),
        ])
        self.assertEqual(self.rows("SELECT actor, action FROM events"), [("Avery", "add")])

    def test_project_records_operator_change_without_attributing_it_to_dri(self):
        self.seed()
        args = ("register-project", "COURSE", "Fictional course", "--dri", "Blake")
        self.command(*args)
        self.command(*args, clock=LATER)
        self.command(*args[:-1], "Avery", clock=LATER, status=1)
        self.assertEqual(self.events(), [
            ("operator", None, "register-project", "project", "COURSE", EARLIER),
        ])

    def test_recurring_edit_and_scheduler_replay_keep_separate_provenance(self):
        fields = dict(key="fixture-key", title="Check a sample", dri="Avery", step="Check sample.",
                      cadence_hours=1, next_at=EARLIER)
        self.save("recurring-add", **fields)
        self.save("recurring-add", clock=LATER, **fields)
        self.command("recurring-tick", "--as-of", EARLIER, clock=LATER)
        self.command("recurring-tick", "--as-of", EARLIER, clock=LATER)
        with self.assertRaisesRegex(ValueError, "for this owner"):
            self.save("recurring-pause", id=1, by="Blake", clock=LATER)
        self.save("recurring-pause", id=1, by="Avery", clock=LATER)
        self.save("recurring-pause", id=1, by="Avery", clock=LATER)
        self.save("recurring-resume", id=1, by="Avery", next_at="2026-11-21T11:00:00Z", clock=LATER)
        self.save("recurring-cancel", id=1, by="Avery", clock=LATER)
        self.assertEqual(self.events(), [
            ("private", "Avery", "recurring-add", "recurrence", "R-1", EARLIER),
            ("operator", None, "recurring-tick", "recurrence", "R-1", LATER),
            ("private", "Avery", "recurring-pause", "recurrence", "R-1", LATER),
            ("private", "Avery", "recurring-resume", "recurrence", "R-1", LATER),
            ("private", "Avery", "recurring-cancel", "recurrence", "R-1", LATER),
        ])
        self.assertEqual(self.rows("SELECT actor, action FROM events ORDER BY id"),
                             [("Avery", "add"), ("Taskboard", "unpark")])

    def test_operator_settings_and_profile_import_record_no_sensitive_values(self):
        self.seed()
        server = "00000000-0000-0000-0000-000000000001"
        subject = "00000000-0000-0000-0000-000000000002"
        profile = {"ok": True, "data": {"kind": "agent", "name": "Avery", "id": subject,
                                       "description": "A fictional profile description."}}
        mount = "https://board.example.test/tasks/"
        for clock in (EARLIER, LATER):
            with patch("tasks_core.timestamp", return_value=clock):
                if self.postgres_dsn:
                    tasks_service.prepare_postgres(self.dsn, mount, server)
                    tasks_service.bind_owner_on(self.db, server, "agent", subject, "Avery")
                    tasks_service.import_assignee_on(self.db, "Avery", profile, None)
                else:
                    tasks_service.prepare(self.database, mount, server)
                    tasks_service.bind_owner(self.database, server, "agent", subject, "Avery")
                    tasks_service.import_assignee(self.database, "Avery", profile, None)
        if self.postgres_dsn:
            with self.assertRaisesRegex(ValueError, "different URL"):
                tasks_service.prepare_postgres(self.dsn, "https://another.example.test/", server)
        self.assertEqual(tasks_core.live_board_url(self.db), mount)
        self.assertEqual(self.events(), [
            ("operator", None, "set", "board_setting", "live_url", EARLIER),
            ("operator", None, "set", "board_setting", "raft_server_id", EARLIER),
            ("operator", None, "bind-owner", "owner_binding", "Avery", EARLIER),
            ("operator", None, "import-assignee", "assignee_profile", "Avery", EARLIER),
        ])


if __name__ == "__main__":
    unittest.main()
