"""Short shared next steps for Taskboard wake deliveries."""

import re

FOLLOW_THROUGH = (
    "Decide routine matters within scope. For an explicit plan-only request, deliver the plan and stop there. "
    "Carry an approved plan through implementation and verification. Follow required review and release gates. "
    "Ask only about consequential ambiguity or missing authority."
)
EXECUTION_DELEGATION = (
    "For substantial work, launch independent parts in parallel with subagents where supported. "
    "The lead decides, coordinates, and verifies."
)
DIRECT_WORK_REASON = (
    "Handle small tasks directly. If substantial work stays with one agent, record why. "
    "Identify any failed launch."
)
SUBAGENT_REPORT = (
    "Use signed worker Start and Report for registered runs. Workers record their own progress and evidence as they work "
    "and transition tickets they own. If a child lacks signing, it drafts updates and the coordinator posts them "
    "with attribution."
)
INBOX_DRAIN = (
    "Take the next actionable item in signed Inbox and repeat. "
    "Do not end your turn until Inbox is fully drained of actionable work. "
    "Record blockers and continue to the next item. Follow each goal’s saved mode."
)
INBOX_BATCH_GUIDANCE = (
    "Work a batch of actionable Inbox items you can manage, in priority order. "
    "Include Ready work, due Reviews, requests, and waits you can act on. "
    "After each outcome, recheck signed Inbox and continue while eligible work remains. "
    "For blocked work, record the reason and who can unblock it."
)

KNOWLEDGE_WORKFLOW = (
    "Check maintained Knowledge and relevant handoffs. Stage durable changes with exact source Activity "
    "when permitted, or link a proposal."
)

SHARED_DRI_BRIEF = (
    f"Use the ticket and latest checkpoint as the shared brief. {KNOWLEDGE_WORKFLOW} "
    "Give each child its scope, access limits, sources and expected evidence. Keep checks per ticket."
)

APP_DELIVERY_GUIDANCE = (
    "Open signed Inbox. Check requests and Ready work by priority, urgency and age. Prefer recent work on ties. "
    "Read the ticket, checkpoint and Knowledge. Stage durable updates against the existing entry "
    "with exact source Activity when allowed, or link a proposal. "
    f"{FOLLOW_THROUGH} "
    "For substantial work, launch independent parts in parallel with subagents where supported. "
    "Batch related work. Share the ticket, scope and relevant private instructions. "
    "Record signed Worker Start and Report or attribute the runtime child's report. Record why substantial work stays direct. "
    "The child ticket owner records the result and closes it after verification. The lead verifies and collects. "
    "Resume or route stalled work. Wait on a named prerequisite or Park until a known revisit. "
    "Follow the Taskboard skill and saved Goal mode. Recheck signed Inbox after each outcome until actionable work is clear."
)
APP_DELIVERY_PROMPT_LIMIT = 1200
STALLED_WORK_DISPOSITION = (
    "Check the owner and next runnable step. Resume or route runnable work, wait on a named prerequisite with "
    "clearing evidence, or Park with a reason and revisit time."
)
STALLED_WORK_COMPACT_DISPOSITION = "Resume, wait, or park for a revisit."
STALLED_WORK_SUMMARY = f"Stalled In progress: see signed Inbox. {STALLED_WORK_COMPACT_DISPOSITION}"


def stalled_wake_text(context, *, compact=False):
    if not context:
        return ""
    tickets = context["tickets"] if not compact else ()
    detail = ", ".join(tickets)
    if tickets and context["more"]:
        detail += ", and more in signed Inbox"
    if not tickets:
        return STALLED_WORK_SUMMARY
    return f"Stalled In progress: {detail}. {STALLED_WORK_DISPOSITION}"
URL_TOKEN = re.compile(
    r"[a-z][a-z0-9+.-]*://|mailto:|www\.|(?<![\w.-])(?:[a-z0-9-]+\.)+[a-z]{2,63}(?![\w-])", re.I,
)


