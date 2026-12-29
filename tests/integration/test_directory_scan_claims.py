"""The claim outlives a failed poll, process restart or competing service."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from threading import Barrier

import test_tasks_service as fixture
from taskboard_server import runtime_directory as directory
import tasks_storage


class ScanClaimsTest(fixture.BackendTestCase):
    def setUp(self):
        board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        board.setUp()
        self.addCleanup(board.doCleanups)
        self.board = board
        board.app()
        self.slot = datetime(2026, 12, 29, 17, tzinfo=timezone.utc)

    def test_race_and_reopen(self):
        barrier = Barrier(2)

        def claim(_):
            with closing(self.board.connect()) as db:
                barrier.wait(timeout=10)
                try:
                    directory._claim_scan(db, "one", self.slot)
                except directory.ScanAlreadyClaimed:
                    return False
                self.assertFalse(db.in_transaction)
                return True

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(claim, range(2)), [True, False])
        with closing(self.board.connect()) as db:
            for offset in (-1, 0):
                with self.assertRaises(directory.ScanAlreadyClaimed):
                    directory._claim_scan(db, "one", self.slot + timedelta(minutes=offset))
            directory._claim_scan(db, "two", self.slot)
            directory._claim_scan(db, "one", self.slot + timedelta(minutes=1))
        self.assertFalse(list(self.board.scratch.rglob("directory-scans.sqlite")))

    def test_outer_transaction_cannot_undo_a_claim(self):
        with closing(self.board.connect()) as db:
            with tasks_storage.write(db), self.assertRaises(directory.DirectoryError):
                directory._claim_scan(db, "one", self.slot)
            directory._claim_scan(db, "one", self.slot)
