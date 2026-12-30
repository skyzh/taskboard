"""Run commands against the shared Taskboard."""

from base64 import b64encode
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import parse_qsl, urlsplit

from taskboard_client import SharedActionUnavailable, SharedBoard, SharedReadError
from taskboard_client.connection import SharedServiceUnavailable, is_stable_person_id, response_feedback
from taskboard_client.direct import DirectBoard, TeamBoard, board_url

from taskboard_client import project_access, relationships
from taskboard_client import references as projects
from taskboard_client import work as ledger
from taskboard_client.merge_details import merge_details
from taskboard_client.work import PEER_ASK

from .ask_hook import COMMAND as ASK_CHECKER_COMMAND, check_ask
from . import attachments, decision_sweep
from .version import cli_context

AGENT_PROMPT_LABELS = {
    "checkpoint": "Checkpoint",
    "end-task": "End task",
    "knowledge": "Knowledge",
    "inbox-follow-up": "Inbox follow-up",
    "app-delivery": "App delivery",
    "goal-advance": "Goal advance",
    "goal-review": "Goal review",
    "goal-explore": "Goal exploration",
    "ready-pickup": "Ready pickup",
    "stalled-follow-up": "Stalled follow-up",
    "review-handoff": "Review handoff",
    "worker-handoff": "Worker handoff",
    "next-action": "Suggested next action",
    "wait": "Wait",
    "unblock-review": "Unblock review",
    "wait-cycle-escalation": "Wait cycle escalation",
}

ADVANCES = {
    "start", "update", "wait", "resume", "done", "park", "remind", "unpark",
    "assign-human", "redirect-decision", "withdraw-decision",
}
READS = {"suggest-duplicates", "ask-capacity", "ask-policy",
         "context", "list", "next", "goals", "show", "workers", "reviews", "watched", "recurring-show", "recurring-list", "tagged",
         "decision-sweep", "search", "search-results", "search-result", "pull-brain", "knowledge-areas", "knowledge-sweep", "knowledge-stage-review",
         "readiness", "raft-channel-show", "wake-subscriptions", "field-guidance",
         "worker-check", "cue-pauses", "projects", "agent-usage", "api-usage", "project-access", "project-watcher-config",
         "project-extension-health", "reporting-lines", "reports-summary", "dependency-edges", "project-resources", "resource-history",
         "stats-runtime-coverage", "dri-postboard", "dri-postboard-history",
         "goal-occurrences", "goal-outcome", "goal-reviews", "ready-wake-history", "wait-verification",
         "reminder-list", "requested-asks", "shared-asks", "team-asks", "sent-requests", "decision-delivery", "fyi-revisions", "my-activity",
         ledger.READ} | attachments.READS
WAIT_VERIFICATION_WRITES = {"propose-wait", "record-wait-verdict", "confirm-external-wait"}
WRITES = ADVANCES | {
    "set-reporting-line", "adjust-ask", "save-ask-policy", "acknowledge-sent-response",
    "confirm-blocker", "create-project", "set-project-icon", "move-task", "raise-attention", "escalate-wait-cycle", "set-agent-prompt",
    "resolve-ask", "resolve-question", "review-request", "ask-recheck-ack", "ask-recheck-defer", "cancel-attention", "edit-fyi",
    "set-ticket-field", "save-dri-postboard", "set-feedback", "submit-feedback",
    "add", "transfer", "log", "delete-activity", "backfill-activity", "record-merge", "priority", "watch", "unwatch", "link-source", "link-reference",
    "save-relationship", "remove-relationship", "remove-ticket-link",
    "tag", "close", "edit", "checklist", "save-goal", "goal-review-time", "goal-complete", "goal-exploration", "raft-channel-set",
    "wake-subscribe", "wake-unsubscribe", "cue-pause", "cue-ack", "knowledge-add", "knowledge-assign", "knowledge-place", "knowledge-stage", "knowledge-archive",
    "knowledge-stage-withdraw", "knowledge-reconcile", "change-goal-work", "save-goal-assessment", "start-goal-run", "complete-goal-run", "save-goal-schedule",
    "save-goal-work-setup", "change-ticket-goal", "transfer-goal-owner",
    "worker-check", "recurring-tick", "complete-recurring-review", "ticket-recurrence", ledger.WRITE, PEER_ASK,
} | ledger.OWNERSHIP_ACTIONS.keys() | ledger.WORKER_WRITES.keys() | ledger.EDITS | attachments.WRITES | WAIT_VERIFICATION_WRITES


def assert_actor(value, actor):
    if value is None:
        return
    names = {actor.get(field, "").casefold() for field in ("id", "name", "username")}
    if value.removeprefix("@").casefold() not in names:
        if actor.get("kind") == "human" and value.startswith("local-dri:"):
            raise ValueError("Select the owned identity with --local-dri LOCAL_DRI_ID before the command.")
        raise ValueError(f"Shared work uses the signed-in actor {actor['name']}.")


def evidence(args):
    links = getattr(args, "link", ())
    if not links:
        return {}
    if len(links) != 1:
        raise ValueError("Shared actions accept one evidence link per record.")
    label, url = links[0]
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None:
        raise ValueError("Evidence needs an HTTP(S) URL.")
    return {"url": url, "label": label}


def review_completion_fields(args):
    return {
        **({"assessment": args.assessment} if args.assessment is not None else {}),
        **advisory_confirmation(args, "force_without_assessment"),
    }


def task_ref(value):
    return f"T-{value}" if isinstance(value, int) else value


def task_url(url, task):
    label = task.get("key") or f"T-{task['id']}"
    anchor = task["id"] if label.startswith("T-") else label
    return f"{url}#task-{anchor}"


def feedback_received_line(url, event):
    return f"Feedback received · {url}#event-{event}-log"


def review_stage_label(stage, state):
    if stage not in ("implementation", "agent_review") or state in ("done", "closed"):
        return None
    if state == "in_progress":
        return "Reviewing" if stage == "agent_review" else "Implementing"
    if state == "ready" and stage == "agent_review":
        return "Ready for agent review"
    return "Agent review" if stage == "agent_review" else "Implementation"


def task_lines(task, board_url, *, feedback_event=None):
    if task.get("record_kind") == "knowledge":
        return [f"{task['key']} · Knowledge · {task['title']}"]
    owner = (task["dri_profile"] or {}).get("name") or task["dri"] or "Unassigned"
    reference = task.get("key") or task_ref(task["id"])
    state = task.get("display_state", task["state"])
    title = f"{reference} · {ledger.STATES[state]} · {owner} · {task['title']}"
    lines = [title, f"  Priority: {task.get('priority', ledger.DEFAULT_PRIORITY).capitalize()}"]
    if label := review_stage_label(task.get("stage"), state):
        lines.append(f"  Stage · {label}")
        if task["stage"] == "agent_review" and (author := task.get("return_owner")):
            lines.append(f"  Return owner · {author}")
        if state == "human_review" and (context := task.get("context", {})).get("review_needed"):
            lines.extend((f"  Why a person must decide · {context['review_needed']}",
                          f"  Recommendation · {context['recommendation']}",
                          f"  Cost of waiting · {context['delay_cost']}"))
    if eta := task.get("eta"):
        lines.append(f"  Estimated: {ledger.local_eta(eta)}")
    if reminder := ledger.review_after_text(task.get("context", {})):
        lines.append(f"  {reminder}")
    if check := task.get("context", {}).get("readiness"):
        lines.append(f"  Review after a change on {check['source_key']}: {check['criteria']}")
    if related := task.get("context", {}).get("closure", {}).get("related"):
        lines.append(f"  Related ticket: {related}")
    if task.get("blockers"):
        lines.extend(f"  {line}" for line in ledger.blocker_lines(task["blockers"], board_url))
    elif task["waiting_on"]:
        wait = task["waiting_on"]
        kind = task.get("wait_kind")
        if kind == "automation":
            lines.append(f"  Blocked by {wait}")
        elif kind == "legacy":
            lines.append(f"  Recorded wait: {wait}")
        elif kind == "attention":
            lines.append("  Waiting for a Team reply" if wait == "Team" else "  Waiting for a reply in Needs me")
        elif kind == "feedback":
            lines.append("  Waiting for the next Feedback response")
        else:
            recipient = (task["waiting_profile"] or {}).get("name") or wait
            lines.append(f"  Waiting on {recipient}")
    if feedback_event is not None:
        lines.append(f"  {feedback_received_line(board_url, feedback_event)}")
    lines.extend(f"  {line}" for line in task["note"].splitlines())
    return lines


def knowledge_stage_lines(stages, url):
    for stage in stages:
        state = "Applied" if stage["applied_event_id"] else "Needs review" if stage["conflict"] else "Staged"
        yield f"  {state} · {stage['source']} → {stage['entry']} · {url}#task-{stage['source']}"
        if staged_event := stage.get("staged_event_id"):
            yield f"    Staged proposal · {url}#event-{staged_event}-log"
        if stage.get("review_event_id"):
            yield f"    Review completion · {url}#event-{stage['review_event_id']}-log"
        if stage["source_event_id"] and stage["source_event_id"] != stage.get("review_event_id"):
            yield f"    Source · {url}#event-{stage['source_event_id']}-log"
        if stage["conflict"]:
            yield f"    {stage['conflict']}"


def event_lines(event, url):
    actor = (event.get("actor_profile") or {}).get("name") or event["actor"]
    reference = event.get("task_key") or task_ref(event["task_id"])
    attribution = f"{actor} · " if actor else ""
    lines = [
        f"  {event['at']} · {reference} · {attribution}{event['label']}",
        f"    {url}#event-{event['id']}-log",
        *(f"    {line}" for line in (event.get("headline") or event["note"]).splitlines()),
    ]
    if details := event.get("details"):
        lines.append("    Details")
        lines.extend(f"      {line}" for line in details.splitlines())
    if event.get("action") == "park" and (reminder := ledger.review_after_text(event.get("context", {}))):
        lines.append(f"    {reminder}")
    lines.extend(f"    {link['label']} · {link['url']}" for link in event["links"] if link["url"])
    return lines


