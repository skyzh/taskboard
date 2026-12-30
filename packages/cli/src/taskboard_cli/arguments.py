"""Manage tickets through a running Taskboard server."""

import argparse
from datetime import date
import json
import os
from pathlib import Path
import re

from taskboard_client import references as projects
from taskboard_client.relationships import MANUAL_LABELS as RELATIONSHIP_LABELS
from taskboard_client.work import (
    ASK_PRIORITIES, CHECKLIST_EDITS, PEER_ASK, PEER_ASK_TRANSITIONS, PRIORITIES, PROJECT_WRITER_TRANSITIONS, PROVIDERS, READ, STATES, STRUCTURED_ACTIVITY,
    QUESTION_SELECTION_MODE_HELP, WORKER_WRITES, WRITE, nonblank, recurrence_id,
)


def add_maintenance_options(parser, *, setup=False):
    prefix = "maintenance-" if setup else ""
    parser.add_argument(f"--{prefix}owner", dest="maintenance_owner", help="Exact ledger key of the maintenance owner.")
    parser.add_argument(f"--{prefix}cadence-hours", dest="maintenance_hours", type=int,
                        help="Hours between checks. The setup default is 168 (one week).")
    parser.add_argument(f"--{prefix}next-at", dest="maintenance_next_at", metavar="UTC",
                        help="Next check at a whole-second UTC time.")
    parser.add_argument(f"--{prefix}state", dest="maintenance_state", choices=("active", "paused"),
                        help="Whether checks are issued.")
    parser.add_argument(f"--{prefix}member", dest="maintenance_members", action="append",
                        help="Exact ledger key in the project's maintenance roster. Repeat for multiple members.")
    if not setup:
        parser.add_argument("--clear-members", action="store_true", help="Stop checking owners against a roster.")


def sent_cursor(value):
    """Mixed answer pages use a JSON array. Older request pages use integer IDs."""
    return value if value.startswith("[") else int(value)


def add_ask_metadata(parser):
    parser.add_argument("--effort", choices=("S", "M", "L"), help="Recipient effort for this Ask.")
    parser.add_argument("--needed-by", type=review_date, metavar="YYYY-MM-DD", help="Date the answer is needed.")
    parser.add_argument("--time-zone", type=nonblank, help="IANA zone for --needed-by, for example America/Los_Angeles.")


def add_ownership_conditions(parser):
    parser.add_argument("--expected-owner", help="Exact task.dri you read, or an empty string for unassigned.")
    parser.add_argument("--expected-state", choices=STATES, help="Exact task.state you read.")
    parser.add_argument("--expected-event-id", type=int, help="Exact task.event_id you read. Supply all three conditions or none.")


def add_request_tags(parser):
    parser.add_argument("--tag", dest="request_tags", type=nonblank, action="append", metavar="TAG",
                        help="Tag this request, for example size:s. Repeat for multiple tags.")


def add_transition_override(parser, *, help_text="Confirm a shared project-writer transition after a warning."):
    parser.add_argument("--force", action="store_true", help=help_text)
    parser.add_argument("--force-reason", type=nonblank, help="Reason to record with the explicit override.")


def add_advisory_confirmation(parser, flag, help_text):
    reason = f"{flag}-reason"
    parser.add_argument(flag, action="store_true", help=f"{help_text} Agents also supply {reason}.")
    parser.add_argument(reason, type=nonblank, help=f"Specific reason for confirming with {flag}.")


