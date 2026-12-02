"""Persist and deliver opted-in GitHub CI Activity from the existing refresh."""

from dataclasses import replace
from datetime import datetime
import json

import tasks_extensions as extensions
from tasks_github_ci import CIReceipt, CIScope, due_ci_batches, summarize_ci


def _stage(db, task_id, source_id, key, head, observed_at, evidence, *, pending=False):
    db.execute(
        """INSERT INTO github_ci_evidence (task_id, source_id, receipt_key, head_sha, observed_at, evidence, pending)
           VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING""",
        (task_id, source_id, key, head, observed_at, json.dumps(evidence), int(pending)),
    )


def _deliver_batches(db, project, task_id, source_id, policy, now, window):
    rows = db.execute(
        """SELECT receipt_key, head_sha, observed_at, evidence FROM github_ci_evidence
           WHERE task_id = ? AND source_id = ? AND pending = 1""",
        (task_id, source_id),
    ).fetchall()
    receipts = [
        CIReceipt(CIScope(project, task_id, source_id, row["head_sha"]), row["receipt_key"],
                  datetime.fromisoformat(row["observed_at"]), json.loads(row["evidence"]))
        for row in rows
    ]
    delivered = 0
    for batch in due_ci_batches(receipts, now=datetime.fromisoformat(now), window_seconds=window):
        first = batch.receipts[0].evidence
        if len(batch.receipts) == 1:
            evidence = first
        else:
            children = [receipt.evidence for receipt in batch.receipts]
            notes = [
                f"- {child['note']} ({child['at']}, [check run {child['context']['check_run_id']}]({child['links'][0][1]}))"
                for child in children
            ]
            evidence = {
                "kind": "ci-batch", "at": max(child["at"] for child in children),
                "note": f"{len(children)} GitHub CI jobs completed.",
                "links": [tuple(first["links"][1])],
                "context": {"head_sha": batch.scope.head_sha, "github_source": first["context"]["github_source"],
                            "ci_receipts": children, "activity_details": "\n".join(notes)},
            }
        delivered += int(extensions.record(db, task_id, source_id, batch.delivery_key, evidence, policy))
        for receipt in batch.receipts:
            db.execute(
                "UPDATE github_ci_evidence SET pending = 0 WHERE task_id = ? AND source_id = ? AND receipt_key = ?",
                (task_id, source_id, receipt.delivery_key),
            )
    return delivered


def _summarize(db, project, task_id, source_id, item, rule, checked_at, snapshot, threshold):
    head, observed = snapshot
    now = datetime.fromisoformat(checked_at)
    tracked = set(rule.tracked_checks)
    attempts = []
    for attempt in observed.attempts:
        if attempt.check not in tracked:
            continue
        if attempt.conclusion is None and attempt.pending_since is None:
            key = f"ci-pending:{head}:{attempt.run_id}"
            _stage(db, task_id, source_id, key, head, checked_at, {})
            first = db.execute(
                "SELECT observed_at FROM github_ci_evidence WHERE task_id = ? AND source_id = ? AND receipt_key = ?",
                (task_id, source_id, key),
            ).fetchone()
            attempt = replace(attempt, pending_since=datetime.fromisoformat(first["observed_at"]))
        attempts.append(attempt)
    summary = summarize_ci(CIScope(project, task_id, source_id, head), tracked=tracked,
                           attempts=attempts, complete=observed.complete, now=now,
                           pending_threshold_seconds=threshold)
    if summary.delivery_key is None:
        return 0
    title = {
        "passed": "All tracked GitHub CI checks passed.",
        "failed": "A tracked GitHub CI check failed.",
        "pending_overdue": "A tracked GitHub CI check is still pending.",
    }[summary.state]
    details = "\n".join(
        f"- {attempt.check.name} — {attempt.conclusion or attempt.status} "
        f"([check run {attempt.run_id}]({item.url}/checks?check_run_id={attempt.run_id}))"
        for attempt in summary.attempts
    )
    return int(extensions.record(db, task_id, source_id, summary.delivery_key, {
        "kind": "ci-summary", "at": checked_at, "note": title,
        "links": [("GitHub pull request", item.url)],
        "context": {"github_source": item.url, "head_sha": head, "conclusion": summary.state,
                    "coverage_complete": summary.coverage_complete, "activity_details": details},
    }, rule.ci_jobs, release_wait=False))


def deliver_ci(db, project, task_id, source_id, item, rule, config, checked_at, checks, snapshot):
    summary = config["ci_mode"] == "summary"
    window = config["batch_window_seconds"]
    if window or summary:
        for key, evidence in checks:
            if not extensions.already_recorded(db, task_id, source_id, key):
                _stage(db, task_id, source_id, key, evidence["context"]["head_sha"], checked_at, evidence,
                       pending=not summary)
    if summary:
        if snapshot is None:
            return 0
        return _summarize(db, project, task_id, source_id, item, rule, checked_at, snapshot,
                          config["pending_threshold_seconds"])
    count = _deliver_batches(db, project, task_id, source_id, rule.ci_jobs, checked_at, window)
    if not window:
        archived = {row[0] for row in db.execute(
            "SELECT receipt_key FROM github_ci_evidence WHERE task_id = ? AND source_id = ?",
            (task_id, source_id),
        )}
        for key, evidence in checks:
            if key not in archived:
                count += int(extensions.record(db, task_id, source_id, key, evidence, rule.ci_jobs))
    return count