def task_details(board, url, number, *, workers_only=False, guidance=None, context_lines=(), exact_offer=None,
                 inbox_batch_guidance=()):
    if exact_offer:
        guidance = (f'Use `./tasks --shared start {number} "<current step>" '
                    f'--wake-member {exact_offer["wake_member"]}` to link the exact Start.')
    ident = {"id": task_ref(number)}
    detail = board.invoke("task", ident)
    task = detail["task"]
    feedback_event = None
    if not workers_only and task["state"] == "ready" and "ticket_feedback" in task.get("context", {}):
        feedback_event = task["event_id"]
    text = task_lines(task, url, feedback_event=feedback_event)
    text.append(task_url(url, task))
    if not workers_only and (event := task.get("event_id")):
        text.append(f"Current event · {event}")
        if "stalled_pause" in detail:
            command = f"./tasks --shared cue-pause {task['key']} stalled --event {event}"
            if pause := detail["stalled_pause"]:
                text.extend([f"Still working until {pause['until']} · {pause['reason']}",
                             f"Resume reminders now with {command} --clear"])
            else:
                text.append(f'Still working until · Pause reminders for up to 10 minutes with {command} '
                            '--minutes 5 --reason "Running checks". Park between runs.')
    if not workers_only:
        for entry in detail.get("fyi_suggestions", ()):
            author = (entry.get("author_profile") or {}).get("name") or entry["author"]
            text.append(f"Private FYI {entry['request_id']} · Revision {entry['revision']} · {author} · {entry['at']}")
            text.extend(f"  │ {line}" for line in entry["text"].splitlines())
    if not workers_only and task.get("wait_prompt"):
        text.append(f"Before waiting · {task['wait_prompt']}")
    if not workers_only and (proof := task.get("context", {}).get("wait_evidence")):
        text.append(f"Blocked action · {proof['blocked_action']}")
        text.append(f"Checked blocker · {url}#event-{proof['blocker_event']}-log")
    text.extend(inbox_batch_guidance)
    if tags := task.get("tags"):
        text.append(f"Tags · {', '.join(tags)}")
    if not workers_only and (ask := task.get("peer_request")):
        phase = {
            "asked": "Requested", "in_progress": "In progress",
            "acknowledgment": "Awaiting acknowledgment", "done": "Acknowledged",
        }.get(ask["phase"], "Closed")
        text.append(f"Peer request for {ask['source_key']} · {phase}")
        if peer_next := detail.get("peer_request_next"):
            guidance = f"{guidance} {peer_next}" if exact_offer and ask["phase"] != "acknowledgment" else peer_next
    if not workers_only:
        if detail.get("routine_explore_paused"):
            text.append(f"Routine Explore is paused for {task['key']}.")
        elif (goal := detail.get("goal")) and goal.get("keep_exploring"):
            criterion = goal.get("stopping_criterion")
            text.append(f"Keep exploring · Stop when {criterion}" if criterion else "Keep exploring")
    if detail["brief"]:
        text.append(detail["brief"])
    feedback = detail.get("feedback") or {}
    if not workers_only and feedback.get("enabled"):
        text.append("Feedback · " + (feedback.get("question") or "Open for feedback"))
        if prompt_id := feedback.get("prompt_id"):
            text.append(f"  Prompt ID {prompt_id}")
        if feedback.get("options"):
            text.extend(f"  --choice {json.dumps(label, ensure_ascii=False)}" for label in feedback["options"])
            text.append("  --other for a written answer")
    if not workers_only:
        for item in detail.get("ticket_asks", ()):
            if item["can_resolve"]:
                recipient = ("Team" if item.get("audience") == "team" else
                             (item.get("recipient_profile") or {}).get("name") or item["recipient"])
                text.extend((f"Ask {item['id']} · Waiting on {recipient}", f"  {item['reason']}"))
                resolve = f"resolve-ask {task['key']} {item['id']}"
                if choices := item.get("choices"):
                    text.append(f"  Choices: {', '.join(choices)}, or Other.")
                    pick = "--select LABEL (repeat for each choice)" if item.get("selection_mode") == "multiple" else "--choice LABEL"
                    text.append(f"  Use {resolve} {pick}, or {resolve} --other ANSWER.")
                else:
                    text.append(f"  Resolve from this ticket with {resolve} ANSWER.")
        if question := detail.get("ticket_question"):
            recipient = (question.get("recipient_profile") or {}).get("name") or question["recipient"]
            request = question["request_id"]
            text.append(f"Question {request} · Waiting on {recipient}")
            resolve = f"resolve-question {task['key']} {request}"
            if question.get("selection_mode") == "multiple":
                text.append(f"  Use {resolve} --select LABEL (repeat for each choice), or {resolve} --other ANSWER.")
            elif task.get("context", {}).get("choices"):
                text.append(f"  Use {resolve} --choice LABEL, or {resolve} --other ANSWER.")
            else:
                text.append(f"  Resolve from this ticket with {resolve} ANSWER.")
    if not workers_only and (rollout := (detail.get("rollout") or {}).get("current")):
        status = rollout["status"].replace("_", " ").capitalize()
        owner = detail["rollout"].get("owner_name") or rollout["owner"]
        text.extend(("", f"Rollout status · {status} · {owner}",
                     f"  Current audience · {rollout['current_audience']}",
                     f"  Intended audience · {rollout['intended_audience']}",
                     f"  Expand when · {rollout['expansion_criteria']}",
                     f"  Roll back when · {rollout['rollback_criteria']}"))
        for field, label in (("next_check_at", "Next check"), ("blocker", "Blocker owner"), ("outcome", "Outcome")):
            if value := rollout[field]:
                text.append(f"  {label} · {value}")
        if rollout["check_request_id"]:
            text.append("  Check due. Verify coverage and use set-rollout-status to record expansion, "
                        "a blocker and next check, completion, or rollback.")
    if not workers_only and (configuration := detail.get("ticket_fields")):
        text.extend(("", "Project ticket fields"))
        for field in configuration["fields"]:
            value = field["value"]
            if value is None:
                summary = "Unknown"
            else:
                unit = field.get("currency") or ("seconds" if field["kind"] == "duration" else "")
                summary = f"{value} {unit}".rstrip()
                summary += f" · {field['method'].capitalize()} · {field['coverage'].capitalize()}"
            text.append(f"  {field['label']} · {summary}")
            if configuration["editable"]:
                text.append(f"    {field['key']} · {field['prompt']}")
        if configuration["editable"]:
            text.append("Record supported values with set-ticket-field before reporting the outcome.")
    if not workers_only and (stages := detail.get("knowledge_stages")):
        text.extend(("", "Knowledge stages", *knowledge_stage_lines(stages, url)))
    if not workers_only and detail["checklist"]:
        text.extend(("", "Checklist"))
        text.extend(
            f"  {step['position']}. {ledger.checklist_mark(step)} {step['label']}"
            for step in detail["checklist"]
        )
    if not workers_only and detail.get("relationships"):
        text.extend(("", "Relationships"))
        for row in detail["relationships"]:
            kind = row["kind"]
            labels = relationships.LABELS.get(kind, (kind, kind))
            label = labels[1] if row["direction"] == "incoming" else labels[0]
            target = row["target"]
            edit = f" · relationship ID {row['id']}" if row.get("can_edit") else ""
            text.append(f"  {label} · {target['key']} · {target['title']} · {target['url']}{edit}")
    if not workers_only and detail.get("related_tasks"):
        typed = {row["target"]["id"] for row in detail.get("relationships", ())}
        related = [item for item in detail["related_tasks"] if item["id"] not in typed]
        if related:
            text.extend(("", "Related tasks", *ledger.related_task_lines(related)))
    if not workers_only and detail.get("sources"):
        text.extend(("", "Sources"))
        text.extend(
            f"  {link['label']} · {link['url']}" if link["url"] else f"  {link['label']} (local file)"
            for link in detail["sources"]
        )
    runs = detail["workers"]
    if workers_only or runs:
        text.extend(("", "Workers"))
        if not runs:
            text.append("  No worker runs.")
        for run in runs:
            worker = (run["worker_profile"] or {}).get("name") or run["worker"]
            text.append(f"  W-{run['id']} · {worker} · {run['role']} · {run['status']}")
            text.extend(f"  {line}" for line in ledger.worker_runtime_lines(run))
            text.extend(f"    {run[field]}" for field in ("brief", "report", "disposition") if run[field])
    if not workers_only:
        history = board.invoke("task-activity", ident)["items"]
        text.extend(("", "Recent activity"))
        for event in history:
            text.extend(event_lines(event, url))
    if context_lines:
        text.extend(("", *context_lines))
    if not workers_only and (prompt := detail.get("goal_review_prompt")):
        text.extend(("", f"Goal review · {prompt['prompt']}"))
    prompt = (exact_offer or {}).get("workflow_prompt") or detail.get("workflow_prompt")
    if prompt and (exact_offer or guidance is None or detail.get("peer_request_next") or workers_only):
        label = AGENT_PROMPT_LABELS.get(prompt["key"], "Workflow guidance")
        text.extend(("", f"{label} · {prompt['prompt']}"))
    if not workers_only and (prompt := detail.get("progress_prompt")):
        text.extend(("", prompt["message"]))
    if guidance is None:
        guidance = (
            "Read the worker status and outstanding handoff before changing it."
            if workers_only else detail.get("next_step") or "Read the ticket's current step."
        )
    return with_guidance("\n".join(text), guidance)


def with_guidance(output, guidance):
    return f"{output}\nNext: {guidance}"


def transition_override(args):
    force = getattr(args, "force", False)
    reason = getattr(args, "force_reason", None)
    if not force and reason is None:
        return {}
    if not force or not reason or not reason.strip():
        raise ValueError("Use --force and a nonempty --force-reason together.")
    return {"force": True, "force_reason": reason}


def advisory_confirmation(args, flag):
    reason_field = f"{flag}_reason"
    reason = getattr(args, reason_field, None)
    return {
        **({flag: True} if getattr(args, flag, False) else {}),
        **({reason_field: reason} if reason is not None else {}),
    }


def checks_human_wait(board, data):
    if not os.environ.get(ASK_CHECKER_COMMAND) or data.get("force") or data.get("automation"):
        return False
    recipient = data.get("on")
    if not recipient:
        return False
    if is_stable_person_id(recipient, "human"):
        return True
    # Assignee search matches names, so an exact legacy ledger key may only
    # appear in the unfiltered project roster.
    project, _ = projects.identifier(data["id"])
    return any(person["kind"] == "human" and person["id"] == recipient
               for person in board.pages("assignees", {"project": project}))


def check_redirect_ask(board, args, data, actor, ask_evidence):
    question = board.invoke("task", {"id": data["id"]})["task"]
    try:
        check_ask("redirect-decision", data["id"], question["note"], recipient=args.on,
                  options=question["context"].get("choices") or None, evidence=ask_evidence or None)
    except ValueError:
        if args.request_key and any(
            item["action"] == "redirect-decision" and item["actor"] == actor
            and item["context"].get("ask_submission", {}).get("key") == args.request_key
            for item in board.pages("task-activity", {"id": data["id"]})
        ):
            # The signed server still decides whether the submitted fields
            # exactly match the saved redirect. A replay cannot send a new one.
            return
        raise


def register_subagent(board, args, actor, assignment):
    """Register one launch without falling back to a partial two-request write."""
    if actor.get("kind") != "agent":
        raise ValueError("Only a signed agent can register a runtime subagent.")
    if len(args.worker) > 200:
        raise ValueError("Use a public runtime handle of at most 200 characters.")
    started = board.invoke("register-subagent", {**assignment, "handle": args.worker}, write=True)
    run = started.get("run_id")
    if not isinstance(run, str) or not re.fullmatch(r"W-[1-9][0-9]*", run) or not started.get("receipt"):
        raise RuntimeError(f"Check `workers {assignment['id']}` before retrying the same handle.")
    if started.get("status") != "running":
        return {**started, "next_step": f"Check the existing run with `workers {assignment['id']}`."}
    return {**started, "next_step": f"Record the child’s result with `worker-report {run}`, "
                                     f"then verify it and run `worker-collect {run}`."}


def ask_capacity_message(result, *, preview=False):
    capacity = result["capacity"]
    used, limit = capacity["used"], capacity["limit"]
    total = capacity["projected"] if preview else used
    message = f"Ask capacity · {used}/{limit} points"
    if preview:
        message += f" · {total}/{limit} after sending"
    else:
        message += " at send"
    if total <= limit:
        return message
    message += f". Over by {total - limit}. Sending is allowed. Changing urgency only reorders Asks."
    editable = result.get("editable", [])
    if editable:
        item = editable[0]
        kind = item.get("kind", "request")
        message += f" Your {kind} {item['id']} on {item['ticket']} ({item['effort']})"
        withdraw = "withdraw-decision" if kind == "decision" else "cancel-attention"
        if item["effort"] == "S":
            message += f" can be withdrawn with {withdraw}."
        else:
            message += f" can be narrowed with adjust-ask or withdrawn with {withdraw}."
    elif not preview:
        message += " Run ask-capacity for your editable Asks."
    return message


