"""Exercise independent review of one exact GitHub release watch."""

from contextlib import closing
import json

from taskboard_server import github_wait_watcher
import tasks_core as ledger
from tasks_extensions import configuration
import tasks_github
from tasks_storage import write
import tasks_wait_verifier as waits
import test_tasks_service as fixtures


class ReleaseWaitTest(fixtures.BackendTestCase):
    def setUp(self, *, reader=None, settings=None):
        fixture = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        config = configuration(json.dumps({"T": {"github-events": {"repository": "example/board"}}}))
        app = fixture.app(reader, portal_reader=True, project_extensions=settings or config)
        self.owner, _ = fixture.login(app, "Avery")
        self.reviewer, self.reviewer_id = fixture.login(app, "Blake")
        fixture.action(self.owner, "create-task", {"title": "Check the release", "step": "Prepare."})
        fixture.action(self.owner, "advance-task", {"id": "T-1", "transition": "start", "note": "Prepare."})

    def register(self, target, condition, action="resume"):
        path = "pull" if isinstance(target, int) else "commit"
        self.url = f"https://github.com/example/board/{path}/{target}"
        watch = self.fixture.action(self.owner, "link-reference", {
            "id": "T-1", "label": "Release source", "url": self.url,
            "release_condition": condition, "release_action": action,
        })["release_watch"]
        self.release = {"source_id": watch["source_id"], "repo": "example/board",
                        "target": target, "condition": condition}
        return watch["generation"]

    def propose(self, status=200, **changes):
        return self.fixture.action(self.owner, "propose-wait", {
            "id": "T-1", "attempt_key": "00000000-0000-0000-0000-000000000001", "reviewer": self.reviewer_id,
            "wait": {"github_release": {**self.release, **changes}, "note": "Check the release.",
                     "trigger": {"event": "Release observed", "actor": "GitHub",
                                 "evidence": "Release receipt", "work_now": "Prepare the comparison."}},
        }, status=status)

    def approve(self, attempt, status=200):
        self.fixture.action(self.reviewer, "record-wait-verdict", {
            "id": "T-1", "attempt_id": attempt, "verdict": "pass", "note": "Checked.", "url": self.url,
        }, status=status)

    def test_reviewed_deployment_wait_is_separate_from_legacy_merge_and_ci_waits(self):
        generation = self.register(4, "deployed")

        def source():
            sources = self.fixture.action(self.owner, "task", query_string={"id": "T-1"})["sources"]
            return next(item for item in sources if item["url"] == self.url)

        self.assertIn("removal_key", source())
        for invalid in ({"target": True}, {"target": "short"}, {"condition": "merged"}, {"unexpected": True}):
            self.propose(400, **invalid)
        for invalid in ({"target": 5}, {"source_id": self.release["source_id"] + 1},
                        {"repo": "other/board"}, {"condition": "eligible"}):
            self.propose(409, **invalid)
        attempt = self.propose()["attempt_id"]
        commit = {"id": "T-1", "transition": "wait", "wait_attempt_id": attempt, "note": "Check the release."}
        self.fixture.action(self.owner, "advance-task", commit, status=409)
        self.approve(attempt)
        self.fixture.action(self.owner, "advance-task", commit)
        self.assertIn("active GitHub wait", source()["removal_blocker"])
        for action in ("remove", "notify"):
            self.fixture.action(self.owner, "link-reference", {
                "id": "T-1", "url": self.url, "label": "Release source",
                "release_condition": "deployed", "release_action": action,
            }, status=409)
        with closing(self.fixture.connect()) as db, write(db):
            task = ledger.get_task(db, 1)
            context = ledger.event_context(task)
            self.assertTrue(waits.external_wait_proof(db, task, context))
            external = context["external_wait"]
            self.assertEqual(external["github_release"], {**self.release, "project": "T", "generation": generation})
            self.assertNotIn("github_ci", external)
            self.assertNotIn("github", external)
            self.assertIsNone(github_wait_watcher.exact_wait(task, tasks_github._source(self.url)))
            waits.release_github_wait(db, task, self.release["source_id"], None,
                                      {"at": "2099-01-01T00:00:00Z", "kind": "pull-merged"})
            self.assertEqual(ledger.get_task(db, 1)["event_id"], task["event_id"])

    def test_commit_wait_rejects_a_superseded_watch(self):
        self.register("a" * 40, "eligible")
        attempt = self.propose()["attempt_id"]
        with closing(self.fixture.connect()) as db, write(db):
            db.execute("UPDATE github_release_watches SET generation = ? WHERE task_id = ?", (attempt, 1))
        self.approve(attempt, status=409)

    def test_notify_only_cannot_back_a_reviewed_wait(self):
        self.register(4, "deployed", "notify")
        self.propose(409)

    def test_signed_registration_retry_edit_and_removal(self):
        url = "https://github.com/example/board/commit/" + "b" * 40
        ref = {"id": "T-1", "label": "Commit", "url": url}
        self.fixture.action(self.owner, "link-reference", ref)

        def watches():
            with closing(self.fixture.connect()) as db:
                return [dict(row) for row in db.execute("SELECT * FROM github_release_watches")]

        self.assertEqual(watches(), [])
        args = ("link-reference", "T-1", "Commit", url, "--release-condition", "eligible", "--release-action")
        status, _, error = self.fixture.shared_cli(self.owner, *args, "notify", "--contains-change")
        self.assertEqual(status, 0, error)
        original, = watches()
        self.assertTrue(original["contains_change"])
        self.assertEqual(original["action"], "notify")
        self.assertEqual(self.fixture.shared_cli(self.owner, *args, "notify", "--contains-change")[0], 0)
        self.assertEqual(watches(), [original])
        changed = self.register("b" * 40, "eligible")
        self.assertGreater(changed, original["generation"])
        self.assertFalse(watches()[0]["contains_change"])
        self.register("b" * 40, "deployed")
        for _ in range(2):
            self.assertEqual(self.fixture.shared_cli(self.owner, *args, "remove")[0], 0)
        self.assertEqual([row["condition"] for row in watches()], ["deployed"])
        sources = self.fixture.action(self.owner, "task", query_string={"id": "T-1"})["sources"]
        commit = next(source for source in sources if source["url"] == url)
        self.assertEqual(commit["label"], "Release source")
        self.fixture.action(self.owner, "remove-ticket-link", {"id": "T-1", "removal_key": commit["removal_key"]})
        self.assertEqual(watches(), [])

    def test_rejects_wrong_owner_repository_and_target_without_attaching(self):
        url = "https://github.com/example/board/pull/42"
        ref = {"id": "T-1", "label": "Release", "url": url, "release_condition": "eligible",
               "release_action": "notify"}
        self.fixture.action(self.reviewer, "link-reference", ref, status=409)
        for change in ({"url": url.replace("example", "other")}, {"url": url.replace("pull", "issues")},
                       {"url": url.replace("pull", "commit")}, {"release_action": "ready"},
                       {"release_condition": "merged"}):
            self.fixture.action(self.owner, "link-reference", {**ref, **change}, status=409)
        with closing(self.fixture.connect()) as db:
            self.assertFalse(db.execute("SELECT * FROM task_sources").fetchone())
            self.assertFalse(db.execute("SELECT * FROM task_references").fetchone())
