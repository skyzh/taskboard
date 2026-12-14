"""Exercise delivery of a release observation to subscribed agents."""

from contextlib import closing
import json
from uuid import UUID

from taskboard_server import watcher_identity
from taskboard_server.inbox_wake import inbox_wake_items
from taskboard_server.sender_schedule import SenderSchedule
import tasks_core as ledger
from tasks_queries import BoardQueries
from tasks_storage import write
from test_tasks_github_conflicts import link_ticket
import test_tasks_inbox_batch as batch
import test_tasks_service as service
import watches


class ReleaseWatchInboxTest(service.BackendTestCase):
    def setUp(self):
        self.sender = batch.InboxBatchTest()
        self.sender.postgres_dsn = self.postgres_dsn
        self.addCleanup(self.sender.doCleanups)
        self.sender.setUp()
        self.fixture = self.sender.fixture
        self.board = self.fixture.service
        self.board.provider.people["Cedar"] = {
            **self.board.provider.people["Blake"], "sub": str(UUID(int=59)), "name": "Cedar", "preferred_username": "cedar",
        }
        app = self.board.app(portal_reader=True)
        author, self.owner = self.board.login(app, "Blake")
        self.other, self.other_id = self.board.login(app, "Cedar")
        self.ticket = link_ticket(self.board, author, "T")
        self.db = self.enterContext(closing(self.board.connect()))
        with write(self.db):
            self.task_id, self.source = self.db.execute("SELECT task_id, source_id FROM task_sources").fetchone()
            self.generation = ledger.get_task(self.db, self.task_id)["event_id"]
            self.db.execute("""
                INSERT INTO github_release_watches (task_id, source_id, condition, action, generation)
                VALUES (?, ?, 'eligible', 'notify', ?)
            """, (self.task_id, self.source, self.generation))
            for watcher in (self.owner, self.fixture.owner, self.other_id):
                watches.watch(self.db, self.task_id, watcher)

    def emit(self, attempt, ready_owner=None):
        with write(self.db):
            actor = watcher_identity.resolve(self.db, "T", "github-events")
            event = ledger.record(self.db, self.task_id, "log", actor, "ready", "Eligible for release.", None, [], {
                "extension": "github-events",
                "release_watch": {"source_id": self.source, "condition": "eligible", "generation": self.generation,
                                  "commit": "a" * 40, "attempt": attempt, "ready_owner": ready_owner},
            })
            self.db.execute("UPDATE github_release_watches SET last_event_id = ? WHERE task_id = ?", (event, self.task_id))
        return event

    def offer(self, client=None):
        return self.board.action(client or self.fixture.board.client, "my-next", query_string={
            "project": "T", "timed_ask_rechecks": "true", "feedback_rechecks": "true",
        }).get("ask_recheck")

    def test_signed_owner_coalescing_fanout_and_receipts(self):
        schedule = SenderSchedule(10)
        before = schedule.plan(self.db, self.fixture.owner)
        event = self.emit("1", ready_owner=self.owner)
        self.assertNotEqual(before, SenderSchedule(10).plan(self.db, self.fixture.owner))
        first = self.offer()
        self.assertEqual((first["kind"], first["request_id"]), ("release", event))
        self.assertEqual(first, self.offer(self.other))
        owner_items = inbox_wake_items(
            BoardQueries(self.db, service.ORIGIN, principal=self.owner), self.owner,
            project="T", wake_at=ledger.timestamp(), sender_order=True,
        )
        self.assertEqual([(item.ticket, item.kind) for item in owner_items], [(self.ticket, "ready")])
        self.sender.established_idle()
        self.assertEqual(self.sender.poll(30)[0], "accepted")
        self.assertIn(f"/activity/events/{event}", json.loads(self.sender.wire[0])["summary"])
        self.assertEqual(self.sender.poll(40)[0], "idle")
        self.fixture.board.invoke("acknowledge-ask-recheck", {"cue_key": first["cue_key"]}, write=True)
        self.assertIsNone(self.offer())
        self.assertEqual(first, self.offer(self.other))
        newer = self.emit("2")
        self.assertEqual(self.offer(self.other)["request_id"], newer)
        self.board.action(self.other, "acknowledge-ask-recheck", {"cue_key": first["cue_key"]}, status=404)

    def test_release_watch_revocation_and_inbox_cutoff(self):
        self.emit("1")
        self.assertIsNotNone(self.offer())
        with write(self.db):
            watches.set_watch_mode(self.db, self.task_id, self.fixture.owner, watches.SUMMARY_ONLY)
        self.assertIsNone(self.offer())
        with write(self.db):
            watches.set_watch_mode(self.db, self.task_id, self.fixture.owner, watches.INBOX_ONLY)
        self.assertIsNone(self.offer())
        self.emit("2")
        self.assertIsNotNone(self.offer())
        with write(self.db):
            watches.unwatch(self.db, self.task_id, self.fixture.owner)
        self.assertIsNone(self.offer())
        self.assertIsNotNone(self.offer(self.other))
        with write(self.db):
            self.db.execute("DELETE FROM task_sources WHERE task_id = ?", (self.task_id,))
        self.assertIsNone(self.offer(self.other))

    def test_stale_generation_and_removed_agent_cannot_receive_a_retry(self):
        event = self.emit("1")
        first = self.offer()
        with write(self.db):
            self.db.execute("INSERT INTO project_dri_removals VALUES ('T', ?, '{}', '{}')", (self.fixture.owner,))
        self.board.action(self.fixture.board.client, "acknowledge-ask-recheck", {"cue_key": first["cue_key"]}, status=404)
        self.assertEqual(self.offer(self.other)["request_id"], event)
        with write(self.db):
            self.db.execute("UPDATE github_release_watches SET generation = ? WHERE task_id = ?", (event, self.task_id))
        self.assertIsNone(self.offer(self.other))
