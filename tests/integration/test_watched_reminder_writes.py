"""Signed reminder readback and drift after server startup."""

from contextlib import closing
from unittest.mock import patch

import test_tasks_service as fixture
from taskboard_server.unified_inbox import WATCHED_DEFERRALS, save_reminder
from tasks_storage import write
from tasks_storage_import import import_snapshot


class ReminderWritesTest(fixture.BackendTestCase):
    def setUp(self):
        board = self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        board.setUp()
        self.addCleanup(board.doCleanups)
        app = board.app(portal_reader=True)
        author, _ = board.login(app, "Avery")
        viewers = [board.login(app, name) for name in ("Sam", "Quinn")]
        board.action(author, "create-task", {"project": "T", "title": "Watch", "step": "Read."})
        for viewer, _ in viewers:
            board.call(viewer, "/api/v1/tasks/T-1/watch", method="POST", json={"watch": True})
        board.action(author, "record-activity", {"id": "T-1", "note": "Update"})
        event, = board.action(author, "task-activity", query_string={"id": "T-1", "limit": 1})["items"]
        self.sam, self.quinn = [v for v, _ in viewers]
        self.path = f"/api/v1/notifications/watched/{event['id']}"
        self.put(date="2099-01-01")
        board.call(self.quinn, self.path + "/reminder", method="PUT", json={"at": "2099-01-02T01:02:03Z"})

    def put(self, status=200, **body):
        return self.board.call(self.sam, self.path + "/reminder", method="PUT", json=body, status=status)

    def dates(self, expected):
        for viewer, value in ((self.sam, expected), (self.quinn, "2099-01-02T01:02:03Z")):
            item, = self.board.call(viewer, "/api/v1/notifications/inbox", query_string={
                "view": "unified", "scope": "all", "state": "active", "type": "watched",
            }).json["items"]
            self.assertEqual(item["remind_on"], value)

    def revisions(self):
        with closing(self.board.connect()) as db:
            return [list(map(tuple, db.execute(sql))) for sql in (
                "SELECT value FROM board_settings WHERE key='revision'",
                "SELECT project, revision FROM project_ring1 ORDER BY project",
            )]

    def rejected(self):
        b = self.board
        if not self.postgres_dsn:
            before = b.database.read_bytes()
            with patch("tasks_storage_import.prepare_postgres", side_effect=AssertionError):
                with self.assertRaisesRegex(ValueError, "watched_notification_deferrals"):
                    import_snapshot(b.database, "unused")
        for mode in ("check", "check-upgrade", "upgrade"):
            with self.assertRaisesRegex(ValueError, "watched_notification_deferrals"):
                b.app(schema_operation=mode)
        if not self.postgres_dsn:
            self.assertEqual(before, b.database.read_bytes())

    def rebuild(self, db, column):
        db.execute("ALTER TABLE watched_notification_deferrals RENAME TO old_dates")
        db.execute(WATCHED_DEFERRALS.replace("remind_on TEXT NOT NULL", "remind_on " + column))
        db.execute("INSERT INTO watched_notification_deferrals SELECT * FROM old_dates")
        db.execute("DROP TABLE old_dates")

    def test_equivalent_schema_and_retries(self):
        with closing(self.board.connect()) as db, write(db):
            if self.postgres_dsn:
                db.execute("ALTER TABLE watched_notification_deferrals RENAME CONSTRAINT "
                           "watched_notification_deferrals_pkey TO reminder_key")
            else:
                self.rebuild(db, "TEXT COLLATE BINARY NOT NULL")
        self.board.app(schema_operation="upgrade")
        for value in ("2100-01-01", None):
            before = self.revisions()
            self.put(date=value)
            self.dates(value)
            after = self.revisions()
            self.assertNotEqual(after, before)
            self.put(date=value)
            self.assertEqual(self.revisions(), after)
            self.dates(value)

    def test_unrelated_database_error_propagates(self):
        if self.postgres_dsn:
            from psycopg.errors import UndefinedTable as MissingTable
        else:
            from sqlite3 import OperationalError as MissingTable
        before = self.revisions()
        with closing(self.board.connect()) as db, self.assertRaises(MissingTable), write(db):
            db.execute("DROP TABLE watched_notification_deferrals")
            save_reminder(db, "Sam", 1, "2100-01-01")
        self.assertEqual(self.revisions(), before)
        self.dates("2099-01-01")

    def test_restrictive_constraint(self):
        with closing(self.board.connect()) as db, write(db):
            if self.postgres_dsn:
                db.execute("ALTER TABLE watched_notification_deferrals ADD CHECK (remind_on < '2100')")
            else:
                self.rebuild(db, "TEXT NOT NULL CHECK (remind_on < '2100')")
        before = self.revisions()
        response = self.put(409, date="2100-01-01")
        self.assertNotIn(b"2099", response.data)
        self.dates("2099-01-01")
        self.assertEqual(self.revisions(), before)
        self.rejected()

    def test_suppressed_writes(self):
        with closing(self.board.connect()) as db, write(db):
            if self.postgres_dsn:
                db.execute("CREATE FUNCTION ignore_date() RETURNS trigger LANGUAGE plpgsql AS "
                           "'BEGIN RETURN NULL; END;'")
                db.execute("CREATE TRIGGER ignore_date BEFORE UPDATE OR DELETE ON watched_notification_deferrals "
                           "FOR EACH ROW EXECUTE FUNCTION ignore_date()")
            else:
                for verb in ("UPDATE", "DELETE"):
                    db.execute(f"CREATE TRIGGER skip_{verb} BEFORE {verb} ON watched_notification_deferrals "
                               "BEGIN SELECT RAISE(IGNORE); END")
        before = self.revisions()
        self.put(409, date="2100-01-01")
        self.put(409, date=None)
        self.board.call(self.sam, self.path + "/acknowledge?view=unified", method="POST", status=409)
        self.dates("2099-01-01")
        self.assertEqual(self.revisions(), before)
        self.rejected()

    def test_suppressed_insert(self):
        self.put(date=None)
        with closing(self.board.connect()) as db, write(db):
            if self.postgres_dsn:
                db.execute("CREATE FUNCTION skip_insert() RETURNS trigger LANGUAGE plpgsql AS "
                           "'BEGIN RETURN NULL; END;'")
                db.execute("CREATE TRIGGER skip_insert BEFORE INSERT ON watched_notification_deferrals "
                           "FOR EACH ROW EXECUTE FUNCTION skip_insert()")
            else:
                db.execute("CREATE TRIGGER skip_insert BEFORE INSERT ON watched_notification_deferrals "
                           "BEGIN SELECT RAISE(IGNORE); END")
        before = self.revisions()
        self.put(409, at="2100-01-01T00:00:00Z")
        self.dates(None)
        self.assertEqual(self.revisions(), before)

    def test_rewritten_update_rolls_back_even_with_positive_rowcount(self):
        with closing(self.board.connect()) as db, write(db):
            if self.postgres_dsn:
                db.execute("""CREATE FUNCTION rewrite_day() RETURNS trigger LANGUAGE plpgsql AS $$
                              BEGIN NEW.remind_on := '2099-12-12'; RETURN NEW; END; $$""")
                db.execute("CREATE TRIGGER rewrite_day BEFORE UPDATE ON watched_notification_deferrals "
                           "FOR EACH ROW EXECUTE FUNCTION rewrite_day()")
            else:
                db.execute("""CREATE TRIGGER rewrite_day AFTER UPDATE ON watched_notification_deferrals
                              WHEN NEW.remind_on <> '2099-12-12' BEGIN
                                UPDATE watched_notification_deferrals SET remind_on='2099-12-12'
                                WHERE recipient=NEW.recipient AND event_id=NEW.event_id;
                              END""")
        before = self.revisions()
        self.put(409, date="2100-01-01")
        self.dates("2099-01-01")
        self.assertEqual(self.revisions(), before)

    def test_comments_and_redundant_indexes(self):
        with closing(self.board.connect()) as db, write(db):
            if self.postgres_dsn:
                db.execute("""COMMENT ON TABLE watched_notification_deferrals IS 'check'""")
            else:
                self.rebuild(db, 'TEXT /* CHECK (x) */ COLLATE -- conflict\n "BINARY" NOT NULL')
            db.execute('CREATE UNIQUE INDEX "check" ON watched_notification_deferrals(recipient, event_id)')
            db.execute("CREATE INDEX by_day ON watched_notification_deferrals(remind_on)")
        for mode in ("check", "check-upgrade", "upgrade"):
            self.board.app(schema_operation=mode)
        self.put(at="2099-04-05T13:14:15Z")
        self.dates("2099-04-05T13:14:15Z")
        self.put(date=None)
        self.dates(None)
        self.put(date="2100-01-01")
        self.dates("2100-01-01")
        self.board.call(self.sam, self.path + "/acknowledge?view=unified", method="POST")
        after = self.revisions()
        self.board.call(self.sam, self.path + "/acknowledge?view=unified", method="POST")
        self.assertEqual(after, self.revisions())
        self.put(409, date="2100-01-02")
        with closing(self.board.connect()) as db:
            dates = db.execute("SELECT remind_on FROM watched_notification_deferrals").fetchall()
        self.assertEqual([row[0] for row in dates], ["2099-01-02T01:02:03Z"])

    def test_restrictive_indexes(self):
        for definition in ("UNIQUE INDEX bad ON watched_notification_deferrals(recipient)",
                           "UNIQUE INDEX bad ON watched_notification_deferrals(recipient, event_id) WHERE event_id > 0",
                           "INDEX bad ON watched_notification_deferrals(lower(recipient))",
                           "UNIQUE INDEX bad ON watched_notification_deferrals(recipient COLLATE "
                           + ('"C"' if self.postgres_dsn else 'NOCASE') + ", event_id)"):
            with self.subTest(definition=definition):
                with closing(self.board.connect()) as db, write(db):
                    db.execute("CREATE " + definition)
                try:
                    self.rejected()
                finally:
                    with closing(self.board.connect()) as db, write(db):
                        db.execute("DROP INDEX bad")
                self.dates("2099-01-01")

    def test_real_check_after_quoted_comment_marker(self):
        with closing(self.board.connect()) as db, write(db):
            if self.postgres_dsn:
                db.execute('ALTER TABLE watched_notification_deferrals ADD CONSTRAINT "/*" CHECK (true)')
            else:
                self.rebuild(db, 'TEXT NOT NULL CONSTRAINT "--" CHECK /* comment */ (1)')
        self.rejected()
        self.dates("2099-01-01")
