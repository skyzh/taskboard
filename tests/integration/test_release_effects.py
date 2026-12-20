"""Project release observations through real signed registrations and reviewed waits."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from unittest.mock import patch

from tasks_github import GitHubReader
from tasks_github_extensions import refresh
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


class ReleaseFixture(fixtures.BackendTestCase):
    def setUp(self, *, reader=None, settings=None):
        self.wait = signed.ReleaseWaitTest()
        self.wait.postgres_dsn = self.postgres_dsn
        self.addCleanup(self.wait.doCleanups)
        self.wait.setUp(reader=reader, settings=settings)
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
        return [(row[0], json.loads(row[1])["release_watch"]) for row in rows if "release_watch" in json.loads(row[1])]

    def capture(self, **options):
        from pathlib import Path
        from taskboard_server import migrate

        engine = (migrate.postgres_engine(self.board.postgres_dsn) if self.postgres_dsn
                  else migrate.sqlite_engine(self.board.database))
        self.addCleanup(engine.dispose)
        scripts = Path(migrate.__file__).with_name("release_proof_migrations")
        migrate.migrate_extension(engine, "release_proof", scripts, apply=True)
        config = extensions.configuration('{"T":{"github-events":{"repository":"example/board","merge":false}}}')
        self.refresh_pull(config, **options)

    def refresh_pull(self, config=CONFIG, *, branch="main", commit=SHA, number=4, merged=-5, on_read=None):
        metadata = {"number": number, "state": "closed", "merged": True, "merge_commit_sha": commit,
                    "merged_at": self.observe(offset=merged)["observed_at"],
                    "base": {"ref": branch, "repo": {"full_name": "Example/Board"}}}

        def transport(request):
            if on_read:
                on_read()
            return 200, {}, metadata

        reader = GitHubReader(transport=transport)
        result = refresh(self.db, reader, config, board_url="https://example.test/tasks/")
        self.assertEqual((result["sources"], result["errors"]), (1, []))

    def add_ticket(self, ticket, url, **options):
        self.board.action(self.wait.owner, "create-task", {"title": "Check the next release", "step": "Read it."})
        self.board.action(self.wait.owner, "link-reference", {
            "id": ticket, "url": url, "label": "Release source", **options,
        })


class ReleaseEffectsTest(ReleaseFixture):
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
        self.assertNotIn("observed_at", receipt)
        self.assertEqual((ticket, receipt["generation"], receipt["ready_owner"]), (1, generation, waiting["dri"]))

    def test_shared_pull_matches_only_registered_tickets_with_verified_merge(self):
        self.wait.register(4, "eligible", "notify")
        self.add_ticket("T-2", self.wait.url, release_condition="eligible", release_action="notify")
        self.add_ticket("T-3", self.wait.url)
        selection = self.observe()
        self.assertEqual(self.apply(selection), NONE)
        self.capture()
        self.assertEqual(self.apply(self.observe(commit=NEXT)), NONE)
        self.assertEqual(self.apply(selection), {"recorded": 2, "resumed": 0})
        self.assertEqual(self.apply(selection), NONE)
        self.assertEqual([(task, event["commit"]) for task, event in self.logs()], [(1, SHA), (2, SHA)])

    def test_unverified_cache_never_binds(self):
        self.wait.register(4, "eligible", "notify")
        for offset in (-7200, 1, 15):
            with write(self.db):
                extensions.save_status(self.db, self.wait.release["source_id"], "merged",
                                       self.observe(offset=offset)["observed_at"], merge_commit=SHA,
                                       merged_at=self.observe(offset=-7300)["observed_at"])
            self.assertEqual(self.apply(self.observe()), NONE)

    def test_refresh_wrong_base(self):
        self.wait.register(4, "eligible", "notify")
        self.refresh_pull(branch="dev")
        self.assertEqual(self.apply(self.observe()), NONE)

    def test_refresh_without_merge_rule_does_not_create_evidence(self):
        config = extensions.configuration('{"T":{"github-events":{"repository":"example/board","merge":false}}}')
        self.wait.register(4, "eligible", "notify")
        self.refresh_pull(config)
        self.assertEqual(self.apply(self.observe(), config), NONE)

    def test_refresh_after_selection_does_not_backdate(self):
        self.wait.register(4, "eligible", "notify")
        start = self.observe(offset=1)["observed_at"]
        finish = self.observe(offset=15)["observed_at"]
        with patch.object(ledger, "timestamp", return_value=start) as clock:
            self.capture(on_read=lambda: setattr(clock, "return_value", finish))
        self.assertEqual(self.db.execute("SELECT checked_at FROM github_source_status").fetchone()[0], start)
        self.assertEqual(self.apply(self.observe()), NONE)
        self.assertEqual(self.apply(self.observe(offset=20)), {"recorded": 1, "resumed": 0})

    def test_refresh_resumes_current_review_once(self):
        self.wait.register(4, "eligible")
        attempt = self.wait.propose()["attempt_id"]
        self.wait.approve(attempt)
        self.board.action(self.wait.owner, "advance-task", {
            "id": "T-1", "transition": "wait", "wait_attempt_id": attempt, "note": "Check the release."})
        self.capture()
        self.assertEqual(ledger.get_task(self.db, 1)["state"], "waiting")
        self.assertEqual(self.apply(self.observe()), {"recorded": 1, "resumed": 1})
        self.assertEqual(self.apply(self.observe()), NONE)
        self.assertEqual(ledger.get_task(self.db, 1)["state"], "ready")

    def test_refresh_requires_current_delivery(self):
        self.wait.register(4, "eligible", "notify")
        self.refresh_pull()
        with write(self.db):
            self.db.execute("DELETE FROM extension_deliveries WHERE observation = ?", ("merged:" + SHA,))
        self.assertEqual(self.apply(self.observe()), NONE)

    def test_refresh_conflict(self):
        self.wait.register(4, "eligible", "notify")
        self.refresh_pull()
        self.refresh_pull(commit=NEXT)
        for commit in (SHA, NEXT):
            self.assertEqual(self.apply(self.observe(commit=commit)), NONE)

    def test_refresh_keeps_revoked_wait_parked(self):
        self.wait.register(4, "eligible")
        attempt = self.wait.propose()["attempt_id"]
        self.wait.approve(attempt)
        self.board.action(self.wait.owner, "advance-task", {
            "id": "T-1", "transition": "wait", "wait_attempt_id": attempt, "note": "Check the release."})
        self.capture()
        owner = ledger.get_task(self.db, 1)["dri"]
        with patch.object(effects.watcher_identity, "eligible", side_effect=lambda db, project, who: who != owner):
            self.assertEqual(self.apply(self.observe())["resumed"], 0)
        self.assertEqual(ledger.get_task(self.db, 1)["state"], "waiting")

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


class MergeBindingTest(ReleaseFixture):
    # The signed in-process reader is SQLite-only. The refresh tests above
    # run with the standalone reader and the normal service on both stores.
    backend_matrix = False

    def setUp(self):
        self.config = extensions.configuration('{"T":{"github-events":{"repository":"example/board","merge":false}}}')
        self.calls = []

        def transport(request):
            self.calls.append(request.full_url)
            return 200, {}, self.metadata

        super().setUp(reader=GitHubReader(transport=transport), settings=self.config)
        self.metadata = {"number": 4, "state": "closed", "merged": True, "merge_commit_sha": SHA,
                         "merged_at": self.observe(offset=-5)["observed_at"],
                         "base": {"ref": "main", "repo": {"full_name": "Example/Board"}}}

    def record_merge(self, status=200):
        report = {"id": "T-1", "merge_url": self.wait.url, "merge_commit": SHA}
        return self.board.action(self.wait.owner, "fetch-github", report, status=status)

    def test_signed_merge_before_refresh(self):
        self.wait.register(4, "eligible")
        self.add_ticket("T-2", self.wait.url, release_condition="eligible", release_action="notify")
        self.add_ticket("T-3", self.wait.url)
        self.add_ticket("T-4", "https://github.com/example/board/commit/" + SHA,
                        release_condition="eligible", release_action="notify")
        self.add_ticket("T-5", self.wait.url, release_condition="deployed", release_action="notify")
        self.record_merge()
        self.record_merge()
        self.capture()
        self.assertEqual(self.calls, ["https://api.github.com/repos/example/board/pulls/4"])
        attempt = self.wait.propose()["attempt_id"]
        self.wait.approve(attempt)
        self.board.action(self.wait.owner, "advance-task", {
            "id": "T-1", "transition": "wait", "wait_attempt_id": attempt, "note": "Check the release."})
        selection = self.observe()
        self.assertEqual(self.apply(selection, self.config), {"recorded": 3, "resumed": 1})
        self.assertEqual(self.apply(selection, self.config), NONE)
        self.assertEqual([t for t, _ in self.logs()], [1, 2, 4])
        self.assertEqual(self.apply(self.observe("deployed", offset=20), self.config), {"recorded": 1, "resumed": 0})
        self.assertEqual([t for t, _ in self.logs()], [1, 2, 4, 5])

    def test_cache_hit_cannot_certify_a_dev_merge(self):
        self.wait.register(4, "eligible", "notify")
        self.refresh_pull(self.config, branch="dev")
        self.record_merge()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.apply(self.observe(), self.config), NONE)

    def test_wrong_provider_identity_and_time_never_bind(self):
        self.wait.register(4, "eligible", "notify")
        for change in ({"number": 5}, {"number": True}, {"base": None},
                       {"base": {"ref": "dev", "repo": {"full_name": "example/board"}}},
                       {"base": {"ref": "main", "repo": {"full_name": "example/other"}}},
                       {"merged_at": "2099-01-01T00:00:00Z"}):
            with self.subTest(change=change), patch.dict(self.metadata, change):
                proof = {}
                import tasks_github as github
                from unittest.mock import Mock
                github.verified_merge(self.db, self.wait.release["source_id"], github.merge_pull(self.wait.url),
                                      SHA, Mock(read_metadata=lambda _: self.metadata), release_proof=proof)
                self.assertEqual(proof, {})
        for change in ({"merged_at": "bad"}, {"merged": False}, {"merge_commit_sha": NEXT}):
            with self.subTest(change=change), patch.dict(self.metadata, change):
                self.record_merge(status=409)
        self.metadata["number"] = 5
        self.record_merge()
        self.assertEqual(self.apply(self.observe(), self.config), NONE)

    def test_late_status_and_conflicts(self):
        self.wait.register(4, "eligible", "notify")
        source = self.wait.release["source_id"]
        with write(self.db):
            extensions.save_status(self.db, source, "open", self.observe(offset=-20)["observed_at"])
        self.record_merge()
        self.capture()
        self.assertEqual(self.apply(self.observe(), self.config), {"recorded": 1, "resumed": 0})
        with write(self.db):
            extensions.save_status(self.db, source, "merged", self.observe(offset=12)["observed_at"],
                                   merge_commit=SHA, merged_at=self.metadata["merged_at"])
        self.assertEqual(self.apply(self.observe(), self.config), NONE)
        for i, (state, commit, at) in enumerate([
            ("merged", SHA, self.observe(offset=1)["observed_at"]),
            ("merged", NEXT, self.metadata["merged_at"]), ("open", None, None),
        ]):
            with self.subTest(state=state, commit=commit):
                with write(self.db):
                    extensions.save_status(self.db, source, state, self.observe(offset=15+i)["observed_at"],
                                           merge_commit=commit, merged_at=at)
                self.assertEqual(self.apply(self.observe(commit=commit or SHA, offset=25,
                                                         attempt="1:2:5:6"), self.config), NONE)

    def test_no_implicit_replay_or_revoked_access(self):
        self.wait.register(4, "eligible", "notify")
        self.assertEqual(self.apply(self.observe(), self.config), NONE)
        self.record_merge()
        self.capture()
        self.assertEqual(self.logs(), [])
        self.assertEqual(self.apply(self.observe(commit=NEXT, offset=20), self.config), NONE)
        self.assertEqual(self.apply(self.observe(), {}), NONE)
        with patch.object(effects.watcher_identity, "eligible", return_value=False):
            self.assertEqual(self.apply(self.observe(), self.config), NONE)

    def test_superseded_wait_does_not_resume(self):
        self.wait.register(4, "eligible")
        self.record_merge()
        self.capture()
        attempt = self.wait.propose()["attempt_id"]
        self.wait.approve(attempt)
        self.board.action(self.wait.owner, "advance-task", {
            "id": "T-1", "transition": "wait", "wait_attempt_id": attempt, "note": "Check the release."})
        with write(self.db):
            self.db.execute("UPDATE github_release_watches SET generation = ? WHERE task_id = 1", (attempt,))
        self.assertEqual(self.apply(self.observe(), self.config)["resumed"], 0)
        self.assertEqual(ledger.get_task(self.db, 1)["state"], "waiting")

    def test_disagreeing_receipts_block_both_revisions(self):
        self.wait.register(4, "eligible", "notify")
        self.record_merge()
        self.add_ticket("T-2", self.wait.url)
        self.metadata["merge_commit_sha"] = NEXT
        self.board.action(self.wait.owner, "fetch-github", {
            "id": "T-2", "merge_url": self.wait.url, "merge_commit": NEXT})
        for revision in (SHA, NEXT):
            self.assertEqual(self.apply(self.observe(commit=revision), self.config), NONE)

    def test_receipt_after_selection_cannot_backdate_a_match(self):
        self.wait.register(4, "eligible", "notify")
        selection = self.observe()
        with patch.object(ledger, "timestamp", return_value=self.observe(offset=15)["observed_at"]):
            self.record_merge()
        self.assertEqual(self.apply(selection, self.config), NONE)

    def test_revoked_owner_cannot_resume(self):
        self.wait.register(4, "eligible")
        self.record_merge()
        self.capture()
        attempt = self.wait.propose()["attempt_id"]
        self.wait.approve(attempt)
        self.board.action(self.wait.owner, "advance-task", {
            "id": "T-1", "transition": "wait", "wait_attempt_id": attempt, "note": "Check the release."})
        owner = ledger.get_task(self.db, 1)["dri"]
        with patch.object(effects.watcher_identity, "eligible", side_effect=lambda db, project, who: who != owner):
            self.assertEqual(self.apply(self.observe(), self.config)["resumed"], 0)
        self.assertEqual(ledger.get_task(self.db, 1)["state"], "waiting")


class InvalidProofTest(ReleaseFixture):
    def check_mixed(self, commit_first):
        url = "https://github.com/example/board/pull/4"
        commit = "https://github.com/example/board/commit/" + SHA
        self.wait.register(SHA if commit_first else 4, "eligible", "notify")
        self.add_ticket("T-2", url if commit_first else commit, release_condition="eligible", release_action="notify")
        self.add_ticket("T-3", url)
        self.refresh_pull()
        self.capture()
        rows = self.db.execute("SELECT id, context FROM events WHERE actor = 'watcher:T:github-events' "
                               "AND action = 'log' ORDER BY id").fetchall()
        self.assertEqual(len(rows), 2)
        for index, field in enumerate(("missing", "invalid", "object", "marker", "id", "base")):
            with self.subTest(field=field):
                bad = rows[index % 2]
                data = ledger.event_context(bad)
                proof = data["verified_release_merge"]
                if field == "missing":
                    del proof["checked_at"]
                elif field == "invalid":
                    proof["checked_at"] = "invalidZ"
                elif field == "object":
                    data["provider_at"] = {}
                elif field == "marker":
                    data["verified_release_merge"] = []
                elif field == "id":
                    proof["source_id"] = True
                else:
                    proof["base"] = "dev"
                with write(self.db):
                    for row in rows:
                        self.db.execute("UPDATE events SET context = ? WHERE id = ?",
                                        (json.dumps(data) if row is bad else row["context"], row["id"]))
                observation = self.observe(offset=10 + index, attempt=f"1:2:{index+1}")
                self.assertEqual(self.apply(observation), {"recorded": 1, "resumed": 0})
                self.assertEqual(self.logs()[-1][0], 1 if commit_first else 2)
                self.assertEqual(self.apply(observation), NONE)

    def test_commit_first(self):
        self.check_mixed(True)

    def test_commit_last(self):
        self.check_mixed(False)