def shared_write(board, args, *, context):
    command = args.command
    ask_evidence = evidence(args)
    data = dict(ask_evidence)
    if command == "raise-attention":
        reference = task_ref(args.id)
        unblocks = task_ref(args.unblocks) if args.unblocks is not None else None
        check_ask(command, reference, args.reason, recipient=args.on, unblocks=unblocks, intent=args.intent,
                  options=args.option, audience=args.audience, evidence=data or None)
        return board.raise_attention(
            reference, args.reason, recipient=args.on, request_key=args.request_key, audience=args.audience,
            check_evidence=args.check_evidence, review_at=args.review_at,
            unblocks=unblocks, intent=args.intent, options=args.option, selection_mode=args.selection_mode,
            priority=args.priority, tags=args.request_tags,
            effort=args.effort, needed_by=args.needed_by, time_zone=args.time_zone,
            **advisory_confirmation(args, "force_text"), **transition_override(args), **data,
        )
    if command == "save-goal":
        action = command
        data.update(kind=args.kind, summary=args.summary, deadline=args.deadline, project=args.project, milestone=args.milestone,
                    tickets=json.dumps(args.ticket) if args.ticket else None, create=args.create or None,
                    ticket=task_ref(args.goal_ticket) if args.goal_ticket is not None else None)
        if args.keep_exploring or args.one_pass:
            data["keep_exploring"] = args.keep_exploring
        elif args.summary.strip():
            data["initial_advance"] = "review_only" if args.review_only else "with_review"
        if args.criterion is not None:
            data["stopping_criterion"] = args.criterion
    elif command == "goal-review-time":
        action = "set-goal-review-time"
        data.update(id=task_ref(args.id), time="" if args.clear else args.at)
    elif command == "set-agent-prompt":
        action = command
        guidance = ""
        if not args.restore:
            guidance = sys.stdin.read() if args.text_file == "-" else Path(args.text_file).read_text(encoding="utf-8")
            if not guidance.strip():
                raise ValueError("Provide prompt text, or use --restore to restore inherited text.")
        data.update(project=projects.prefix(args.project), prompt=args.prompt, guidance=guidance)
    elif command == PEER_ASK:
        action = PEER_ASK
        reference = task_ref(args.id)
        transition = f"manual-{args.change}" if args.manual_review else args.change
        data.update(id=reference, transition=transition, title=args.title, note=args.note)
        if args.recipient:
            data["recipient"] = board.person(args.recipient, "agent", reference)
        if args.review is not None:
            data["review"] = f"W-{args.review}"
        if getattr(args, "prerequisite_ticket", None) is not None:
            data["prerequisite_ticket"] = task_ref(args.prerequisite_ticket)
        if getattr(args, "resume_source", False):
            data["resume_source"] = "true"
        if recheck := getattr(args, "park_source_until", None):
            data["park_source_until"] = recheck
        if revision := args.stamp_review or args.manual_review:
            data.update(zip(("review_pr", "review_head", "review_base"), revision))
    elif command == "add":
        action = "create-task"
        data.update(title=ledger.task_title(args.title), step=args.step, brief=args.brief, project=args.project)
        if args.origin is not None:
            data["origin"] = args.origin
        if args.origin_ticket is not None:
            data["origin_ticket"] = task_ref(args.origin_ticket)
    elif command in ("save-relationship", "remove-relationship"):
        author = {"ticket": task_ref(args.ticket), "goal_id": args.goal_id, "relationship_id": args.relationship_id}
        if command == "remove-relationship":
            return relationships.remove(board, **author)
        return relationships.save(board, **author, kind=args.kind, target_id=args.target_id)
    elif command == "escalate-wait-cycle":
        action = command
        data.update(id=task_ref(args.id), prerequisite_ticket=task_ref(args.prerequisite_ticket),
                    source_event=args.source_event, note=args.note)
    elif command == "confirm-blocker":
        action = command
        data.update(id=task_ref(args.id), wait_event=args.wait_event, note=args.note)
        if args.blocker_event is not None:
            data["blocker_event"] = args.blocker_event
    elif command == "propose-wait":
        action = command
        encoded = sys.stdin.read() if args.wait_file == "-" else Path(args.wait_file).read_text(encoding="utf-8")
        try:
            wait = json.loads(encoded)
        except json.JSONDecodeError as error:
            raise ValueError(f"Invalid wait JSON at line {error.lineno}, column {error.colno}.") from error
        if not isinstance(wait, dict):
            raise ValueError("Provide a JSON object for the proposed wait.")
        data.update(id=task_ref(args.id), attempt_key=args.attempt_key, reviewer=args.reviewer, wait=wait)
    elif command == "record-wait-verdict":
        action = command
        data.update(id=task_ref(args.id), attempt_id=args.attempt_id, verdict=args.verdict, note=args.note)
    elif command == "confirm-external-wait":
        action = command
        data.update(id=task_ref(args.id), wait_event_id=args.wait_event_id, note=args.note, url=args.url, label=args.label)
    elif command == "close":
        action = "close-task"
        data.update(id=task_ref(args.id), reason=args.note, verified_by=args.verified_by, remaining=args.remaining)
        if args.related is not None:
            data["related"] = task_ref(args.related)
    elif command == "edit":
        action = "edit-task-details"
        data.update(id=task_ref(args.id), reason=args.note, title=args.title)
        if args.clear_brief:
            data["clear_brief"] = True
        elif args.brief and args.brief.strip():
            data["brief"] = args.brief
    elif command == "checklist":
        action = "edit-checklist"
        data.update(id=task_ref(args.id), action=args.change, position=args.position, label=args.label)
    elif command in ledger.OWNERSHIP_ACTIONS:
        action = "change-ownership"
        reference = task_ref(args.id)
        data.update(id=reference, action=command, reason=args.note)
        if command == "reassign" and args.review_action:
            data.update(review_action=args.review_action, expected_event=args.expected_event)
        if command != "unassign" and args.dri is not None:
            data["owner"] = board.person(args.dri, None, reference)
    elif command == "knowledge-add":
        action = "create-knowledge"
        data.update(project=projects.prefix(args.project), title=ledger.task_title(args.title), brief=args.brief,
                    area=args.area)
    elif command == "knowledge-assign":
        action = command
        data.update(id=task_ref(args.id), dri=args.dri)
    elif command == "knowledge-archive":
        action = command
        data.update(id=task_ref(args.id), archived=args.state == "archive", expected_revision=args.revision)
    elif command == "knowledge-place":
        action = command
        data.update(id=task_ref(args.id), area=args.area, index=str(args.index).lower())
    elif command == "knowledge-stage":
        action = command
        if (args.brief is None) != (args.source_event is None and args.review_event is None):
            raise ValueError("Provide --brief and an exact --source-event or --review-event.")
        data.update(id=task_ref(args.id), source=task_ref(args.source), brief=args.brief,
                    source_event=args.source_event, review_event=args.review_event)
    elif command == "knowledge-stage-withdraw":
        action = command
        data.update(id=task_ref(args.id), staged_event=args.staged_event, entry_revision=args.entry_revision)
    elif command == "tag":
        action = "task-tag"
        data.update(id=task_ref(args.id), tag=args.tag, action=args.tag_action)
    elif command == ledger.WRITE:
        action = command
        members = args.maintenance_members
        if args.clear_members:
            if members is not None:
                raise ValueError("Set or clear the roster in one update.")
            members = []
        data.update(project=args.project, owner=args.maintenance_owner, cadence_hours=args.maintenance_hours,
                    next_at=args.maintenance_next_at, state=args.maintenance_state,
                    members=json.dumps(members) if members is not None else None)
    elif command == "recurring-add":
        action = command
        data.update(key=args.key, title=args.title, step=args.step,
                    cadence_hours=args.cadence_hours, next_at=args.next_at, project=args.project)
    elif command in ledger.EDITS:
        action = "recurring-state"
        data.update(id=f"R-{args.id}", change=command.removeprefix("recurring-"),
                    next_at=getattr(args, "next_at", None))
    elif command == "ticket-recurrence":
        action = command
        data.update(id=task_ref(args.id), change=args.change, schedule_id=args.schedule_id, cadence_hours=args.cadence_hours,
                    next_at=args.next_at, review_time=args.review_time, note=args.note, details=args.details,
                    review_ready_event_id=args.review_ready_event_id)
    elif command == "complete-recurring-review":
        action = command
        data.update(id=f"R-{args.id}", note=args.note, details=args.details,
                    review_ready_event_id=args.review_ready_event_id)
    elif command == "priority":
        action = "set-priority"
        data.update(id=task_ref(args.id), priority=args.priority)
    elif command in ("watch", "unwatch"):
        action = "watch-task"
        data.update(id=task_ref(args.id), watch=command == "watch")
    elif command == "link-reference":
        action = "link-reference"
        data.update(id=task_ref(args.id), label=args.label, url=args.url)
        if args.watch is not None:
            data["watch"] = args.watch
        if args.release_condition or args.release_action or args.contains_change:
            if not args.release_condition or not args.release_action:
                raise ValueError("Provide --release-condition and --release-action together.")
            data.update(release_condition=args.release_condition, release_action=args.release_action)
            if args.contains_change:
                data["contains_change"] = True
        if args.duplicate_reason is not None:
            data["duplicate_reason"] = args.duplicate_reason
        if args.icon is not None:
            data["icon"] = args.icon
    elif command == "remove-ticket-link":
        action = command
        data.update(id=task_ref(args.id), removal_key=args.removal_key)
    elif command == "record-merge":
        action = "fetch-github"
        data.update(id=task_ref(args.id), merge_url=args.pull_url, merge_commit=args.merge_commit)
    elif command == "link-source":
        from taskboard_client.github import linked_source
        if args.kind != "github":
            raise ValueError("Shared source linking supports GitHub.")
        key, url = linked_source(args.target)
        if key != args.key:
            raise ValueError(f"Use GitHub source key {key} for this URL.")
        action = "link-github"
        data.update(id=task_ref(args.id), github_url=url)
    elif command == "delegate":
        if data:
            raise ValueError("Attach evidence to the task or the worker’s report.")
        action = "delegate"
        reference = task_ref(args.id)
        data.update(id=reference, brief=args.brief, role=args.role, effort=args.effort,
                    model=args.model, runtime=args.runtime)
        if not args.subagent:
            try:
                data["worker"] = board.person(args.worker, "agent", reference)
            except ValueError as error:
                raise ValueError(f"{error} For a runtime child you already launched, use "
                                 f"`delegate {reference} HANDLE BRIEF --role {args.role} --subagent`.") from error
    elif command == "delete-activity":
        action = command
        data.update(id=task_ref(args.id), event=args.event)
    elif command == "backfill-activity":
        action = command
        data.update(id=task_ref(args.id), note=args.note, kind=args.kind, occurred_at=args.occurred_at,
                    source_url=args.source_url, source_author=args.source_author, request_key=args.request_key,
                    details=args.details)
    elif command.startswith("worker-"):
        action = "worker-handoff"
        data.update(run=f"W-{args.run}", transition=command.removeprefix("worker-"),
                    note=getattr(args, "note", None), handle=getattr(args, "handle", None),
                    result=getattr(args, "result", None))
        if getattr(args, "subagent", False):
            data["subagent"] = True
        data.update({name: value for name in ledger.WORKER_RUNTIME_FIELDS
                     if (value := getattr(args, name, None)) is not None})
    else:
        data.update(id=task_ref(args.id), note=args.note)
        if getattr(args, "details", None) is not None:
            data["details"] = args.details
        if command == "log":
            action = "record-activity"
            if args.decision:
                action = "record-decision"
            elif args.checkpoint:
                action = "record-checkpoint"
                if key := getattr(args, "wait_review_key", None):
                    data["wait_review_key"] = key
            elif args.response_ref:
                data.update(response_ref=args.response_ref, disposition=args.disposition)
            elif args.human_request:
                data["human_request"] = args.human_request
        elif command == "transfer":
            action = "handoff"
            if context.get("handoff_recipient_lookup") is True and not is_stable_person_id(args.dri, None):
                data["owner_name"] = args.dri
            else:
                data["owner"] = board.person(args.dri, None, data["id"])
        else:
            action = "advance-task"
            data["transition"] = command
            if command == "start" and args.wake_member is not None:
                data["wake_member"] = args.wake_member
            if command == "withdraw-decision" and args.request_id is not None:
                data["request_id"] = args.request_id
            if command == "resume" and args.review_wait is not None:
                data["review_wait"] = args.review_wait
            if command == "done":
                data.update(verified_by=args.verified_by, remaining=args.remaining)
            if command == "done" and args.verification_attempt is not None:
                data.update(verification_attempt=args.verification_attempt,
                            verification_revision=args.verification_revision)
            if getattr(args, "standing_pass", False):
                data["standing_pass"] = "complete"
            if getattr(args, "criterion_met", False):
                data["standing_pass"] = "criterion-met"
            if command in ("assign-human", "redirect-decision"):
                if args.review_at is not None:
                    data["review_at"] = args.review_at
                if args.request_key is not None:
                    data["request_key"] = args.request_key
                if context["actor"].get("dri_kind") == "local":
                    if (context.get("human_questions") != "taskboard"
                            and (args.on is None or context.get("explicit_question_recipients") is not True)):
                        raise ValueError("Use your runtime's local question prompt.")
                    if context.get("local_question_recipients") is not True and (
                        command == "redirect-decision" or args.on is not None
                    ):
                        raise ValueError("Local DRI decisions go to their creator. Omit --on.")
                elif args.on is None:
                    raise ValueError("Supply the decision recipient with --on.")
                if args.on is not None:
                    if context.get("decision_recipient_lookup") is True and not args.on.startswith("raft:human:"):
                        data["on_name"] = args.on
                    else:
                        data["on"] = board.person(args.on, "human")
            elif command == "wait" and args.wait_attempt is not None:
                if data.pop("details", "").strip():
                    raise ValueError("Use only the exact attempt and the original note for a reviewed wait.")
                data["wait_attempt_id"] = args.wait_attempt
            elif command == "wait":
                data.update(on=args.on, automation=args.automation, attention_request_id=args.attention_request_id,
                            feedback_prompt_id=args.feedback_prompt_id,
                            recheck_at=getattr(args, "recheck_at", None),
                            blocked_by_step=getattr(args, "blocked_by_step", None),
                            blocked_by_step_label=getattr(args, "blocked_by_step_label", None))
                if args.blocked_by is not None:
                    data["blocked_by"] = task_ref(args.blocked_by)
                    if args.blocker_event is not None:
                        data.update(blocker_event=args.blocker_event, blocked_action=args.blocked_action)
            if command == "assign-human" and args.review_needed:
                data.update(review_needed=args.review_needed, recommendation=args.recommendation, delay_cost=args.delay_cost)
            if command == "assign-human" and args.request_tags:
                data["tags"] = json.dumps(args.request_tags, ensure_ascii=False)
            if command == "assign-human" and args.option:
                data["options"] = json.dumps(args.option)
            if command == "assign-human" and args.selection_mode is not None:
                data["selection_mode"] = args.selection_mode
            if command == "assign-human":
                data.update(priority=args.priority, effort=args.effort, needed_by=args.needed_by, time_zone=args.time_zone)
            if command in ("start", "update"):
                if args.checklist_step:
                    data["steps"] = json.dumps(args.checklist_step)
                if args.start_check:
                    data["started"] = json.dumps(args.start_check)
            if command in ("start", "update", "done") and args.check:
                data["checked"] = json.dumps(args.check)
            if command == "update":
                data["eta"] = args.eta
                if args.clear_eta:
                    data["clear_eta"] = "true"
            data.update(reason=getattr(args, "reason", None), review_after=getattr(args, "review_after", None))
            if command in ("park", "remind"):
                data["defer_until"] = args.defer_until
            if command == "park":
                data.update(defer_minutes=args.defer_minutes, reviewed_event=args.reviewed_event)
                if args.feature_deferred:
                    data["feature_deferred"] = "true"
    if command in ("transfer", "reassign") and args.expected_event_id is not None:
        data.update(expected_owner=args.expected_owner, expected_state=args.expected_state,
                    expected_event_id=args.expected_event_id)
    data.update(transition_override(args))
    for flag in ("force_delivery", "force_text", "confirm_long_park"):
        data.update(advisory_confirmation(args, flag))
    if command == "assign-human" or (command == "wait" and checks_human_wait(board, data)):
        check_ask(command, data["id"], data["note"], recipient=args.on, details=data.get("details"),
                  options=getattr(args, "option", None) or None, evidence=ask_evidence or None)
    elif command == "redirect-decision" and os.environ.get(ASK_CHECKER_COMMAND):
        check_redirect_ask(board, args, data, context["actor"]["id"], ask_evidence)
    elif command == PEER_ASK and args.change == "create":
        check_ask(command, data["id"], data["note"], recipient=args.recipient, evidence=ask_evidence or None)
    elif command == "escalate-wait-cycle":
        check_ask(command, data["id"], data["note"] or "Which ticket should move next?")
    fields = {key: value for key, value in data.items() if value is not None}
    if command == "delegate" and args.subagent:
        return register_subagent(board, args, context["actor"], fields)
    if command == "add" and (args.request_key or args.action_id):
        from taskboard_cli import create_action

        return create_action.create(board, context, fields, args.request_key or args.action_id,
                                    legacy=args.request_key is not None)
    return board.invoke(action, fields, write=True)


