"""Project opt-in for agent completion evidence, independent of mandatory verification."""

import tasks_core as ledger
import tasks_projects as projects
import tasks_workflow_settings as settings
from taskboard_server.request_fields import RequestError


class Advisory(RequestError):
    code = "DONE_EVIDENCE_REQUIRED"


def confirm(db, task, args):
    """Run after permission and verifier checks, before committing any checklist changes."""
    evidence = {key: value for key in ("verified_by", "remaining") if (value := getattr(args, key))}
    if settings.effective(db, projects.row_project(task))["done_evidence_advisory"]:
        pending = db.execute("""
            SELECT COUNT(*) FROM attention_requests WHERE task_id = ? AND sender = ?
              AND handled_at IS NULL AND canceled_at IS NULL AND (intent IS NULL OR intent = 'ask')
        """, (task["id"], args.by)).fetchone()[0]
        unchecked = [step["position"] for step in ledger.checklist_rows(db, task["id"])
                     if not step["checked"] and not step["outcome"] and step["position"] not in args.check]
        workers = db.execute("""
            SELECT COUNT(*) FROM worker_runs
            WHERE task_id = ? AND status IN ('planned', 'running', 'reported')
        """, (task["id"],)).fetchone()[0]
        issues = []
        if workers:
            issues.append(f"Worker handoffs awaiting completion or collection: {workers}.")
        if pending:
            issues.append(f"Unanswered Asks you sent on this ticket: {pending}.")
        if unchecked:
            issues.append("Open checklist steps: " + ", ".join(map(str, unchecked)) + ".")
        if issues or len(evidence) != 2:
            if not args.force_reason:
                raise Advisory(" ".join([
                    *issues, "What requested outcome did you complete? Compare the Done note with the ticket objective.",
                    "Supply verified_by (--verified-by) with the check and result, and remaining (--remaining) with",
                    "unfinished work and its next owner, or None. Keep unfinished work open. For a narrower completed",
                    "scope, explain why with force=true and force_reason (--force and --force-reason).",
                ]), 409)
            evidence["override_reason"] = args.force_reason
    return {"done_evidence": evidence} if evidence else {}
