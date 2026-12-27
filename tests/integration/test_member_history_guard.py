"""Run with TASKBOARD_TEST_POSTGRES_DSN only in a disposable test cluster."""
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import os
import sys
import unittest
from unittest.mock import patch

import taskboard_server
from taskboard_server import known_history, migrate
import tasks_service
from tasks_storage import has_table, write
import test_tasks_service as fixture


class MemberHistoryGuard(unittest.TestCase):
    def test_sqlite(self):
        self.exercise(None)

    @unittest.skipUnless(os.environ.get("TASKBOARD_TEST_POSTGRES_DSN"), "requires disposable PostgreSQL")
    def test_postgres(self):
        self.exercise(os.environ["TASKBOARD_TEST_POSTGRES_DSN"])

    def exercise(self, dsn):
        board = fixture.TasksServiceTest(postgres_dsn=dsn)
        board.setUp()
        self.addCleanup(board.doCleanups)
        config = board.scratch / "startup.toml"
        config.write_text('[initial_project]\nprefix = "T"\ntitle = "Taskboard"\n')
        config.with_name("index.html").touch()
        args = ["--postgres"] if dsn else ["--db", str(board.database)]
        args += ["--config", str(config)]
        env = {
            "TASKS_PUBLIC_URL": fixture.ORIGIN + fixture.BASE,
            "TASKS_PORTAL_UPSTREAM_TOKEN": fixture.PORTAL_FIXTURE,
            "TASKS_RAFT_SERVER_ID": fixture.SERVER,
            "TASKS_RAFT_CLIENT_ID": fixture.CLIENT,
            "TASKS_RAFT_CLIENT_SECRET": "synthetic-fixture-only",
            "TASKS_TEAM_DRI_PROJECT": "T",
        }
        expected = "main"
        if dsn:
            env["TASKS_POSTGRES_DSN"] = board.postgres_dsn
            with closing(board.connect()) as db:
                expected = db.execute("SELECT current_schema()").fetchone()[0]

        def run(command, schema=None, refuse=False):
            settings = dict(env)
            if schema is not None:
                settings[known_history.REQUIRE] = schema
            errors = StringIO()
            with patch.dict(os.environ, settings, clear=True), redirect_stderr(errors), redirect_stdout(StringIO()):
                if command == "serve":
                    with (patch.object(sys, "argv", ["taskboard-serve", *args]),
                          patch.object(tasks_service, "DIST", config.parent),
                          patch("tasks_service.socket"), patch("waitress.serve") as serve):
                        if refuse:
                            with self.assertRaisesRegex(ValueError, known_history.REQUIRE):
                                taskboard_server.main()
                            serve.assert_not_called()
                        else:
                            taskboard_server.main()
                            serve.assert_called_once()
                elif refuse:
                    with self.assertRaises(SystemExit) as stopped:
                        migrate.main([*args, command])
                    self.assertEqual(stopped.exception.code, 1)
                    self.assertIn(known_history.REQUIRE, errors.getvalue())
                else:
                    self.assertEqual(migrate.main([*args, command]), 0, errors.getvalue())

        for command in ("serve", "upgrade"):
            run(command, expected, refuse=True)
        if not dsn:
            self.assertFalse(board.database.exists())
        with patch.object(known_history, "require", side_effect=AssertionError("unexpected inspection")):
            run("upgrade")
            run("serve")
            run("check")
        for command in ("serve", "upgrade", "check"):
            run(command, expected)
            for wrong in ("", "other", " " + expected):
                run(command, wrong, refuse=True)
        auto = config.read_text()
        config.write_text(auto + '[schema]\nstartup = "validate-only"\n')
        run("serve", expected)
        run("serve", "other", refuse=True)
        config.write_text(auto)
        with closing(board.connect()) as db, write(db):
            db.execute("DROP TABLE inbox_wake_members" + (" CASCADE" if dsn else ""))
        with patch.object(migrate, "prepare_connection", side_effect=AssertionError("entered preparation")):
            for command in ("serve", "upgrade", "check"):
                run(command, expected, refuse=True)
        with closing(board.connect()) as db:
            self.assertFalse(has_table(db, "inbox_wake_members"))
        run("serve")
        with closing(board.connect()) as db:
            self.assertTrue(has_table(db, "inbox_wake_members"))
