"""Decide what to report from already-collected GitHub CI observations."""

from collections import defaultdict
from dataclasses import dataclass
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
    pending_since: datetime | None = None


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
_REPORTABLE = {"passed", "failed", "pending_overdue"}


def summarize_ci(scope, *, tracked, attempts, complete, now, pending_threshold_seconds):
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

    verified, unverified, pending, failed = [], [], [], []
    for check in sorted(expected):
        candidates = matches[check]
        if len(candidates) != 1:
            unverified.append(check)
            continue

        attempt = next(iter(candidates))
        verified.append(attempt)
        if attempt.status in _PENDING and attempt.conclusion is None:
            pending.append(attempt)
        elif attempt.status == "completed" and attempt.conclusion in _FAILURES:
            failed.append(attempt)
        elif (attempt.status, attempt.conclusion) != ("completed", "success"):
            unverified.append(check)

    coverage_complete = bool(expected and complete and not unverified)
    threshold = timedelta(seconds=pending_threshold_seconds)
    if failed:
        state = "failed"
    elif any(attempt.pending_since is not None and now - attempt.pending_since > threshold for attempt in pending):
        state = "pending_overdue"
    elif not coverage_complete:
        state = "unknown"
    elif pending:
        state = "pending"
    else:
        state = "passed"

    key = f"ci-summary:{scope.head_sha}:{state}" if state in _REPORTABLE else None
    return CISummary(scope, state, key, tuple(verified), tuple(unverified), coverage_complete)
