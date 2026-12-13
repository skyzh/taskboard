"""Decide what to report from already-collected GitHub CI observations."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timedelta


@dataclass(frozen=True, order=True)
class CIScope:
    """A linked pull request and head within one ticket's visibility boundary."""

    project: str
    task_id: int
    source_id: int
    head_sha: str


@dataclass(frozen=True)
class CIReceipt:
    scope: CIScope
    delivery_key: str
    received_at: datetime
    evidence: dict


@dataclass(frozen=True)
class CIBatch:
    scope: CIScope
    receipts: tuple[CIReceipt, ...]

    @property
    def delivery_key(self):
        first_key = self.receipts[0].delivery_key
        if len(self.receipts) == 1:
            return first_key
        return f"ci-batch:{self.scope.head_sha}:{first_key}"


def due_ci_batches(receipts, *, now, window_seconds):
    """Group undelivered receipts by arrival within a first-receipt window.

    Pass the full set of outstanding receipts, including those from prior
    refreshes. Keep unreturned receipts pending. A group key is scoped by the
    caller's ticket and source, as with existing extension delivery keys.
    """
    arrivals = sorted(receipts, key=lambda receipt: (receipt.received_at, receipt.scope, receipt.delivery_key))
    by_scope = defaultdict(dict)
    for receipt in arrivals:
        by_scope[receipt.scope].setdefault(receipt.delivery_key, receipt)

    window = timedelta(seconds=window_seconds)
    ready = []
    for scope, unique in by_scope.items():
        batch = []
        for receipt in unique.values():
            if batch and receipt.received_at - batch[0].received_at >= window:
                ready.append(CIBatch(scope, tuple(batch)))
                batch = []
            if not batch and receipt.received_at + window > now:
                break
            batch.append(receipt)
        if batch:
            ready.append(CIBatch(scope, tuple(batch)))

    return ready


@dataclass(frozen=True, order=True)
class TrackedCheck:
    name: str
    app_id: int


@dataclass(frozen=True)
class CheckAttempt:
    """Provider evidence for the current attempt of an explicitly tracked check."""

    check: TrackedCheck
    head_sha: str
    run_id: int
    status: str
    conclusion: str | None
    started_at: datetime | None = None
    completed_at: datetime | None = None


@dataclass(frozen=True)
class CISummary:
    scope: CIScope
    state: str
    delivery_key: str | None
    attempts: tuple[CheckAttempt, ...]
    unverified_checks: tuple[TrackedCheck, ...]
    coverage_complete: bool


_PENDING = {"queued", "in_progress", "requested", "waiting", "pending"}
_FAILURES = {"failure", "cancelled", "timed_out", "action_required", "startup_failure"}
_FINISHED = _FAILURES | {"success", "skipped", "neutral", "stale"}
LEGACY_SUMMARY_STATES = ("passed", "failed", "pending_overdue")
_REPORTABLE = {*LEGACY_SUMMARY_STATES, "completed"}


def summarize_ci(scope, *, tracked, attempts, complete, now, deadline):
    """Reduce an explicit current-attempt snapshot without making provider reads.

    The observer supplies the current head and only current attempts. If the
    provider cannot disambiguate reruns it leaves those attempts ambiguous.
    Complete means the collector verified coverage across all relevant pages.
    """
    expected = set(tracked)
    matches = defaultdict(set)
    for attempt in attempts:
        if attempt.head_sha == scope.head_sha and attempt.check in expected:
            matches[attempt.check].add(attempt)

    verified, unverified, unfinished = [], [], []
    timed_out = deadline is not None and now >= deadline
    for check in sorted(expected):
        candidates = matches[check]
        if len(candidates) != 1:
            unverified.append(check)
            continue

        attempt = next(iter(candidates))
        if attempt.status == "completed" and attempt.conclusion in _FINISHED:
            if timed_out and attempt.completed_at is not None and attempt.completed_at > deadline:
                attempt = replace(attempt, status="pending", conclusion=None)
                unfinished.append(attempt)
        elif attempt.status in _PENDING and attempt.conclusion is None:
            unfinished.append(attempt)
        else:
            unverified.append(check)
            continue
        verified.append(attempt)

    coverage_complete = bool(expected and complete and not unverified)
    if coverage_complete and not unfinished:
        conclusions = {attempt.conclusion for attempt in verified}
        if conclusions & _FAILURES:
            state = "failed"
        else:
            state = "passed" if conclusions == {"success"} else "completed"
    elif expected and timed_out:
        state = "pending_overdue"
    elif not coverage_complete:
        state = "unknown"
    else:
        state = "pending"

    key = f"ci-summary:{scope.head_sha}" if state in _REPORTABLE else None
    return CISummary(scope, state, key, tuple(verified), tuple(unverified), coverage_complete)


@dataclass(frozen=True)
class CheckSnapshot:
    """One bounded current-head collection, with unmodified provider jobs."""

    jobs: tuple[dict, ...]
    attempts: tuple[CheckAttempt, ...]
    complete: bool
    first_page: tuple[dict, ...]


def _check_time(at):
    if isinstance(at, str):
        try:
            observed = datetime.fromisoformat(at)
        except ValueError:
            return None
        if observed.tzinfo is not None:
            return observed
    return None


def read_check_snapshot(read_page, *, head_sha, tracked, page_limit):
    """Collect pages in one refresh using the caller's allotted provider reads.

    The caller supplies the read budget and fetches pages of the same head.
    Return None from read_page when the provider cannot supply a page.
    A bounded or inconsistent snapshot retains job evidence, but cannot say
    which attempt is current. Multiple same-name and app attempts in a
    complete snapshot remain ambiguous for the reducer.
    """
    tracked = set(tracked)
    jobs = {}
    total = None
    complete = False
    first_page = ()
    for number in range(1, page_limit + 1):
        response = read_page(number)
        if response is None:
            break
        headers, document = response
        page = document.get("check_runs")
        count = document.get("total_count")
        if number == 1 and isinstance(page, list):
            first_page = tuple(page[:100])
        if not isinstance(page, list) or len(page) > 100 or type(count) is not int or count < 0:
            break
        if total is not None and total != count:
            break
        total = count
        for job in page:
            if not isinstance(job, dict) or type(job.get("id")) is not int or job["id"] <= 0:
                break
            if job["id"] in jobs or job.get("head_sha") != head_sha:
                break
            jobs[job["id"]] = job
        else:
            link = headers.get("link", "")
            if 'rel="next"' in link and len(jobs) < total and page:
                continue
            complete = 'rel="next"' not in link and len(jobs) == total
        break

    attempts = []
    for job in jobs.values():
        app = job.get("app")
        name = job.get("name")
        status = job.get("status")
        conclusion = job.get("conclusion")
        if (not isinstance(app, dict) or type(app.get("id")) is not int
                or not isinstance(name, str) or not isinstance(status, str)
                or conclusion is not None and not isinstance(conclusion, str)):
            # A malformed job could be a tracked rerun.
            complete = False
            continue
        check = TrackedCheck(name, app["id"])
        if check in tracked:
            attempts.append(CheckAttempt(check, head_sha, job["id"], status, conclusion,
                                         _check_time(job.get("started_at")), _check_time(job.get("completed_at"))))
    return CheckSnapshot(tuple(jobs.values()), tuple(attempts), complete, first_page)