def task_id(value):
    try:
        project, number = projects.identifier(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error
    return number if project == projects.DEFAULT else f"{project}-{number}"


def wake_event_type(value):
    if value in ("owned-ready", "goal-occurrences"):
        return value
    if value.startswith("pull-conflict:"):
        try:
            project, number = projects.identifier(value.split(":", 1)[1])
            if value == f"pull-conflict:{project}-{number}":
                return value
        except ValueError:
            pass
    raise argparse.ArgumentTypeError("Choose owned-ready, goal-occurrences or pull-conflict:TICKET.")


def worker_run_id(value):
    try:
        number = int(value.upper().removeprefix("W-"))
        if number > 0:
            return number
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("use a worker run ID such as W-1")


def source_watch(value):
    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise argparse.ArgumentTypeError("Use each watch field only once.")
        return fields

    try:
        watch = json.loads(value, object_pairs_hook=unique_fields)
    except json.JSONDecodeError as error:
        raise argparse.ArgumentTypeError("Provide a valid JSON object for --watch.") from error
    if not isinstance(watch, dict) or not watch:
        raise argparse.ArgumentTypeError("Provide a nonempty JSON object for --watch.")
    return watch


def removal_key(value):
    if not re.fullmatch(r"[0-9a-f]{64}", value):
        raise argparse.ArgumentTypeError("use the exact removal_key from signed ticket details")
    return value


def full_text(value):
    nonblank(value)
    return value


def review_date(value):
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError("use a review date such as 2026-11-24") from None


OPERATOR_EVIDENCE_HELP = "Repeat for each path or HTTP(S) URL."
FIELD_GUIDANCE_HELP = "Run ./tasks field-guidance --project T for field wording, formats, locations and examples."


SHARED_EVIDENCE_HELP = "One HTTP(S) URL per record."


def add_link_flag(command, help_text=SHARED_EVIDENCE_HELP, *, required=False):
    command.add_argument(
        "--link", action="append", nargs=2, type=nonblank, default=[],
        metavar=("LABEL", "TARGET"), help=help_text, required=required,
    )


def add_details_flag(command):
    command.add_argument(
        "--details", nargs="?", const="", metavar="TEXT",
        help="Attach block Markdown details to a brief Activity headline. Fenced mermaid diagrams are supported.",
    )


def add_review_assessment_flags(command):
    command.add_argument(
        "--assessment", nargs=3, metavar=("STATUS", "REASON", "NEXT_ACTION"),
        help=("Provide on_track or at_risk, a reason, and the next action for a Review. "
              "Pass an empty string for each missing field to see which fields need confirmation."),
    )
    add_advisory_confirmation(command, "--force-without-assessment",
                              "Confirm completing a Review when its assessment is missing fields.")


EXPLICIT_LEDGER = {"oidc-member", "release-event", "release-observation", "notification-event", "restore-legacy-goals", "migrate-goals"}
SERVER_COMMANDS = EXPLICIT_LEDGER | {"serve", "register-project", "bind-owner", "import-assignee", "source-event"}
POSTGRES_OPERATORS = SERVER_COMMANDS | {READ, WRITE, "postgres-import", "recurring-tick"}


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, help="Select the SQLite ledger for serving or explicit administration.")
    parser.add_argument("--url", dest="board_url", help="Connect to the Taskboard HTTPS URL directly.")
    direct_identity = parser.add_mutually_exclusive_group()
    direct_identity.add_argument("--local-dri", help="Select an owned Local DRI using the approved CLI sign-in.")
    direct_identity.add_argument("--team-dri", type=nonblank, metavar="ENROLLMENT_ID",
                                 help="Select a Team DRI token enrollment by UUID.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--shared", dest="mode", action="store_const", const="shared", help=argparse.SUPPRESS)
    mode.add_argument("--postgres", dest="mode", action="store_const", const="postgres",
                      help="Use the configured PostgreSQL board for service and operator commands.")
    commands = parser.add_subparsers(dest="command", required=True)

    duplicates = commands.add_parser("suggest-duplicates", help="Preview up to five similar open tickets before adding one.")
    duplicates.add_argument("title", type=nonblank)
    duplicates.add_argument("--project", type=nonblank, help="Project prefix. Defaults to the board’s default project.")

    add = commands.add_parser("add", help="Create a ready task with one named owner.",
                              epilog=FIELD_GUIDANCE_HELP + " Use suggest-duplicates to check for similar work first.")
    add.add_argument("title", type=nonblank)
    add.add_argument("--project", type=nonblank, help="Project prefix. Defaults to the board’s default project.")
    add.add_argument("--dri", type=nonblank, help="Verify the signed-in owner.")
    add.add_argument("--by", type=nonblank, help="Verify the signed-in creator.")
    add.add_argument("--brief", type=nonblank)
    add.add_argument("--step", required=True, type=nonblank, help="First step for the owner.")
    add.add_argument("--origin", type=nonblank, help="Project origin choice from field-guidance.")
    add.add_argument("--origin-ticket", type=task_id, help="Explicit source ticket for a follow-up. Creates no wait.")
    identity = add.add_mutually_exclusive_group()
    identity.add_argument("--request-key", type=nonblank, help="Legacy shared creation key. Reuse only for the same request.")
    identity.add_argument("--action-id", type=nonblank, help="Local creation ID. Repeat to show a confirmed ticket or stop if unresolved.")
    add_link_flag(add)

    reminder = commands.add_parser("remind", help="Set or clear an exact-time or date-only task reminder.")
    reminder.add_argument("id", type=task_id)
    options = reminder.add_mutually_exclusive_group(required=True)
    options.add_argument("--until", dest="defer_until", metavar="DATETIME",
                         help="Return the task to Ready at the given time with a UTC offset.")
    options.add_argument("--on", dest="review_after", type=review_date, metavar="YYYY-MM-DD",
                         help="For shared ordinary work, schedule the start of this Pacific date.")
    options.add_argument("--clear", action="store_true", help="Clear the reminder from a parked task.")
    add_advisory_confirmation(reminder, "--confirm-long-park",
                              "Confirm an exact reminder beyond the project Park advisory.")
    reminder.add_argument("--by", type=nonblank)
    add_transition_override(reminder)
    reminder.set_defaults(note="Update the task reminder.")

    attention = commands.add_parser("raise-attention", help="Send a Team Ask or Question, or a Person Question or FYI.")
    attention.add_argument("--check-evidence", action="store_true",
                           help="Include sender-only guidance about missing or unverified evidence in the receipt.")
    review_help = "Shared: review this unanswered request at a future UTC timestamp (YYYY-MM-DDTHH:MM:SSZ)."
    attention.add_argument("--review-at", type=nonblank, help=review_help)
    add_request_tags(attention)
    add_ask_metadata(attention)
    resolve_ask = commands.add_parser("resolve-ask", help="Answer a Team ask or nonblocking Question from its ticket.")
    resolve_ask.add_argument("id", type=task_id, metavar="TICKET")
    resolve_ask.add_argument("request_id", type=int)
    resolve_ask.add_argument("answer", nargs="?", type=full_text)
    resolve_ask.add_argument("--choice", type=nonblank)
    resolve_ask.add_argument("--select", dest="selected_choices", action="append", type=nonblank,
                             help="One saved label for a multiple-selection Question. Repeat as needed.")
    resolve_ask.add_argument("--other", action="store_true", default=None)
    resolve_question = commands.add_parser("resolve-question", help="Resolve an open Question found on a visible ticket.")
    resolve_question.add_argument("id", type=task_id, metavar="TICKET")
    resolve_question.add_argument("request_id", type=int)
    resolve_question.add_argument("note", nargs="?", type=nonblank)
    resolve_question.add_argument("--choice", type=nonblank)
    resolve_question.add_argument("--select", dest="selected_choices", action="append", type=nonblank,
                                  help="One saved label for a multiple-selection Question. Repeat as needed.")
    resolve_question.add_argument("--other", action="store_true")
    add_details_flag(resolve_question)
    attention.add_argument("id", type=task_id)
    attention.add_argument("reason", type=nonblank)
    attention.add_argument("--audience", choices=("person", "team"),
                           help="Use team for the ticket's project queue. Defaults to person.")
    attention.add_argument("--on", type=nonblank,
                           help="Person audience: exact human handle, name, or ID. A Taskboard-mode Local DRI defaults to its creator.")
    attention.add_argument("--by", type=nonblank)
    attention.add_argument("--unblocks", type=task_id, help="Separate ticket whose owner can wait on this request.")
    attention.add_argument("--intent", choices=("ask", "fyi"), help="Send a Question with choices, or request a read receipt for an FYI.")
    attention.add_argument("--option", action="append", type=nonblank, metavar="LABEL",
                           help="Question choice. Repeat as needed. Other is included automatically.")
    attention.add_argument("--selection-mode", choices=("single", "multiple"),
                           help=QUESTION_SELECTION_MODE_HELP)
    attention.add_argument("--priority", type=str.lower, choices=ASK_PRIORITIES,
                           help="FYI urgency defaults to normal. Questions inherit ticket priority.")
    attention.add_argument("--request-key", type=nonblank,
                           help="Required for Team. Reuse this key and the same fields when retrying a send.")
    add_transition_override(attention, help_text="Confirm a Question after the pending Ask advisory.")
    add_link_flag(attention, SHARED_EVIDENCE_HELP)

    capacity = commands.add_parser("ask-capacity", help="Preview advisory points and your editable Asks as JSON.")
    capacity.add_argument("id", type=task_id, metavar="TICKET")
    capacity.add_argument("--on", type=nonblank, required=True, help="Human recipient's exact handle, name or ID.")
    capacity.add_argument("--effort", choices=("S", "M", "L"), required=True)
    adjust = commands.add_parser("adjust-ask", help="Change urgency or narrow the effort of your open Ask.")
    adjust.add_argument("id", type=task_id, metavar="TICKET")
    adjust.add_argument("request_id", type=int, help="ID from ask-capacity.")
    adjust.add_argument("--kind", choices=("request", "decision"), default="request")
    adjust.add_argument("--expected-revision", type=int, required=True, help="Current revision from ask-capacity.")
    adjust.add_argument("--priority", type=str.lower, choices=ASK_PRIORITIES, help="Reorder without freeing points.")
    adjust.add_argument("--effort", choices=("S", "M", "L"), help="Smaller recipient effort.")
    adjust.add_argument("--prompt", type=nonblank, help="Correct the wording privately without changing the options.")
    policy_read = commands.add_parser("ask-policy", help="Read board Ask settings or a project's urgency levels.")
    policy_read.add_argument("--project", type=projects.prefix, help="Read this project's urgency labels and enabled levels.")
    policy = commands.add_parser("save-ask-policy", help="Update board Ask settings or a project's urgency levels.")
    policy.add_argument("--project", type=projects.prefix, help="Set urgency levels for this project only.")
    policy.add_argument("--urgency-levels", type=nonblank, metavar="JSON",
                        help="With --project, supply a JSON array of {priority, label, enabled} for all six levels in order: "
                             + ", ".join(ASK_PRIORITIES) + ".")
    policy.add_argument("--limit", type=int, help="Board recipient point budget.")
    policy.add_argument("--weights", type=nonblank, help="Board JSON object mapping S, M and L to points.")
    policy.add_argument("--labels", type=nonblank, help="Board JSON object mapping high, normal and low to labels.")

    requested_asks = commands.add_parser("requested-asks", help="Read your pending attention and decision requests as JSON.")
    ask_scope = requested_asks.add_mutually_exclusive_group()
    ask_scope.add_argument("--project", type=nonblank, help="Limit results to one project.")
    ask_scope.add_argument("--scope", choices=("all",), help="Read across visible projects.")
    requested_asks.add_argument("--cue-key", type=nonblank, help="Exact Ask or Feedback recheck key from signed Inbox.")
    shared_asks = commands.add_parser("shared-asks", help="Read Questions and Decisions on visible tickets as JSON.")
    shared_ask_scope = shared_asks.add_mutually_exclusive_group()
    shared_ask_scope.add_argument("--project", type=nonblank, help="Limit results to one project.")
    shared_ask_scope.add_argument("--scope", choices=("all",), help="Read across visible projects.")
    shared_asks.add_argument("--kind", choices=("question", "decision"), help="Filter by ask kind.")
    shared_asks.add_argument("--request-id", type=int, help="Read an exact ask with --kind.")
    shared_asks.add_argument("--limit", type=int, help="Results per page (1–100).")
    shared_asks.add_argument("--before", type=nonblank, help="next_cursor from the previous page.")
    shared_asks.add_argument("--count", action="store_true", help="Include a count of remaining visible rows.")
    team_asks = commands.add_parser("team-asks", help="Read the shared Team ask queue as JSON.")
    team_ask_scope = team_asks.add_mutually_exclusive_group()
    team_ask_scope.add_argument("--project", type=nonblank, help="Limit results to one project.")
    team_ask_scope.add_argument("--scope", choices=("all",), help="Read across visible projects.")
    team_asks.add_argument("--state", choices=("open", "history"), help="Choose open asks or history.")
    team_asks.add_argument("--tag", type=nonblank, help="Filter Team asks by exact request tag.")
    team_asks.add_argument("--limit", type=int, help="Results per page (1–100).")
    team_asks.add_argument("--before", type=nonblank, help="next_cursor from the previous page.")
    team_asks.add_argument("--count", action="store_true", help="Include a count of remaining visible rows.")
    review = commands.add_parser("review-request", help="Keep an unanswered request open and set its next review.")
    review.add_argument("cue_key", type=nonblank, help="Exact review key from signed Inbox.")
    review.add_argument("--evidence", required=True, type=nonblank, help="What changed and why the answer is still needed.")
    review.add_argument("--at", required=True, type=nonblank, help="Next review in UTC (YYYY-MM-DDTHH:MM:SSZ).")
    ask_ack = commands.add_parser("ask-recheck-ack", help="Acknowledge one due Ask or Feedback recheck.")
    ask_ack.add_argument("cue_key", type=nonblank)
    ask_defer = commands.add_parser("ask-recheck-defer", help="Defer one due Ask or Feedback recheck.")
    ask_defer.add_argument("cue_key", type=nonblank)
    ask_expiry = ask_defer.add_mutually_exclusive_group(required=True)
    ask_expiry.add_argument("--minutes", type=nonblank, help="Positive duration in minutes.")
    ask_expiry.add_argument("--clear", action="store_true", help="Clear the deferral before it expires.")
    sent_ack = commands.add_parser("acknowledge-sent-response", help="Privately acknowledge an answer you received.")
    sent_ack.add_argument("id", type=task_id, metavar="TICKET")
    sent_ack.add_argument("response_ref", help="Exact response_ref from sent-requests --include-answered.")
    sent_requests = commands.add_parser("sent-requests", help="Read sent requests and first-page before_asking guidance before drafting a Question or Decision.")
    sent_requests.add_argument("id", type=task_id, metavar="TICKET")
    sent_requests.add_argument("--include-fyi-history", action="store_true",
                               help="Include acknowledged and canceled FYIs.")
    sent_requests.add_argument("--include-answered", action="store_true", help="Include answered Questions and Decisions.")
    sent_requests.add_argument("--limit", type=int, default=20, help="Results per page (1–100).")
    sent_requests.add_argument("--before", type=sent_cursor, help="next_cursor from the previous page.")

    cancel_attention = commands.add_parser("cancel-attention", help="Cancel a Question or FYI you sent.")
    cancel_attention.add_argument("--reason", type=nonblank, help="Private reason for withdrawing a directed Question.")
    cancel_attention.add_argument("id", type=task_id, metavar="TICKET")
    cancel_attention.add_argument("request_id", type=int, help="Exact request ID from sent-requests.")

    set_feedback = commands.add_parser(
        "set-feedback", help="Open or close optional feedback on a ticket or Goal you own.",
        epilog="Example: ./tasks --shared set-feedback T-123 --enable --question 'What should we improve?' "
               "To wait for the next response, use the returned prompt_id with wait --feedback-prompt-id.",
    )
    set_feedback.add_argument("id", type=task_id, metavar="TICKET")
    feedback_state = set_feedback.add_mutually_exclusive_group(required=True)
    feedback_state.add_argument("--enable", dest="enabled", action="store_true", help="Invite optional feedback.")
    feedback_state.add_argument("--disable", dest="enabled", action="store_false", help="Close the feedback prompt.")
    set_feedback.add_argument("--question", type=nonblank, help="Optional question for an enabled prompt.")
    set_feedback.add_argument("--option", action="append", type=nonblank,
                              help="Repeat for each choice. Other is included automatically. Omit for text.")

    submit_feedback = commands.add_parser(
        "submit-feedback", help="Leave optional feedback on a ticket or Goal with an open prompt.",
        description=("Feedback saves immediately. A blocking Decision or required wait stays in place until resolved. "
                     "A ticket dependency clears when its prerequisite completes."),
        epilog="Use resolve-ask or resolve-question for a reply to a directed request.",
    )
    submit_feedback.add_argument("id", type=task_id, metavar="TICKET")
    submit_feedback.add_argument("answer", nargs="?", type=nonblank, help="Written feedback or optional choice note.")
    selection = submit_feedback.add_mutually_exclusive_group()
    selection.add_argument("--choice", type=nonblank, help="One exact saved Feedback label.")
    selection.add_argument("--other", action="store_true", help="Write an alternative to the listed choices.")
    submit_feedback.add_argument("--request-key", type=nonblank, required=True,
                                 help="Unique key for this submission. Reuse it with the same answer on retry.")

    decision_delivery = commands.add_parser("decision-delivery", help="Read the current delivery route for a decision you requested as JSON.")
    decision_delivery.add_argument("id", type=task_id, metavar="TICKET")
    decision_delivery.add_argument("request_id", type=int, help="Exact request ID from the original decision receipt.")
    fyi_revisions = commands.add_parser("fyi-revisions", help="Read superseded revisions of an FYI you sent or received as JSON.")
    fyi_revisions.add_argument("id", type=task_id, metavar="TICKET")
    fyi_revisions.add_argument("request_id", type=int, help="Exact FYI request ID.")
    fyi_revisions.add_argument("--limit", type=int, help="Results per page (1–100).")
    fyi_revisions.add_argument("--before", type=int, help="next_cursor from the previous page.")

    edit_fyi = commands.add_parser("edit-fyi", help="Update an unacknowledged FYI you sent.")
    edit_fyi.add_argument("id", type=task_id, metavar="TICKET")
    edit_fyi.add_argument("request_id", type=int, help="Exact request ID from sent-requests.")
    edit_fyi.add_argument("reason", type=nonblank, help="Full updated FYI text.")
    edit_fyi.add_argument("--expected-revision", type=int, required=True, help="Current revision from sent-requests.")
    edit_fyi.add_argument("--priority", type=str.lower, choices=ASK_PRIORITIES,
                          help="Change FYI urgency. Omit to preserve it.")
    tags = edit_fyi.add_mutually_exclusive_group()
    add_request_tags(tags)
    tags.add_argument("--clear-tags", dest="request_tags", action="store_const", const=[],
                      help="Remove all FYI tags. Omit both tag flags to keep the current tags.")
    add_link_flag(edit_fyi, SHARED_EVIDENCE_HELP)

    actions = {
        "start": "Start a ready task and record the current step.",
        "update": "Log progress and the current step.",
        "wait": "Name a dependency or a blocking ticket and describe what will unblock the task.",
        "resume": "Resolve a wait and record the next step.",
        "done": "Finish a running task and record its outcome.",
        "close": "Close work that will not be done and record the reason.",
        "assign-human": "Route a decision to a named human.",
        "redirect-decision": "Send an open decision to a new recipient and record the reason.",
        "withdraw-decision": "Withdraw an open decision and return the task to Ready with its next step.",
        "decide": "Use resolve-question for an assigned decision.",
        "park": "Schedule a return time or refresh a Park reason. Use wait --blocked-by for ticket dependencies.",
        "unpark": "Return a parked task to Ready with its next step.",
        "transfer": "Hand off a ready or running task to a new owner.",
    }
    note_labels = {
        "close": "REASON", "assign-human": "QUESTION", "redirect-decision": "REASON",
        "withdraw-decision": "NEXT_STEP", "decide": "ANSWER",
    }
    note_formats = {
        "assign-human": "Decision question in block Markdown, including fenced mermaid diagrams.",
        "redirect-decision": "Reason in block Markdown, including fenced mermaid diagrams.",
        "decide": "One-line answer in inline Markdown. Use --details for longer context.",
    }
    for action, help_text in actions.items():
        command = commands.add_parser(action, help=help_text, description=help_text, epilog=FIELD_GUIDANCE_HELP)
        command.add_argument("id", type=task_id)
        command.add_argument("note", type=nonblank, metavar=note_labels.get(action, "note"),
                             help=note_formats.get(action))
        command.add_argument("--by", type=nonblank)
        if action in ("assign-human", "redirect-decision"):
            add_transition_override(command, help_text="Confirm a Decision after the pending Ask advisory.")
        elif action in PROJECT_WRITER_TRANSITIONS or action == "close":
            add_transition_override(command)
        if action == "resume":
            command.add_argument("--review-wait", type=int, help="Exact signed Inbox wait event to resume for preparation.")
        if action == "start":
            command.add_argument("--wake-member", type=nonblank, help="Exact member opened in your signed Inbox.")
        if action in ("done", "close"):
            command.add_argument("--verified-by", type=nonblank, help="Shared evidence for completion or closure.")
            command.add_argument("--remaining", type=nonblank, help="Shared follow-up and owner, or None.")
        if action == "done":
            command.add_argument("--verification-attempt", type=int, metavar="ID",
                                 help="Shared: exact passing completion verification attempt.")
            command.add_argument("--verification-revision", type=nonblank, metavar="DIGEST",
                                 help="Shared: full artifact revision from the verified attempt.")
        if action == "wait":
            command.formatter_class = argparse.RawDescriptionHelpFormatter
            command.epilog = (
                "Sending a Team Ask or enabling Feedback does not put the ticket in Waiting.\n"
                "As the owner, choose one open request or prompt and use its actual ID.\n\n"
                "  ./tasks --shared wait T-123 'Review the answer' --attention-request-id 42\n"
                "  ./tasks --shared wait T-123 'Review the next reply' --feedback-prompt-id 85\n\n"
                + FIELD_GUIDANCE_HELP
            )
            command.add_argument("--force-delivery", action="store_true", help=argparse.SUPPRESS)
            command.add_argument("--recheck-at", type=nonblank, metavar="DATETIME",
                                 help="Future datetime with a UTC offset for a forced external wait.")
        if action in STRUCTURED_ACTIVITY:
            add_details_flag(command)
        if action == "update":
            command.add_argument("--standing-pass", action="store_true", help="Record a completed Keep exploring pass.")
        if action == "park":
            command.add_argument("--criterion-met", action="store_true", help="Park a Keep exploring goal until its next scheduled Review.")
        if action == "close":
            command.add_argument("--related", type=task_id, help="Related ticket, such as the duplicate or successor.")
        if action in ("assign-human", "redirect-decision"):
            command.add_argument("--review-at", type=nonblank, help=review_help)
            on_help = "New decision recipient." if action == "redirect-decision" else "Owner of the dependency."
            if action == "assign-human":
                on_help = "Decision recipient. A Taskboard-mode Local DRI defaults to its creator."
            command.add_argument("--on", required=action == "redirect-decision", type=nonblank, help=on_help)
            command.add_argument("--request-key", type=nonblank, help="Shared: reuse this key for an exact retry.")
            if action == "assign-human":
                add_request_tags(command)
                add_ask_metadata(command)
                command.add_argument("--review-needed", type=nonblank, metavar="REASON",
                                     help="During agent review, explain why a person must decide.")
                command.add_argument("--recommendation", type=nonblank, metavar="TEXT",
                                     help="During agent review, recommend a choice.")
                command.add_argument("--delay-cost", type=nonblank, metavar="TEXT",
                                     help="During agent review, explain the cost of waiting.")
                command.add_argument("--priority", type=str.lower, choices=ASK_PRIORITIES,
                                     help="Shared Decision priority. If omitted, use the ticket's current priority.")
        if action == "withdraw-decision":
            command.add_argument("--request-id", type=int, help="Require this exact open Decision event ID.")
            command.add_argument("--reason", required=True, type=nonblank,
                                 help="Why the request was withdrawn. Block Markdown and fenced mermaid diagrams are supported.")
        if action == "wait":
            dependency = command.add_mutually_exclusive_group(required=True)
            dependency.add_argument("--on", type=nonblank, help="External wait with explicit force and reason.")
            dependency.add_argument("--blocked-by", type=task_id, help="Another ticket that must move first.")
            dependency.add_argument("--wait-attempt", type=int, metavar="ID",
                                    help="Shared: independently passed wait attempt. Use its original note.")
            command.add_argument("--prerequisite-ticket", type=task_id, help=argparse.SUPPRESS)
            command.add_argument("--blocker-event", type=int, metavar="ID",
                                 help="Current event ID from the blocking ticket you checked.")
            command.add_argument("--blocked-action", type=nonblank,
                                 help="What cannot proceed? Explain why in the wait note.")
            command.add_argument("--blocked-by-step", type=int, metavar="NUMBER",
                                 help="Shared: wait for this numbered checklist step on --blocked-by.")
            command.add_argument("--blocked-by-step-label", type=nonblank, metavar="LABEL",
                                 help="Shared: require the linked step to still have this label.")
            dependency.add_argument(
                "--attention-request-id", type=int, metavar="ID",
                help="Shared: wait for your open Team Ask or a linked Question. Use the request ID from "
                     "raise-attention. Use assign-human for a blocking human decision.",
            )
            dependency.add_argument(
                "--feedback-prompt-id", type=int, metavar="ID",
                help="Shared: wait for the next Feedback response. Use the current prompt ID from show "
                     "or set-feedback.",
            )
            command.add_argument(
                "--automation", action="store_true", help=argparse.SUPPRESS,
            )
        if action == "assign-human":
            command.add_argument(
                "--option", action="append", default=[], type=nonblank, metavar="LABEL",
                help="Offer a named choice in inline Markdown. Repeatable.",
            )
            command.add_argument("--selection-mode", choices=("single", "multiple"),
                                 help=QUESTION_SELECTION_MODE_HELP)
        if action == "decide":
            command.add_argument("--choice", type=nonblank, help="Exact label of the selected option.")
            command.add_argument("--request-id", type=int, help="Request ID from the recipient inbox.")
        if action == "park":
            revisit = command.add_mutually_exclusive_group()
            revisit.add_argument("--review-after", type=review_date, metavar="YYYY-MM-DD",
                                 help="For shared ordinary work, schedule the start of this Pacific date.")
            revisit.add_argument("--in-minutes", dest="defer_minutes", metavar="MINUTES", type=int,
                                 help="Return to Ready this many whole minutes after server acceptance.")
            revisit.add_argument("--until", dest="defer_until", metavar="DATETIME",
                                 help="Return the task to Ready at the given time with a UTC offset.")
            add_advisory_confirmation(command, "--confirm-long-park",
                                      "Confirm a later revisit after the project Park advisory.")
            command.add_argument("--reviewed-event", type=int, metavar="ID",
                                 help="Acknowledge a legacy dependency event while leaving this ticket parked.")
            command.add_argument("--feature-deferred", action="store_true",
                                 help="Record an explicit feature deferral for dependent tickets.")
        if action == "transfer":
            add_ownership_conditions(command)
            command.add_argument("--dri", required=True, type=nonblank, help="New accountable owner.")
        if action == "update":
            estimate = command.add_mutually_exclusive_group()
            estimate.add_argument("--eta", type=nonblank, metavar="DATETIME",
                                  help="Estimated completion time with a UTC offset (Z or ±HH:MM). While Waiting or "
                                       "Parked, the owner can update the estimate alone. The note stays in Activity.")
            estimate.add_argument("--clear-eta", action="store_true",
                                  help="Clear the estimated completion time. Waiting and Parked handoffs stay unchanged.")
        if action in ("start", "update"):
            command.add_argument(
                "--checklist-step", action="append", type=nonblank, default=[], metavar="TEXT",
                help="Append a step to the checklist. Repeatable.",
            )
            command.add_argument(
                "--start-check", action="append", type=int, default=[], metavar="NUMBER",
                help="Start a numbered checklist step. Repeatable.",
            )
        if action in ("start", "update", "done"):
            command.add_argument(
                "--check", action="append", type=int, default=[], metavar="NUMBER",
                help="Complete a numbered checklist step. Repeatable.",
            )
        add_link_flag(command)

    for action, description in (
        ("unassign", "Clear the owner of an open task as its project manager."),
        ("reassign", "Give an open task to a new owner with project write access."),
        ("reopen", "Return a completed or closed ticket to Ready and keep its owner."),
    ):
        command = commands.add_parser(action, help=description, description=description)
        command.add_argument("id", type=task_id)
        command.add_argument("note", type=nonblank, metavar="REASON")
        command.add_argument("--by", type=nonblank)
        if action == "reassign":
            add_ownership_conditions(command)
            command.add_argument("--dri", required=True, type=nonblank,
                                 help="New accountable owner. Changing another person's assignment returns an advisory.")
            command.add_argument("--review-action", choices=("review", "changes", "approve"),
                                 help="Send the ticket to a reviewer, or return it to the author for changes or remaining checks.")
            command.add_argument("--expected-event", type=int, metavar="NUMBER",
                                 help="With --review-action, supply the current event from show.")
        if action == "reopen":
            command.add_argument("--dri", type=nonblank,
                                 help="New accountable owner. Only a project manager can change ownership on reopen.")
            add_transition_override(command)
        add_link_flag(command)

    log = commands.add_parser("log", help="Record ticket or Knowledge Activity without advancing work.",
                              epilog=FIELD_GUIDANCE_HELP)
    log.add_argument("id", type=task_id)
    log.add_argument("note", type=nonblank)
    log.add_argument("--by", type=nonblank, help="Check the effective actor's identity.")
    activity_type = log.add_mutually_exclusive_group()
    activity_type.add_argument("--decision", action="store_true", help="Record a Decision with rationale and next change in --details.")
    activity_type.add_argument("--checkpoint", action="store_true", help="Record a Checkpoint without changing the current handoff.")
    activity_type.add_argument("--response-ref", type=nonblank,
                               help="With --disposition, cite ask:ID (attention request), decision:EVENT (answer) or feedback:EVENT.")
    activity_type.add_argument(
        "--human-request", type=nonblank, metavar="SOURCE_KEY",
        help="As owner, attest that a human directly requested this outcome in a session or Raft. "
             "Use a distinct opaque key (1–160 characters) per request and reuse it on retry. "
             "Exclude status checks, reminders and private text. The server hashes the key.",
    )
    log.add_argument("--disposition", choices=("action", "handoff", "decline"),
                     help="Use with --response-ref and explain the outcome in the note.")
    log.add_argument("--wait-review-key", help="Exact signed Inbox cue key when the wait remains open.")
    add_transition_override(log, help_text="Confirm an advisory for manual Activity or Checkpoints on a record you do not own.")
    add_details_flag(log)
    add_link_flag(log)

    delete_activity = commands.add_parser("delete-activity", help="Replace an exact Activity record with a deletion marker.")
    delete_activity.add_argument("id", type=task_id)
    delete_activity.add_argument("event", type=int, help="Stable Activity event ID on this ticket.")

    backfill = commands.add_parser("backfill-activity", help="Record historical ticket or Knowledge Activity as a signed agent.")
    backfill.add_argument("id", type=task_id)
    backfill.add_argument("note", type=nonblank)
    backfill.add_argument("--kind", required=True, choices=("activity", "checkpoint"))
    backfill.add_argument("--occurred-at", required=True, type=nonblank)
    backfill.add_argument("--source-url", required=True, type=nonblank)
    backfill.add_argument("--source-author", type=nonblank)
    backfill.add_argument("--request-key", required=True, type=nonblank)
    add_details_flag(backfill)
    add_link_flag(backfill)

    move = commands.add_parser("move-task", help="Move a work ticket as a manager of both projects.")
    move.add_argument("id", type=task_id, help="Current work ticket key.")
    move.add_argument("project", type=nonblank, help="Destination project prefix.")

    ticket_field = commands.add_parser("set-ticket-field", help="Record a configured ticket field on the signed shared board.")
    ticket_field.add_argument("id", type=task_id, help="Ticket key.")
    ticket_field.add_argument("field", help="Configured field key from field-guidance.")
    ticket_field.add_argument("--method", required=True, help="Measured, estimated, declared (choice fields), or unknown (lowercase).")
    ticket_field.add_argument("--basis", required=True, help="Source or estimation basis.")
    ticket_field.add_argument("--value", help="Typed value as text. Omit for unknown.")
    ticket_field.add_argument("--currency", help="Three-letter currency code for money.")
    ticket_field.add_argument("--coverage", help="Complete or partial (lowercase). Omit for unknown.")
    ticket_field.add_argument("--url", help="HTTP(S) link to ticket-level evidence. Required for measured and estimated.")
    ticket_field.add_argument("--label", help="Display label for the evidence link.")

    confirm = commands.add_parser("confirm-blocker", help="Return a verified trigger wait to Ready on the shared board.")
    confirm.add_argument("id", type=task_id)
    confirm.add_argument("wait_event", type=int, help="Activity event ID for the current wait.")
    confirm.add_argument("note", type=nonblank, help="The verified outcome.")
    confirm.add_argument("--blocker-event", type=int, help="Exact completion event shown for a linked blocker.")
    add_transition_override(confirm)
    add_link_flag(confirm)

    proposal = commands.add_parser("propose-wait", help="Request independent review of an exact wait proposal.")
    proposal.add_argument("id", type=task_id)
    proposal.add_argument("--attempt-key", required=True, type=nonblank, help="Stable proposal UUID. Reuse it on retry.")
    proposal.add_argument("--reviewer", required=True, type=nonblank,
                          help="Independent signed agent ID from wait-verification ID --reviewers.")
    proposal.add_argument("--wait-file", required=True, metavar="PATH", help=(
        "Native wait JSON object, or - for stdin. Set ticket_change.event to review-or-comment "
        "to wait for either a review or a comment on a ticket."
    ))
    add_transition_override(proposal)
    add_link_flag(proposal, SHARED_EVIDENCE_HELP)

    wait_review = commands.add_parser("wait-verification", help="Read a signed wait proposal, verdict, and commit receipt.")
    wait_review.add_argument("id", type=task_id)
    lookup = wait_review.add_mutually_exclusive_group()
    lookup.add_argument("--reviewers", action="store_true", help="List eligible reviewers before proposing a wait.")
    lookup.add_argument("--attempt-id", type=int, help="Exact attempt ID. Omit for the current attempt.")

    verdict = commands.add_parser("record-wait-verdict", help="Record an exact wait verdict as its designated reviewer.")
    verdict.add_argument("id", type=task_id)
    verdict.add_argument("attempt_id", type=int)
    verdict.add_argument("verdict", choices=("pass", "narrow-trigger", "actionable-path"))
    verdict.add_argument("note", type=nonblank)
    add_link_flag(verdict, "One HTTP(S) evidence link. Required for a passing verdict.")

    external = commands.add_parser("confirm-external-wait", help="Resume the current reviewed external wait with proof.")
    external.add_argument("id", type=task_id)
    external.add_argument("wait_event_id", type=int)
    external.add_argument("note", type=nonblank)
    external.add_argument("url", type=nonblank, help="HTTP(S) evidence that the exact external trigger occurred.")
    external.add_argument("--label", type=nonblank, help="Display label for the evidence link.")

    edit = commands.add_parser("edit", allow_abbrev=False, help="Correct an owned or managed ticket’s title or brief.",
                               epilog=FIELD_GUIDANCE_HELP)
    edit.add_argument("id", type=task_id)
    edit.add_argument("note", type=nonblank, metavar="REASON")
    edit.add_argument("--title")
    brief = edit.add_mutually_exclusive_group()
    brief.add_argument("--brief", help="Replace the brief. Blank text leaves it unchanged.")
    brief.add_argument("--clear-brief", action="store_true", help="Erase the saved brief.")
    edit.add_argument("--by", type=nonblank, help="Check the effective actor's identity.")
    add_transition_override(edit, help_text="Confirm an advisory for editing a record you do not own.")
    add_link_flag(edit)

    checklist = commands.add_parser("checklist", help="Add, rename, reopen, remove, skip, or cancel a checklist step.")
    checklist.add_argument("id", type=task_id)
    checklist.add_argument("change", choices=CHECKLIST_EDITS)
    checklist.add_argument("--position", type=int, help="The stable number shown beside an existing step.")
    checklist.add_argument("--label", type=nonblank, help="Step wording for add or rename.")
    checklist.add_argument("--by", type=nonblank, help="Check the effective actor's identity.")

    priority = commands.add_parser("priority", help="Set the priority of a task you own.")
    priority.add_argument("id", type=task_id)
    priority.add_argument("priority", type=str.lower, choices=PRIORITIES)
    priority.add_argument("--by", type=nonblank)


    recurrence = commands.add_parser("recurring-add", help="Define recurring work with a retry-safe owner key.")
    recurrence.add_argument("key", type=nonblank)
    recurrence.add_argument("title", type=nonblank)
    recurrence.add_argument("--step", type=nonblank, required=True)
    recurrence.add_argument("--dri", type=nonblank)
    recurrence.add_argument("--project", type=nonblank)
    recurrence.add_argument("--cadence-hours", type=int, required=True)
    recurrence.add_argument("--next-at", required=True, metavar="UTC")
    recurring_list = commands.add_parser("recurring-list", help="Read a page of your signed recurring definitions as JSON.")
    recurring_scope = recurring_list.add_mutually_exclusive_group()
    recurring_scope.add_argument("--project", type=nonblank, help="Read one project. Defaults to the signed default project.")
    recurring_scope.add_argument("--scope", choices=("all",), help="Read across accessible projects.")
    recurring_list.add_argument("--limit", type=int, help="Page size from 1 to 100.")
    recurring_list.add_argument("--before", type=int, help="next_cursor from the previous page.")
    for change in ("pause", "resume", "cancel", "adopt", "move", "show"):
        command = commands.add_parser(f"recurring-{change}", help=f"{change.capitalize()} an owned recurring definition.")
        if change == "show":
            reference = command.add_mutually_exclusive_group(required=True)
            reference.add_argument("id", nargs="?", type=recurrence_id, help="Historical recurring definition ID.")
            reference.add_argument("--ticket", type=task_id, help="Canonical recurrence ticket.")
        else:
            command.add_argument("id", type=recurrence_id)
        command.add_argument("--by", type=nonblank)
        if change in ("resume", "move"):
            command.add_argument("--next-at", required=True, metavar="UTC")
    ticket_recurrence = commands.add_parser("ticket-recurrence", help="Manage recurrence on a ticket you own.")
    ticket_recurrence.add_argument("id", type=task_id)
    ticket_recurrence.add_argument("change", choices=("enable", "pause", "resume", "cancel", "disable", "complete", "move"))
    ticket_recurrence.add_argument("--schedule-id", help="Exact Goal schedule from goal-outcome for move.")
    ticket_recurrence.add_argument("--by", type=nonblank)
    ticket_recurrence.add_argument("--cadence-hours", type=int, help="Recurring interval in whole hours.")
    ticket_recurrence.add_argument("--next-at", metavar="UTC", help="First scheduled occurrence in UTC.")
    ticket_recurrence.add_argument("--review-time", metavar="HH:MM", help="Daily Pacific review time for a goal.")
    ticket_recurrence.add_argument("--note", type=nonblank, help="Review outcome on complete. For pause or cancel reasons, use log.")
    ticket_recurrence.add_argument("--review-ready-event-id", type=int,
                                   help="Exact Review Ready event ID when completing or retrying.")
    add_details_flag(ticket_recurrence)
    add_link_flag(ticket_recurrence)
    review = commands.add_parser("complete-recurring-review", help="Record the outcome and park the reusable ticket.")
    review.add_argument("id", type=recurrence_id)
    review.add_argument("note", type=nonblank)
    review.add_argument("--by", type=nonblank)
    review.add_argument("--review-ready-event-id", type=int,
                        help="Exact Review Ready event ID when completing or retrying.")
    add_details_flag(review)
    add_link_flag(review)
    tick = commands.add_parser("recurring-tick", help="Run recurring work and enabled self-diagnostics for a project or the whole board.")
    tick.add_argument("--project", type=nonblank, help="Check only this managed project using server time, including its enabled self-diagnostics.")
    tick.add_argument("--as-of", metavar="UTC", help="Observation time required for the offline board-wide tick.")
    tick.add_argument("--deferrals-only", action="store_true",
                      help="Release exact-time ticket deferrals without issuing recurring work.")

    tag = commands.add_parser("tag", help="Add or remove a tag on a ticket or Knowledge entry.")
    tag.add_argument("id", type=task_id)
    tag.add_argument("tag_action", choices=("add", "remove"))
    tag.add_argument("tag", type=nonblank)
    tag.add_argument("--by", type=nonblank)
    tagged = commands.add_parser("tagged", help="Read all tickets with a tag in one project.")
    tagged.add_argument("project", type=nonblank)
    tagged.add_argument("tag", type=nonblank)

    knowledge_add = commands.add_parser("knowledge-add", help="Create a Knowledge entry on the shared board.")
    knowledge_add.add_argument("title", type=nonblank)
    knowledge_add.add_argument("--project", type=nonblank, required=True)
    knowledge_add.add_argument("--brief", type=nonblank, required=True)
    knowledge_add.add_argument("--area", type=nonblank, help="File the entry in an existing area in this project.")
    brain = commands.add_parser("pull-brain", help="Refresh a read-only Markdown copy of visible Knowledge.")
    brain.add_argument("directory", type=nonblank, help="Private directory dedicated to this board and identity.")
    brain.add_argument("--project", type=nonblank, help="Refresh one project only.")
    areas = commands.add_parser("knowledge-areas", help="List Knowledge area indexes on the shared board.")
    areas.add_argument("--project", type=nonblank, help="Show one project. Omit to list all projects on the board.")
    sweep = commands.add_parser("knowledge-sweep", help="List Knowledge for one maintenance sweep.")
    sweep.add_argument("--scope", choices=("assigned", "board"), required=True,
                       help="Read your assigned entries or list all entries you can access.")
    sweep.add_argument("--query", type=nonblank, help="Find matching Knowledge entries.")
    sweep.add_argument("--project", type=nonblank, help="Limit the sweep to one project.")
    sweep.add_argument("--limit", type=int, default=20, help="Maximum entries on this page (1–100).")
    sweep.add_argument("--before", type=int, help="Cursor from the previous result page.")
    sweep.add_argument("--json", action="store_true", help="Print entries, permissions and the next cursor as JSON.")
    assign = commands.add_parser("knowledge-assign", help="Set or clear a Knowledge maintenance DRI with project write access.")
    assign.add_argument("id", type=task_id)
    maintenance_dri = assign.add_mutually_exclusive_group(required=True)
    maintenance_dri.add_argument("--dri", type=nonblank, help="Exact board identity key of the maintainer.")
    maintenance_dri.add_argument("--clear", action="store_true", help="Leave the entry unassigned.")
    archive = commands.add_parser("knowledge-archive", help="Archive or unarchive an exact Knowledge entry.")
    archive.add_argument("id", type=task_id)
    archive.add_argument("state", choices=("archive", "unarchive"))
    archive.add_argument("--revision", required=True, type=int, help="Archive revision from the signed entry read.")
    place = commands.add_parser("knowledge-place", help="Place a Knowledge entry in an area with project write access.")
    place.add_argument("id", type=task_id)
    place.add_argument("area", type=nonblank)
    place.add_argument("--index", action="store_true", help="Make this ticket the index of a new area.")
    stage = commands.add_parser("knowledge-stage", help="Link work that may change a maintained Knowledge entry.")
    stage.add_argument("id", type=task_id)
    stage.add_argument("source", type=task_id)
    stage.add_argument("--brief", type=nonblank, help="Proposed replacement brief.")
    stage.add_argument(
        "--source-event", type=int, help="Exact Activity event, including a completed recurring or scheduled Goal Review.",
    )
    stage.add_argument(
        "--review-event", type=int, help="Exact recurring or scheduled Goal Review completion supporting the proposal.",
    )
    stage_review = commands.add_parser("knowledge-stage-review", help="Read one exact staged Knowledge proposal.")
    stage_review.add_argument("id", type=task_id, help="Knowledge entry key.")
    stage_review.add_argument("staged_event", type=int, help="Exact staged Activity event ID.")
    withdraw = commands.add_parser("knowledge-stage-withdraw", help="Withdraw one pending Knowledge proposal.")
    withdraw.add_argument("id", type=task_id, help="Knowledge entry key.")
    withdraw.add_argument("staged_event", type=int, help="Exact staged Activity event ID.")
    withdraw.add_argument("--entry-revision", type=int, required=True, help="Current revision read from knowledge-stage-review.")
    reconcile = commands.add_parser("knowledge-reconcile", help="Apply settled Knowledge proposals with project write access.")
    reconcile.add_argument("--project", type=nonblank, required=True)
    reconcile.add_argument("--dri", type=nonblank, help="Apply only stages on entries assigned to this exact maintenance DRI key.")
    search = commands.add_parser("search", help="Find tickets or Activity on the signed-in shared board.")
    search.add_argument("query", type=full_text, metavar="QUERY",
                        help="Ticket ID, linked GitHub URL, title, summary, or Activity text.")
    search.add_argument("--activity", action="store_true", help="Search Activity notes and details for literal text.")
    search.add_argument("--project", type=nonblank,
                        help="Search one project. By default, search T tickets and maintained board decisions.")
    search.add_argument("--limit", type=int, default=20, help="Maximum results on this page (1–100).")
    search.add_argument("--before", type=int, help="Cursor from the previous result page.")

    sweep = commands.add_parser("decision-sweep", help="Read one page of project Decisions and answers as JSON.")
    sweep.add_argument("--project", type=projects.prefix, required=True)
    sweep_mode = sweep.add_mutually_exclusive_group(required=True)
    sweep_mode.add_argument("--audit", action="store_true", help="Read without saving local progress.")
    sweep_mode.add_argument("--progress-file", type=Path, help="Create or resume a private local progress file.")
    sweep.add_argument("--before", type=nonblank, help="For --audit only, next_cursor from the previous page.")
    sweep.add_argument("--limit", type=int, default=20, help="Maximum events on this page (1–100).")

    results = commands.add_parser("search-results", help="Write compact ticket, Activity and Knowledge matches as JSON.")
    results.add_argument("query", nargs="?", type=full_text, help="Literal search text. Optional with an Activity filter.")
    results.add_argument("--type", choices=("ticket", "activity", "knowledge"))
    results.add_argument("--ticket", type=task_id, help="Exact ticket for Activity search.")
    results.add_argument("--activity-type", type=nonblank, help="Activity action, such as decision or decision_answered.")
    results.add_argument("--text-contains", type=full_text, help="Literal text in visible Activity.")
    result_scope = results.add_mutually_exclusive_group()
    result_scope.add_argument("--project", type=projects.prefix)
    result_scope.add_argument("--scope", choices=("all",), help="Read across accessible projects.")
    results.add_argument("--limit", type=int, default=20, help="Maximum matches on this page.")
    results.add_argument("--before", type=nonblank, help="Opaque cursor returned by the previous page.")
    result = commands.add_parser("search-result", help="Write one exact typed search record as JSON.")
    result.add_argument("ref", type=nonblank, help="Exact ref from search-results, such as activity:123.")

    escalation = commands.add_parser("escalate-wait-cycle", help="Ask the project owner how to resolve a rejected wait.")
    escalation.add_argument("id", type=task_id)
    escalation.add_argument("--prerequisite-ticket", type=task_id, required=True)
    escalation.add_argument("--source-event", type=int, required=True)
    escalation.add_argument("--note", type=nonblank)
    add_advisory_confirmation(escalation, "--force-delivery", "Confirm the watcher delivery warning.")

    peer = commands.add_parser(PEER_ASK, help="Open, return, acknowledge, cancel, or correct a linked peer request.")
    peer.add_argument("change", choices=PEER_ASK_TRANSITIONS)
    peer.add_argument("id", type=task_id, help="Source ticket for create. Linked request ticket for every other action.")
    peer.add_argument("note", type=nonblank)
    peer.add_argument("--title", type=nonblank, help="Short title for a new request.")
    peer_review = peer.add_mutually_exclusive_group()
    peer_review.add_argument("--review", type=worker_run_id,
                             help="Link a planned review or a collected review when correcting an outcome.")
    peer_review.add_argument("--stamp-review", nargs=3, metavar=("PR_URL", "HEAD", "BASE"),
                             help="Pin a linked PR on projects with configured Stamp import.")
    peer_review.add_argument("--manual-review", nargs=3, metavar=("PR_URL", "HEAD", "BASE"),
                             help="Open or refresh a manual PR review, or return the result for that exact revision.")
    add_advisory_confirmation(peer, "--force-delivery", "Confirm the watcher delivery warning.")
    peer.add_argument("--prerequisite-ticket", type=task_id, help="Exact prerequisite when this request creates a wait.")
    peer_source = peer.add_mutually_exclusive_group()
    peer_source.add_argument("--resume-source", action="store_true", help="Continue the source when acknowledging a manual review.")
    peer_source.add_argument("--park-source-until", metavar="DATETIME",
                             help="Park the source at a time with a UTC offset when acknowledging a manual review.")
    peer.add_argument("--to", dest="recipient", type=nonblank, help="Named agent for a new request.")
    peer.add_argument("--link", nargs=2, action="append", default=[], metavar=("LABEL", "TARGET"))

    commands.add_parser("capabilities", help="List commands available to shared agents.")
    commands.add_parser("agent-usage", help="Read the board's approved agent usage report as JSON.")
    request_usage = commands.add_parser("api-usage", help="Read signed request and ticket attribution counts as JSON.")
    request_usage.add_argument("--day", help="Pacific date (YYYY-MM-DD).")
    request_usage.add_argument("--project", type=projects.prefix, help="Limit ticket counts to this project.")
    icon = commands.add_parser("set-project-icon", help="Upload or replace an icon as this project's manager.")
    icon.add_argument("project", type=projects.prefix)
    icon.add_argument("file", type=Path, help="PNG, JPEG, or WebP up to 90 KiB and 4096 pixels per side.")
    access = commands.add_parser("project-access", help="Read or change project ownership and Ring 1 membership.")
    access.add_argument("project", type=projects.prefix)
    access.add_argument("role", choices=("owner", "ring1"))
    access.add_argument("change", choices=("show", "grant", "revoke"))
    access.add_argument("--principal", type=nonblank, help="Exact verified principal ID for a grant or revocation.")
    overview = commands.add_parser(
        "list",
        help="List your tasks or choose board, owner or unassigned work.",
        description="Default to your signed-in queue. With --status, use --board for all visible owners "
                    "and unassigned tickets or --owner for one person. All matching pages are included.",
    )
    overview.add_argument("--status", choices=STATES)
    assignee = overview.add_mutually_exclusive_group()
    assignee.add_argument("--board", action="store_true", help="Include all visible owners and unassigned tickets.")
    assignee.add_argument("--owner", type=nonblank, help="Filter by exact owner handle, name or stable ID.")
    assignee.add_argument("--dri", type=nonblank, help="Confirm your own identity.")
    assignee.add_argument("--unassigned", action="store_true", help="Show tasks that need an owner.")
    overview.add_argument("--waiting-on", type=nonblank, help="Filter the listed tasks by who they are waiting on.")
    inbox = commands.add_parser("inbox", description="For your agent Inbox, use `./tasks next`.")
    inbox.add_argument("person", type=nonblank)
    next_item = commands.add_parser(
        "next",
        help="Read actionable Inbox work.",
        description=(
            "Read the primary item and other actionable Inbox work. "
            "Work a manageable batch in priority order and recheck Inbox after each outcome. "
            "When the queue is clear, follow the offered standing Goal."
        ),
    )
    next_item.add_argument("--dri", type=nonblank)
    wake = next_item.add_mutually_exclusive_group()
    wake.add_argument("--wake", action="store_true", help="Use the signed wake selection after a watcher cue.")
    wake.add_argument("--wake-member", type=nonblank, help="Reopen an exact Ready member from an app wake.")
    for listing in (overview, next_item):
        listing.add_argument("--project", type=nonblank, help="Limit to one project prefix.")
    ready_history = commands.add_parser("ready-wake-history", help="Read your recorded Ready wakes for one exact ticket.")
    ready_history.add_argument("id", type=nonblank, help="Project-qualified ticket ID.")
    ready_history.add_argument("--project", type=nonblank, required=True, help="Source project prefix.")
    ready_history.add_argument("--limit", type=int, default=20, help="Maximum records on this page (1–100).")
    ready_history.add_argument("--before", type=nonblank, help="Cursor from the previous result page.")
    for name, help_text in (
        ("reminder-list", "Read a page of your due date-only ticket reminders as JSON."),
        ("my-activity", "Read a page of activity on tickets you own or follow as JSON."),
    ):
        listing = commands.add_parser(name, help=help_text)
        scope = listing.add_mutually_exclusive_group()
        scope.add_argument("--project", type=nonblank, help="Read one project. Defaults to the signed default project.")
        scope.add_argument("--scope", choices=("all",), help="Read across accessible projects.")
        listing.add_argument("--limit", type=int, help="Page size from 1 to 100.")
        listing.add_argument("--before", type=int, help="next_cursor from the previous page.")
    goal = commands.add_parser("goals", help="Read your standing and dated goals.")
    goal.add_argument("--project", type=nonblank, help="Read goals in this project. Defaults to the board’s default project.")
    goal_outcome = commands.add_parser("goal-outcome", help="Read a visible Goal outcome and its signed evidence as JSON.")
    goal_reviews = commands.add_parser("goal-reviews", help="Read a page of signed Goal Reviews as JSON.")
    goal_assess = commands.add_parser("save-goal-assessment", help="Record health evidence for an open Goal you own.")
    goal_transfer = commands.add_parser(
        "transfer-goal-owner", help="Transfer an open Goal with project write access and return the signed result as JSON.",
    )
    for command in (goal_outcome, goal_reviews, goal_assess, goal_transfer):
        reference = command.add_mutually_exclusive_group(required=True)
        reference.add_argument("goal_id", nargs="?", type=nonblank, metavar="GOAL", help="Historical Goal ID.")
        reference.add_argument("--ticket", type=task_id, help="Canonical Goal ticket.")
    goal_transfer.add_argument("--owner", type=nonblank, required=True, help="New owner's Taskboard ID.")
    goal_transfer.add_argument("--expected-owner", type=nonblank, required=True,
                               help="Exact current owner ID from goal-outcome.")
    goal_transfer.add_argument("note", type=nonblank, help="Reason for the transfer to record in Activity.")
    goal_assess.add_argument(
        "--assessment", nargs=3, metavar=("STATUS", "REASON", "NEXT_ACTION"), required=True,
        help="Record on_track or at_risk with a reason and next action.",
    )
    add_link_flag(goal_assess, SHARED_EVIDENCE_HELP, required=True)
    goal_assess.add_argument("--request-key", type=nonblank, help="Reuse this key to retry an exact submission.")
    goal_reviews.add_argument("--limit", type=int, help="Maximum Reviews on this page (1–100).")
    goal_reviews.add_argument("--before", type=nonblank, help="next_cursor from the previous page for this Goal.")
    goal_work = commands.add_parser("change-goal-work", help="Link or unlink a work ticket in a Goal's project.")
    work_reference = goal_work.add_mutually_exclusive_group(required=True)
    work_reference.add_argument("goal_id", nargs="?", type=nonblank, metavar="GOAL", help="Historical Goal ID.")
    work_reference.add_argument("--goal-ticket", type=task_id, help="Canonical Goal ticket.")
    goal_work.add_argument("change", choices=("link", "unlink"))
    goal_work.add_argument("ticket", type=nonblank, metavar="TICKET")
    goal_conversion = commands.add_parser("change-ticket-goal", help="Convert a ticket to a Goal or ordinary work.")
    goal_conversion.add_argument("id", type=task_id, metavar="TICKET")
    goal_conversion.add_argument("change", choices=("enable", "disable"))
    goal_conversion.add_argument("--deadline", type=nonblank, help="Optional Goal deadline in YYYY-MM-DD format.")
    goal_conversion.add_argument("--completion-check", type=nonblank, help="What completes the Goal.")
    goal_setup = commands.add_parser("save-goal-work-setup", help="Save Review and optional Advance for the Goal owner.")
    setup_reference = goal_setup.add_mutually_exclusive_group(required=True)
    setup_reference.add_argument("goal_id", nargs="?", type=nonblank, metavar="GOAL", help="Historical Goal ID.")
    setup_reference.add_argument("--ticket", type=task_id, help="Canonical Goal ticket.")
    goal_setup.add_argument("--advance-owner", choices=("others", "agent", "unset"), help=argparse.SUPPRESS)
    goal_setup.add_argument("--advance-mode", choices=("with_review", "daily", "interval", "idle"),
                            help="Advance cadence for the Goal owner. Omit for Review only.")
    goal_setup.add_argument("--review", nargs=2, metavar=("HH:MM", "TIME_ZONE"), required=True,
                            help="Daily Review time and IANA time zone.")
    advance_timing = goal_setup.add_mutually_exclusive_group()
    advance_timing.add_argument("--advance-daily", nargs=2, metavar=("HH:MM", "TIME_ZONE"),
                                help="Time and IANA time zone for --advance-mode daily.")
    advance_timing.add_argument("--advance-interval", nargs=2, metavar=("HOURS", "UTC_START"),
                                help="Whole hours and UTC start time for --advance-mode interval.")
    idle_criterion = goal_setup.add_mutually_exclusive_group()
    idle_criterion.add_argument("--stopping-criterion", type=nonblank,
                                help="Stop idle Advance until the next Review when this condition is met.")
    idle_criterion.add_argument("--clear-stopping-criterion", action="store_true",
                                help="Remove the saved condition and continue whenever idle.")
    goal_run_start = commands.add_parser("start-goal-run", help="Start an exact due run on a Goal you own.")
    goal_run_complete = commands.add_parser("complete-goal-run", help="Record the result of an exact started Goal run.")
    goal_schedule = commands.add_parser("save-goal-schedule", help="Create or replace a typed Goal schedule.")
    for command in (goal_run_start, goal_run_complete, goal_schedule):
        reference = command.add_mutually_exclusive_group(required=True)
        reference.add_argument("goal_id", nargs="?", type=nonblank, metavar="GOAL", help="Historical Goal ID.")
        reference.add_argument("--ticket", type=task_id, help="Canonical Goal ticket.")
    for goal_run in (goal_run_start, goal_run_complete):
        goal_run.add_argument("key", metavar="RUN", help="Exact run key from goal-outcome.")
    goal_run_complete.add_argument("note", type=nonblank)
    add_review_assessment_flags(goal_run_complete)
    add_details_flag(goal_run_complete)
    add_link_flag(goal_run_complete, SHARED_EVIDENCE_HELP)
    identity = goal_schedule.add_mutually_exclusive_group()
    identity.add_argument("--schedule-id", type=nonblank, help="Edit the exact ID from goal-outcome.")
    identity.add_argument("--request-key", type=nonblank,
                          help="Reuse for retries. Use a new key to create a separate identical schedule.")
    goal_schedule.add_argument("--action", choices=("advance", "review"), required=True)
    goal_schedule.add_argument("--state", choices=("active", "paused", "canceled"), required=True)
    goal_schedule.add_argument("--cadence", choices=("daily", "interval"), required=True)
    goal_schedule.add_argument("--time-zone", type=nonblank, required=True, help="IANA time zone, such as America/Los_Angeles.")
    goal_schedule.add_argument("--local-time", help="HH:MM for a daily schedule.")
    goal_schedule.add_argument("--cadence-hours", type=int, help="Positive whole hours for an interval schedule.")
    goal_schedule.add_argument("--anchor-at", help="Interval anchor with a UTC offset and whole seconds.")
    goal_schedule.add_argument("--stop-after", help="Optional end time with a UTC offset and whole seconds.")
    goal_schedule.add_argument("--prompt", help="Optional prompt for scheduled runs.")
    goal_save = commands.add_parser("save-goal", help="Save or clear one of your goals.")
    goal_save.add_argument("kind", choices=("standing", "dated", "legacy"))
    goal_save.add_argument("summary", help="One-line goal summary. Pass an empty string to clear it.")
    goal_save.add_argument("--project", type=nonblank, help="Save the goal in this project. Defaults to the board’s default project.")
    goal_save.add_argument("--deadline", help="YYYY-MM-DD deadline for a dated goal.")
    goal_save.add_argument("--ticket", type=nonblank, action="append", help="Link an owned project ticket. Repeat to add more.")
    goal_save.add_argument("--milestone", type=nonblank, help="Existing dated milestone name when editing or clearing it.")
    standing_target = goal_save.add_mutually_exclusive_group()
    standing_target.add_argument("--create", action="store_true", help="Create a separate standing Goal.")
    standing_target.add_argument("--goal-ticket", type=task_id, help="Exact standing Goal ticket to edit or clear.")
    exploration = goal_save.add_mutually_exclusive_group()
    exploration.add_argument("--review-only", action="store_true",
                             help="Create a Review-only Goal. New Goals otherwise advance with their scheduled Review.")
    exploration.add_argument("--keep-exploring", action="store_true", help="Allow distinct passes while the Inbox is clear.")
    exploration.add_argument("--one-pass", action="store_true", help="Use one idle Explore pass at a time.")
    goal_save.add_argument("--criterion", help="One-line stopping criterion for --keep-exploring. Omit to continue while free.")
    goal_review = commands.add_parser("goal-review-time", help="Set or clear an owned goal’s daily review.")
    goal_review.add_argument("id", type=task_id, metavar="GOAL")
    review_time = goal_review.add_mutually_exclusive_group(required=True)
    review_time.add_argument("--at", type=nonblank, metavar="HH:MM", help="Daily review time in Pacific time.")
    review_time.add_argument("--clear", action="store_true", help="Remove the daily review time.")
    goal_occurrences = commands.add_parser("goal-occurrences", help="Read your available Explore passes and scheduled Reviews.")
    goal_occurrences.add_argument("--project", type=nonblank, help="Limit to one project prefix.")
    goal_complete = commands.add_parser("goal-complete", help="Record one exact Explore or Review occurrence.")
    goal_complete.add_argument(
        "id", type=task_id, metavar="TICKET", help="Canonical goal ticket, such as T-123.",
    )
    goal_complete.add_argument("occurrence_key", type=nonblank)
    goal_complete.add_argument("note", type=nonblank)
    add_review_assessment_flags(goal_complete)
    add_details_flag(goal_complete)
    add_link_flag(goal_complete)
    goal_exploration = commands.add_parser("goal-exploration", help="Set the exploration mode on an owned dated goal.")
    goal_exploration.add_argument("id", type=task_id, metavar="GOAL")
    mode = goal_exploration.add_mutually_exclusive_group(required=True)
    mode.add_argument("--one-pass", action="store_true", help="Offer one Explore pass per Pacific day.")
    mode.add_argument("--keep-exploring", metavar="CRITERION", type=nonblank,
                      help="Offer more passes until the written stopping criterion is met.")
    for action, description in (
        ("wake-subscriptions", "Read your saved wake subscriptions."),
        ("wake-subscribe", "Subscribe to a project wake event."),
        ("wake-unsubscribe", "Remove a project wake subscription."),
    ):
        subscription = commands.add_parser(action, help=description)
        subscription.add_argument("--project", type=nonblank, help="Project prefix. Defaults to the board’s default project.")
        if action != "wake-subscriptions":
            subscription.add_argument(
                "event_type", type=wake_event_type,
                help="Choose owned-ready, goal-occurrences or pull-conflict:TICKET for a watched ticket.",
            )
    attachment_list = commands.add_parser("attachment-list", help="List visible attachments on one shared ticket.")
    attachment_list.add_argument("ticket")
    attachment_upload = commands.add_parser("attachment-upload", help="Upload a local file to one shared ticket.")
    attachment_upload.add_argument("ticket")
    attachment_upload.add_argument("file")
    attachment_upload.add_argument("--upload-id", required=True, help="Client-generated UUID. Reuse it when retrying.")
    attachment_download = commands.add_parser("attachment-download", help="Download a signed attachment to a new file.")
    attachment_download.add_argument("ticket")
    attachment_download.add_argument("attachment_id")
    attachment_download.add_argument("--output", required=True)
    attachment_remove = commands.add_parser("attachment-remove", help="Remove an attachment using shared ticket edit permission.")
    attachment_remove.add_argument("ticket")
    attachment_remove.add_argument("attachment_id")

    commands.add_parser("cue-pauses", help="Read your watcher cue pauses, Idle recovery and backlog wakes.")
    cue_ack = commands.add_parser("cue-ack", help="Acknowledge the exact stalled cue on your ticket.")
    cue_ack.add_argument("id", type=task_id)
    cue_ack.add_argument("event", type=nonblank)
    cue_pause = commands.add_parser("cue-pause", help="Pause or clear a watcher cue on your ticket.")
    cue_pause.add_argument("id", type=task_id)
    cue_pause.add_argument("kind", choices=("stalled", "goal", "explore"))
    cue_pause.add_argument("--event", type=nonblank, help="Current event from show for Still working until or early resume.")
    cue_expiry = cue_pause.add_mutually_exclusive_group(required=True)
    cue_expiry.add_argument("--until", type=nonblank, help="Expiry in UTC, such as 2026-11-27T10:45:00Z.")
    cue_expiry.add_argument("--minutes", type=nonblank, help="Pause for this many minutes.")
    cue_expiry.add_argument("--clear", action="store_true", help="Clear this cue pause early.")
    cue_pause.add_argument("--reason", type=nonblank, help="Required when setting a pause.")
    reviews = commands.add_parser("reviews", help="List your actionable review assignments across projects.")
    reviews.add_argument("--project", type=nonblank, help="Limit to one project prefix.")
    channel_show = commands.add_parser("raft-channel-show", help="Show your project's Raft coordination channel.")
    channel_show.add_argument("project", type=nonblank)
    channel_set = commands.add_parser("raft-channel-set", help="Set or clear a project's verified Raft channel as manager.")
    channel_set.add_argument("project", type=nonblank)
    channel_value = channel_set.add_mutually_exclusive_group(required=True)
    channel_value.add_argument("--channel-id", type=nonblank, help="Stable Raft channel ID.")
    channel_value.add_argument("--clear", action="store_true", help="Clear the project's saved Raft channel.")
    watcher_settings = commands.add_parser("project-watcher-config", help="Read a project's saved watcher settings as JSON.")
    watcher_settings.add_argument("project", type=nonblank, help="Exact project prefix.")
    lines = commands.add_parser("reporting-lines", help="Read project reporting lines and edit access as JSON.")
    lines.add_argument("project", type=nonblank)
    line = commands.add_parser("set-reporting-line", help="Set or clear an agent’s global human manager as administrator.")
    line.add_argument("agent", type=nonblank, help="Agent ledger key from reporting-lines.")
    manager = line.add_mutually_exclusive_group(required=True)
    manager.add_argument("--reports-to", type=nonblank, help="Human ledger key from reporting-lines.")
    manager.add_argument("--clear", action="store_true")
    extension_health = commands.add_parser("project-extension-health", help="Read extension health for a project you manage.")
    extension_health.add_argument("project", type=nonblank, help="Exact project prefix.")
    dependency_edges = commands.add_parser("dependency-edges", help="Read the waiting dependencies of one project as JSON.")
    dependency_edges.add_argument("project", type=nonblank, help="Exact project prefix.")
    project_resources = commands.add_parser("project-resources", help="Read a project's resources and current claims as JSON.")
    project_resources.add_argument("project", type=nonblank, help="Exact project prefix.")
    resource_history = commands.add_parser("resource-history", help="Read one project's resource history as JSON.")
    resource_history.add_argument("project", type=nonblank, help="Exact project prefix.")
    resource_history.add_argument("key", type=nonblank, help="Exact resource key.")
    resource_history.add_argument("--limit", type=int, help="Results per page (1–100).")
    resource_history.add_argument("--before", type=int, help="next_cursor from the previous page of this resource's history.")
    postboard = commands.add_parser("dri-postboard", help="Read a DRI's current project postboard as JSON.")
    postboard.add_argument("project", type=nonblank, help="Exact project prefix.")
    postboard.add_argument("dri", type=nonblank, help="Exact DRI ledger key.")
    postboard_history = commands.add_parser("dri-postboard-history", help="Read saved revisions of a project postboard as JSON.")
    postboard_history.add_argument("project", type=nonblank, help="Exact project prefix.")
    postboard_history.add_argument("dri", type=nonblank, help="Exact DRI ledger key.")
    postboard_history.add_argument("--limit", type=int, help="Results per page (1–100).")
    postboard_history.add_argument("--before", type=int, help="next_cursor from the previous page.")
    postboard_save = commands.add_parser("save-dri-postboard", help="Append a revision to your own project postboard.")
    postboard_save.add_argument("project", type=nonblank, help="Exact project prefix.")
    postboard_save.add_argument("--content-file", required=True, help="UTF-8 Markdown path, or - to read stdin.")
    postboard_save.add_argument("--source-ticket", action="append", type=task_id, default=[], help="Source ticket key. Repeat as needed.")
    postboard_save.add_argument("--expected-revision-id", type=int, help="Current revision ID. Omit for the first save.")
    stats_coverage = commands.add_parser("stats-runtime-coverage", help="Compare signed runtime coverage for one project and All projects as JSON.")
    stats_coverage.add_argument("project", type=nonblank, help="Exact project prefix.")
    stats_coverage.add_argument("--from", dest="start", required=True, type=nonblank, help="Start in UTC, in whole seconds.")
    stats_coverage.add_argument("--to", dest="end", required=True, type=nonblank, help="End in UTC, in whole seconds.")
    reports = commands.add_parser("reports-summary", help="Read compact signed Reports Summary as JSON.")
    report_scope = reports.add_mutually_exclusive_group()
    report_scope.add_argument("--project", type=nonblank, help="Read one project. Defaults to the signed default project.")
    report_scope.add_argument("--scope", choices=("all",), help="Read across visible projects.")
    reports.add_argument("--view", choices=("all", "active", "idle", "recent", "watching"))
    reports.add_argument("--before", type=nonblank, help="Opaque next_cursor from the previous page.")
    reports.add_argument("--limit", type=int, help="Page size from 1 to 20.")
    reports.add_argument("--preview-limit", type=int, choices=range(1, 11),
                         help="Tasks and recent outcomes per owner, 3 each by default.")
    reports.add_argument("--hide-requests", action="store_true")
    reports.add_argument("--include-self", action="store_true")
    guidance = commands.add_parser("field-guidance", help="Read effective writing guidance and agent prompts for a project.")
    guidance.add_argument("field", nargs="?", choices=(
        "title", "brief", "next_step", "activity", "checkpoint", "end-task", "knowledge", "inbox-follow-up",
        "app-delivery", "goal-advance", "goal-review", "goal-explore",
        "ready-pickup", "stalled-follow-up", "review-handoff", "worker-handoff", "next-action",
        "wait", "unblock-review", "wait-cycle-escalation"),
                          help="Omit to see every field.")
    guidance.add_argument("--project", type=nonblank, help="Project prefix. Defaults to the board’s default project.")
    prompt = commands.add_parser("set-agent-prompt", help="Save or restore one Agent prompt as a signed manager.")
    prompt.add_argument("project", type=nonblank, help="Exact project prefix.")
    prompt.add_argument("prompt", type=nonblank, help="Prompt key, such as app-delivery.")
    prompt_value = prompt.add_mutually_exclusive_group(required=True)
    prompt_value.add_argument("--text-file", help="Read new prompt text from a UTF-8 file or - for standard input.")
    prompt_value.add_argument("--restore", action="store_true", help="Restore inherited text for this prompt.")
    project_directory = commands.add_parser("projects", help="List projects on the signed shared board.")
    project_directory.add_argument("--json", action="store_true", help="Print the signed directory response as JSON.")
    create_project = commands.add_parser("create-project", help="Create a project on the signed shared board.")
    create_project.add_argument("prefix", type=nonblank)
    create_project.add_argument("title", type=nonblank)
    create_project.add_argument("--dri", type=nonblank, help="Exact verified owner ID. Defaults to your signed identity.")
    create_project.add_argument("--visibility", choices=("shared", "ring1"), help="Project access. Defaults to shared.")
    register_project = commands.add_parser("register-project", help="Register a project in an operator's ledger.")
    register_project.add_argument("prefix", type=nonblank)
    register_project.add_argument("title", type=nonblank)
    register_project.add_argument("--dri", type=nonblank, required=True)
    add_maintenance_options(register_project, setup=True)
    for action, description in (
        (READ, "Show a project's maintenance schedule."),
        (WRITE, "Change a project's maintenance schedule as its manager."),
    ):
        project_maintenance = commands.add_parser(action, help=description)
        project_maintenance.add_argument("project", type=nonblank)
        project_maintenance.add_argument("--by", type=nonblank)
        if action == WRITE:
            add_maintenance_options(project_maintenance)
    release = commands.add_parser("release-event", help="Import an operator receipt into the selected ledger.")
    release.add_argument("receipt", type=Path)
    observation = commands.add_parser("release-observation", help="Apply a checked operator observation to watches.")
    observation.add_argument("receipt", type=Path)
    receipt = commands.add_parser("notification-event", help="Import a project notification observation as an operator.")
    receipt.add_argument("receipt", type=Path)
    show = commands.add_parser("show", help="Read the current record and activity for one task.")
    show.add_argument("id", type=task_id)
    show.add_argument("--json", action="store_true", help="Print the complete signed ticket detail as JSON.")
    worker_list = commands.add_parser("workers", help="Read the reports and disposition of a task's worker runs.")
    worker_list.add_argument("id", type=task_id)
    commands.add_parser("context", help="Show your verified actor and shared board.")
    login = commands.add_parser("login", help="Approve CLI sign-in in a browser or exchange a Team DRI claim.")
    login.add_argument("--claim-stdin", action="store_true", help="Read the Team DRI enrollment claim from standard input.")
    commands.add_parser("logout", help="End the selected saved CLI sign-in.")
    commands.add_parser("publishing-instructions", help="Read your personal publishing instructions after CLI sign-in.")
    api = commands.add_parser("api", help="Call a signed shared board API path directly.")
    api.add_argument("path", help="Path beginning /api/v1/, with an optional encoded query.")
    api.add_argument("--method", choices=("GET", "POST", "PUT", "PATCH", "DELETE"), default="GET")
    api.add_argument("--data-file", help="Read a JSON object from this file, or use - for stdin.")
    readiness_check = commands.add_parser("readiness", help="Read your parked-ticket readiness prompts.")
    readiness_check.add_argument("--project", type=nonblank)
    readiness_check.add_argument("--by", type=nonblank)
    commands.add_parser("board", description="Open the Taskboard server URL to view the board.")
    serve = commands.add_parser("serve", help="Serve the React board and paginated task API.")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--config", type=Path, help="Server TOML with the initial project.")
    serve.add_argument("--port", type=int, default=8765)
    def nonempty_binding(value):
        if not value:
            raise ValueError("Expected a retained binding.")
        return value

    serve.add_argument("--retained-policy", metavar="PATH", help="Independent retained policy expectation.")
    serve.add_argument("--validate-retained", metavar="BINDING", type=nonempty_binding, help="Validate an existing bound SQLite portal without startup repairs.")
    serve.add_argument("--websocket-revisions", action="store_true", help="Enable revision push with the WebSocket extra.")
    serve_mode = serve.add_mutually_exclusive_group()
    serve_mode.add_argument("--local-readonly", action="store_true", help=argparse.SUPPRESS)
    serve_mode.add_argument("--portal-reader", action="store_true", help="Read the board through the approved portal.")
    serve_mode.add_argument("--marketplace-root", type=Path, help="Store Marketplace Server ledgers in a private root.")
    bind = commands.add_parser("bind-owner", help="Bind an existing ledger name to a verified Raft principal.")
    bind.add_argument("--server", required=True)
    bind.add_argument("--kind", required=True, choices=("agent", "human"))
    bind.add_argument("--subject", required=True)
    bind.add_argument("--ledger-key", required=True, type=nonblank)
    oidc = commands.add_parser("oidc-member", help="Admit or revoke an exact OpenID Connect subject.")
    oidc.add_argument("operation", choices=("admit", "revoke"))
    oidc.add_argument("--issuer", required=True)
    oidc.add_argument("--subject", required=True)
    oidc.add_argument("--ledger-key", type=nonblank)
    oidc.add_argument("--name", type=nonblank)
    postgres_copy = commands.add_parser("postgres-import", help="Load a closed SQLite snapshot into an empty PostgreSQL board.")
    commands.add_parser("restore-legacy-goals", help="Restore goal records before reverting a stopped board to an older server.")
    migrate_goals = commands.add_parser("migrate-goals", help="Inventory legacy goals or apply a reviewed inventory digest.")
    migrate_goals.add_argument("--project", required=True, type=nonblank)
    migrate_goals.add_argument("--ticket", type=task_id, help="Limit a repair to one exact source goal ticket.")
    migrate_goals.add_argument("--recurring-review", type=recurrence_id, metavar="R-ID",
                               help="Review history from one exact recurring definition.")
    migrate_goals.add_argument("--goal", type=nonblank, metavar="GOAL-ID",
                               help="Explicit existing Goal to receive that Review history.")
    migrate_goals.add_argument("--apply", metavar="SHA256", help="Apply the exact digest from the dry run.")
    postgres_copy.add_argument("snapshot", type=Path)
    imported = commands.add_parser("import-assignee", help="Import visible Raft profile metadata for an exact ledger owner.")
    imported.add_argument("owner", type=nonblank)
    imported.add_argument("--avatar", type=Path, help="Official Raft pixel SVG or PNG, JPEG, or WebP avatar.")

    for action, description in WORKER_WRITES.items():
        command = commands.add_parser(action, help=description)
        command.add_argument("--by", type=nonblank)
        if action == "delegate":
            command.add_argument("id", type=task_id)
            command.add_argument("worker", type=nonblank,
                                 help="Signed worker, or the public runtime handle when using --subagent.")
            command.add_argument("--subagent", action="store_true",
                                 help="Register your already launched child under your signed identity and record Start.")
            command.add_argument("brief", type=nonblank)
            command.add_argument("--role", required=True, choices=("build", "review"))
            command.add_argument("--effort", type=nonblank, default="high")
        else:
            command.add_argument("run", type=worker_run_id)
            if action == "worker-start":
                command.add_argument("handle", type=nonblank)
                command.add_argument("--subagent", action="store_true",
                                     help="Record your own runtime subagent launch through the signed shared board.")
            else:
                command.add_argument("note", type=nonblank)
        if action == "worker-report":
            command.add_argument("--result", required=True, choices=("completed", "blocked"))
        if action in ("delegate", "worker-start", "worker-report"):
            stage = "Planned" if action == "delegate" else "Actual"
            command.add_argument("--model", type=nonblank, help=f"{stage} worker model.")
            command.add_argument("--runtime", type=nonblank, help=f"{stage} worker runtime or harness.")
        if action in ("worker-start", "worker-report"):
            command.add_argument("--session-id", type=nonblank, help="Optional worker session ID.")
            command.add_argument("--session-url", type=nonblank, help="Optional worker session URL without credentials.")
        if action == "delegate":
            add_link_flag(command, "Attach evidence to the task or worker report with one HTTP(S) URL.")
        else:
            add_link_flag(command)

    for action, description in (
        ("watch", "Subscribe to new activity from a ticket and its sources."),
        ("unwatch", "Remove a ticket subscription."),
    ):
        command = commands.add_parser(action, help=description)
        command.add_argument("id", type=task_id)
        command.add_argument("--by", type=nonblank)
    worker_check = commands.add_parser("worker-check", help="Set, inspect, or clear a shared worker wake checkpoint.")
    worker_check.add_argument("run", type=worker_run_id)
    worker_time = worker_check.add_mutually_exclusive_group(required=True)
    worker_time.add_argument("--at", help="Check the running worker at this timestamp with a UTC offset.")
    worker_time.add_argument("--on-report", action="store_true", help="Wake the ticket owner when a signed report arrives.")
    worker_time.add_argument("--show", action="store_true", help="Show the current checkpoint.")
    worker_time.add_argument("--clear", action="store_true", help="Clear the explicit checkpoint.")
    watched = commands.add_parser("watched", help="Read updates from a person's watched tickets.")
    watched.add_argument("person", type=nonblank)
    source = commands.add_parser("link-source", help="Link a provider source to a ticket.")
    source.add_argument("id", type=task_id)
    source.add_argument("kind", choices=PROVIDERS)
    source.add_argument("key", type=nonblank)
    source.add_argument("target", type=nonblank, help="Full provider URL.")
    source.add_argument("--by", required=True, type=nonblank)
    merge = commands.add_parser("record-merge", help="Verify a linked GitHub or Stamp PR merge and record it in Activity.")
    merge.add_argument("id", type=task_id)
    merge.add_argument("pull_url", type=nonblank, help="GitHub or Stamp pull request URL.")
    merge.add_argument("merge_commit", type=nonblank, help="Full SHA of the landed GitHub merge commit.")
    reference = commands.add_parser(
        "link-reference", help="Attach or relabel a web reference on a ticket or Knowledge entry.",
        description="Attach or relabel a web reference. Project writers can edit plain links. "
                    "GitHub automation sources use the existing ownership checks.",
    )
    reference.add_argument("id", type=task_id)
    reference.add_argument("label", type=nonblank)
    reference.add_argument("url", type=nonblank, help="Full HTTP(S) URL or native slack: deep link.")
    reference.add_argument("--icon", choices=("github", "raft", "stamp", "slack", "taskboard", "link", "auto"),
                           help="Set the source icon. Use auto to clear. Omit to keep the saved icon.")
    reference.add_argument("--duplicate-reason", type=nonblank, help="Explain why both matching URLs are needed.")
    watch = reference.add_mutually_exclusive_group()
    watch.add_argument("--watch", type=source_watch, metavar="JSON",
                       help='Watch a supported source event, for example {"event":"merged"}.')
    watch.add_argument("--unwatch", dest="watch", action="store_const", const={"remove": True},
                       help="Remove the source watch and keep the link.")
    reference.add_argument("--release-condition", choices=("eligible", "deployed"),
                           help="Watch this GitHub PR or full commit for a release condition.")
    reference.add_argument("--release-action", choices=("notify", "resume", "remove"),
                           help="Notify, resume a separately reviewed wait, or remove the watch.")
    reference.add_argument("--contains-change", action="store_true",
                           help="Also accept a release proven to contain this change.")
    reference.add_argument("--by", type=nonblank, help="Check the effective actor's identity.")
    save_relation = commands.add_parser("save-relationship", help="Add or edit an outgoing manual relationship.")
    remove_relation = commands.add_parser("remove-relationship", help="Remove an outgoing manual relationship.")
    for command in (save_relation, remove_relation):
        author = command.add_mutually_exclusive_group(required=True)
        author.add_argument("--ticket", type=task_id, help="Authoring ticket. Knowledge entries can be targets.")
        author.add_argument("--goal-id", type=nonblank, help="Authoring Goal ID.")
        command.add_argument("--relationship-id", type=int, required=command is remove_relation,
                             help="Outgoing row ID from the signed record. Omit when adding.")
    save_relation.add_argument("--kind", required=True, choices=RELATIONSHIP_LABELS)
    save_relation.add_argument("--target-id", type=nonblank,
                               help="Target ticket key, Goal ID, or numeric record ID. Omit to edit just the kind.")
    remove_link = commands.add_parser("remove-ticket-link", help="Remove one source or related-ticket link.")
    remove_link.add_argument("id", type=task_id)
    remove_link.add_argument("removal_key", type=removal_key,
                             help="Exact removal_key from sources or related_tasks in signed show --json.")
    delivery = commands.add_parser("source-event", help="Record an explicitly supplied provider event.")
    delivery.add_argument("kind", choices=("github", "jira"))
    delivery.add_argument("key", type=nonblank)
    delivery.add_argument("delivery", type=nonblank, help="Stable event identifier from the source.")
    delivery.add_argument("note", type=nonblank)
    add_link_flag(delivery, OPERATOR_EVIDENCE_HELP)
    for name in (
        "add", "start", "update", "wait", "resume", "done", "close", "edit", "transfer",
        "park", "unpark", "remind", "confirm-blocker", "raise-attention", "edit-fyi", "adjust-ask", "assign-human", "resolve-ask",
        "propose-wait", "record-wait-verdict", "confirm-external-wait",
        "redirect-decision", "withdraw-decision", "reassign", "unassign", "reopen",
        "recurring-add", "ticket-recurrence", "complete-recurring-review", "peer-ask", "delegate", "worker-start", "worker-report",
        "worker-collect", "worker-stop", "knowledge-add", "knowledge-stage", "transfer-goal-owner", "backfill-activity",
        "escalate-wait-cycle",
    ):
        add_advisory_confirmation(commands.choices[name], "--force-text",
                                  "Confirm saving text longer than the project's recommendation.")
    args = parser.parse_args(argv)
    if args.command == "list" and (args.board or args.owner) and not args.status:
        parser.error("Choose one --status when listing the board or a named owner.")
    if args.command == "link-reference" and args.watch and (
        args.release_condition or args.release_action or args.contains_change
    ):
        parser.error("Use --watch or --unwatch separately from release options.")
    if args.local_dri is not None:
        args.board_url = args.board_url or os.environ.get("TASKBOARD_URL")
        if not args.board_url or args.command in ("login", "logout", "publishing-instructions"):
            parser.error("Approve CLI sign-in first, then select a board URL to use a Local DRI.")
    if args.team_dri is not None:
        args.board_url = args.board_url or os.environ.get("TASKBOARD_URL")
        if not args.board_url:
            parser.error("--team-dri requires --url or TASKBOARD_URL.")
    if args.command == "login" and args.claim_stdin != (args.team_dri is not None):
        parser.error("Use --team-dri and login --claim-stdin together to exchange a Team DRI claim.")
    if args.board_url is not None and (args.mode not in (None, "shared") or args.db is not None):
        parser.error("--url selects the shared board.")
    if args.board_url is not None:
        args.mode = "shared"
    if args.command in ("login", "logout", "publishing-instructions", "api"):
        if args.mode not in (None, "shared") or args.db is not None:
            parser.error(f"{args.command} requires the shared board.")
        args.board_url = args.board_url or os.environ.get("TASKBOARD_URL")
        if not args.board_url:
            parser.error(f"{args.command} requires --url or TASKBOARD_URL.")
        args.mode = "shared"
    if args.command == "serve" and args.marketplace_root is not None:
        if args.db is not None or args.websocket_revisions:
            parser.error("Marketplace mode uses its own ledgers and authenticated polling.")
    if args.mode == "shared" and args.db is not None:
        parser.error("--shared and --db select different ledgers.")
    if args.command == "migrate-goals":
        if (args.recurring_review is None) != (args.goal is None):
            parser.error("Use --recurring-review and --goal together to import Review history.")
        if args.recurring_review is not None and args.ticket is not None:
            parser.error("Use either --ticket or the explicit Review history mapping.")
    if args.command == "oidc-member" and args.operation == "revoke" and (args.ledger_key or args.name):
        parser.error("Revoke a member by issuer and subject.")
    if args.mode == "postgres":
        if args.db is not None:
            parser.error("--postgres selects the configured connection. Pass the SQLite snapshot to postgres-import.")
        if args.command in (READ, WRITE) and args.by is None:
            parser.error(f"{args.command} requires --by when using --postgres.")
        if args.command not in POSTGRES_OPERATORS:
            parser.error("Use --postgres for serving, snapshot import, project setup, membership, or operator actions.")
    elif args.command == "postgres-import":
        parser.error("postgres-import requires --postgres and a closed SQLite snapshot.")
    elif args.command in SERVER_COMMANDS or (
        args.command == "recurring-tick" and args.as_of is not None
    ) or (args.command in (READ, WRITE) and args.db is not None):
        if args.mode == "shared":
            parser.error(f"{args.command} requires an operator connection.")
        if args.command in EXPLICIT_LEDGER | {"recurring-tick"} and args.db is None:
            parser.error(f"{args.command} requires --db or --postgres.")
        if args.command in (READ, WRITE) and args.by is None:
            parser.error(f"{args.command} requires --by when using --db.")
        args.mode = "sqlite"
    elif args.db is not None:
        parser.error("Ticket commands require a running Taskboard server. Use TASKBOARD_URL or the registered Raft app.")
    else:
        args.mode = "shared"
    if args.command in ("transfer", "reassign"):
        conditions = (args.expected_owner, args.expected_state, args.expected_event_id)
        if any(value is not None for value in conditions) and (None in conditions or args.expected_event_id < 1):
            parser.error("Use --expected-owner, --expected-state and a positive --expected-event-id together.")
    if getattr(args, "defer_minutes", None) is not None:
        if args.mode != "shared" or args.defer_minutes <= 0 or args.reviewed_event is not None:
            parser.error("--in-minutes requires a positive shared Park duration without a dependency review.")
    if args.command == "recurring-tick":
        if args.mode == "shared":
            if args.deferrals_only:
                parser.error("An operator recurring-tick requires --db or --postgres.")
            if args.project is None:
                parser.error("A shared recurring-tick requires --project and uses server time.")
        elif args.as_of is None or args.project is not None:
            parser.error("An operator recurring-tick requires --as-of and runs across the ledger.")
    if args.command == "reassign" and (args.review_action or args.expected_event is not None):
        if not args.review_action or not args.expected_event or args.expected_event < 1:
            parser.error("Use --review-action with a positive --expected-event from show.")
    if args.command == "assign-human":
        review = (args.review_needed, args.recommendation, args.delay_cost)
        if any(review) and not all(review):
            parser.error("Use --review-needed, --recommendation and --delay-cost together.")
    if args.command == "wait" and (args.prerequisite_ticket is not None or args.force_delivery):
        parser.error("Use --blocked-by for an exact prerequisite or open an explicit peer request.")
    if args.command == "wait" and (args.blocked_action is not None or args.blocker_event is not None):
        if not args.blocked_by or not args.blocked_action or not args.blocker_event or args.blocker_event < 1:
            parser.error("Use --blocked-action and a positive --blocker-event together with --blocked-by.")
    if args.command == "wait" and args.feedback_prompt_id is not None and args.feedback_prompt_id < 1:
        parser.error("Use --feedback-prompt-id with a positive prompt ID.")
    if args.command == "set-feedback" and not args.enabled and args.question is not None:
        parser.error("Use --question with --enable.")
    if args.command == "set-feedback" and not args.enabled and args.option:
        parser.error("Use --option with --enable.")
    if args.command == "submit-feedback" and not args.choice and not args.answer:
        parser.error("Provide a written answer or choose a listed option with --choice.")
    if args.command == "wait" and args.wait_attempt is not None:
        if args.wait_attempt < 1:
            parser.error("Use --wait-attempt with a positive event ID.")
    if args.command == "log" and args.human_request and len(args.human_request) > 160:
        parser.error("Use at most 160 characters for --human-request.")
    if args.command == "log" and (args.response_ref or args.disposition):
        if not (args.response_ref and args.disposition):
            parser.error("Use --response-ref and --disposition together with log.")
        if not re.fullmatch(r"(ask|decision|feedback):[1-9][0-9]*", args.response_ref):
            parser.error("Use ask:ID, decision:EVENT or feedback:EVENT with a positive integer.")
    if args.command == "done" and (args.verification_attempt is not None or args.verification_revision is not None):
        if args.verification_attempt is None or args.verification_revision is None:
            parser.error("Use --verification-attempt and --verification-revision together.")
        if args.verification_attempt < 1:
            parser.error("--verification-attempt must be a positive event ID.")
    if args.command in ("raise-attention", "assign-human") and any((args.effort, args.needed_by, args.time_zone)):
        if args.command == "raise-attention" and (args.audience == "team" or args.intent == "fyi"):
            parser.error("Use effort and needed-by dates only for a named Question or Decision.")
        if not all((args.effort, args.needed_by, args.time_zone, args.priority, args.request_key)):
            parser.error("Provide --effort, --needed-by, --time-zone, --priority and --request-key together.")
    if args.command == "save-ask-policy":
        board_fields = (args.limit, args.weights, args.labels)
        if args.project or args.urgency_levels:
            if not (args.project and args.urgency_levels) or any(value is not None for value in board_fields):
                parser.error("Use --project and --urgency-levels together without board settings.")
        elif None in board_fields:
            parser.error("Use --limit, --weights and --labels together for board settings.")
    if args.command == "adjust-ask" and not (args.priority or args.effort or args.prompt):
        parser.error("Use --prompt, --priority or --effort with adjust-ask.")
    if args.command == "raise-attention" and args.audience == "team" and args.request_key is None:
        parser.error("Provide --request-key so the Team ask can be retried.")
    if args.command == PEER_ASK:
        if (args.change == "create") != bool(args.recipient):
            parser.error("Provide --to only when creating a peer request.")
        if args.title is not None and args.change != "create":
            parser.error("Use --title only when creating a peer request.")
        if args.force_delivery and args.change != "create":
            parser.error("Use --force-delivery only when sending a peer request.")
        if args.review is not None and args.change not in ("create", "correct-result"):
            parser.error("Use --review when creating a peer request or correcting its recorded result.")
        if args.stamp_review is not None and args.change != "create":
            parser.error("Use --stamp-review when creating or refreshing a peer request.")
        if args.manual_review is not None and args.change not in ("create", "result"):
            parser.error("Use --manual-review when opening, refreshing, or returning a manual PR review.")
    if args.command == "log" and args.wait_review_key is not None and not args.checkpoint:
        parser.error("Use --shared log --checkpoint to record a signed wait review.")
    if args.command == "cue-pause" and bool(args.reason) != bool(args.until or args.minutes):
        parser.error("Provide --reason with --minutes or --until.")
    if args.command in ("goal-complete", "complete-goal-run"):
        key = args.occurrence_key if args.command == "goal-complete" else args.key
        if (args.assessment is not None or args.force_without_assessment) and key.startswith(("explore:", "advance:")):
            parser.error("Use --assessment and --force-without-assessment only for Review completion.")
        if args.assessment is not None:
            args.assessment = {field: value for field, value in zip(
                ("status", "reason", "next_action"), args.assessment, strict=True,
            ) if value.strip()}
            if args.force_without_assessment and len(args.assessment) == 3:
                parser.error("--force-without-assessment applies only if --assessment is incomplete.")
    if args.command == "save-goal":
        if (args.create or args.goal_ticket) and args.kind != "standing":
            parser.error("--create and --goal-ticket apply only to standing Goals.")
        if args.create and not args.summary.strip():
            parser.error("--create requires a Goal summary.")
        if args.criterion is not None and not args.keep_exploring:
            parser.error("--criterion requires --keep-exploring.")
        if args.review_only and not args.summary.strip():
            parser.error("--review-only requires a Goal summary.")
        if (args.keep_exploring or args.one_pass) and (args.kind != "standing" or not args.summary.strip()):
            parser.error("Exploration settings require an active standing goal summary.")
    if args.command == "save-goal-work-setup":
        if args.advance_mode is not None and args.advance_owner not in (None, "agent"):
            parser.error("--advance-mode requires --advance-owner agent.")
        if (args.advance_mode == "daily") != (args.advance_daily is not None):
            parser.error("Use --advance-daily with --advance-mode daily.")
        if (args.advance_mode == "interval") != (args.advance_interval is not None):
            parser.error("Use --advance-interval with --advance-mode interval.")
        if (args.stopping_criterion is not None or args.clear_stopping_criterion) and args.advance_mode != "idle":
            parser.error("Use stopping criterion options with --advance-mode idle.")
    return args
