"""Offline deployment-only trial with two signed listeners and a simulated recipient."""

from contextlib import closing
from datetime import datetime, timezone
import json
from unittest.mock import patch

import tasks_release_watches as effects
import test_github_release_wait as signed
import test_release_effects as release
import test_tasks_inbox_batch as batch


class DeploymentTrialTest(release.ReleaseFixture):
    def setUp(self):
        self.sender = batch.InboxBatchTest()
        self.sender.postgres_dsn = self.postgres_dsn
        self.addCleanup(self.sender.doCleanups)
        self.sender.setUp()
        self.board = self.sender.fixture.service
        self.db = self.enterContext(closing(self.board.connect()))
        self.wait = signed.ReleaseWaitTest()
        self.wait.fixture = self.board
        first = self.board.app(portal_reader=True, project_extensions=release.CONFIG)
        second = self.board.app(portal_reader=True, project_extensions=release.CONFIG)
        self.board.provider.issued.discard("Avery")
        self.wait.owner, owner = self.board.login(first, "Avery")
        self.wait.reviewer, self.wait.reviewer_id = self.board.login(second, "Blake")
        self.board.provider.issued.discard("Avery")
        other, other_id = self.board.login(second, "Avery")
        self.assertEqual(owner, other_id)
        self.listeners = self.wait.owner, other
        self.now = datetime.fromtimestamp(self.sender.origin, timezone.utc).replace(microsecond=0)
        clock = self.enterContext(patch.object(effects, "datetime", wraps=datetime))
        clock.now.side_effect = lambda tz: datetime.fromtimestamp(self.sender.fixture.now, tz)

    def read(self, ticket):
        first, second = [self.board.action(client, "task", query_string={"id": ticket})
                         for client in self.listeners]
        self.assertEqual(first["task"], second["task"])
        self.assertEqual(first["sources"], second["sources"])
        return first

    def prepare(self):
        self.board.action(self.wait.owner, "create-task", {"title": "Verify deployment", "step": "Prepare."})
        self.start("T-1")
        self.previous = self.wait.register(release.SHA, "deployed", "notify")
        generation = self.wait.register(release.SHA, "deployed")
        self.assertGreater(generation, self.previous)
        attempt = self.wait.propose()["attempt_id"]
        self.wait.approve(attempt)
        self.board.action(self.wait.owner, "advance-task", {
            "id": "T-1", "transition": "wait", "wait_attempt_id": attempt, "note": "Check the release.",
        })
        self.add_ticket("T-2", self.wait.url)
        self.start("T-2")
        self.assertEqual(self.read("T-1")["task"]["state"], "waiting")
        self.assertEqual(self.read("T-2")["task"]["state"], "in_progress")
        trial = {"task_id": 1, "source_id": self.wait.release["source_id"], "generation": generation,
                 "expires_at": self.sender.stamp(120), "grant_id": "c" * 32}
        self.sender.fixture.now = self.sender.origin + 10
        return self.observe("deployed", trial=trial)

    def start(self, ticket):
        self.board.action(self.wait.owner, "advance-task", {
            "id": ticket, "transition": "start", "note": "Prepare.",
        })

    def test_exact_deployment_replay_and_cleanup(self):
        deployment = self.prepare()
        passive = self.read("T-2")
        self.assertEqual(self.apply(deployment), {"recorded": 1, "resumed": 1})
        ready = self.read("T-1")["task"]
        self.assertEqual(ready["state"], "ready")
        self.sender.established_idle(first=10)
        status, key = self.sender.poll(40)
        self.assertEqual(status, "accepted")
        self.sender.restart()
        self.assertEqual(self.apply(deployment), release.NONE)
        with self.assertRaises(ValueError):
            self.apply({**deployment, "trial": {**deployment["trial"], "grant_id": "d" * 32}})
        with self.assertRaises(ValueError):
            self.apply({**deployment, "deployed_at": self.sender.stamp(8)})
        self.assertEqual(self.read("T-1")["task"]["event_id"], ready["event_id"])
        self.assertEqual(self.read("T-2")["task"], passive["task"])
        self.assertEqual(self.read("T-2")["sources"], passive["sources"])
        self.assertEqual(self.sender.poll(50)[0], "idle")
        self.assertEqual(len(self.sender.wire), 1)
        members = json.loads(self.sender.history(key)["members"])
        self.assertEqual([(m["ticket"], m["kind"]) for m in members], [("T-1", "ready")])
        receipts = self.sender.fixture.receipts()
        self.assertEqual([r["source_event_id"] for r in receipts
                          if r["acceptance"] == "accepted"], [ready["event_id"]])
        (task, saved), = self.logs()
        self.assertEqual(saved["grant_id"], deployment["trial"]["grant_id"])
        self.assertEqual((task, saved["generation"], saved["commit"], saved["attempt"], saved["ready_owner"]),
                         (1, deployment["trial"]["generation"], release.SHA, deployment["attempt"],
                          self.sender.fixture.owner))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events WHERE action = 'resume'").fetchone()[0], 1)
        for ticket in ("T-1", "T-2"):
            source = next(row for row in self.read(ticket)["sources"] if row["url"] == self.wait.url)
            self.board.action(self.wait.owner, "remove-ticket-link",
                              {"id": ticket, "removal_key": source["removal_key"]})
            self.assertFalse(self.read(ticket)["sources"])
        for table in ("github_release_watches", "task_sources"):
            self.assertEqual(self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
        self.assertEqual(self.logs(), [(task, saved)])
        self.assertEqual(self.sender.fixture.receipts(), receipts)

    def test_trial_preserves_original_proof_time_across_replay(self):
        deployment = self.prepare()
        self.sender.fixture.now = self.sender.origin + 20
        self.assertEqual(self.apply(deployment), {"recorded": 1, "resumed": 1})

        def receipts():
            with closing(self.board.connect()) as db:
                rows = db.execute("SELECT context FROM events WHERE task_id = 1 "
                                  "AND actor = 'watcher:T:github-events' ORDER BY id")
                logged, resumed = [json.loads(row[0]) for row in rows]
            return logged["release_watch"], resumed["verified_github_wait"]["release"]

        original = receipts()
        self.assertEqual([(item["at"], item.get("observed_at")) for item in original],
                         [(deployment["deployed_at"], deployment["observed_at"])] * 2)
        self.sender.restart()
        self.assertEqual(self.apply({**deployment, "observed_at": self.sender.stamp(19)}), release.NONE)
        self.assertEqual(receipts(), original)

    def test_stale_grant_ancestor_or_unrelated_watch_cannot_project(self):
        deployment = self.prepare()
        waiting = self.read("T-1")["task"]
        trial = deployment["trial"]
        for change in ({"generation": self.previous}, {"task_id": 2}, {"source_id": trial["source_id"] + 1},
                       {"expires_at": self.sender.stamp(10)}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.apply({**deployment, "trial": {**trial, **change}})
        with self.assertRaises(ValueError):
            self.apply(self.observe("deployed", release.NEXT, ancestors=[release.SHA], trial=trial))
        self.board.action(self.wait.owner, "link-reference", {
            "id": "T-2", "label": "Unrelated watch", "url": self.wait.url,
            "release_condition": "deployed", "release_action": "notify",
        })
        with self.assertRaises(ValueError):
            self.apply(deployment)
        self.assertEqual(self.read("T-1")["task"], waiting)
        self.assertEqual(self.logs(), [])
        self.assertFalse(self.sender.wire)

    def test_expiry_after_resume_rolls_back_then_fresh_grant_can_retry(self):
        deployment = self.prepare()
        waiting = self.read("T-1")["task"]
        resume = effects.ledger.record_confirmed_blocker

        def interrupt(*args, **kwargs):
            result = resume(*args, **kwargs)
            self.sender.fixture.now = self.sender.origin + 120
            return result

        with patch.object(effects.ledger, "record_confirmed_blocker", side_effect=interrupt) as transition:
            with self.assertRaises(ValueError):
                self.apply(deployment)
            transition.assert_called_once()
        self.assertEqual(self.read("T-1")["task"], waiting)
        self.assertEqual(self.logs(), [])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events WHERE action = 'resume'").fetchone()[0], 0)
        self.assertIsNone(self.db.execute("SELECT last_event_id FROM github_release_watches").fetchone()[0])
        with self.assertRaises(ValueError):
            self.apply(deployment)
        fresh = {**deployment["trial"], "expires_at": self.sender.stamp(240), "grant_id": "d" * 32}
        self.assertEqual(self.apply(self.observe("deployed", offset=120, trial=fresh)), {"recorded": 1, "resumed": 1})
        self.assertEqual(self.read("T-1")["task"]["state"], "ready")
