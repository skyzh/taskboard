"""Explicit replay for an isolated PostgreSQL test cluster on a local Unix socket."""

import os
from pathlib import Path
import re
from shutil import which
import subprocess
import unittest

from tasks_storage import ScheduleBoard
from tools.release.release_backup import save_offline_backup
import test_tasks_service


def dump_fixture(db, output):
    info = db.connection.info
    schema = db.execute("SELECT current_schema()").fetchone()[0]
    if not Path(info.host).is_absolute() or not re.fullmatch(r"[a-z_][a-z0-9_]*", schema):
        raise ValueError("Use one disposable schema on a local Unix socket.")
    # Use only the connected fixture endpoint. Never pass the DSN, the parent
    # environment, password files or driver diagnostics to the release runner.
    environment = dict(PGHOST=info.host, PGUSER=info.user, PGDATABASE=info.dbname,
                       PGPORT=str(info.port), PGPASSFILE=os.devnull)
    subprocess.run([which("pg_dump"), "--no-password", "--format=custom", "--schema", schema],
                   env=environment, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL,
                   check=True, timeout=60)


class DumpFixtureTest(unittest.TestCase):
    def test_dump_and_read_disposable_ticket(self):
        from psycopg.conninfo import conninfo_to_dict

        dsn = os.environ["TASKBOARD_TEST_POSTGRES_DSN"]
        fields = conninfo_to_dict(dsn)
        if (fields.keys() != {"user", "host", "port", "dbname"} or "," in fields["host"]
                or not Path(fields["host"]).is_absolute()):
            self.fail("Run only on a disposable local socket with explicit connection fields.")
        if not which("pg_dump") or not which("pg_restore"):
            self.fail("Install matching PostgreSQL client tools for this replay.")
        from postgres_fixture import disposable_schema

        board = test_tasks_service.TasksServiceTest(postgres_dsn=dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        client, _ = board.login(board.app(), "Avery")
        board.action(client, "create-task", {"title": "Offline fixture sample", "step": "Read."})
        empty = ScheduleBoard(board.scratch / "empty", disposable_schema(dsn, self.addCleanup))
        target = ScheduleBoard(board.scratch / "plan", board.postgres_dsn)
        output = board.scratch / "archive"
        with self.assertRaisesRegex(ValueError, "Cannot back up"):
            save_offline_backup(empty, output, offline=True, dump=dump_fixture)
        self.assertFalse(output.exists())
        save_offline_backup(target, output, offline=True, dump=dump_fixture)
        original = output.read_bytes()
        with self.assertRaises(FileExistsError):
            save_offline_backup(target, output, offline=True, dump=dump_fixture)
        self.assertEqual(output.read_bytes(), original)
        rows = subprocess.check_output([which("pg_restore"), "--data-only", "--table=tasks", "--file=-", output],
                                       env={}, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        self.assertIn(b"Offline fixture sample", rows)
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)
