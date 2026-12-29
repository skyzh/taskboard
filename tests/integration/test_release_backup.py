"""Check that a release snapshot is private and cannot race a serving process."""

from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from taskboard_server.scheduled_work import ownership
from tasks_storage import ScheduleBoard
from tools.release import release_backup
import test_tasks_service


class OfflineBackupTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.ledger = self.root / "ledger"
        self.out = self.root / "snapshot"

    def test_ownership_required_before_opening_the_source(self):
        self.ledger.touch()
        alias = self.root / "link"
        alias.symlink_to(self.ledger)
        with patch.object(release_backup, "open_job_ledger") as connect:
            with self.assertRaises(ValueError):
                release_backup.save_offline_backup(self.ledger, self.out, offline=False)
            with ownership(self.ledger, "process"), self.assertRaises(BlockingIOError):
                release_backup.save_offline_backup(alias, self.out, offline=True)
            connect.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_planned_owner_blocks_staged_upgrade_and_competing_backup(self):
        from taskboard_server import migrate
        from tasks_storage import worker_runtime

        with closing(sqlite3.connect(self.ledger)) as db:
            db.execute("CREATE TABLE sample (id INTEGER)")
        self.out.touch(mode=0o600)
        with ownership(self.ledger, "process"), closing(worker_runtime(self.ledger)) as runtime:
            with patch("tasks_service.serve") as launch, self.assertRaises(SystemExit) as stopped:
                migrate.main(["--db", str(self.ledger), "--portal-reader", "app-upgrade"])
            self.assertEqual(stopped.exception.code, 1)
            launch.assert_not_called()
            with self.assertRaises(BlockingIOError):
                release_backup.save_reserved_snapshot(self.ledger, self.out)
            release_backup.save_reserved_snapshot(self.ledger, self.out, runtime=runtime)
        with closing(sqlite3.connect(self.out)) as restored:
            self.assertEqual(restored.execute("SELECT COUNT(*) FROM sample").fetchone(), (0,))

    def test_empty_database_fails_and_releases_ownership(self):
        self.ledger.touch()
        with self.assertRaises(ValueError):
            release_backup.save_offline_backup(self.ledger, self.out, offline=True)
        with ownership(self.ledger, "process"):
            self.assertFalse(self.out.exists())

    def test_sqlite_snapshot_keeps_the_ticket_and_never_overwrites(self):
        board = test_tasks_service.TasksServiceTest()
        self.addCleanup(board.doCleanups)
        board.setUp()
        client, _ = board.login(board.app(), "Avery")
        board.action(client, "create-task", {"title": "Offline sample", "step": "Read."})
        release_backup.save_offline_backup(board.database, self.out, offline=True)
        self.assertEqual(self.out.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            release_backup.save_offline_backup(board.database, self.out, offline=True)
        with closing(sqlite3.connect(self.out)) as restored:
            self.assertEqual(restored.execute("SELECT title FROM tasks").fetchall(), [("Offline sample",)])

    def test_missing_dump_adapter_does_not_open_the_board(self):
        target = ScheduleBoard(self.root / "plan", "fixture")
        with patch.object(release_backup, "open_job_ledger") as connect, self.assertRaises(ValueError):
            release_backup.save_offline_backup(target, self.out, offline=True)
        connect.assert_not_called()


class BackupAdapterTest(test_tasks_service.BackendTestCase):
    def test_adapter_failure_never_publishes_or_repeats_diagnostics(self):
        board = test_tasks_service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        board.app()
        output = board.scratch / "snapshot"

        def failed(db, stream):
            stream.write(b"PGDMP")
            raise RuntimeError("private diagnostic")

        target = ScheduleBoard(board.scratch / "plan", board.postgres_dsn or "unused")
        with patch.object(release_backup, "open_job_ledger", side_effect=lambda *a, **kw: board.connect()):
            with self.assertRaisesRegex(ValueError, "^Cannot back up the initialized offline board.$"):
                release_backup.save_offline_backup(target, output, offline=True, dump=failed)
            self.assertFalse(output.exists())
            release_backup.save_offline_backup(target, output, offline=True, dump=lambda db, f: f.write(b"PGDMPdata"))
        self.assertEqual(output.read_bytes(), b"PGDMPdata")
