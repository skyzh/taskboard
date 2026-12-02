"""Require the observed branch, check identities and exact protected-main revision."""

import unittest

from checked_main import CHECKS, CHECK_POLL_SECONDS, CHECK_WAIT_SECONDS, allowed
from github_main import RequiredChecksNotReady
from release_plan import ReleaseRejected

REVISION = "a" * 40
BASE = "/repos/example/board"


class CheckedMainTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.now = 0
        self.pauses = []
        self.check_path = BASE + f"/commits/{REVISION}/check-runs?filter=latest&per_page=100"
        self.deploy_path = BASE + f"/deployments?sha={REVISION}&environment=github-pages&per_page=10"
        self.documents = {
            BASE + "/branches/main": {"name": "main", "protected": True, "commit": {"sha": REVISION}},
            self.check_path: {
                "total_count": len(CHECKS),
                "check_runs": [
                    {"name": name, "app": {"id": app}, "id": index, "head_sha": REVISION,
                     "status": "completed", "conclusion": "success"}
                    for index, (name, app) in enumerate(CHECKS.items(), 1)
                ],
            },
            BASE + "/rules/branches/main": [
                {"type": "pull_request"},
                {"type": "required_status_checks", "parameters": {
                    "strict_required_status_checks_policy": True,
                    "required_status_checks": [
                        {"context": name, "integration_id": app} for name, app in CHECKS.items()
                    ],
                }},
            ],
            self.deploy_path: [],
        }

    def read(self, url):
        self.calls.append(url)
        return self.documents[url]

    def schedule(self, pause):
        def delay(seconds):
            self.pauses.append(seconds)
            self.now += seconds
            pause()

        return allowed("example/board", REVISION, automatic=True, read=self.read,
                       clock=lambda: self.now, pause=delay)

    def test_current_branch_and_pinned_checks_pass(self):
        self.assertTrue(allowed("example/board", REVISION, read=self.read))

    def test_superseded_commit_skips_before_checks_or_publication(self):
        self.assertFalse(allowed("example/board", "b" * 40, read=self.read))
        self.assertEqual(self.calls, [BASE + "/branches/main"])

    def test_failed_required_check_stops_manual_and_automatic_paths(self):
        first, second = self.documents[self.check_path]["check_runs"]
        first.update(status="in_progress", conclusion=None)
        second["conclusion"] = "failure"
        with self.assertRaises(ReleaseRejected):
            allowed("example/board", REVISION, read=self.read)
        with self.assertRaises(ReleaseRejected):
            self.schedule(lambda: self.fail("Do not wait for a failed check."))
        self.assertEqual(self.pauses, [])

    def test_scheduled_run_waits_for_pending_checks_with_current_branch_policy(self):
        document = self.documents[self.check_path]
        first, second = document["check_runs"]
        first.update(status="in_progress", conclusion=None)
        document.update(total_count=1, check_runs=[first])
        rules = self.documents[BASE + "/rules/branches/main"]
        rules[1]["parameters"]["strict_required_status_checks_policy"] = False
        with self.assertRaises(RequiredChecksNotReady):
            allowed("example/board", REVISION, read=self.read)

        def checked():
            first.update(status="completed", conclusion="success")
            document.update(total_count=2, check_runs=[first, second])

        self.assertTrue(self.schedule(checked))
        self.assertEqual(self.pauses, [CHECK_POLL_SECONDS])

    def test_changed_required_check_identity_still_rejects_publication(self):
        policy = self.documents[BASE + "/rules/branches/main"][1]["parameters"]
        policy["strict_required_status_checks_policy"] = False
        policy["required_status_checks"][0]["integration_id"] = 999
        with self.assertRaises(ReleaseRejected):
            allowed("example/board", REVISION, read=self.read)

    def test_scheduled_run_skips_if_protected_tip_moves_while_waiting(self):
        self.documents[self.check_path]["check_runs"][0].update(status="queued", conclusion=None)
        self.assertFalse(self.schedule(lambda: self.documents[BASE + "/branches/main"]["commit"].update(sha="b" * 40)))
        self.assertEqual(self.calls.count(self.check_path), 1)
        self.assertNotIn(self.deploy_path, self.calls)

    def test_scheduled_run_times_out_instead_of_accepting_a_pending_check(self):
        self.documents[self.check_path]["check_runs"][0].update(status="in_progress", conclusion=None)

        def elapse():
            self.now = CHECK_WAIT_SECONDS

        with self.assertRaises(RequiredChecksNotReady):
            self.schedule(elapse)
        self.assertEqual(self.pauses, [CHECK_POLL_SECONDS])
        self.assertNotIn(self.deploy_path, self.calls)

    def test_automatic_repeat_is_skipped_and_manual_fallback_is_available(self):
        self.documents[self.deploy_path] = [{"id": 789, "sha": REVISION, "environment": "github-pages"}]
        statuses = BASE + "/deployments/789/statuses?per_page=1"
        self.documents[statuses] = [{"state": "success", "environment_url": ""}]
        self.assertTrue(allowed("example/board", REVISION, automatic=True, read=self.read))
        self.documents[statuses][0]["environment_url"] = "https://example.test/"
        self.assertFalse(allowed("example/board", REVISION, automatic=True, read=self.read))
        self.assertTrue(allowed("example/board", REVISION, read=self.read))


if __name__ == "__main__":
    unittest.main()
