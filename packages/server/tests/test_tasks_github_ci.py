"""Fictional CI observations for batching and current-head summary decisions."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest

from tasks_github import GitHubReader, _source
from tasks_github_ci import (
    CIReceipt, CIScope, CheckAttempt, TrackedCheck, due_ci_batches, read_check_snapshot, summarize_ci,
)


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
                            complete=complete, now=now, deadline=AT + timedelta(hours=1))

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
        self.assertEqual(self.summary([old], complete=False).state, "unknown")
        self.assertEqual(self.summary(earlier + [old, rerun]).state, "unknown")
        recovery = self.summary(earlier + [rerun])
        self.assertEqual(recovery.state, "passed")
        self.assertEqual(recovery.attempts[-1], rerun)
        self.assertEqual(failure.delivery_key, recovery.delivery_key)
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

    def test_timeout_preserves_pass_fail_and_pending_checks_at_the_boundary(self):
        pending = replace(self.attempts[-1], status="queued", conclusion=None, started_at=AT)
        failed = replace(self.attempts[-2], conclusion="failure")
        checks = self.attempts[:-2] + [failed, pending]
        boundary = AT + timedelta(hours=1)
        self.assertEqual(self.summary(checks, now=boundary - timedelta(seconds=1)).state, "pending")
        overdue = self.summary(checks, now=boundary)
        self.assertEqual(overdue.state, "pending_overdue")
        self.assertEqual(overdue.attempts[-3:], (self.attempts[-3], failed, pending))
        self.assertEqual(overdue.delivery_key, self.summary(checks, now=boundary + timedelta(days=1)).delivery_key)
        incomplete = self.summary(checks[:-1], complete=False, now=boundary)
        self.assertEqual(incomplete.state, "pending_overdue")
        self.assertFalse(incomplete.coverage_complete)
        self.assertEqual(incomplete.unverified_checks, (pending.check,))

    def test_first_poll_after_deadline_distinguishes_late_and_on_time_completion(self):
        deadline = AT + timedelta(hours=1)
        after = deadline + timedelta(minutes=1)
        finished = self.attempts[:-1] + [replace(self.attempts[-1], completed_at=deadline)]
        self.assertEqual(self.summary(finished, now=after).state, "passed")
        late = finished[:-1] + [replace(finished[-1], completed_at=after)]
        timed_out = self.summary(late, now=after)
        self.assertEqual(timed_out.state, "pending_overdue")
        self.assertIsNone(timed_out.attempts[-1].conclusion)
        self.assertEqual(timed_out.attempts[-1].status, "pending")

    def test_nonpassing_terminal_conclusions_never_produce_green(self):
        for conclusion in ("skipped", "neutral", "stale"):
            with self.subTest(conclusion=conclusion):
                checks = self.attempts[:-1] + [replace(self.attempts[-1], conclusion=conclusion)]
                self.assertEqual(self.summary(checks).state, "completed")
        unknown = self.attempts[:-1] + [replace(self.attempts[-1], conclusion=None)]
        self.assertEqual(self.summary(unknown).state, "unknown")


class GitHubCICheckSnapshotTest(unittest.TestCase):
    def setUp(self):
        self.jobs = [{"id": number, "name": f"Matrix {number}", "app": {"id": 17}, "head_sha": HEAD,
                      "status": "completed", "conclusion": "success"} for number in range(1, 114)]
        self.tracked = [TrackedCheck(job["name"], 17) for job in self.jobs]
        self.calls = []

    def collect(self, *, limit=2, missing=False, mutate_second=None):
        def read(number):
            self.calls.append(number)
            jobs = self.jobs[:100] if number == 1 else self.jobs[100:]
            headers = {"link": '<https://provider.example/checks?page=2>; rel="next"'} if number == 1 else {}
            if number == 2 and missing:
                return None
            if number == 2 and mutate_second:
                jobs = mutate_second(jobs)
            return headers, {"check_runs": jobs, "total_count": len(self.jobs)}

        return read_check_snapshot(read, head_sha=HEAD, tracked=self.tracked, page_limit=limit)

    def summary(self, snapshot):
        return summarize_ci(SCOPE, tracked=self.tracked, attempts=snapshot.attempts,
                            complete=snapshot.complete, now=AT, deadline=AT + timedelta(hours=1))

    def test_requires_verified_final_page_and_preserves_all_provider_jobs(self):
        complete = self.collect()
        self.assertEqual(self.calls, [1, 2])
        self.assertEqual(complete.jobs, tuple(self.jobs))
        self.assertTrue(complete.complete)
        self.assertEqual(self.summary(complete).state, "passed")

        for args, pages in (({"limit": 1}, [1]), ({"missing": True}, [1, 2]),
                            ({"mutate_second": lambda jobs: jobs[:-1]}, [1, 2]),
                            ({"mutate_second": lambda jobs: [self.jobs[0], *jobs[1:]]}, [1, 2])):
            with self.subTest(args=args):
                self.calls.clear()
                partial = self.collect(**args)
                self.assertEqual(self.calls, pages)
                self.assertFalse(partial.complete)
                self.assertEqual(partial.jobs[:100], tuple(self.jobs[:100]))
                self.assertEqual(partial.attempts[:100], complete.attempts[:100])
                self.assertEqual(self.summary(partial).state, "unknown")

    def test_ambiguous_rerun_and_head_change_cannot_pass(self):
        rerun = {**self.jobs[-1], "id": 114, "status": "queued", "conclusion": None}
        self.jobs.append(rerun)
        ambiguous = self.collect()
        self.assertTrue(ambiguous.complete)
        self.assertEqual(self.summary(ambiguous).state, "unknown")
        self.assertEqual([attempt.run_id for attempt in ambiguous.attempts if attempt.check == self.tracked[-1]],
                         [113, 114])

        stale = self.collect(mutate_second=lambda jobs: [{**jobs[0], "head_sha": NEXT_HEAD}, *jobs[1:]])
        self.assertFalse(stale.complete)
        self.assertEqual(self.summary(stale).state, "unknown")