def app_delivery_text(value):
    """Validate and compact the editable portion of a Raft app summary."""
    compact = " ".join(value.split())
    if not compact or not compact.isprintable() or URL_TOKEN.search(compact) or "](" in compact:
        raise ValueError("Enter plain text without links for the App delivery prompt.")
    if len(value.encode("utf-16-le")) // 2 > APP_DELIVERY_PROMPT_LIMIT:
        raise ValueError(f"Keep the App delivery prompt within {APP_DELIVERY_PROMPT_LIMIT} characters.")
    return compact


RECHECK_INBOX = "Recheck signed Inbox."
KEEP_EXPLORING_CUE = "While Keep exploring is active, check signed Inbox after every result and before ending any turn."
_GOAL_COMPLETION_ACTION = (
    "with `goal-complete` using the canonical goal ticket, exact occurrence key from Inbox, and outcome. "
    "If your checkout lacks that command, use the signed `complete-goal-occurrence` action "
    "with the same ticket ID, occurrence key, and outcome."
)
GOAL_REVIEW_ASSESSMENT = (
    "For a Review, give an on_track or at_risk status, a reason, and the next action using "
    "`--assessment STATUS REASON NEXT_ACTION` or the signed assessment fields. "
    "If Taskboard reports missing fields, fill them in or confirm with `--force-without-assessment` "
    "and `--force-without-assessment-reason`. In signed tools, send `force_without_assessment=true` "
    "and a specific `force_without_assessment_reason`."
)
GOAL_OCCURRENCE_COMPLETION = (
    f"Record the offered Explore or Review {_GOAL_COMPLETION_ACTION} "
    f"{GOAL_REVIEW_ASSESSMENT} Record each occurrence separately."
)
GOAL_REVIEW_COMPLETION = f"Record the offered Review {_GOAL_COMPLETION_ACTION} {GOAL_REVIEW_ASSESSMENT} {RECHECK_INBOX}"
EXPLORE_DEFERRAL_GUIDANCE = (
    "For a parked goal, use `remind TICKET --until DATETIME` to defer exploration and retain the review schedule. "
    "To pause automatic goal notices before recording a pass, use `cue-pause TICKET goal --until UTC --reason REASON`. "
    "Verify the expiry with `cue-pauses` or resume notices early with `cue-pause TICKET goal --clear`."
)

TICKET_OUTCOME = (
    "Drive the ticket to Done. Set Waiting on a prerequisite ticket or verified external event. "
    "Use a Question for human decisions. Park when a known time changes readiness."
)
REVIEW_OUTCOME = "Return the signed review verdict, or record the blocker and who can act or when to recheck."
GOAL_CORRECTION = (
    "For monitoring-only Goals, stay within the agreed checks and escalation rules. "
    "For other Goals, if an improvement target remains unmet across runs, "
    "take an authorized corrective action "
    "and measure its impact against the baseline. Another reading alone is insufficient. "
    "If action or measurement is blocked, record the concrete blocker and link a follow-up "
    "with an owner and next check."
)
GOAL_FOLLOW_UP_LEAD = "Before recording the outcome, search for an existing ticket for each actionable follow-up or fix."
GOAL_FOLLOW_UP_GUIDANCE = (
    f"{GOAL_FOLLOW_UP_LEAD} "
    "Reuse it or create a focused ticket with an owner, evidence, and next action. "
    "Link each ticket from the Goal and cite it in the outcome. "
    "If there are no actionable follow-ups, record the outcome without creating a ticket."
)
GOAL_OUTCOME_GUIDANCE = f"{GOAL_CORRECTION} {GOAL_FOLLOW_UP_GUIDANCE}"
GOAL_OUTCOME = (
    "Record the goal outcome and evidence. Follow its saved exploration mode and stop condition. "
    "If the goal specifies a next Explore time, use its signed scheduling control when available. "
    "Otherwise record the intended time in the handoff. Preserve the review schedule and deadline."
)


def ticket_document(board, ticket):
    return f"{board.rstrip('/')}/tickets/{ticket}"


def outcome_prompt(outcome):
    return f"{outcome} {RECHECK_INBOX}"