NEXT_LABELS = {
    "review": "Independent review", "report": "Collect a worker report", "readiness": "Check readiness",
    "request": "Answer an open request", "decision": "Decision requested", "reminder": "Review a task reminder",
    "goal_timed": "Goal reminder due",
    "goal_review": "Review a due goal", "in_progress": "Continue work in progress", "shared_ready": "Review unassigned Ready work",
    "resolved-wait": "Confirm a resolved blocker", "wait-review": "Review waiting work",
    "worker_checkpoint": "Check a due worker handoff",
}


def inbox_selection(board, params):
    try:
        return board.invoke("my-next", params)
    except SharedReadError as error:
        if error.reason != "http-404":
            raise
        raise SharedActionUnavailable(f"Could not load my-next. Check the board URL and service version. {error}") from error
    except SharedActionUnavailable as error:
        raise SharedActionUnavailable(
            "The board does not offer my-next. Use the web Inbox or update the Taskboard service and integration."
        ) from error


def timed_goal_heading(work):
    return f"{work['key']} · {NEXT_LABELS['goal_timed']} · {work['title']} · {work['occurrence_key']}"


def goal_run_heading(work):
    run = work["goal_run"]
    label = "Advance goal" if run["action"] == "advance" else "Review goal"
    return f"{work['key']} · {label} · {work['title']} · {run['key']}"


def completion_queue(cue, project):
    if not isinstance(cue, dict) or cue.get("project") != project:
        return None
    match cue:
        case {"kind": "work", "work": {"kind": str(), "key": str(), "title": str()} as work}:
            return {"work": work, "standing_goals": [], "next_step": cue.get("instruction"),
                    "goal_review_prompt": cue.get("goal_review_prompt")}
        case {"kind": "ask_recheck", "ask_recheck": {"ticket": str()} as ask}:
            return {"work": None, "standing_goals": [], "ask_recheck": ask}
        case {"kind": "goal_occurrences", "goal_occurrences": list() as occurrences,
              "instruction": str(instruction)}:
            return {"work": None, "standing_goals": [], "goal_occurrences": occurrences,
                    "goal_occurrence_guidance": instruction}
        case {"kind": "standing_goal", "goal": {"ticket": str(), "summary": str()} as goal,
              "instruction": str(instruction)}:
            return {"work": None, "standing_goals": [goal], "next_step": instruction,
                    "goal_review_prompt": cue.get("goal_review_prompt")}
        case {"kind": "empty"}:
            return {"work": None, "standing_goals": []}
        case {"kind": "unavailable"}:
            return {"unavailable": True}
    return None


def completion_guidance(board, reference, fallback=None, *, cue=None, timed_ask_rechecks=False, feedback_rechecks=False):
    project, _ = projects.identifier(reference)
    inbox = f"`./tasks --shared next --project {project}`"
    unavailable = f"Check your Inbox with {inbox}. The next item could not be loaded."
    try:
        result = completion_queue(cue, project)
        if result is None:
            params = {"project": project}
            if feedback_rechecks:
                params["feedback_rechecks"] = "true"
                if timed_ask_rechecks:
                    params["timed_ask_rechecks"] = "true"
            result = inbox_selection(board, params)
        if result.get("unavailable"):
            return unavailable
        work = result.get("work")
        if work and work["kind"] == "goal_timed":
            return "\n".join((timed_goal_heading(work), *goal_occurrence_lines(result.get("goal_occurrences", ())),
                              result.get("next_step") or work["instruction"]))
        if occurrences := result.get("goal_occurrences"):
            return "\n".join((*goal_occurrence_lines(occurrences), result["goal_occurrence_guidance"]))
        prompt = result.get("goal_review_prompt")
        goal_guidance = f"\nGoal review · {prompt['prompt']}" if prompt else ""
        if work:
            instruction = result.get("next_step") or work.get("instruction")
            if work.get("goal_run"):
                return f"{goal_run_heading(work)}\n{instruction}" if instruction else unavailable
            label = NEXT_LABELS.get(work["kind"], "Start Ready work")
            if instruction:
                return f"{label} on {work['key']} · {work['title']}. {instruction}"
            return f"{label} on {work['key']} · {work['title']}. Read it with {inbox}.{goal_guidance}"
        if ask := result.get("ask_recheck"):
            if ask.get("kind") == "release":
                return f"Watched release update on {ask['ticket']}. Read it with {inbox}."
            if ask.get("kind") == "conflict":
                return f"Watched PR conflict on {ask['ticket']}. Read it with {inbox}."
            if ask.get("kind") == "feedback":
                return f"Feedback recheck due for {ask['ticket']}. Read it with {inbox}."
            return f"Finish the due ask recheck for {ask['ticket']}. Read it with {inbox}."
        if result["standing_goals"]:
            goal = result["standing_goals"][0]
            if ticket := goal["ticket"]:
                return (
                    f"Standing goal {ticket} · {goal['summary']}\n"
                    f'{result["next_step"]}{goal_guidance}\nWhen eligible, run '
                    f'`./tasks --shared start {ticket} "<what you will check>"`.'
                )
    except SharedActionUnavailable as error:
        return f"The next item could not be loaded. {error}"
    except (SharedReadError, KeyError, TypeError):
        # A failed or incomplete read cannot invalidate the earlier write receipt.
        return unavailable
    return fallback or f"Check your Inbox with {inbox}."


def queue_goal_lines(result, url):
    lines = [
        f"Routine Explore is paused for {project}."
        for project in result.get("routine_explore_paused_projects", ())
    ]
    for label, goals in (
        ("Standing goal", result["standing_goals"]),
        ("Dated goal", result.get("dated_goals", [])),
    ):
        for goal in goals:
            ticket = goal.get("ticket")
            heading = f"{ticket or goal['project']} · {label}"
            if deadline := goal.get("deadline"):
                heading += f" · {deadline}"
            lines.extend((heading, f"  {goal['summary']}"))
            if goal.get("routine_explore_paused"):
                lines.append("  Routine Explore is paused.")
            elif goal.get("keep_exploring"):
                criterion = goal["stopping_criterion"]
                lines.append(f"  Keep exploring · Stop when {criterion}" if criterion else "  Keep exploring")
            if ticket:
                _, number = projects.identifier(ticket)
                lines.append(f"  {task_url(url, {'id': number, 'key': ticket})}")
            lines.extend(
                f"  {related['key']} · {related['title']} · {task_url(url, related)}"
                for related in goal.get("tickets", [])
            )
    return lines


def inbox_guidance_lines(result):
    refresh = result.get("inbox_refresh")
    if "inbox_refresh" in result and not refresh:
        return []
    lines = [refresh] if refresh else []
    if follow_up := result.get("inbox_follow_up"):
        scope = follow_up.get("project")
        label = f"Inbox follow-up for {scope}" if scope else "Inbox follow-up"
        lines.append(f"{label} · {follow_up['prompt']}")
    return lines


def goal_occurrence_lines(items):
    for item in items:
        label = "Explore" if item["kind"] == "explore" else "Scheduled Review"
        yield f"{item['ticket']} · {label} · {item['key']}"
        if item.get("due_at"):
            yield f"  Due at {item['due_at']}"
        if pause := item.get("watcher_pause"):
            yield f"  Automatic goal notices paused until {pause['until']} · {pause['reason']}"
        if criterion := item.get("stopping_criterion"):
            yield f"  Stop condition · {criterion}"
        if prompt := item.get("goal_explore_prompt"):
            yield f"  Goal exploration · {prompt['prompt']}"
        if prompt := item.get("goal_review_prompt"):
            yield f"  Goal review · {prompt['prompt']}"
        if progress := item.get("review_progress"):
            yield f"  {progress['message']}"


def recheck_lines(recheck):
    reminder = recheck["remind_on"]
    when = f"{reminder} Pacific" if len(reminder) == 10 else reminder
    if recheck.get("kind") in ("question_review", "decision_review"):
        decision = recheck["kind"] == "decision_review"
        label = "Decision" if decision else "Question"
        ticket, request_id = recheck["ticket"], recheck["request_id"]
        withdraw = (f'withdraw-decision {ticket} "$next_step" --request-id {request_id}' if decision
                    else f"cancel-attention {ticket} {request_id}")
        return (
            f"{ticket} · {label} review due · {when}",
            recheck["question"], recheck["source_url"],
            "Check the current request, ticket Activity and related work. Silence never grants approval.",
            f'Keep open with ./tasks --shared review-request {recheck["cue_key"]} --evidence "$evidence" --at "$next_utc"',
            "To correct the wording, use adjust-ask with the current revision and check the next deadline.",
            f'If obsolete and authorized, use ./tasks --shared {withdraw} --reason "$evidence"',
        )
    label = {
        "feedback": "Feedback recheck due", "conflict": "Watched PR conflict", "release": "Watched release update",
        "question_evidence": "Question evidence changed", "decision_evidence": "Decision evidence changed",
        "goal_answer": "Goal decision answered", "team_answer": "Team Ask answered",
    }.get(recheck.get("kind"), "Ask recheck due")
    return (
        f"{recheck['ticket']} · {label} · {when}",
        recheck["question"], recheck["source_url"],
        f"Acknowledge: ./tasks --shared ask-recheck-ack {recheck['cue_key']}",
        f"Defer: ./tasks --shared ask-recheck-defer {recheck['cue_key']} --minutes N",
    )


def other_inbox_lines(result, url):
    work = result.get("work") or {}
    ask = result.get("ask_recheck") or {}
    occurrences = {item["key"] for item in result.get("goal_occurrences", ())}
    labels = {**NEXT_LABELS, "goal_explore": "Explore goal", "ask_recheck": "Ask recheck due"}
    lines = []
    for item in result.get("ranked_items", ()):
        kind, ticket = item["kind"], item["key"]
        occurrence = item.get("occurrence_key")
        if run := item.get("goal_run"):
            if run["key"] == work.get("occurrence_key"):
                continue
            action = "complete-goal-run" if run.get("started_at") else "start-goal-run"
            lines.append(f"  {goal_run_heading(item)} · Signed action {action} --ticket {ticket}")
            continue
        if (kind, ticket) == (work.get("kind"), work.get("key")) or occurrence in occurrences:
            continue
        if kind == "ask_recheck":
            recheck = item.get("recheck") or {}
            if recheck.get("kind") in ("feedback", "conflict", "release", "goal_answer", "team_answer",
                                       "question_evidence", "decision_evidence", "question_review", "decision_review"):
                if recheck["cue_key"] != ask.get("cue_key"):
                    lines.extend(f"  {line}" for line in recheck_lines(recheck))
                continue
            if ticket == ask.get("ticket"):
                continue
        label = labels.get(kind, "Start Ready work")
        if kind in ("ready", "in_progress") and (stage := review_stage_label(item.get("stage"), kind)):
            label = stage
        exact = f" · {occurrence}" if occurrence else ""
        instruction = f" · {item['instruction']}" if item.get("instruction") else ""
        lines.append(f"  {ticket} · {label} · {item['title']}{exact}{instruction}")
        feedback_event = item.get("feedback_event")
        if type(feedback_event) is int and feedback_event > 0:
            lines.append(f"    {feedback_received_line(url, feedback_event)}")
    return ["", "Also actionable", *lines] if lines else []


def shared_next(board, url, filters, actor, *, refresh_guidance=False, timed_ask_rechecks=False, feedback_rechecks=False):
    guidance = {"refresh_guidance": "true"} if refresh_guidance else {}
    if timed_ask_rechecks:
        guidance["timed_ask_rechecks"] = "true"
    if feedback_rechecks:
        guidance["feedback_rechecks"] = "true"
    result = inbox_selection(board, {**filters, **guidance})
    goal_lines = queue_goal_lines(result, url)
    batch_guidance = [result["inbox_batch_guidance"]] if result.get("inbox_batch_guidance") else []
    occurrences = result.get("goal_occurrences")
    if occurrences:
        goal_lines.extend(goal_occurrence_lines(occurrences))
    lead_prompt = result.get("workflow_prompt") or {}
    prompted_projects = {lead_prompt["project"]} if lead_prompt.get("key") == "unblock-review" else set()
    for candidate in result.get("wait_review", ()):
        ticket = candidate["key"]
        goal_lines.append(f"{ticket} · Review waiting work · {candidate['title']}")
        if due := candidate.get("due_at"):
            goal_lines.append(f"  Scheduled for {due}. Review what still blocks the ticket.")
        if candidate.get("ask_recipient"):
            goal_lines.append("  Open the ticket and send a linked ask if the named agent can act.")
        else:
            goal_lines.append("  Check for preparation you can do now and the exact evidence that clears the wait.")
        if candidate.get("may_resume", True):
            goal_lines.append(
                f'  To start preparation now, run `./tasks --shared resume {ticket} "<what you can do now>" '
                f'--review-wait {candidate["wait_event"]}`.'
            )
        if cue := candidate.get("cue_key"):
            goal_lines.append(
                f'  If the wait stays open, run `./tasks --shared log {ticket} "<why it still waits>" '
                f'--checkpoint --wait-review-key {cue}`.'
            )
        if (prompt := candidate.get("workflow_prompt")) and prompt["project"] not in prompted_projects:
            prompted_projects.add(prompt["project"])
            goal_lines.append(f"  Unblock review · {prompt['prompt']}")
    goal_lines.extend(inbox_guidance_lines(result))
    other = other_inbox_lines(result, url)
    work = result.get("work")
    if work and work["kind"] == "goal_timed":
        lines = (timed_goal_heading(work), task_url(url, work), *batch_guidance, *goal_lines, *other)
        return with_guidance("\n".join(lines), result["next_step"])
    if occurrences:
        return with_guidance("\n".join((*batch_guidance, *goal_lines, *other)), result["goal_occurrence_guidance"])
    if work:
        if work.get("goal_run"):
            lines = (goal_run_heading(work), f"{url}#task-{work['key']}?view=goal", *batch_guidance, *other)
            return with_guidance("\n".join(lines), result["next_step"])
        details = task_details(
            board, url, work["key"], guidance=result.get("next_step"),
            context_lines=(*goal_lines, *other), inbox_batch_guidance=batch_guidance,
        )
        label = NEXT_LABELS.get(work["kind"])
        return f"{label}\n{details}" if label else details
    if ask := result.get("ask_recheck"):
        return "\n".join((*recheck_lines(ask), *batch_guidance, *other))
    if prompt := result.get("goal_review_prompt"):
        goal_lines.extend(("", f"Goal review · {prompt['prompt']}"))
    if not result["standing_goals"] and not result.get("goal_runs"):
        goal_lines.insert(0, f"No actionable work in your queue ({actor['name']}).")
    return with_guidance("\n".join((*batch_guidance, *goal_lines, *other)), result["next_step"])


