"""Exercise the merge notice workflow against a disposable Taskboard ledger."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import unittest
from unittest.mock import patch

from signal_ledger import add_ticket, transition
from test_shared_signal_outbox import SignalFixture
from taskboard_server import merge_signal as tasks_merge_signal
from tasks_core import get_task


BOARD = "https://board.example.test/tasks"
FIRST = "a" * 40
SECOND = "b" * 40
SQUASH = "c" * 40


class MergeSignalTest(SignalFixture):
    def setUp(self):
        super().setUp()
        self.outbox = self.folder / "merges.sqlite3"

    def signal(self, *args, status=0, board=BOARD):
        argv = ["merge-signal", *self.storage_args(self.outbox), "--board-url", board, *args]
        output, errors = StringIO(), StringIO()
        with patch("sys.argv", argv), redirect_stdout(output), redirect_stderr(errors):
            self.assertEqual(tasks_merge_signal.main(), status, errors.getvalue())
        return json.loads(output.getvalue()) if status == 0 else errors.getvalue()

    def create(self, title):
        add_ticket(self.db, title, "Avery", "Check the result.")

    def merge_activity(self, ticket, action, candidate=FIRST, squash=None, actor="Avery"):
        payload = {"schema": "taskboard-merge/v1", "action": action, "candidate": candidate, "target": "main"}
        if squash is not None:
            payload["squash"] = squash
        transition(self.db, "log", ticket, "Record the exact merge activity.", by=actor, details=json.dumps(payload))

    def accept(self, ticket, candidate=FIRST, squash=SQUASH):
        self.merge_activity(ticket, "submit", candidate)
        self.merge_activity(ticket, "review", candidate, actor="Casey")
        self.merge_activity(ticket, "merged", candidate, squash)

    def test_notice_follows_current_owner_and_deduplicates_the_landed_commit(self):
        self.create("A first change")
        self.create("Another ticket for the same change")
        self.assertEqual(self.signal("init")["after_event"], 2)
        if self.postgres_dsn:
            self.assertFalse(self.outbox.exists())
        else:
            self.assertEqual(self.outbox.stat().st_mode & 0o777, 0o600)
        self.merge_activity(1, "submit")
        self.merge_activity(1, "review", actor="Casey")
        transition(self.db, "log", 1, "CI passed. PR closed without a merge.")
        self.assertEqual(self.signal("pending")["pending"], [])

        self.merge_activity(1, "merged", squash=SQUASH)
        original = self.signal("pending")["pending"][0]
        self.merge_activity(1, "merged", squash=SQUASH)
        self.accept(1, SECOND)
        self.accept(2)
        offers = self.signal("pending")["pending"]
        self.assertEqual([notice["task_id"] for notice in offers], ["T-1", "T-2"])
        self.assertEqual(offers[0], original)
        self.assertEqual(offers[1]["squash"], SQUASH)

        transition(self.db, "transfer", 1, "Blake handles the follow-up.", dri="Blake")
        event = str(original["event_id"])
        transferred = self.signal("pending", "--event-id", event)["pending"]
        self.assertEqual(transferred, [{**original, "owner": "Blake"}])
        self.assertEqual(transferred[0]["task_url"], f"{BOARD}/#task-1")
        task = get_task(self.db, 1)
        self.assertEqual((task["state"], task["dri"]), ("ready", "Blake"))
        offered = self.signal("export-log", "--event-id", event)
        self.assertTrue(offered["pending"])
        self.assertEqual(offered["recipient"], "Blake")
        self.assertEqual(offered["observations"], {})
        before = self.ledger_snapshot()
        for _ in range(2):
            result = self.signal("ack", "--event-id", event, "--owner", "Blake", "--receipt", "fixture-1")
            self.assertEqual(result["acknowledged_event"], original["event_id"])
        exported = self.signal("export-log", "--event-id", event)
        self.assertFalse(exported["pending"])
        self.assertEqual(exported["recipient"], "Blake")
        self.assertEqual(exported["source"]["task"], "T-1")
        self.assertEqual(set(exported["observations"]), {"send_confirmed"})
        self.assertNotIn("fixture-1", json.dumps(exported))
        self.assertEqual(self.ledger_snapshot(), before)
        self.assertEqual(self.signal("pending", "--event-id", event)["pending"], [])
        self.assertIn("different delivery receipt", self.signal(
            "ack", "--event-id", event, "--owner", "Blake", "--receipt", "fixture-2", status=1,
        ))
        if self.postgres_dsn:
            rows = self.db.execute("SELECT owner, event_id, receipt FROM merge_deliveries")
            self.assertEqual([tuple(row) for row in rows], [("Blake", original["event_id"], "fixture-1")])
        transition(self.db, "transfer", 1, "Avery handles the follow-up.", dri="Avery", by="Blake")
        self.assertEqual([notice["task_id"] for notice in self.signal("pending")["pending"]], ["T-2"])

    def test_existing_receipts_and_completed_work_do_not_wake_owners(self):
        self.create("Historical merge")
        self.accept(1)
        self.signal("init")
        self.accept(1, SECOND)
        self.create("Already closed by the owner")
        self.accept(2)
        transition(self.db, "start", 2, "Check the result.")
        transition(self.db, "done", 2, "The result is verified.")
        self.assertEqual(self.signal("pending")["pending"], [])
        self.assertIn("not an accepted merge receipt", self.signal(
            "ack", "--event-id", "2", "--owner", "Avery", "--receipt", "fixture-1", status=1,
        ))
        self.assertIn("Outbox scope differs", self.signal("pending", status=1, board=BOARD + "-other"))


if __name__ == "__main__":
    unittest.main()
