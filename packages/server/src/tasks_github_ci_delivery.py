"""Persist and deliver opted-in GitHub CI Activity from the existing refresh."""

from datetime import datetime, timedelta
import json

import tasks_core as ledger
import tasks_extensions as extensions
import tasks_wait_verifier as wait_verifier
import tasks_ring1 as ring1
from taskboard_server import watcher_identity
from tasks_github_ci import CIReceipt, CIScope, LEGACY_SUMMARY_STATES, due_ci_batches, summarize_ci


def _stage(db, task_id, source_id, key, head, observed_at, evidence, *, pending=False):
    return bool(db.execute(
        """INSERT INTO github_ci_evidence (task_id, source_id, receipt_key, head_sha, observed_at, evidence, pending)
           VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING""",
        (task_id, source_id, key, head, observed_at, json.dumps(evidence), int(pending)),
    ).rowcount)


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
    tracked = set(rule.tracked_checks)
    if not tracked:
        return 0
    head, observed = snapshot
    now = datetime.fromisoformat(checked_at)
    starts = [attempt.started_at for attempt in observed.attempts
              if attempt.check in tracked and attempt.started_at is not None and attempt.started_at <= now]
    clock_key = f"ci-summary-start:{head}"
    # The revision keeps its original clock when a job reruns or a later poll is partial.
    _stage(db, task_id, source_id, clock_key, head, min(starts, default=now).isoformat(), {})
    clock = db.execute(
        "SELECT observed_at FROM github_ci_evidence WHERE task_id = ? AND source_id = ? AND receipt_key = ?",
        (task_id, source_id, clock_key),
    ).fetchone()
    deadline = datetime.fromisoformat(clock["observed_at"]) + timedelta(seconds=threshold)
    summary = summarize_ci(CIScope(project, task_id, source_id, head), tracked=tracked,
                           attempts=observed.attempts, complete=observed.complete, now=now, deadline=deadline)
    if summary.delivery_key is None:
        return 0
    legacy_keys = [f"{summary.delivery_key}:{state}" for state in LEGACY_SUMMARY_STATES]
    if any(extensions.already_recorded(db, task_id, source_id, key) for key in legacy_keys):
        return 0
    title = {
        "passed": "All tracked GitHub CI checks passed.",
        "failed": "Tracked GitHub CI checks finished with failures.",
        "completed": "All tracked GitHub CI checks finished.",
        "pending_overdue": "GitHub CI reached the reporting timeout.",
    }[summary.state]
    details = [
        f"- {attempt.check.name} — {attempt.conclusion or attempt.status} "
        f"([check run {attempt.run_id}]({item.url}/checks?check_run_id={attempt.run_id}))"
        for attempt in summary.attempts
    ]
    details.extend(f"- {check.name} — current status unverified" for check in summary.unverified_checks)
    if not summary.coverage_complete:
        details[:0] = ["The watcher could not verify complete coverage of the tracked checks.", ""]
    saved = extensions.record(db, task_id, source_id, summary.delivery_key, {
        "kind": "ci-summary", "at": checked_at, "note": title,
        "links": [("GitHub pull request", item.url)],
        "context": {"github_source": item.url, "head_sha": head, "conclusion": summary.state,
                    "coverage_complete": summary.coverage_complete, "activity_details": "\n".join(details)},
    }, rule.ci_jobs, release_wait=False)
    if saved:
        # A watcher rolled back to the previous delivery format must not repost this revision.
        for key in legacy_keys:
            extensions.accept_delivery(db, task_id, source_id, key)
    return int(saved)


def _resume_ci_wait(db, project, task_id, source_id, item, rule, checked_at, snapshot):
    task = ledger.get_task(db, task_id)
    if task["state"] != "waiting" or not task["dri"] or checked_at <= task["at"]:
        return
    context = ledger.event_context(task)
    wait = context.get("external_wait") or {}
    target = wait.get("github_ci")
    head, observed = snapshot
    if (not target or target["source_id"] != source_id or target["project"] != project
            or target["head_sha"] != head or target["pull"] != item.url or ring1.private(db, project)
            or not wait_verifier.external_wait_proof(db, task, context)
            or set(extensions.parse_checks(target["required_checks"])) != set(rule.tracked_checks)):
        return

    # Activity is reported once per head, possibly at timeout. A reviewed wait
    # instead needs the current complete snapshot, even after that report.
    now = datetime.fromisoformat(checked_at)
    result = summarize_ci(CIScope(project, task_id, source_id, head), tracked=rule.tracked_checks,
                          attempts=observed.attempts, complete=observed.complete, now=now, deadline=None)
    if result.state not in ("passed", "failed", "completed"):
        return
    times = [attempt.completed_at for attempt in result.attempts]
    if None in times or max(times) <= datetime.fromisoformat(task["at"]) or max(times) > now:
        return
    actor = watcher_identity.resolve(db, project, extensions.EVENTS)
    if not actor:
        return
    note = {
        "passed": "Required checks passed. Verify the review and merge requirements.",
        "failed": "Required checks failed. Inspect the result before continuing.",
        "completed": "Required checks finished without a clean pass. Inspect the result.",
    }[result.state]
    runs = [{"name": run.check.name, "app_id": run.check.app_id, "run_id": run.run_id,
             "conclusion": run.conclusion, "completed_at": run.completed_at.isoformat()} for run in result.attempts]
    ledger.record_confirmed_blocker(db, task, actor, note, [("GitHub pull request", item.url)], {
        "verified_github_wait": {**wait, "event": "ci-result", "owner": task["dri"], "conclusion": result.state,
                                 "provider_at": max(times).isoformat(), "runs": runs},
    })


def deliver_ci(db, project, task_id, source_id, item, rule, config, checked_at, checks, snapshot, *, open_pull):
    summary = config["ci_mode"] == "summary"
    window = config["batch_window_seconds"]
    latest_job = None
    if window or summary:
        for key, evidence in checks:
            if not extensions.already_recorded(db, task_id, source_id, key):
                staged = _stage(db, task_id, source_id, key, evidence["context"]["head_sha"], checked_at, evidence,
                                pending=not summary)
                if summary and staged and (latest_job is None or evidence["at"] > latest_job["at"]):
                    latest_job = evidence
    if summary:
        if latest_job is not None:
            wait_verifier.release_github_wait(db, ledger.get_task(db, task_id), source_id, None, latest_job)
        if snapshot is None:
            return 0
        if open_pull:
            _resume_ci_wait(db, project, task_id, source_id, item, rule, checked_at, snapshot)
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
