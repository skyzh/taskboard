from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from taskboard_server import ready_backlog_state as backlog


class ReadyBacklogStateTest(unittest.TestCase):
    postgres_dsn = None

    def setUp(self):
        if self.postgres_dsn:
            import test_tasks_service as fixture

            self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
            self.addCleanup(self.board.doCleanups)
            self.board.setUp()
            self.board.app()
            return
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "sender.sqlite"

    @contextmanager
    def state(self):
        if self.postgres_dsn:
            from taskboard_server.sender_journal import Journal

            with closing(self.board.connect()) as db:
                yield Journal(db, "recipient")
        else:
            with closing(sqlite3.connect(self.path)) as db:
                yield db

    def unexpected_document(self, _episode):
        self.fail("An unchanged threshold episode must not build a new document.")

    def test_saves_exact_document_and_retry_across_restart_and_acceptance(self):
        document = b'{ "externalEventId": "T-1", "summary": "Saved JSON", "kind": "event"}\n'
        with self.state() as state:
            backlog.initialize(state)
            self.assertIsNone(backlog.observe(state, "T", False, make_document=self.unexpected_document))
            episode = backlog.observe(state, "T", True, make_document=lambda _: document)
            self.assertEqual((episode.episode, episode.document), (1, document))
            self.assertTrue(episode.pending)
            self.assertTrue(backlog.retry(state, "T", episode.episode, 120))
            self.assertTrue(backlog.retry(state, "T", episode.episode, 110))

        with self.state() as state:
            backlog.initialize(state)
            episode = backlog.observe(state, "T", True, make_document=self.unexpected_document)
            self.assertEqual((episode.document, episode.retry_at), (document, 120))
            self.assertTrue(episode.pending)
            self.assertTrue(backlog.accept(state, "T", episode.episode))
            self.assertFalse(backlog.accept(state, "T", episode.episode))
            self.assertFalse(backlog.retry(state, "T", episode.episode, 130))

        with self.state() as state:
            episode = backlog.observe(state, "T", True, make_document=self.unexpected_document)
            self.assertEqual((episode.episode, episode.document, episode.retry_at), (1, document, 0))
            self.assertTrue(episode.active)
            self.assertTrue(episode.accepted)
            self.assertFalse(episode.pending)
            closed = backlog.observe(state, "T", False, make_document=self.unexpected_document)
            self.assertTrue(closed.accepted)
            self.assertFalse(closed.active)
            fresh = backlog.observe(state, "T", True, make_document=lambda number: f'{{"episode":{number}}}'.encode())
            self.assertEqual((fresh.episode, fresh.document), (2, b'{"episode":2}'))
            self.assertTrue(fresh.pending)

    def test_rearms_after_a_low_sample_and_isolates_projects_and_stale_receipts(self):
        def document(number):
            return f'{{"episode": {number}}}'.encode()

        with self.state() as state:
            backlog.initialize(state)
            first = backlog.observe(state, "T", True, make_document=document)
            other = backlog.observe(state, "OPS", True, make_document=document)
            self.assertEqual((first.episode, other.episode), (1, 1))
            self.assertTrue(backlog.retry(state, "T", first.episode, 120))
            closed = backlog.observe(state, "T", False, make_document=self.unexpected_document)
            self.assertEqual((closed.episode, closed.document, closed.retry_at), (1, first.document, 0))
            self.assertFalse(closed.active)
            self.assertFalse(closed.pending)
            self.assertFalse(backlog.accept(state, "T", first.episode))
            self.assertFalse(backlog.retry(state, "T", first.episode, 150))
            self.assertEqual(backlog.observe(state, "T", False, make_document=self.unexpected_document), closed)
            self.assertEqual(backlog.read(state, "OPS"), other)

        with self.state() as state:
            second = backlog.observe(state, "T", True, make_document=document)
            self.assertEqual((second.episode, second.document), (2, document(2)))
            self.assertTrue(second.pending)
            self.assertFalse(backlog.accept(state, "T", first.episode))
            self.assertFalse(backlog.retry(state, "T", first.episode, 150))
            self.assertEqual(backlog.read(state, "T"), second)
            self.assertTrue(backlog.accept(state, "OPS", other.episode))
            self.assertTrue(backlog.read(state, "T").pending)

    def test_invalid_document_preserves_the_closed_episode(self):
        with self.state() as state:
            backlog.initialize(state)
            backlog.observe(state, "T", True, make_document=lambda _: b"{}")
            closed = backlog.observe(state, "T", False, make_document=self.unexpected_document)
            with self.assertRaises(ValueError):
                backlog.observe(state, "T", True, make_document=lambda _: b"[]")
            self.assertEqual(backlog.read(state, "T"), closed)
            reopened = backlog.observe(state, "T", True, make_document=lambda _: b'{"summary":"Ready"}')
            self.assertEqual(reopened.episode, 2)
