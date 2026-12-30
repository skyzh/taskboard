"""Exercise delivery of a release observation to subscribed agents."""

from contextlib import closing
import json
from unittest.mock import patch
from uuid import UUID

from taskboard_server import watcher_identity
from taskboard_server.inbox_wake import inbox_wake_items
from taskboard_server.sender_schedule import SenderSchedule
import tasks_core as ledger
import tasks_release_watches as effects
from tasks_queries import BoardQueries
from tasks_storage import write
import test_deployment_trial as trial
import test_release_effects as release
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


class CompletedReleaseInboxTest(service.BackendTestCase):
    def test_replayed_completion_resumes_and_delivers_once_without_a_trial_grant(self):
        fixture = trial.DeploymentTrialTest()
        fixture.postgres_dsn = self.postgres_dsn
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        item = fixture.prepare()
        generation = item.pop("trial")["generation"]
        passive = fixture.read("T-2")
        sender = fixture.sender

        def complete():
            with write(fixture.db):
                return effects.apply_completed(fixture.db, release.CONFIG, item, started_at=sender.stamp(5))

        self.assertEqual(complete(), {"recorded": 1, "resumed": 1})
        ready = fixture.read("T-1")["task"]
        self.assertEqual(ready["state"], "ready")
        sender.established_idle(first=10)
        status, key = sender.poll(40)
        self.assertEqual(status, "accepted")
        sender.restart()
        self.assertEqual(complete(), release.NONE)
        self.assertEqual(sender.poll(50)[0], "idle")
        self.assertEqual(len(sender.wire), 1)
        members = json.loads(sender.history(key)["members"])
        self.assertEqual([(m["ticket"], m["kind"]) for m in members], [("T-1", "ready")])
        accepted = [r["source_event_id"] for r in sender.fixture.receipts() if r["acceptance"] == "accepted"]
        self.assertEqual(accepted, [ready["event_id"]])
        self.assertEqual(fixture.read("T-1")["task"]["event_id"], ready["event_id"])
        self.assertEqual(fixture.read("T-2")["task"], passive["task"])
        self.assertEqual(fixture.db.execute("SELECT COUNT(*) FROM events WHERE action = 'resume'").fetchone()[0], 1)
        (task, saved), = fixture.logs()
        self.assertNotIn("grant_id", saved)
        self.assertEqual((task, saved["generation"], saved["commit"], saved["ready_owner"]),
                         (1, generation, release.SHA, sender.fixture.owner))


class CompletedReleaseSelectionTest(release.ReleaseFixture):
    def reviewed_wait(self, target=release.SHA, *, delay=1, contains_change=False):
        self.wait.register(target, "deployed")
        if contains_change:
            self.board.action(self.wait.owner, "link-reference", {
                "id": "T-1", "label": "Release source", "url": self.wait.url,
                "release_condition": "deployed", "release_action": "resume", "contains_change": True,
            })
        attempt = self.wait.propose()["attempt_id"]
        self.wait.approve(attempt)
        with patch.object(ledger, "timestamp", return_value=self.observe(offset=delay)["observed_at"]):
            self.board.action(self.wait.owner, "advance-task", {
                "id": "T-1", "transition": "wait", "wait_attempt_id": attempt, "note": "Check the release.",
            })
        return attempt

    def ignored(self, item=None):
        before = ledger.get_task(self.db, 1)["event_id"]
        with write(self.db):
            result = effects.apply_completed(self.db, release.CONFIG, item or self.observe("deployed"),
                                             started_at=self.observe(offset=5)["observed_at"])
        self.assertEqual(result, release.NONE)
        self.assertEqual(ledger.get_task(self.db, 1)["event_id"], before)
        self.assertEqual(self.logs(), [])

    def test_requires_current_review_for_exact_repository_commit_and_generation(self):
        attempt = self.reviewed_wait()
        self.ignored(self.observe("deployed", repo="different/board"))
        self.ignored(self.observe("deployed", release.NEXT))
        with patch("tasks_wait_verifier.external_wait_proof", return_value=None):
            self.ignored()
        with write(self.db):
            self.db.execute("UPDATE github_release_watches SET generation = ? WHERE task_id = 1", (attempt,))
        self.ignored()

    def test_wait_committed_during_deployment_is_too_late(self):
        self.reviewed_wait(delay=6)
        self.ignored()

    def test_wait_in_the_preparation_second_cannot_prove_order(self):
        self.reviewed_wait(delay=5)
        with write(self.db):
            result = effects.apply_completed(self.db, release.CONFIG, self.observe("deployed"),
                                             started_at=self.observe(offset=5.5)["observed_at"])
        self.assertEqual(result, release.NONE)
        self.assertEqual(self.logs(), [])

    def test_verified_pull_merge_is_not_an_exact_commit_wait(self):
        self.reviewed_wait(4)
        self.capture()
        self.ignored()

    def test_notify_only_and_uncommitted_resume_do_not_generate_observations(self):
        self.wait.register(release.SHA, "deployed", "notify")
        self.ignored()
        self.wait.register(release.SHA, "deployed")
        self.wait.approve(self.wait.propose()["attempt_id"])
        self.ignored()

    def test_contains_change_registration_is_not_an_exact_watch(self):
        self.reviewed_wait(contains_change=True)
        self.ignored()

    def test_completed_input_rejects_ancestor_expansion_and_other_main_tip(self):
        self.reviewed_wait()
        for changes in ({"ancestors": [release.NEXT]}, {"main_tip": release.NEXT}):
            with self.subTest(changes=changes), self.assertRaises(ValueError), write(self.db):
                effects.apply_completed(self.db, release.CONFIG, self.observe("deployed", **changes),
                                        started_at=self.observe(offset=5)["observed_at"])
        self.assertEqual(self.logs(), [])
