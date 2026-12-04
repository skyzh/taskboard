"""Exercise the Ready ordering shared by signed pickup and mixed App selection."""

from contextlib import closing
import unittest
from unittest.mock import patch
from uuid import UUID

from taskboard_server.inbox_wake import inbox_wake_items
from tasks_core import release_due_deferrals
from tasks_projects import set_owner
from tasks_queries import BoardQueries, decode_ready_order_cursor
from tasks_storage import open_sqlite, read, write
import test_tasks_service as fixtures


RANK_AT = "2030-04-01T19:00:00Z"
BOARD = fixtures.ORIGIN + fixtures.BASE


class ReadyOrderTest(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.TasksServiceTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        app = self.fixture.app(portal_reader=True)
        self.owner, self.owner_id = self.fixture.login(app, "Avery")
        self.reviewer, self.reviewer_id = self.fixture.login(app, "Blake")

    def create(self, minute, title="Read the Ready fixture.", *, hour=18):
        with patch("tasks_core.timestamp", return_value=f"2030-04-01T{hour:02}:{minute:02}:00Z"):
            result = self.fixture.action(self.owner, "create-task", {"title": title, "step": "Check the sample."})
        return result["receipt"].split()[0]

    def keys(self, page):
        return [row["key"] for row in page["items"]]

    def ranked(self, board, *, at=RANK_AT, **fields):
        return board.tasks(dri=self.owner_id, project="T", state="ready", priority_order=True,
                           ready_order_at=at, **fields)

    def test_priority_aged_verified_recent_and_future_order_match_signed_and_app(self):
        aged = self.create(15)
        at_cutoff = self.create(30)
        first_recent = self.create(31)
        parked = self.create(32)
        due = "2030-04-01T18:34:00Z"
        with patch("tasks_core.timestamp", return_value="2030-04-01T18:33:00Z"):
            self.fixture.action(self.owner, "advance-task", {
                "id": parked, "transition": "park", "note": "Wait for the fixture.", "defer_until": due,
            })
        with closing(open_sqlite(self.fixture.database)) as db, write(db):
            self.assertEqual(release_due_deferrals(db, due), [parked])

        peer = self.create(35)
        pull = "https://github.com/example/board/pull/1"
        with patch("tasks_core.timestamp", return_value="2030-04-01T18:36:00Z"):
            self.fixture.action(self.owner, "advance-task", {"id": peer, "transition": "start", "note": "Prepare."})
            self.fixture.action(self.owner, "link-reference", {"id": peer, "label": "PR", "url": pull})
            pair = {"review_pr": pull, "review_head": "a" * 40, "review_base": "b" * 40}
            result = self.fixture.action(self.owner, "peer-ask", {
                "id": peer, "transition": "manual-create", "recipient": self.reviewer_id, "note": "Verify the PR.",
                **pair,
            })
            ask = result["receipt"].split()[0]
            self.fixture.action(self.reviewer, "advance-task", {"id": ask, "transition": "start", "note": "Review."})
            self.fixture.action(self.reviewer, "peer-ask", {
                "id": ask, "transition": "manual-result", "note": "Verified.", "url": f"{pull}#pullrequestreview-1",
                **pair,
            })
            self.fixture.action(self.owner, "peer-ask", {"id": ask, "transition": "acknowledge", "note": "Accepted."})

        last_recent = self.create(55)
        future = self.create(1, hour=19)
        high = self.create(59)
        low = self.create(0)
        for ticket, priority in ((high, "high"), (low, "low")):
            self.fixture.action(self.owner, "set-priority", {"id": ticket, "priority": priority})

        expected = [high, aged, at_cutoff, parked, peer, last_recent, first_recent, future, low]
        with closing(open_sqlite(self.fixture.database)) as db, read(db):
            board = BoardQueries(db, BOARD, principal=self.owner_id)
            self.assertEqual(self.keys(self.ranked(board)), expected)
            page = self.ranked(board, limit=1)
            for position, ticket in enumerate(expected):
                self.assertEqual(self.keys(page), [ticket])
                if position + 1 < len(expected):
                    at, before = decode_ready_order_cursor(page["next_cursor"])
                    page = self.ranked(board, at=at, before=before, limit=1)
            self.assertIsNone(page["next_cursor"])
            self.assertEqual(self.keys(self.ranked(board, legacy_ready_order=True)),
                             [high, aged, at_cutoff, parked, peer, first_recent, last_recent, future, low])
            expected_events = {row["key"]: row["event_id"] for row in self.ranked(board)["items"]}
            app_items = [item for item in inbox_wake_items(board, self.owner_id, project="T", wake_at=RANK_AT)
                         if item.kind == "ready"]
            self.assertEqual([(item.ticket, item.source_event) for item in app_items],
                             [(ticket, expected_events[ticket]) for ticket in expected])

        with patch("tasks_core.timestamp", return_value=RANK_AT):
            signed = self.fixture.action(self.owner, "my-next", query_string={"project": "T"})
        self.assertEqual(signed["work"]["key"], high)
        self.assertEqual([item["key"] for item in signed["ranked_items"] if item["kind"] == "ready"], expected)

    def test_paging_keeps_its_ranking_clock_across_the_cutoff(self):
        earlier = self.create(31)
        later = self.create(32)
        fresh_at = "2030-04-01T19:03:00Z"
        with closing(open_sqlite(self.fixture.database)) as db, read(db):
            board = BoardQueries(db, BOARD, principal=self.owner_id)
            first = self.ranked(board, limit=1)
            self.assertEqual(self.keys(first), [later])
            at, before = decode_ready_order_cursor(first["next_cursor"])
            self.assertEqual((at, before), (RANK_AT, ("normal", 1, first["items"][0]["event_id"])))
            second = self.ranked(board, at=at, before=before, limit=1, inbox_ready_at=fresh_at)
            self.assertEqual(self.keys(second), [earlier])
            self.assertIsNone(second["next_cursor"])
            self.assertEqual(self.keys(self.ranked(board, at=fresh_at)), [earlier, later])

    @patch("tasks_core.timestamp", new=lambda: RANK_AT)
    def test_signed_inbox_guides_a_batch_and_rechecks_after_each_outcome(self):
        fixture, owner = self.fixture, self.owner
        _, human = fixture.login(owner.application, "Sam")

        low = self.create(55, "Check the low-priority example.")
        normal = self.create(56, "Check the normal-priority example.")
        high = self.create(57, "Check the high-priority example.")
        blocked = self.create(58, "Check the example that needs an answer.")
        for ticket, priority in ((high, "high"), (low, "low")):
            fixture.action(owner, "set-priority", {"id": ticket, "priority": priority})
        fixture.action(owner, "advance-task", {"id": blocked, "transition": "start", "note": "Check the sample."})
        reason = "Which export columns should we keep?"
        fixture.action(owner, "advance-task", {
            "id": blocked, "transition": "assign-human", "on": human, "note": reason,
            "options": '["Keep the current columns"]',
        })
        wait_event = fixture.action(owner, "task", query_string={"id": blocked})["task"]["event_id"]
        ready = [high, normal, low]
        inbox_outputs = []
        for offset, ticket in enumerate(ready):
            signed = fixture.action(owner, "my-next", query_string={"project": "T"})
            self.assertEqual(signed["work"]["key"], ticket)
            self.assertEqual([item["key"] for item in signed["ranked_items"]], ready[offset:])
            self.assertIn("Work a batch", signed["inbox_batch_guidance"])
            code, output, errors = fixture.shared_cli(owner, "next", "--project", "T")
            self.assertEqual((code, errors), (0, ""))
            self.assertIn(f"{ticket} · Ready", output)
            self.assertEqual("Also actionable" in output, offset < len(ready) - 1)
            inbox_outputs.append(output)

            fixture.action(owner, "advance-task", {"id": ticket, "transition": "start", "note": "Check the sample."})
            fixture.action(owner, "advance-task", {"id": ticket, "transition": "done", "note": "Verified the sample."})

        waiting = fixture.action(owner, "task", query_string={"id": blocked})["task"]
        self.assertEqual((waiting["state"], waiting["waiting_on"], waiting["event_id"], waiting["note"]),
                         ("human_review", human, wait_event, reason))
        empty = fixture.action(owner, "my-next", query_string={"project": "T"})
        self.assertIsNone(empty["work"])
        self.assertEqual(empty["ranked_items"], [])
        self.assertNotIn("inbox_batch_guidance", empty)
        code, output, errors = fixture.shared_cli(owner, "next", "--project", "T")
        self.assertEqual((code, errors), (0, ""))
        self.assertNotIn("Work a batch", output)

        fixture.action(owner, "save-goal", {"kind": "standing", "summary": "Improve fixture handoffs."})
        offered = fixture.action(owner, "my-next", query_string={"project": "T"})
        explore, = offered["goal_occurrences"]
        self.assertIn("Work a batch", offered["inbox_batch_guidance"])
        fixture.action(owner, "complete-goal-occurrence", {
            "id": explore["ticket"], "occurrence_key": explore["key"], "note": "Checked the fixture handoffs.",
        })
        fallback = fixture.action(owner, "my-next", query_string={"project": "T"})
        self.assertIsNone(fallback["work"])
        self.assertEqual(fallback["standing_goals"][0]["summary"], "Improve fixture handoffs.")
        self.assertNotIn("inbox_batch_guidance", fallback)
        code, output, errors = fixture.shared_cli(owner, "next", "--project", "T")
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("Standing goal", output)
        self.assertNotIn("Work a batch", output)
        for output in inbox_outputs:
            self.assertIn("Work a batch", output)

    def test_mixed_ready_lane_keeps_newest_first_across_internal_pages(self):
        tickets = [self.create(45, f"Ready fixture {index}") for index in range(52)]
        with closing(open_sqlite(self.fixture.database)) as db, read(db):
            board = BoardQueries(db, BOARD, principal=self.owner_id)

            def selected(**fields):
                items, _ = board.mixed_inbox_work(self.owner_id, project="T", wake_at=RANK_AT, **fields)
                return [item["key"] for item in items if item["kind"] == "ready"]

            self.assertEqual(selected(), tickets[::-1])
            self.assertEqual(selected(legacy_ready_order=True), tickets)

    def test_frozen_order_does_not_freeze_resource_grant_eligibility(self):
        held = self.create(46)
        ordinary = self.create(45)
        grant_at = "2030-04-01T18:47:00Z"
        with closing(open_sqlite(self.fixture.database)) as db, write(db):
            set_owner(db, "T", self.owner_id, True)
        scope = {"project": "T", "key": "fixture"}
        with patch("tasks_core.timestamp", return_value=grant_at):
            self.fixture.action(self.owner, "define-resource", {
                **scope, "title": "Proof slot", "conditions": "Verify availability.", "max_minutes": 5,
            })
            grant = self.fixture.action(self.owner, "enqueue-resource", {
                **scope, "ticket": held, "request_key": str(UUID(int=1)), "minutes": 5, "checked_conditions": True,
            })["queue"]
        self.assertEqual(grant["state"], "granted")
        expired_at = grant["claim"]["expires_at"]
        with closing(open_sqlite(self.fixture.database)) as db, read(db):
            board = BoardQueries(db, BOARD, principal=self.owner_id)

            def selected(eligibility_at):
                items = board.actionable_work(
                    self.owner_id, project="T", today="2030-04-01", pickup_at=eligibility_at, ready_order_at=grant_at,
                )
                return next(items)["key"]

            self.assertEqual(expired_at, "2030-04-01T18:52:00Z")
            self.assertEqual(selected(grant_at), held)
            self.assertEqual(selected(expired_at), ordinary)

    def test_rejects_malformed_or_noncanonical_pickup_cursors(self):
        for value in (
            "normal:7",
            "ready1:urgent:1:7:2030-04-01T19:00:00Z",
            "ready1:normal:3:7:2030-04-01T19:00:00Z",
            "ready1:normal:0:0:2030-04-01T19:00:00Z",
            "ready1:normal:2:9223372036854775808:2030-04-01T19:00:00Z",
            "ready1:normal:0:7:2030-04-01T19:00:00.001Z",
            "ready1:normal:0:7:2030-04-31T19:00:00Z",
            "ready1:normal:0:7:0001-01-01T00:00:00Z",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                decode_ready_order_cursor(value)
