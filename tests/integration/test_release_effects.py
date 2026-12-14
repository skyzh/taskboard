"""Project release observations through real signed registrations and reviewed waits."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from unittest.mock import patch

import tasks_core as ledger
import tasks_extensions as extensions
import tasks_release_watches as effects
from tasks_storage import write
import test_github_release_wait as signed
import test_tasks_service as fixtures


SHA = "a" * 40
NEXT = "b" * 40
NONE = {"recorded": 0, "resumed": 0}
CONFIG = extensions.configuration(json.dumps({"T": {"github-events": {"repository": "example/board"}}}))


class ReleaseEffectsTest(fixtures.BackendTestCase):
    def setUp(self):
        self.wait = signed.ReleaseWaitTest()
        self.wait.postgres_dsn = self.postgres_dsn
        self.addCleanup(self.wait.doCleanups)
        self.wait.setUp()
        self.board = self.wait.fixture
        self.db = self.enterContext(closing(self.board.connect()))
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        clock = self.enterContext(patch.object(effects, "datetime", wraps=datetime))
        clock.now.return_value = self.now + timedelta(minutes=1)

    def observe(self, condition="eligible", commit=SHA, *, offset=10, **changes):
        at = self.now + timedelta(seconds=offset)
        event = {"condition": condition, "repo": "example/board", "commit": commit, "main_tip": commit,
                 "attempt": "1:2:3:4", "ancestors": [], "observed_at": at.isoformat().replace("+00:00", "Z")}
        if condition == "deployed":
            event["attempt"] = "release-main-" + commit
            event["deployed_at"] = (at - timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
        return {**event, **changes}

    def apply(self, observation, config=CONFIG):
        with write(self.db):
            return effects.apply(self.db, config, observation)

    def logs(self):
        rows = self.db.execute("SELECT task_id, context FROM events WHERE actor = 'watcher:T:github-events' "
                               "AND action = 'log' ORDER BY task_id, id")
        return [(row[0], json.loads(row[1])["release_watch"]) for row in rows]

    def test_reviewed_wait_resumes_once_only_for_the_watched_deployment(self):
        generation = self.wait.register(SHA, "deployed")
        attempt = self.wait.propose()["attempt_id"]
        self.wait.approve(attempt)
        self.board.action(self.wait.owner, "advance-task", {
            "id": "T-1", "transition": "wait", "wait_attempt_id": attempt, "note": "Check the release.",
        })
        waiting = ledger.get_task(self.db, 1)
        self.assertEqual(waiting["state"], "waiting")
        self.assertEqual(self.apply(self.observe()), NONE)
        self.assertEqual(self.apply(self.observe("deployed", NEXT, ancestors=[SHA])), NONE)
        self.assertEqual(ledger.get_task(self.db, 1)["event_id"], waiting["event_id"])
        deployment = self.observe("deployed")
        self.assertEqual(self.apply(deployment), {"recorded": 1, "resumed": 1})
        ready = ledger.get_task(self.db, 1)
        self.assertEqual(ready["state"], "ready")
        self.assertEqual(self.apply({**deployment, "observed_at": self.observe(offset=30)["observed_at"]}), NONE)
        self.assertEqual(ledger.get_task(self.db, 1)["event_id"], ready["event_id"])
        (ticket, receipt), = self.logs()
        self.assertEqual((ticket, receipt["generation"], receipt["ready_owner"]), (1, generation, waiting["dri"]))

    def add_ticket(self, ticket, url, **options):
        self.board.action(self.wait.owner, "create-task", {"title": "Check the next release", "step": "Read it."})
        self.board.action(self.wait.owner, "link-reference", {
            "id": ticket, "url": url, "label": "Release source", **options,
        })

    def test_shared_pull_matches_only_registered_tickets_with_verified_merge(self):
        self.wait.register(4, "eligible", "notify")
        self.add_ticket("T-2", self.wait.url, release_condition="eligible", release_action="notify")
        self.add_ticket("T-3", self.wait.url)
        selection = self.observe()
        self.assertEqual(self.apply(selection), NONE)
        with write(self.db):
            at = self.observe(offset=1)["observed_at"]
            extensions.save_status(self.db, self.wait.release["source_id"], "merged", at, merge_commit=SHA, merged_at=at)
        self.assertEqual(self.apply(self.observe(commit=NEXT)), NONE)
        self.assertEqual(self.apply(selection), {"recorded": 2, "resumed": 0})
        self.assertEqual(self.apply(selection), NONE)
        self.assertEqual([(task, event["commit"]) for task, event in self.logs()], [(1, SHA), (2, SHA)])

    def test_ancestor_requires_opt_in_and_current_repository_config(self):
        self.wait.register(SHA, "eligible", "notify")
        self.add_ticket("T-2", self.wait.url, release_condition="eligible", release_action="notify", contains_change=True)
        selection = self.observe(commit=NEXT, ancestors=[SHA])
        self.assertEqual(self.apply(selection, {}), NONE)
        self.assertEqual(self.apply({**selection, "repo": "other/board"}), NONE)
        self.assertEqual(self.apply(self.observe(commit=NEXT)), NONE)
        self.assertEqual(self.apply(selection), {"recorded": 1, "resumed": 0})
        (ticket, receipt), = self.logs()
        self.assertEqual((ticket, receipt["commit"]), (2, NEXT))
        self.assertIsNone(receipt["ready_owner"])

    def test_newer_eligibility_attempt_supersedes_an_older_observation(self):
        self.wait.register(SHA, "eligible", "notify")
        first = self.observe()
        second = self.observe(offset=20, attempt="1:2:5:6")
        for observation in (first, second):
            self.assertEqual(self.apply(observation), {"recorded": 1, "resumed": 0})
        self.assertEqual(self.apply(first), NONE)
        self.assertEqual(self.apply(self.observe(offset=30)), NONE)
        self.assertEqual([event["attempt"] for _, event in self.logs()], [first["attempt"], second["attempt"]])

    def test_old_deployment_cannot_replace_a_newer_release_on_a_later_poll(self):
        self.wait.register(SHA, "deployed", "notify")
        newer = self.observe("deployed", offset=20, attempt=f"release-main-{SHA}-retry-{'c' * 32}")
        earlier = self.observe("deployed", observed_at=self.observe(offset=30)["observed_at"])
        self.assertEqual(self.apply(newer), {"recorded": 1, "resumed": 0})
        self.assertEqual(self.apply(earlier), NONE)
        self.assertEqual([event["attempt"] for _, event in self.logs()], [newer["attempt"]])

    def test_rollback_leaves_the_observation_available_for_retry(self):
        self.wait.register(SHA, "eligible", "notify")
        selection = self.observe()
        with self.assertRaisesRegex(RuntimeError, "interrupted"), write(self.db):
            self.assertEqual(effects.apply(self.db, CONFIG, selection), {"recorded": 1, "resumed": 0})
            raise RuntimeError("interrupted")
        self.assertEqual(self.logs(), [])
        self.assertEqual(self.apply(selection), {"recorded": 1, "resumed": 0})

    def test_invalid_observations_leave_no_effect(self):
        self.wait.register(SHA, "eligible", "notify")
        for bad in (self.observe(offset=70), self.observe(ancestors=[SHA]), self.observe(attempt="1"),
                    self.observe("deployed", attempt="release-main-" + NEXT), self.observe(main_tip="short")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.apply(bad)
        self.assertEqual(self.logs(), [])

    def test_operator_projects_a_signed_watch_once(self):
        from argparse import Namespace
        from contextlib import redirect_stdout
        from io import StringIO
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory

        self.wait.register(SHA, "eligible", "notify")
        settings = {"T": {"github-events": {"repository": "example/board"}}}
        with TemporaryDirectory() as folder, patch.dict(os.environ, TASKS_PROJECT_EXTENSIONS=json.dumps(settings)):
            receipt = Path(folder) / "observation.json"
            receipt.write_text(json.dumps(self.observe()))
            args = Namespace(command="release-observation", receipt=receipt)
            for count in (1, 0):
                with redirect_stdout(StringIO()) as output:
                    if self.postgres_dsn:
                        ledger._run_project_or_receipt(args, db=self.db)
                    else:
                        ledger._run_project_or_receipt(args, path=self.board.database)
                self.assertEqual(json.loads(output.getvalue()), {"recorded": count, "resumed": 0})