def require_local_dri_context(context, expected):
    if expected is not None and (context["actor"].get("dri_kind") != "local" or context["actor"]["id"] != expected):
        raise ValueError("The board did not verify the selected Local DRI.")


def managed_context(board, selected_url, agent_id):
    try:
        context = cli_context(board)
    except SharedServiceUnavailable:
        raise
    except (SharedActionUnavailable, SharedReadError) as error:
        if isinstance(error, SharedReadError) and error.reason in ("http-401", "http-403", "raft-client-binding"):
            raise
        raise ValueError("Could not verify this Raft agent. Check its signed Taskboard integration session.") from error
    if board_url(context["board"]) != board_url(selected_url):
        raise ValueError("The requested URL is outside this agent's registered Taskboard. Check tasks --shared context.")
    actor = context.get("actor", {})
    subject = context.get("raft_agent_subject")
    ledger_key = actor.get("id", "")
    if subject is None and ledger_key.startswith("raft:agent:"):
        subject = ledger_key.removeprefix("raft:agent:")
    if actor.get("kind") != "agent" or subject != agent_id:
        raise ValueError("The registered Taskboard did not verify this Raft agent. Check its signed integration session.")
    return context


def managed_api(board, context, path, method, body):
    parsed = urlsplit(path)
    prefix = "/api/v1/raft/"
    if (parsed.scheme or parsed.netloc or "#" in path or not re.fullmatch(r"/api/v1/raft/[a-z][a-z0-9-]*", parsed.path)
            or method not in ("GET", "POST") or (method == "POST" and parsed.query)):
        raise ValueError("Use a registered signed Taskboard action under /api/v1/raft/ in a managed Raft session.")
    action = parsed.path.removeprefix(prefix)
    registered = board.action_manifest(context["action_manifest"])
    mount = urlsplit(context["board"]).path.rstrip("/")
    expected = {"method": method, "path": mount + parsed.path}
    if not isinstance(registered, list) or not any(
        item.get("name") == action and item.get("endpoint") == expected for item in registered
    ):
        raise ValueError("The registered Taskboard does not expose that action with the requested method.")
    if method == "GET":
        fields = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True)
        body = dict(fields)
        if len(body) != len(fields):
            raise ValueError("Give each signed action parameter once.")
    return board.invoke(action, body, write=method == "POST")


def feedback_lines(feedback):
    for item in response_feedback({"feedback": feedback}):
        message = "".join(character for character in " ".join(item["message"].split()) if character.isprintable())
        code = "".join(character for character in item["code"] if character.isalnum() or character == "_")
        yield f"{item['level'].capitalize()} [{code}] · {message}"
        if override := item.get("override"):
            option = f"--{override.replace('_', '-')}"
            reason = item.get("reason_field", "force_reason" if override == "force" else None)
            if reason is not None:
                option += f" and --{reason.replace('_', '-')} with a nonempty reason"
            yield f"To confirm the same operation, use {option}."


TEAM_DRI_COMMANDS = {
    "context": "context", "list": "my-queue", "next": "my-next", "show": "task",
    **dict.fromkeys(ledger.PROJECT_WRITER_TRANSITIONS, "advance-task"),
    "add": "create-task", "log": "record-activity", "field-guidance": "field-guidance",
    "set-ticket-field": "set-ticket-field",
    "ticket-recurrence": "ticket-recurrence", "goal-review-time": "set-goal-review-time",
    "save-goal-schedule": "save-goal-schedule", "save-goal-work-setup": "save-goal-work-setup",
    "goal-outcome": "goal-outcome", "goal-occurrences": "my-goal-occurrences", "goals": "my-goals",
    "worker-start": "worker-handoff", "worker-report": "worker-handoff",
}


def team_dri_command(board, args):
    command = args.command
    if command == "login":
        return board.login(sys.stdin.readline(256).rstrip("\r\n"))
    if command == "logout":
        return board.logout()
    if command != "capabilities" and command not in TEAM_DRI_COMMANDS:
        raise ValueError("Use `capabilities` to see the commands available for a Team DRI token.")
    context = cli_context(board)
    actor, url = context["actor"], context["board"]
    if actor.get("kind") != "agent" or board_url(url) != board.base:
        raise ValueError("Taskboard did not verify a Team DRI on the selected board.")
    project = context["project"]
    transitions = context.get("transitions", ("start", "done"))
    allowed = {name for name, action in TEAM_DRI_COMMANDS.items() if action in context["actions"]
               and (action != "advance-task" or name in transitions)}
    if command == "capabilities":
        return f"Team DRI · {project}\nCommands: " + ", ".join(sorted(allowed | {"capabilities", "login", "logout"}))
    if command not in allowed:
        raise ValueError("This command is outside the Team DRI enrollment grant.")
    assert_actor(getattr(args, "dri", None), actor)
    assert_actor(getattr(args, "by", None), actor)
    if command == "context":
        return f"Team DRI · {actor['name']} · {project} · {url}\nActor ID · {actor['id']}"
    board.project_transitions = "transitions" in context
    if command not in ("start", "done", "worker-start", "worker-report", "show", "next", "list"):
        if command == "log" and not (args.checkpoint or args.decision):
            merge_details((args.details or "").strip())
        return run_shared_action(board, args, context)
    if command in ("start", "done", "worker-start", "worker-report"):
        result = shared_write(board, args, context=context)
        lines = [f"Committed · {result['receipt']}"]
        if command == "start" and (event := result.get("start_event_id")) is not None:
            lines.append(f"Signed Start event: {event}")
        lines.extend(feedback_lines(result.get("feedback", [])))
        return "\n".join(lines)
    if command == "show":
        result = board.invoke("task", {"id": task_ref(args.id)})
        if args.json:
            return json.dumps(result, ensure_ascii=False)
        task = result["task"]
        review = result.get("review")
        return "\n".join(line for line in (
            f"{task['key']} · {ledger.STATES[task['state']]} · {task['title']}", task_url(url, task),
            result.get("brief"), task.get("note"),
            f"{review['run']} · {review['status']} · {review['brief']}" if review else None,
        ) if line)
    filters = {"project": projects.prefix(args.project) if args.project else project}
    if command == "next":
        if args.wake or args.wake_member is not None:
            raise ValueError("Open the Team DRI Inbox with `next` using this enrollment.")
        work = board.invoke("my-next", filters)["work"]
        if not work:
            return f"No actionable work in your queue ({actor['name']})."
        label = NEXT_LABELS.get(work["kind"], "Start Ready work")
        reference = f"{work['key']} · {work['run']}" if work["kind"] == "review" else work["key"]
        return f"{label}\n{reference} · {work['title']}\n{task_url(url, work)}"
    if args.board or args.owner or args.unassigned or args.waiting_on is not None:
        raise ValueError("A Team DRI token lists its own assigned tickets. Use --status to filter them.")
    if args.status:
        filters["state"] = args.status
    return "\n".join(
        f"{task['key']} · {ledger.STATES[task['state']]} · {task['title']}" for task in board.pages("my-queue", filters)
    ) or f"No matching tasks in your queue ({actor['name']})."


def shared_command(args):
    command = args.command
    direct_url = getattr(args, "board_url", None) or os.environ.get("TASKBOARD_URL")
    if (team_dri := getattr(args, "team_dri", None)) is not None:
        return team_dri_command(TeamBoard(direct_url, team_dri), args)
    local_dri = getattr(args, "local_dri", None)
    direct_options = {"local_dri": local_dri} if local_dri is not None else {}
    agent_id = os.environ.get("SLOCK_CURRENT_AGENT_ID") or os.environ.get("SLOCK_AGENT_ID")
    managed = bool(direct_url and local_dri is None and agent_id)
    service = os.environ.get("TASKS_RAFT_SERVICE", "tasks-board")
    if command in ("login", "logout", "publishing-instructions", "api"):
        if managed and command != "api":
            raise ValueError("Use the registered Raft Taskboard integration for this managed agent session.")
        board = SharedBoard(service) if managed else DirectBoard(direct_url, **direct_options)
        if command == "login":
            return board.login()
        if command == "logout":
            return board.logout()
        if command == "publishing-instructions":
            result = board.api("/api/v1/personal-agents/publishing-instructions", "GET")
            instructions = result.get("instructions")
            if not isinstance(instructions, str):
                raise ValueError("Taskboard did not return publishing instructions.")
            return instructions
        body = None
        if args.data_file is not None:
            if args.method == "GET":
                raise ValueError("Send GET filters in the query string.")
            encoded = sys.stdin.read() if args.data_file == "-" else Path(args.data_file).read_text(encoding="utf-8")
            try:
                body = json.loads(encoded)
            except ValueError as error:
                raise ValueError("Provide a JSON object for the API request.") from error
            if not isinstance(body, dict):
                raise ValueError("Provide a JSON object for the API request.")
        if managed:
            context = managed_context(board, direct_url, agent_id)
            return json.dumps(managed_api(board, context, args.path, args.method, body), ensure_ascii=False)
        if local_dri is not None:
            require_local_dri_context(cli_context(board), local_dri)
        return json.dumps(board.api(args.path, args.method, body), ensure_ascii=False)
    if command == "capabilities":
        reads, writes = READS | {"capabilities"}, WRITES
        heading = "Taskboard commands for signed-in shared agents"
        guidance = ("Run `./tasks --shared <command> --help` for options and see "
                    "docs/taskboard/AGENT-STARTUP.md for when to use them.")
        if local_dri is not None:
            context = cli_context(DirectBoard(direct_url, **direct_options))
            require_local_dri_context(context, local_dri)
            limits = context.get("unavailable_actions")
            if not isinstance(limits, dict):
                raise ValueError("This board does not advertise Local DRI action limits. Update the board before continuing.")
            action_names = {
                "wake-subscriptions": "my-wake-subscriptions",
                "wake-subscribe": "set-wake-subscription",
                "wake-unsubscribe": "set-wake-subscription",
                "cue-pauses": "my-cue-pauses",
                "cue-pause": "set-cue-pause",
                "cue-ack": "acknowledge-stalled-cue",
                "create-project": "create-project",
                "raise-attention": "raise-attention",
                "cancel-attention": "cancel-attention",
                "set-feedback": "set-ticket-feedback",
                "submit-feedback": "submit-ticket-feedback",
            }
            excluded = {command for command, action in action_names.items() if action in limits}
            if context.get("human_questions") != "taskboard" and context.get("explicit_question_recipients") is not True:
                excluded.update(("assign-human", "redirect-decision", "raise-attention"))
            elif context.get("local_question_recipients") is not True:
                excluded.add("redirect-decision")
            reads, writes = reads - excluded, writes - excluded
            heading = f"Taskboard commands for Local DRI · {context['project']}"
            guidance = ("Actions default to your registered project. Explicit projects use their normal access and ownership checks. "
                        "Read context for your question route and the signed HTTP manifest.")
        return "\n".join((
            heading,
            "Read: " + ", ".join(sorted(reads)),
            "Write: " + ", ".join(sorted(writes)),
            guidance,
        ))
    if command == "inbox":
        raise ValueError(
            "For your shared agent Inbox, run `./tasks --shared next`. "
            "For a human decision, sign in as the assigned human and open Notifications → Needs me."
        )
    if command == "decide":
        raise ValueError("Open the shared ticket or use resolve-question with its exact Question ID.")
    if command == "board":
        raise ValueError("Open the Taskboard server URL to view the board.")
    if command not in READS | WRITES:
        raise ValueError(f"{command} is unavailable through the Taskboard server.")
    if command == "log" and not (args.checkpoint or args.decision):
        merge_details((args.details or "").strip())
    board = DirectBoard(direct_url, **direct_options) if direct_url and not managed else SharedBoard(service)
    context = managed_context(board, direct_url, agent_id) if managed else cli_context(board)
    require_local_dri_context(context, local_dri)
    actor, url = context["actor"], context["board"]
    if actor["kind"] != "agent" and not (direct_url and actor["kind"] == "human"):
        raise ValueError("The shared CLI requires a verified Raft agent.")
    assert_actor(getattr(args, "by", None), actor)
    if command in ("add", "list", "next", "recurring-add"):
        assert_actor(args.dri, actor)
    if command in attachments.READS | attachments.WRITES:
        if context.get("attachments_enabled") is False:
            raise ValueError("Attachments are disabled on this board. Ask the board operator to enable them before transferring files.")
        return attachments.transfer(board, args)
    return run_shared_action(board, args, context, local_dri=local_dri)


