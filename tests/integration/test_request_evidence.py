"""Signed Inbox rechecks use only current, sender-readable request evidence."""

from contextlib import closing
from unittest.mock import Mock, patch

import test_tasks_service as service
import tasks_ring1 as ring1
from tasks_storage import write
from taskboard_server.inbox_batch import select_batch_members
from taskboard_server.request_evidence import Connector


class RequestEvidenceTest(service.BackendTestCase):
    def setUp(self):
        self.board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.read = Mock(return_value="2026-04-01T11:01:00Z")
        self.readers = {"T": [
            Connector("pull", "https://github.com/example/board/pull/", self.read),
            Connector("reply", "https://discuss.example.test/topic/", self.read),
        ]}
        self.app = self.board.app(evidence_readers=self.readers)
        self.owner, self.key = self.board.login(self.app, "Avery")
        self.other, _ = self.board.login(self.app, "Blake")
        _, self.human = self.board.login(self.app, "Sam")
        self.action = self.board.action

    def cue(self, client):
        with patch("tasks_core.timestamp", return_value="2026-04-01T11:05:00Z"):
            return self.action(client, "my-next", query_string={"timed_ask_rechecks": "true"}).get("ask_recheck")

    def batch(self, observed=()):
        with closing(self.board.connect()) as db:
            members, *_ = select_batch_members(
                db, service.ORIGIN + service.BASE, self.key, "T", "2026-04-01T11:05:00Z",
                observed=lambda kind, key: key in observed, allows_ready=lambda event: True,
                evidence_readers=self.readers,
            )
            return [item.key for item in members if item.kind == "ask_recheck"]

    def send(self, url, *, decision=False):
        with patch("tasks_core.timestamp", return_value="2026-04-01T11:00:00Z"):
            ticket = self.action(self.owner, "create-task", {
                "title": "Check the sample", "step": "Check the format.", "project": "T",
            })["receipt"].split()[0]
            draft = {"id": ticket, "url": url, "options": '["Keep it"]'}
            self.action(self.owner, "advance-task", {
                "id": ticket, "transition": "start", "note": "Prepare the choices.",
            })
            if decision:
                self.action(self.owner, "advance-task", {
                    **draft, "transition": "assign-human", "on": self.human, "note": "Choose the format.",
                })
            else:
                self.action(self.owner, "raise-attention", {
                    **draft, "recipient": self.human, "intent": "ask", "reason": "Private choice",
                })
                self.action(self.owner, "advance-task", {
                    "id": ticket, "transition": "done", "note": "Format checked.",
                })
            return ticket

    def test_repeated_change_and_access_loss(self):
        ticket = self.send("https://github.com/example/board/pull/27")
        notice = self.cue(self.owner)
        self.assertEqual(notice["ticket"], ticket)
        self.assertEqual(notice["question"], "Linked pull request changed.")
        self.assertEqual(self.cue(self.owner), notice)
        self.assertEqual(self.batch(), [notice["cue_key"]])
        self.assertEqual(self.batch([notice["cue_key"]]), [])
        self.read.assert_called_with(self.key, "27")
        self.assertNotIn("Private choice", str(notice))
        self.assertNotIn("github.com", str(notice))
        self.assertIsNone(self.cue(self.other))
        cue = {"cue_key": notice["cue_key"]}
        self.action(self.owner, "acknowledge-ask-recheck", cue)
        self.assertIsNone(self.cue(self.owner))
        self.read.return_value = "2026-04-01T11:02:00Z"
        newer = self.cue(self.owner)
        self.assertNotEqual(newer["cue_key"], notice["cue_key"])
        self.assertEqual(self.batch(), [newer["cue_key"]])
        self.read.side_effect = PermissionError()
        self.assertEqual(self.batch(), [])
        self.assertIsNone(self.cue(self.owner))
        self.action(self.owner, "acknowledge-ask-recheck", {"cue_key": newer["cue_key"]}, status=404)

    def test_reply(self):
        self.send("https://discuss.example.test/topic/37", decision=True)
        self.assertEqual(self.cue(self.owner)["question"], "Linked discussion received a reply.")
        self.read.assert_called_with(self.key, "37")

    def test_unconfigured_or_inaccessible_link(self):
        self.send("https://github.com/other/repo/pull/27")
        self.assertIsNone(self.cue(self.owner))
        self.read.assert_not_called()
        self.send("https://discuss.example.test/topic/abc", decision=True)
        for value in (None, "invalid", "2026-04-01T10:59:00Z", "2026-04-01T11:10:00Z"):
            self.read.return_value = value
            self.assertIsNone(self.cue(self.owner))
        self.read.assert_called_with(self.key, "abc")
        self.readers.clear()
        self.read.reset_mock()
        self.assertIsNone(self.cue(self.owner))
        self.read.assert_not_called()

    def test_lost_board_access_prevents_the_read_itself(self):
        self.send("https://github.com/example/board/pull/27")
        self.assertIsNotNone(self.cue(self.owner))
        with closing(self.board.connect()) as db, write(db):
            ring1.mark_private(db, "T", [self.human])
        self.read.reset_mock()
        self.assertEqual(self.batch(), [])
        self.read.assert_not_called()
