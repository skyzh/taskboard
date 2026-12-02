"""Fictional CI observations for batching and current-head summary decisions."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest

from tasks_github import GitHubReader, _source
from tasks_github_ci import CIReceipt, CIScope, CheckAttempt, TrackedCheck, due_ci_batches, summarize_ci


AT = datetime(2030, 1, 1, 10, tzinfo=timezone.utc)
HEAD, NEXT_HEAD = "a" * 40, "b" * 40
SCOPE = CIScope("T", 17, 8, HEAD)


def receipt(run, seconds, *, scope=SCOPE):
    provider_at = "2030-01-01T09:59:59Z"
    key = f"github:ci-job:{run}:{provider_at}"
    return CIReceipt(scope, key, AT + timedelta(seconds=seconds), {
        "kind": "ci-job", "at": provider_at, "note": f"Check {run} passed.",
        "context": {"check_run_id": run, "github_activity_id": key, "head_sha": scope.head_sha},
        "links": [("GitHub check", f"https://github.com/fictional/board/actions/runs/17/job/{run}")],
    })


class GitHubCIBatchesTest(unittest.TestCase):
    def test_first_receipt_starts_the_window_and_boundary_starts_the_next(self):
        first, simultaneous, last, boundary = (receipt(index, seconds) for index, seconds in
                                                enumerate((0, 0, 59, 60), 1))
        candidates = [boundary, last, first, simultaneous, first]

        self.assertEqual(due_ci_batches(candidates, now=AT + timedelta(seconds=59), window_seconds=60), [])
        once = due_ci_batches(candidates, now=AT + timedelta(seconds=60), window_seconds=60)
        self.assertEqual(len(once), 1)
        self.assertEqual(once[0].receipts, (first, simultaneous, last))
        self.assertEqual(due_ci_batches(reversed(candidates), now=AT + timedelta(seconds=60), window_seconds=60), once)

        next_batch = due_ci_batches([boundary], now=AT + timedelta(seconds=120), window_seconds=60)
        self.assertEqual(next_batch[0].receipts, (boundary,))
        self.assertNotEqual(once[0].delivery_key, next_batch[0].delivery_key)
        immediate = due_ci_batches(candidates, now=AT + timedelta(seconds=60), window_seconds=0)
        self.assertEqual([group.receipts for group in immediate], [(first,), (simultaneous,), (last,), (boundary,)])
        self.assertEqual([group.delivery_key for group in immediate],
                         [item.delivery_key for item in (first, simultaneous, last, boundary)])

    def test_batch_preserves_each_receipt_from_the_existing_github_reader(self):
        source = _source("https://github.com/fictional/board/pull/17")
        finished_at = "2030-01-01T09:59:59Z"
        jobs = [{
            "id": run, "name": name, "head_sha": HEAD, "app": {"slug": "github-actions"},
            "status": "completed", "conclusion": result, "completed_at": finished_at,
            "html_url": f"https://github.com/fictional/board/actions/runs/7/job/{run}",
        } for run, name, result in [(1, "Portable checks", "success"), (2, "Release qualification", "skipped"),
                                    (3, "Database replay", "failure")]]
        requested = []

        def read(request):
            requested.append(request.full_url)
            return 200, {}, {"total_count": len(jobs), "check_runs": jobs}

        observed, warning = GitHubReader(transport=read).completed_ci_jobs(source, {"head": {"sha": HEAD}})
        self.assertIsNone(warning)
        self.assertEqual(len(requested), 1)
        receipts = [CIReceipt(SCOPE, key, AT, evidence) for key, evidence in observed]
        groups = due_ci_batches(receipts, now=AT + timedelta(minutes=1), window_seconds=60)
        self.assertEqual(len(groups), 1)
        self.assertEqual(tuple((event.delivery_key, event.evidence) for event in groups[0].receipts), tuple(observed))
        self.assertEqual({event.evidence["at"] for event in groups[0].receipts}, {finished_at})
        self.assertEqual(len(requested), 1)

    def test_same_receipt_identity_cannot_join_across_visibility_or_head(self):
        scopes = [
            SCOPE, replace(SCOPE, project="PRIVATE"), replace(SCOPE, task_id=18),
            replace(SCOPE, source_id=9), replace(SCOPE, head_sha=NEXT_HEAD),
        ]
        candidates = [receipt(run, 0, scope=scope) for scope in scopes for run in (1, 2)]
        groups = due_ci_batches(candidates, now=AT + timedelta(seconds=60), window_seconds=60)
        self.assertEqual({group.scope for group in groups}, set(scopes))
        for group in groups:
            self.assertEqual(group.receipts, tuple(receipt(run, 0, scope=group.scope) for run in (1, 2)))


class GitHubCISummaryTest(unittest.TestCase):
    def setUp(self):
        self.tracked = [TrackedCheck(f"Matrix {job:03}", 17) for job in range(113)]
        self.attempts = [CheckAttempt(check, HEAD, number, "completed", "success")
                         for number, check in enumerate(self.tracked, 1)]

    def summary(self, attempts, *, complete=True, now=AT, scope=SCOPE, tracked=None):
        return summarize_ci(scope, tracked=self.tracked if tracked is None else tracked, attempts=attempts,
                            complete=complete, now=now, pending_threshold_seconds=3600)

    def test_more_than_one_page_requires_verified_coverage_of_every_tracked_job(self):
        first, second = self.attempts[:100], self.attempts[100:]
        for complete in (True, False):
            result = self.summary(first, complete=complete)
            self.assertEqual((result.state, result.delivery_key), ("unknown", None))
            self.assertEqual(result.unverified_checks, tuple(self.tracked[100:]))

        self.assertEqual(self.summary(first + second, complete=False).state, "unknown")
        ready = self.summary(first + second)
        self.assertEqual(ready.state, "passed")
        self.assertTrue(ready.coverage_complete)
        self.assertEqual(ready.attempts, tuple(self.attempts))
        self.assertEqual(self.summary(second + first + first), ready)
        self.assertEqual(self.summary(first + second, tracked=[]).state, "unknown")

    def test_final_page_failure_and_rerun_preserve_current_evidence_and_delivery_identity(self):
        old = replace(self.attempts[-1], conclusion="failure")
        rerun = replace(self.attempts[-1], run_id=114)
        earlier = self.attempts[:-1]
        failure = self.summary(earlier + [old])
        self.assertEqual(failure.state, "failed")
        self.assertEqual(failure.attempts[-1], old)
        self.assertEqual(self.summary([old], complete=False).state, "failed")
        self.assertEqual(self.summary(earlier + [old, rerun]).state, "unknown")
        recovery = self.summary(earlier + [rerun])
        self.assertEqual(recovery.state, "passed")
        self.assertEqual(recovery.attempts[-1], rerun)
        self.assertNotEqual(failure.delivery_key, recovery.delivery_key)
        self.assertEqual(recovery.delivery_key, self.summary(self.attempts).delivery_key)

    def test_old_head_and_untracked_app_never_satisfy_current_check(self):
        new_scope = replace(SCOPE, head_sha=NEXT_HEAD)
        self.assertEqual(self.summary(self.attempts, scope=new_scope).state, "unknown")
        current = [replace(attempt, head_sha=NEXT_HEAD) for attempt in self.attempts]
        wrong_app = replace(current[-1], check=TrackedCheck(self.tracked[-1].name, 42))
        self.assertEqual(self.summary(current[:-1] + [wrong_app], scope=new_scope).state, "unknown")
        replacement = self.summary(self.attempts + current, scope=new_scope)
        self.assertEqual(replacement.attempts, tuple(current))
        self.assertNotEqual(replacement.delivery_key, self.summary(self.attempts).delivery_key)

    def test_pending_alert_is_strictly_after_threshold_and_ignores_unverified_timing(self):
        pending = replace(self.attempts[-1], status="queued", conclusion=None, pending_since=AT)
        checks = self.attempts[:-1] + [pending]
        boundary = AT + timedelta(hours=1)
        self.assertEqual(self.summary(checks, now=boundary).state, "pending")
        overdue = self.summary(checks, now=boundary + timedelta(seconds=1))
        self.assertEqual(overdue.state, "pending_overdue")
        self.assertEqual(overdue.delivery_key, self.summary(checks, now=boundary + timedelta(days=1)).delivery_key)
        no_time = self.attempts[:-1] + [replace(pending, pending_since=None)]
        self.assertEqual(self.summary(no_time, now=boundary + timedelta(days=1)).state, "pending")

    def test_nonpassing_terminal_conclusions_never_produce_green(self):
        for conclusion in ("skipped", "neutral", "stale", None):
            with self.subTest(conclusion=conclusion):
                checks = self.attempts[:-1] + [replace(self.attempts[-1], conclusion=conclusion)]
                self.assertEqual(self.summary(checks).state, "unknown")