def cue_pause_summary(result):
    lines = [f"{item['ticket']} · {item['kind']} · until {item['until']} · {item['reason']}"
             for item in result["items"]] or ["No active watcher cue pauses."]
    app = result.get("app_delivery")
    if not app:
        return "\n".join(lines)
    runtime = app["runtime"]
    state = app["delivery"]["state"]
    lines.append(f"Board App delivery · {state}")
    if state == "unknown":
        lines.append("No current worker report. Idle recovery and backlog status are unknown.")
    if recovery := app.get("recovery"):
        lines.append(f"Idle recovery · {recovery['remaining']} attempts remaining in the series with the most wakes")
        if recovery["paused"]:
            lines.append(f"Paused since {recovery['paused_at']}. Quiet Inbox delivery continues.")
        elif recovery["pause_deadline"]:
            lines.append(f"Final response window ends {recovery['pause_deadline']}. Quiet Inbox delivery continues.")
        if last := recovery.get("last_exhausted"):
            lines.append(f"Most recent limit reached by {last['ticket']} at {last['at']}")
        if recovery["latest_recovery_at"]:
            reason = "Signed work" if recovery["reset_kind"] == "signed_work" else "Operator resume"
            lines.append(f"{reason} reset recovery at {recovery['latest_recovery_at']}")
    for row in app.get("backlog", []):
        outcome = "pending"
        if row["accepted"]:
            outcome = "accepted " + (row["accepted_at"] or "(time unknown)")
        lines.append(f"{row['project']} backlog wake #{row['episode']} · {outcome} · observed {runtime['observed_at']}")
    return "\n".join(lines)


