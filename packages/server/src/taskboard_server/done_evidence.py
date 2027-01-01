"""Project opt-in for agent completion evidence, independent of mandatory verification."""

import tasks_storage
import tasks_activity_deletions as deletions
import tasks_core as ledger
import tasks_projects as projects
import tasks_workflow_settings as settings
from taskboard_server.request_fields import RequestError


class Advisory(RequestError):
    code = "DONE_EVIDENCE_REQUIRED"


def responses(db, task):
    """Return pending requests and answered items still needing explicit owner Activity."""
    pending, answered, acknowledged = [], set(), set()
    for row in db.execute("""
        SELECT id, handled_at, answer FROM attention_requests WHERE task_id = ?
          AND canceled_at IS NULL AND (intent IS NULL OR intent = 'ask') ORDER BY id
    """, (task["id"],)):
        ref = f"ask:{row['id']}"
        if row["handled_at"] is None:
            pending.append(ref)
        elif row["answer"] is not None:
            answered.add(ref)
    if task["state"] == "human_review":
        pending.append(f"decision:{task['event_id']}")
    for row in db.execute(f"""
        SELECT id, action, context FROM events
        WHERE task_id = ? AND {deletions.visible_sql(db)}
          AND (action = 'decide' OR
               (action IN ('log', 'resume') AND {tasks_storage.json_kind('context', 'ticket_feedback')} = 'object') OR
               (action = 'log' AND {tasks_storage.json_kind('context', 'response_acknowledgment')} = 'object'))
    """, (task["id"],)):
        if row["action"] == "decide":
            answered.add(f"decision:{row['id']}")
        elif ack := ledger.event_context(row).get("response_acknowledgment"):
            acknowledged.add(ack["response_ref"])
        else:
            answered.add(f"feedback:{row['id']}")
    return pending, answered - acknowledged


def acknowledge(db, task, args):
    if not args.response_ref or args.disposition not in ("action", "handoff", "decline"):
        raise RequestError("Supply response_ref and a disposition of action, handoff or decline.")
    if args.by != task["dri"]:
        raise PermissionError("Only the ticket owner can acknowledge a response.")
    if args.response_ref not in responses(db, task)[1]:
        raise RequestError("Choose an outstanding answer or Feedback on this ticket.", 409)
    return {"response_ref": args.response_ref, "disposition": args.disposition}


def confirm(db, task, args):
    """Run after permission and verifier checks, before committing any checklist changes."""
    evidence = {key: value for key in ("verified_by", "remaining") if (value := getattr(args, key))}
    if settings.effective(db, projects.row_project(task))["done_evidence_advisory"]:
        pending, outstanding = responses(db, task)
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
            issues.append("Unanswered Asks on this ticket: " + ", ".join(pending) + ".")
        if outstanding:
            issues.append("Owner acknowledgment required for " + ", ".join(sorted(outstanding)) +
                          ". Log each with --response-ref and --disposition action, handoff or decline. "
                          "Describe the action, next owner or reason declined in the note.")
        if unchecked:
            issues.append("Open checklist steps: " + ", ".join(map(str, unchecked)) + ".")
        if "verified_by" not in evidence:
            issues.append("Supply verified_by (--verified-by) with the check and result.")
        if "remaining" not in evidence:
            issues.append("Supply remaining (--remaining) with unfinished work and its next owner, or None.")
        if issues:
            if not args.force_reason:
                raise Advisory(" ".join([
                    *issues, "What requested outcome did you complete? Compare the completion note with the ticket objective.",
                    "Keep unfinished work open. For a narrower completed",
                    "scope, explain why with force=true and force_reason (--force and --force-reason).",
                ]), 409)
            evidence["override_reason"] = args.force_reason
    return {"done_evidence": evidence} if evidence else {}
