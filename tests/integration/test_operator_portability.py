"""Run the same local operator commands against either configured ledger."""

from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import json
from unittest.mock import patch
from uuid import UUID

from taskboard_cli import main
from tasks_storage import write
import test_tasks_service as fixtures
from watches import link_source


class OperatorPortabilityTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.board.seed_ticket("Sample", dri="Avery", step="Check.")

    def command(self, *args, data=None, status=0):
        errors = StringIO()
        with self.board.operator_args() as options, patch("sys.stdin", StringIO(json.dumps(data))), \
                redirect_stdout(StringIO()), redirect_stderr(errors):
            self.assertEqual(main([*options, *args]), status, errors.getvalue())
        return errors.getvalue()

    def test_binding_and_import_preserve_identity_and_audit_only_changes(self):
        subject = str(UUID(int=40))
        profile = {"ok": True, "data": {"kind": "agent", "id": subject, "name": "Avery"}}
        bind = ("bind-owner", "--kind", "agent", "--subject", subject, "--ledger-key", "Avery")
        for _ in range(2):
            self.command(*bind, "--server", fixtures.SERVER)
            self.command("import-assignee", "Avery", data=profile)
        self.assertIn("another Raft Server", self.command(*bind, "--server", str(UUID(int=42)), status=1))
        profile["data"]["id"] = str(UUID(int=41))
        self.assertIn("different verified identity", self.command("import-assignee", "Avery", data=profile, status=1))
        with closing(self.board.connect()) as db:
            rows = db.execute("""SELECT operation FROM audit_events
                                 WHERE operation IN ('bind-owner', 'import-assignee') ORDER BY id""")
            self.assertEqual([r[0] for r in rows], ["bind-owner", "import-assignee"])
            for table in ("board_principals", "board_assignee_imports"):
                self.assertEqual(db.execute(f"SELECT subject FROM {table} WHERE ledger_key='Avery'").fetchone()[0], subject)

    def test_refuse_malformed_settings_without_binding(self):
        with closing(self.board.connect()) as db, write(db):
            db.execute("ALTER TABLE board_settings ADD COLUMN unexpected TEXT")
        message = self.command("bind-owner", "--server", fixtures.SERVER, "--kind", "agent",
                               "--subject", str(UUID(int=40)), "--ledger-key", "Avery", status=1)
        self.assertIn("board_settings", message)
        with closing(self.board.connect()) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM board_principals WHERE ledger_key='Avery'").fetchone())

    def test_source_event_is_idempotent(self):
        with closing(self.board.connect()) as db, write(db):
            link_source(db, 1, "jira", "DEMO-4", "https://example.org/4")
        for _ in range(2):
            self.command("source-event", "jira", "DEMO-4", "delivery-4", "Changed.")
        with closing(self.board.connect()) as db:
            rows = db.execute("SELECT task_id, note FROM events WHERE action='source-event'")
            self.assertEqual([tuple(row) for row in rows], [(1, "Changed.")])