def run_shared_action(board, args, context, *, local_dri=None):
    command = args.command
    actor, url = context["actor"], context["board"]
    prompts = context.get("cli_guidance", {})
    if command == "requested-asks":
        params = {key: value for key, value in {
            "project": projects.prefix(args.project) if args.project else None,
            "scope": args.scope, "cue_key": args.cue_key,
        }.items() if value is not None}
        return json.dumps(board.invoke("my-requested-asks", params), ensure_ascii=False)
    if command in ("shared-asks", "team-asks"):
        fields = ("scope", "before", "limit") + (("state", "tag") if command == "team-asks" else ("kind", "request_id"))
        params = {key: getattr(args, key) for key in fields if getattr(args, key) is not None}
        if args.project:
            params["project"] = projects.prefix(args.project)
        if args.count:
            params["count"] = "true"
        return json.dumps(board.invoke(command, params), ensure_ascii=False)
    if command == "review-request":
        data = {"cue_key": args.cue_key, "evidence": args.evidence, "at": args.at}
        return json.dumps(board.invoke(command, data, write=True), ensure_ascii=False)
    if command == "ask-recheck-ack":
        return json.dumps(board.invoke("acknowledge-ask-recheck", {"cue_key": args.cue_key}, write=True))
    if command == "ask-recheck-defer":
        data = {"cue_key": args.cue_key}
        if args.minutes is not None:
            data["minutes"] = args.minutes
        return json.dumps(board.invoke("defer-ask-recheck", data, write=True))
    if command == "ask-capacity":
        recipient = "recipient" if is_stable_person_id(args.on, "human") else "recipient_name"
        result = board.invoke(command, {"id": task_ref(args.id), recipient: args.on, "effort": args.effort})
        return json.dumps({**result, "advisory": ask_capacity_message(result, preview=True)}, ensure_ascii=False)
    if command == "ask-policy":
        result = board.invoke(command, {"project": args.project}) if args.project else board.invoke(command)
        return json.dumps(result, ensure_ascii=False)
    if command == "save-ask-policy":
        params = ({"project": args.project, "urgency_levels": args.urgency_levels} if args.project else
                  {"limit": args.limit, "weights": args.weights, "labels": args.labels})
        return json.dumps(board.invoke(command, params, write=True), ensure_ascii=False)
    if command == "adjust-ask":
        params = {"id": task_ref(args.id), "request_id": args.request_id, "kind": args.kind,
                  "expected_revision": args.expected_revision, "priority": args.priority, "effort": args.effort,
                  "prompt": args.prompt, **advisory_confirmation(args, "force_text")}
        return json.dumps(board.invoke(command, {k: v for k, v in params.items() if v is not None}, write=True),
                          ensure_ascii=False)
    if command == "acknowledge-sent-response":
        return json.dumps(board.invoke(command, {
            "id": task_ref(args.id), "response_ref": args.response_ref,
        }, write=True), ensure_ascii=False)
    if command == "sent-requests":
        return json.dumps(board.sent_requests(
            task_ref(args.id), include_fyi_history=args.include_fyi_history, before=args.before, limit=args.limit,
            include_answered=args.include_answered,
        ), ensure_ascii=False)
    if command == "cancel-attention":
        data = {"id": task_ref(args.id), "request_id": args.request_id}
        if args.reason is not None:
            data["review_evidence"] = args.reason
        return json.dumps(board.invoke(command, data, write=True), ensure_ascii=False)
    if command == "set-feedback":
        data = {"id": task_ref(args.id), "enabled": args.enabled}
        if args.question is not None:
            data["question"] = args.question
        if args.option:
            data["options"] = json.dumps(args.option)
        return json.dumps(board.invoke("set-ticket-feedback", data, write=True), ensure_ascii=False)
    if command == "submit-feedback":
        data = {"id": task_ref(args.id), "request_key": args.request_key}
        if args.answer:
            data["answer"] = args.answer
        if args.choice:
            data["choice"] = args.choice
        if args.other:
            data["other"] = True
        return json.dumps(board.invoke("submit-ticket-feedback", data, write=True), ensure_ascii=False)
    if command in ("decision-delivery", "fyi-revisions"):
        params = {"id": task_ref(args.id), "request_id": args.request_id}
        if command == "fyi-revisions":
            params.update(limit=args.limit, before=args.before)
        return json.dumps(board.invoke(command, {key: value for key, value in params.items() if value is not None}),
                          ensure_ascii=False)
    if command == "edit-fyi":
        return json.dumps(board.edit_fyi(
            task_ref(args.id), args.request_id, args.expected_revision, args.reason, tags=args.request_tags,
            priority=args.priority,
            **advisory_confirmation(args, "force_text"), **evidence(args),
        ), ensure_ascii=False)
    if command in ("resolve-ask", "resolve-question"):
        names = ("answer", "choice", "other") if command == "resolve-ask" else ("note", "choice", "other", "details")
        data = {name: getattr(args, name) for name in names if getattr(args, name) is not None}
        if args.selected_choices is not None:
            data["selected_choices"] = json.dumps(args.selected_choices)
        if command == "resolve-ask":
            data.update(advisory_confirmation(args, "force_text"))
        data.update(id=task_ref(args.id), request_id=args.request_id)
        action = "resolve-ticket-ask" if command == "resolve-ask" else "resolve-ticket-question"
        return json.dumps(board.invoke(action, data, write=True), ensure_ascii=False)
    if command == "api-usage":
        params = {key: value for key, value in {"day": args.day, "project": args.project}.items() if value}
        return json.dumps(board.invoke("api-usage-report", params), ensure_ascii=False)
    if command == "agent-usage":
        return json.dumps(board.invoke("agent-usage-report"), ensure_ascii=False)
    if command == "set-project-icon":
        limit = 90 * 1024
        with args.file.open("rb") as stream:
            icon = stream.read(limit + 1)
        if not icon or len(icon) > limit:
            raise ValueError("Choose a PNG, JPEG, or WebP image up to 90 KiB.")
        result = board.invoke(command, {
            "project": args.project, "icon_base64": b64encode(icon).decode("ascii"),
        }, write=True)
        return result["receipt"]
    if command == "project-access":
        edit = args.change != "show"
        if edit != (args.principal is not None):
            raise ValueError("Supply --principal for a grant or revocation only.")
        if edit:
            result = project_access.change(board, args.project, args.role, args.principal, args.change == "grant")
        else:
            result = project_access.read(board, args.project, args.role)
        return json.dumps(result, ensure_ascii=False)
    if command == "projects":
        directory = board.invoke("list-projects")
        if args.json:
            return json.dumps(directory, ensure_ascii=False)
        default = directory["default_project"]
        lines = [f"Default project: {default}"] if default else []
        lines.extend(f"{project['prefix']} · {project['title']}" for project in directory["items"])
        return with_guidance("\n".join(lines) or "No projects registered.", directory["next_step"])
    if command == "create-project":
        payload = {"prefix": args.prefix, "title": args.title}
        if args.dri is not None:
            payload["dri"] = args.dri
        if args.visibility is not None:
            payload["visibility"] = args.visibility
        result = board.invoke("create-project", payload, write=True)
        return with_guidance(result["receipt"], result.get("next_step"))
    if command == "move-task":
        payload = {"id": task_ref(args.id), "project": args.project}
        return json.dumps(board.invoke(command, payload, write=True), ensure_ascii=False)
    if command == "set-ticket-field":
        return json.dumps(board.set_ticket_field(
            task_ref(args.id), args.field, args.method, args.basis, value=args.value,
            currency=args.currency, coverage=args.coverage, url=args.url, label=args.label,
        ), ensure_ascii=False)
    if command == "context":
        if local_dri is not None:
            guidance = (
                ("Ask with assign-human TICKET QUESTION. Add --on PERSON to choose an eligible recipient."
                 if context.get("local_question_recipients") is True
                 else "Ask your creator with assign-human TICKET QUESTION. Omit --on.")
                if context.get("human_questions") == "taskboard" else "Use your runtime's local question prompt."
            )
            return f"Local DRI · {actor['name']} · {context['project']} · {url}\n{guidance}"
        if actor["kind"] == "human":
            return f"Shared board · {actor['name']} · {url}"
        return with_guidance(
            f"Shared board · {actor['name']} · {url}",
            prompts.get("context", "Check your Inbox with `./tasks --shared next`. "
                        "Use `./tasks --shared capabilities` to see available commands."),
        )
    if command == "worker-check":
        data = {"run": f"W-{args.run}"}
        if args.show:
            result = board.invoke("worker-check-show", data)
        else:
            data["mode"] = "at" if args.at else "report" if args.on_report else "clear"
            if args.at:
                data["at"] = args.at
            result = board.invoke("worker-check", data, write=True)
        checkpoint = result["checkpoint"]
        label = "No explicit checkpoint"
        if checkpoint:
            label = f"Check at {checkpoint['at']}" if checkpoint["mode"] == "at" else "Wake on worker report"
        return f"{result['run']} · {result['ticket']} · {label}"
    if command in {"raft-channel-show", "raft-channel-set"}:
        write = command == "raft-channel-set"
        data = {"project": projects.prefix(args.project)}
        if write:
            data["channel_id"] = "" if args.clear else args.channel_id
        result = board.invoke(command, data, write=write)
        if channel := result["channel"]:
            summary = f"{result['project']} · Raft channel · {channel['name']} · {channel['id']}"
        else:
            summary = f"{result['project']} · Raft channel · {result['state'].capitalize()}"
        return with_guidance(summary, prompts.get(
            "raft-channel", "Use Raft for shared coordination when a verified channel is configured.",
        ))
    if command == "set-reporting-line":
        params = {"agent": args.agent}
        if args.clear:
            params["clear"] = "true"
        else:
            params["reports_to"] = args.reports_to
        return json.dumps(board.invoke(command, params, write=True), ensure_ascii=False)
    if command in {"reporting-lines", "project-watcher-config", "project-extension-health", "dependency-edges", "project-resources"}:
        return json.dumps(board.invoke(command, {"project": projects.prefix(args.project)}), ensure_ascii=False)
    if command == "resource-history":
        params = {"project": projects.prefix(args.project), "key": args.key, "limit": args.limit, "before": args.before}
        return json.dumps(board.invoke(command, {key: value for key, value in params.items() if value is not None}),
                          ensure_ascii=False)
    if command in ("dri-postboard", "dri-postboard-history"):
        params = {"project": projects.prefix(args.project), "dri": args.dri}
        if command == "dri-postboard-history":
            params.update(limit=args.limit, before=args.before)
        return json.dumps(board.invoke(command, {key: value for key, value in params.items() if value is not None}),
                          ensure_ascii=False)
    if command == "save-dri-postboard":
        content = sys.stdin.read() if args.content_file == "-" else Path(args.content_file).read_text(encoding="utf-8")
        params = {
            "project": projects.prefix(args.project), "content": content,
            "source_ticket_ids": json.dumps([task_ref(ticket) for ticket in args.source_ticket]),
        }
        if args.expected_revision_id is not None:
            params["expected_revision_id"] = args.expected_revision_id
        return json.dumps(board.invoke(command, params, write=True), ensure_ascii=False)
    if command == "stats-runtime-coverage":
        return json.dumps(board.invoke(command, {
            "project": projects.prefix(args.project), "from": args.start, "to": args.end,
        }), ensure_ascii=False)
    if command == "reports-summary":
        params = {key: getattr(args, key) for key in ("scope", "view", "before", "limit", "preview_limit")
                  if getattr(args, key) is not None}
        if args.project:
            params["project"] = projects.prefix(args.project)
        if args.hide_requests:
            params["hide_requests"] = "true"
        if args.include_self:
            params["include_self"] = "true"
        return json.dumps(board.invoke(command, params), ensure_ascii=False)
    if command == "field-guidance":
        query = {"project": projects.prefix(args.project)} if args.project else {}
        result = board.invoke(command, query)
        fields = result["fields"]
        lines = [f"{result['project']} · Writing guidance"]
        if recommendation := result.get("writing_recommendation"):
            lines.append(f"Ticket writing recommendation · {recommendation:,} characters")
        if recommendation := result.get("knowledge_writing_recommendation"):
            lines.append(f"Knowledge writing recommendation · {recommendation:,} characters")
        if args.field is None and (advisory := result.get("peer_review_advisory")):
            lines.extend(("", "Peer review requests", advisory))
        ordinary_fields = ("title", "brief", "next_step", "activity")
        for field in ordinary_fields if args.field is None else (args.field,):
            if field not in ordinary_fields:
                continue
            item = fields[field]
            lines.extend(("", field.replace("_", " ").capitalize(), item["guidance"], f"Appears in {item['where']}"))
            if item.get("format"):
                lines.append(f"Format · {item['format']}")
            lines.append(f"Example · {item['example']}")
        for name, label in AGENT_PROMPT_LABELS.items():
            if args.field not in (None, name):
                continue
            prompt = result.get("prompts", {}).get(name)
            if prompt is None:
                if args.field == name:
                    raise ValueError(f"This board does not return {label} guidance. Update the board first.")
                continue
            lines.extend(("", label, prompt["prompt"]))
            if example := prompt.get("example"):
                lines.extend(("", "Fictional example", example["current_handoff"], example["note"],
                              example["details"], f"{example['label']} · {example['url']}"))
        if not args.field and (configured := result.get("ticket_fields")):
            lines.extend(("", "Project ticket fields"))
            for item in configured:
                lines.extend((f"{item['label']} · {item['key']} · {item['kind']}", item["prompt"]))
                if choices := item.get("choices"):
                    label = "Add with --origin" if item["key"] == "origin" else "Choices"
                    lines.append(f"{label} · {', '.join(choices)}")
            lines.append("Use the signed set-ticket-field action with a basis. "
                         "Include evidence and coverage for measured or estimated values.")
        return "\n".join(lines)
    if command in {"wake-subscriptions", "wake-subscribe", "wake-unsubscribe"}:
        data = {"project": projects.prefix(args.project)} if args.project else {}
        write = command != "wake-subscriptions"
        if write:
            data.update(event_type=args.event_type, enabled="true" if command == "wake-subscribe" else "false")
        result = board.invoke("set-wake-subscription" if write else "my-wake-subscriptions", data, write=write)
        selection = ", ".join(result["subscriptions"]) or "None"
        output = f"Wake subscriptions · {result['project']} · {selection}"
        if write:
            output = f"Committed · {result['receipt']}\n{output}"
        return with_guidance(output, result["next_step"])
    if command == "cue-pauses":
        result = board.invoke("my-cue-pauses")
        return cue_pause_summary(result)
    if command == "cue-ack":
        result = board.invoke("acknowledge-stalled-cue", {"id": task_ref(args.id), "event": args.event}, write=True)
        return f"Committed · {result['receipt']}"
    if command == "cue-pause":
        data = {"id": task_ref(args.id), "kind": args.kind}
        if args.event:
            data["event"] = args.event
        if args.reason:
            data["reason"] = args.reason
            if args.minutes:
                data["minutes"] = args.minutes
            else:
                data["until"] = args.until
        result = board.invoke("set-cue-pause", data, write=True)
        expiry = f" · until {result['until']}" if result.get("until") else ""
        return f"Committed · {result['receipt']}{expiry}"
    if command == "goal-occurrences":
        items = board.invoke("my-goal-occurrences", {"project": args.project} if args.project else {})["items"]
        return "\n".join(goal_occurrence_lines(items)) or "No goal occurrences available."
    if command in {"goal-outcome", "goal-reviews", "save-goal-assessment"}:
        data = {"ticket": task_ref(args.ticket)} if args.ticket is not None else {"goal_id": args.goal_id}
        if command == "goal-reviews":
            data.update({key: value for key, value in {"limit": args.limit, "before": args.before}.items() if value is not None})
        if command == "save-goal-assessment":
            status, reason, next_action = args.assessment
            data.update(assessment={"status": status, "reason": reason, "next_action": next_action}, **evidence(args))
            if args.request_key is not None:
                data["request_key"] = args.request_key
            return json.dumps(board.invoke(command, data, write=True), ensure_ascii=False)
        return json.dumps(board.invoke(command, data), ensure_ascii=False)
    if command == "change-goal-work":
        data = {"goal_ticket": task_ref(args.goal_ticket)} if args.goal_ticket is not None else {"goal_id": args.goal_id}
        data.update(ticket=args.ticket, change=args.change)
        return json.dumps(board.invoke(command, data, write=True), ensure_ascii=False)
    if command == "transfer-goal-owner":
        data = {"ticket": task_ref(args.ticket)} if args.ticket is not None else {"goal_id": args.goal_id}
        data.update(owner=args.owner, expected_owner=args.expected_owner, note=args.note)
        data.update(advisory_confirmation(args, "force_text"))
        return json.dumps(board.invoke(command, data, write=True), ensure_ascii=False)
    if command == "change-ticket-goal":
        data = {"ticket": task_ref(args.id), "change": args.change}
        if args.deadline is not None:
            data["deadline"] = args.deadline
        if args.completion_check is not None:
            data["completion_check"] = args.completion_check
        return json.dumps(board.invoke(command, data, write=True), ensure_ascii=False)
    if command == "save-goal-work-setup":
        data = {"ticket": task_ref(args.ticket)} if args.ticket is not None else {"goal_id": args.goal_id}
        review_time, review_zone = args.review
        advance_schedule = None
        if args.advance_daily is not None:
            local_time, time_zone = args.advance_daily
            advance_schedule = {"local_time": local_time, "time_zone": time_zone}
        if args.advance_interval is not None:
            hours, anchor_at = args.advance_interval
            try:
                cadence_hours = int(hours)
            except ValueError as error:
                raise ValueError("Provide whole hours for --advance-interval.") from error
            advance_schedule = {"cadence_hours": cadence_hours, "anchor_at": anchor_at}
        advance_owner = args.advance_owner or ("agent" if args.advance_mode is not None else "others")
        data.update(advance_owner=None if advance_owner == "unset" else advance_owner,
                    advance_mode=args.advance_mode, review={"local_time": review_time, "time_zone": review_zone},
                    advance_schedule=advance_schedule)
        if args.stopping_criterion is not None or args.clear_stopping_criterion:
            data["stopping_criterion"] = args.stopping_criterion
        return json.dumps(board.invoke(command, data, write=True), ensure_ascii=False)
    if command in ("start-goal-run", "complete-goal-run"):
        data = {"ticket": task_ref(args.ticket)} if args.ticket is not None else {"goal_id": args.goal_id}
        data["key"] = args.key
        if command == "complete-goal-run":
            data.update(note=args.note, **evidence(args))
            if args.details is not None:
                data["details"] = args.details
            data.update(review_completion_fields(args))
        return json.dumps(board.invoke(command, data, write=True), ensure_ascii=False)
    if command == "save-goal-schedule":
        fields = (
            "schedule_id", "request_key", "action", "state", "cadence", "time_zone", "local_time", "cadence_hours",
            "anchor_at", "stop_after", "prompt",
        )
        data = {field: getattr(args, field) for field in fields if getattr(args, field) is not None}
        data.update({"ticket": task_ref(args.ticket)} if args.ticket is not None else {"goal_id": args.goal_id})
        return json.dumps(board.invoke(command, data, write=True), ensure_ascii=False)
    if command == "goal-complete":
        data = {"id": task_ref(args.id), "occurrence_key": args.occurrence_key, "note": args.note, **evidence(args)}
        if args.details is not None:
            data["details"] = args.details
        data.update(review_completion_fields(args))
        result = board.invoke("complete-goal-occurrence", data, write=True)
        next_step = result["next_step"]
        receipt = f"Committed · {result['receipt']}\n{url}#event-{result['event_id']}-log"
        return with_guidance("\n".join((receipt, *feedback_lines(result.get("feedback", [])))), next_step)
    if command == "goal-exploration":
        data = {"id": task_ref(args.id), "keep_exploring": not args.one_pass}
        if args.keep_exploring:
            data["stopping_criterion"] = args.keep_exploring
        result = board.invoke("set-goal-exploration", data, write=True)
        line = f"Committed · {result['receipt']}"
        if criterion := result["stopping_criterion"]:
            line += f" · Stop when {criterion}"
        return line
    if command == "goals":
        saved = board.invoke("my-goals", {"project": args.project} if args.project else {})
        legacy, dated = saved["standing_goal"], saved["goal"]
        standing = saved.get("standing_goals", [legacy] if legacy else [])
        lines = []
        for goal in standing:
            reference = f" · {goal['ticket']}" if goal.get("ticket") else ""
            lines.append(f"Standing goal · {goal['summary']}{reference}")
            if goal.get("keep_exploring"):
                lines.append("Keep exploring")
                if goal["stopping_criterion"]:
                    lines.append(f"  Stop when {goal['stopping_criterion']}")
        if dated:
            lines.append(f"Original dated goal · {dated['deadline']} · {dated['summary']}")
            if dated.get("keep_exploring"):
                lines.append(f"  Keep exploring · Stop when {dated['stopping_criterion']}")
            links = ", ".join(ticket["key"] for ticket in dated["tickets"])
            if links:
                lines.append(f"  Related tasks: {links}")
        for milestone in saved["milestones"]:
            deadline = milestone["deadline"]
            label = "Undated goal" if deadline is None else f"Dated goal · {deadline}"
            lines.append(f"{label} · {milestone['summary']}")
            if milestone.get("keep_exploring"):
                lines.append(f"  Keep exploring · Stop when {milestone['stopping_criterion']}")
            links = ", ".join(ticket["key"] for ticket in milestone["tickets"])
            if links:
                lines.append(f"  Related tasks: {links}")
        for ticket, at in sorted(saved.get("review_times", {}).items()):
            lines.append(f"{ticket} · Daily review at {at} Pacific time.")
        for ticket, schedule in sorted(saved.get("review_schedules", {}).items()):
            if schedule["cadence"] == "interval":
                hours = schedule["cadence_hours"]
                label = "hour" if hours == 1 else f"{hours} hours"
                state = " · Paused" if schedule["state"] == "paused" else ""
                lines.append(f"{ticket} · Review every {label} from {schedule['anchor_at']}{state}.")
            elif schedule["state"] == "paused":
                lines.append(f"{ticket} · Daily review paused at {schedule['review_time']} Pacific time.")
            if schedule.get("next_at"):
                lines.append(f"  {ticket} next scheduled slot · {schedule['next_at']}")
        guidance = saved.get("next_step") or "Choose a daily Pacific review time for each active goal with goal-review-time."
        if not standing:
            flag = f" --project {projects.prefix(args.project)}" if args.project else ""
            guidance = f'Save your role goal with `./tasks --shared save-goal standing "<summary>"{flag}`. {guidance}'
        key = "goals-existing" if standing else "goals-missing"
        return with_guidance("\n".join(lines) or "No goals set.", prompts.get(key, guidance))
    if command == "pull-brain":
        from .brain import pull

        return pull(board, url, Path(args.directory), projects.prefix(args.project) if args.project else None)
    if command == "knowledge-areas":
        result = board.invoke(command, {"project": projects.prefix(args.project)} if args.project else {})
        lines = []
        for area in result["areas"]:
            availability = "Available" if area["available"] else "Under review"
            lines.append(f"{area['project']} · {area['path']} · {area['index']} · {area['title']} · {availability}")
            if area["available"]:
                lines.append(f"  {url}#knowledge?entry={area['index']}")
        if not lines:
            return "No Knowledge areas found."
        return with_guidance("\n".join(lines), "Open a listed index with `./tasks --shared show INDEX-TICKET`.")
    if command == "knowledge-stage-review":
        result = board.invoke(command, {"id": task_ref(args.id), "staged_event": args.staged_event})
        return json.dumps(result, ensure_ascii=False)
    if command == "knowledge-reconcile":
        filters = {"project": projects.prefix(args.project)}
        if args.dri is not None:
            filters["dri"] = args.dri
        return json.dumps(board.invoke(command, filters, write=True), ensure_ascii=False)
    if command == "knowledge-sweep":
        filters = {"scope": args.scope, "limit": args.limit}
        if args.query is not None:
            filters["q"] = args.query
        if args.project is not None:
            filters["project"] = projects.prefix(args.project)
        if args.before is not None:
            filters["before"] = args.before
        result = board.invoke(command, filters)
        if args.json:
            return json.dumps(result, ensure_ascii=False)
        lines = []
        for entry in result["items"]:
            owner = entry["maintenance_dri"]
            permission = "Can reconcile" if entry["can_reconcile"] else "Route changes to a project writer"
            lines.append(f"{entry['key']} · {entry['title']}")
            lines.append(f"  {owner['name'] if owner else 'Unassigned'} · {permission}")
            lines.append(f"  {url}#knowledge?entry={entry['key']}")
        cursor = result["next_cursor"]
        guidance = f"Use --before {cursor} with the same filters for the next page." if cursor is not None else (
            "Open the linked entries and review their staged work and sources."
        )
        return with_guidance("\n".join(lines) or "No knowledge entries in this sweep.", guidance)
    if command == "recurring-tick":
        return json.dumps(board.invoke(command, {"project": args.project}, write=True), ensure_ascii=False)
    if command == "wait-verification":
        params = {"id": task_ref(args.id)}
        if args.reviewers:
            params["reviewers"] = "true"
        if args.attempt_id is not None:
            params["attempt_id"] = args.attempt_id
        return json.dumps(board.invoke(command, params), ensure_ascii=False)
    if command in WRITES:
        result = shared_write(board, args, context=context)
        if command in WAIT_VERIFICATION_WRITES or command in (
            "save-relationship", "remove-relationship",
            "backfill-activity", "delete-activity", "remove-ticket-link", "knowledge-archive",
        ):
            return json.dumps(result, ensure_ascii=False)
        receipt = result["receipt"]
        if command == "recurring-add" and (ticket := result.get("ticket")):
            schedule, _, summary = receipt.partition(" · ")
            receipt = f"{ticket} · {summary.removesuffix(f' · {ticket}')} · {schedule}"
        output = "Committed · " + receipt
        if command == "park" and result.get("defer_until"):
            output += f" · Deferred until {result['defer_until']}"
        if feedback := result.get("feedback"):
            output = "\n".join((output, *feedback_lines(feedback)))
        if advisory := result.get("origin_advisory"):
            output += f"\nAdvisory · {advisory}"
        if advisory := result.get("completion_link_advisory"):
            output += f"\nAdvisory · {advisory}"
        if advisory := result.get("relationship_advisory"):
            output += f"\nAdvisory · {advisory}"
        if command == PEER_ASK and (advisory := result.get("peer_review_advisory")):
            output += f"\nAdvisory · {advisory}"
        if command in {"reassign", "knowledge-assign"} and (advisory := result.get("assignment_advisory")):
            output += f"\nAdvisory · {advisory}"
        if command in {"knowledge-add", "knowledge-place"} and (advisory := result.get("placement_advisory")):
            output += f"\nAdvisory · {advisory}"
        if command == "start":
            if (start_event := result.get("start_event_id")) is not None:
                output += f"\nSigned Start event: {start_event}"
            if prompt := result.get("workflow_prompt"):
                label = AGENT_PROMPT_LABELS.get(prompt["key"], "Workflow guidance")
                output += f"\n\n{label} · {prompt['prompt']}"
        if command == "raise-attention":
            output += f"\nAttention request ID: {result['id']}"
            if hint := result.get("evidence_advisory"):
                output += f"\nAdvisory · {hint}"
        if delivery := result.get("decision_delivery"):
            output += f"\nDecision request ID: {delivery['request_id']}\n{delivery['url']}"
            if delivery["destination"] == "raft":
                output += (f"\nSend only this decision link with raft message send --target {delivery['target']}."
                           "\nIf Raft cannot resolve the recipient, use the same decision in the Taskboard Inbox.")
            elif delivery["destination"] == "local_prompt":
                output += "\nShow this decision link in the recipient's current session."
            else:
                output += "\nDecision available in Taskboard Needs me."
            if delivery["reason"]:
                output += f"\n{delivery['reason']}"
        if command in ("raise-attention", "assign-human") and result.get("capacity"):
            output += f"\n{ask_capacity_message(result)}"
        if policy := result.get("ask_policy"):
            if warning := policy["ticket"]["warning"]:
                output += f"\n{warning}"
            quota = policy["recipient"]
            if quota["remaining"] is not None and not result.get("capacity"):
                output += f"\nRecipient Ask quota · {quota['remaining']} of {quota['limit']} remaining."
                if next_eligible := quota["next_eligible_at"]:
                    output += f" Next slot at {next_eligible}."
        guidance = result.get("next_step")
        if command == "link-reference" and (watch := result.get("source_watch")) and not watch.get("remove"):
            target = {"url": watch["url"], "generation": watch["generation"]}
            output += f"\nSource watch · {watch['event']} · {watch['url']} · generation {watch['generation']}"
            guidance = f'To wait for this event, use propose-wait with "source_watch": {json.dumps(target)}.'
        if command == "save-goal" and (ticket := result.get("ticket")):
            if not result.get("feedback") and (advisory := (result.get("work_setup") or {}).get("advisory")):
                output += f"\n{advisory['message']}"
            command_help = f"Run `./tasks --shared save-goal-work-setup --ticket {ticket} --help` for setup options."
            guidance = f"{guidance or ''} {command_help}".strip()
        if command in {"done", "transfer"} or (command == PEER_ASK and args.change == "result"):
            fallback = prompts.get("completion") or guidance
            guidance = completion_guidance(
                board, args.id, fallback, cue=result.get("next_action"),
                timed_ask_rechecks=context.get("timed_ask_rechecks") is True,
                feedback_rechecks=context.get("feedback_rechecks") is True,
            )
        return with_guidance(output, guidance or "Check the updated record or your Inbox.")
    if command == "readiness":
        project = args.project or context.get("project")
        filters = {"project": project} if project else {"scope": "all"}
        items = board.pages("my-readiness", filters)
        output = "\n".join(ledger.readiness_line(item, url) for item in items)
        if output:
            return with_guidance(output, prompts.get("readiness", "Read the linked evidence before resuming a ticket."))
        return with_guidance("No readiness prompts.", prompts.get("readiness-empty", "Check your Inbox for other work."))
    if command == "tagged":
        tag = ledger.tag_name(args.tag)
        project = projects.prefix(args.project)
        tasks = board.pages("tagged-tasks", {"project": project, "tag": tag})
        output = "\n".join(line for task in tasks for line in task_lines(task, url))
        if output:
            return with_guidance(output, prompts.get("tagged", "Open a ticket to read its current step and evidence."))
        return with_guidance(f"No {tag} tickets in {project}.", prompts.get(
            "tagged-empty", "Check the tag or project before searching again.",
        ))
    if command == "ready-wake-history":
        params = {"project": args.project, "id": args.id, "limit": args.limit}
        if args.before is not None:
            params["before"] = args.before
        return json.dumps(board.invoke("my-ready-wake-history", params), ensure_ascii=False)
    if command == "decision-sweep":
        def emit(page):
            print(json.dumps(page, ensure_ascii=False), flush=True)

        decision_sweep.sweep(board, context, args, emit=emit)
        return None
    if command == "suggest-duplicates":
        params = {"title": args.title}
        if args.project:
            params["project"] = projects.prefix(args.project)
        return json.dumps(board.invoke(command, params), ensure_ascii=False)
    if command == "search-results":
        params = {"q": args.query, "project": args.project, "scope": args.scope, "type": args.type,
                  "limit": args.limit, "before": args.before, "ticket": args.ticket,
                  "activity_type": args.activity_type, "text_contains": args.text_contains}
        result = board.invoke("search-results", {key: value for key, value in params.items() if value is not None})
        return json.dumps(result, ensure_ascii=False)
    if command == "search-result":
        return json.dumps(board.invoke("search-result", {"ref": args.ref}), ensure_ascii=False)
    if command == "search":
        project = projects.prefix(args.project or context.get("project") or context.get("default_project") or projects.DEFAULT)
        params = {"project": project, "q": args.query if args.activity else args.query.strip(), "limit": args.limit}
        if args.before is not None:
            params["before"] = args.before
        if args.activity:
            result = board.invoke("search-activity", params)
            lines = [
                f"{event['task_key']} · " + (f"{event['actor_profile']['name']} · " if event.get("actor_profile") else "")
                + f"{event['excerpt']}\n  {event['url']}"
                for event in result["items"]
            ]
            if not lines:
                return with_guidance(f"No matching Activity in {project}.", "Try a shorter phrase.")
            guidance = result.get("next_step", "Open a result link to read the Activity entry.")
        else:
            if args.project is None:
                try:
                    query = {key: value for key, value in params.items() if key != "project"}
                    result = board.invoke("search-with-decisions", query)
                except SharedActionUnavailable:
                    result = board.invoke("search-tasks", params)
            else:
                result = board.invoke("search-tasks", params)
            lines = []
            for task in result["items"]:
                if decision := task.get("decision"):
                    lines.append(f"{task['key']} · Decision · {task['title']}\n  {task_url(url, task)}")
                    if decision["summary"]:
                        lines.append(f"  {decision['summary']}")
                    if area := decision.get("area"):
                        lines.append(f"  Knowledge area · {area}")
                    lines.extend(f"  {source['label']} · {source['url']}" for source in decision["sources"] if source["url"])
                    if stages := decision.get("staged_work"):
                        lines.extend(knowledge_stage_lines(stages, url))
                        if any(not row["applied_event_id"] for row in stages):
                            lines.append("  Check the latest staged work and its source before applying this decision.")
                else:
                    label = "Knowledge" if task.get("record_kind") == "knowledge" else ledger.STATES[task["state"]]
                    lines.append(f"{task['key']} · {label} · {task['title']}\n  {task_url(url, task)}")
            if not lines:
                return with_guidance(f"No matching tickets in {project}.", prompts.get(
                    "search-empty", "Try a shorter phrase or a ticket ID.",
                ))
            guidance = prompts.get("search", "Open a matching ticket with `./tasks --shared show T-123`.")
        if cursor := result["next_cursor"]:
            lines.append(f"More results: repeat with --before {cursor}.")
        return with_guidance("\n".join(lines), guidance)
    if command == ledger.READ:
        result = board.invoke(command, {"project": args.project})
        result.setdefault("next_step", "Check the next scheduled maintenance review.")
        return json.dumps(result)
    paged_reads = {
        "recurring-list": "my-recurring-schedules",
        "reminder-list": "my-task-reminders",
        "my-activity": "my-activity",
    }
    if command in paged_reads:
        params = {field: getattr(args, field) for field in ("project", "scope", "limit", "before")
                  if getattr(args, field) is not None}
        return json.dumps(board.invoke(paged_reads[command], params), ensure_ascii=False)
    if command == "recurring-show":
        data = {"ticket": task_ref(args.ticket)} if args.ticket is not None else {"id": f"R-{args.id}"}
        result = board.invoke(command, data)
        result.setdefault("next_step", "Check the next occurrence and any open tickets.")
        return json.dumps(result)
    if command in ("show", "workers"):
        if command == "show" and args.json:
            return json.dumps(board.invoke("task", {"id": task_ref(args.id)}), ensure_ascii=False)
        workers_only = command == "workers"
        return task_details(board, url, args.id, workers_only=workers_only,
                            guidance=prompts.get("workers") if workers_only else None)
    if command == "watched":
        assert_actor(args.person, actor)
        filters = {"project": context["project"]} if local_dri is not None else {"scope": "all"}
        output = "\n".join(
            line for event in board.pages("my-watches", filters) for line in event_lines(event, url)
        )
        if output:
            return with_guidance(output, prompts.get("watched", "Open the linked ticket if an update needs action."))
        return with_guidance("No new activity on watched tasks.", prompts.get(
            "watched-empty", "Check your Inbox for other work.",
        ))
    filters = {"project": args.project} if args.project else {}
    if command == "reviews":
        lines = []
        seen_projects = set()
        for run in board.pages("my-reviews", filters):
            lines.append(f"W-{run['id']} · {run['task_key']} · {run['status']} · {run['task_title']}\n  {run['brief']}")
            if (prompt := run.get("workflow_prompt")) and prompt["project"] not in seen_projects:
                seen_projects.add(prompt["project"])
                lines.append(f"  Review handoff for {prompt['project']} · {prompt['prompt']}")
        output = "\n".join(lines)
        if output:
            return with_guidance(output, prompts.get("reviews", "Open the ticket and check the review brief before starting."))
        flag = f" --project {projects.prefix(args.project)}" if args.project else ""
        return with_guidance("No actionable reviews.", prompts.get(
            "reviews-empty", f"Check for other work with `./tasks --shared next{flag}`.",
        ))
    if not args.project:
        if local_dri is not None:
            filters["project"] = context["project"]
        else:
            filters["scope"] = "all"
    if command == "next":
        if args.wake_member is not None:
            exact = {"wake_member": args.wake_member}
            if args.project:
                exact["project"] = args.project
            result = board.invoke("open-ready-wake", exact, write=True)
            if "start_event_id" in result:
                return f"{result['receipt']} at signed event {result['start_event_id']}."
            ticket = result["work"]["key"]
            return task_details(board, url, ticket, exact_offer=result)
        if args.wake and context.get("inbox_wake_cues") is True:
            filters["for_wake"] = "true"
        return shared_next(board, url, filters, actor, refresh_guidance=context.get("daily_inbox_refresh") is True,
                           timed_ask_rechecks=context.get("timed_ask_rechecks") is True,
                           feedback_rechecks=context.get("feedback_rechecks") is True)
    if args.status:
        filters["state"] = args.status
    if args.status == "ready":
        filters["order"] = "priority"
    listing = "unassigned-tasks" if args.unassigned else "my-queue"
    if args.board or args.owner:
        listing = "board-tasks"
        if args.owner:
            filters["dri"] = board.person(args.owner, None, project=filters.get("project"))
    if args.waiting_on is not None:
        filters["waiting_on"] = args.waiting_on
    tasks = list(board.pages(listing, filters))
    if tasks or listing == "board-tasks":
        output = "\n".join(line for task in tasks for line in task_lines(task, url))
        if listing == "board-tasks":
            scope = f"Owner {args.owner}" if args.owner else "Board · All owners and unassigned"
            project = filters.get("project") or "All visible active projects"
            header = f"{scope} · {project} · {ledger.STATES[args.status]} · {len(tasks)} matching"
            if not tasks:
                return with_guidance(header, "Check the selected state, project and owner.")
            output = header + "\n" + output
        return with_guidance(output, prompts.get("list", "Open a ticket to read its current step and evidence."))
    if args.unassigned:
        return with_guidance("No matching unassigned tasks.", prompts.get(
            "list-unassigned-empty", "Check your Inbox for other work.",
        ))
    return with_guidance(f"No matching tasks in your queue ({actor['name']}).", prompts.get(
        "list-empty", "Check your Inbox or adjust the filters.",
    ))
