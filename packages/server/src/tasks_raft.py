"""Raft HTTP action manifest and request adapter for the shared task board."""

from dataclasses import dataclass, field
from functools import partial
import re
from typing import Callable
from urllib.parse import urlsplit

from flask import Flask, g, jsonify, request

from taskboard_client.connection import WORK_TICKET_PARAMETER
from taskboard_client.work import ASK_PRIORITIES, QUESTION_SELECTION_MODE_HELP
from taskboard_server.local_dri import DELIVERY_ACTION as LOCAL_DRI_DELIVERY_ACTION
from taskboard_server.request_fields import action_feedback, advisory_reason_fields
from tasks_recurring import state_note_hint

_ACTION_PREFIX = "/api/v1/raft"
ACTION_MANIFEST_PATH = "/.well-known/raft-agent-manifest.json"
_REVIEW_RATIONALE = {
    "review_needed": "Why this agent review needs a human decision.",
    "recommendation": "Recommended decision.",
    "delay_cost": "Effect of waiting for a decision.",
}
_TASK = {"id": "Task ID, such as T-1 or COURSE-1."}
_PROJECT = {"project": "Optional Tasks project prefix, such as T or COURSE."}
_PROJECT_ACCESS = {"project": "Project prefix.", "principal": "Exact verified board identity.",
                   "allowed": "Send true to grant access or false to revoke it."}
_SCOPE = {"scope": "Use all to read across projects. Omit scope and project for the legacy T queue."}
_PAGINATION = {"before": "Cursor from the previous page.", "limit": "Maximum records to return."}
_EVIDENCE = {"url": "HTTP(S) evidence link.", "label": "Display label for the evidence link."}
_TEXT_OVERRIDE = {"force_text": "Use true to confirm saving text longer than the project's recommendation."}
_FORCE_OVERRIDE = {
    "force": "Use true when retrying a project-writer transition that requires confirmation.",
    "force_reason": "Reason to record for the explicit override. Supply with force=true.",
}
_TRANSITION_OVERRIDE = {
    **_FORCE_OVERRIDE,
    **_TEXT_OVERRIDE,
}
OWNERSHIP_CONDITIONS = {
    "expected_owner": "Exact task.dri at read time, or empty for unassigned. Supply all three conditions or none.",
    "expected_state": "Exact task.state at read time. Conditions apply to handoff and reassign only.",
    "expected_event_id": "Exact task.event_id at read time. A mismatch leaves the ticket unchanged.",
}
_ASK_PRIORITY = "Choose an enabled Ask urgency level (" + ", ".join(ASK_PRIORITIES) + ")."
_ASK_SCHEDULE = {
    "effort": "Recipient effort S, M or L. Supply with priority, needed_by, time_zone and request_key.",
    "needed_by": "Recipient-local date YYYY-MM-DD.",
    "time_zone": "IANA zone for the needed-by date.",
}
_ASK_OVERRIDE = {
    "force": "Use true to confirm another Ask after ASK_ALREADY_PENDING.",
    "force_reason": "Reason to save for sending another Ask. Supply with force=true.",
}
_OUTCOME_EVIDENCE = {
    "verified_by": "How you checked the outcome and what you found.",
    "remaining": "Unfinished work with its next owner, or None if complete.",
}
_NOTE = "Activity or decision to record."
_DETAILS = "Optional handoff details. Send an empty string for a headline alone. With this field, note is a one-line headline."
_GOAL_REVIEW_ASSESSMENT = {
    "assessment": ("Review-only JSON object with status (on_track or at_risk), reason and next_action. "
                   "You can send a partial draft to see the missing fields before confirming completion."),
    "force_without_assessment": ("Use true to confirm Review completion with missing assessment fields. "
                                 "The incomplete draft is not saved as an assessment."),
}
CODEX_SNAPSHOT_ACTION = "install-codex-snapshot"
STANDING_RAFT_ACTIONS = {
    "my-wake-subscriptions", "set-wake-subscription", "idle-goal-offer", "my-ticket-cues", "my-inbox-wake",
    "my-wake-workers", "worker-check", "my-cue-pauses", "set-cue-pause", "acknowledge-stalled-cue",
    "my-agent-delivery-choice", "confirm-agent-delivery-choice",
}
STANDING_RAFT_REQUIRED = "This action requires a standing Raft agent."


@dataclass(frozen=True)
class _Action:
    method: str
    description: str
    required: dict[str, str] = field(default_factory=dict)
    optional: dict[str, str] = field(default_factory=dict)

    @property
    def parameters(self):
        return self.required | self.optional | advisory_reason_fields(self.optional)

    def manifest_entry(self, name, mount):
        parameters = {
            key: {"type": "string", "description": description, "required": key in self.required}
            for key, description in self.parameters.items()
        }
        return {
            "name": name,
            "description": (f"{self.description} {STANDING_RAFT_REQUIRED}"
                            if name in STANDING_RAFT_ACTIONS else self.description),
            "endpoint": {"method": self.method, "path": f"{mount}{_ACTION_PREFIX}/{name}"},
            "parameters": parameters,
        }


# Only the enrolled watcher ingress can dispatch these actions.
_WATCHER_TICKET = {
    "id": "Exact ticket reference in the enrolled project, such as T-1.",
    "expected_event": "Integer ID of the current state event.",
    "expected_owner": "Exact current owner ID.",
}
_WATCHER_OWNER = {"dri": "Approved eligible agent ID."}
_WATCHER_ACTIONS = {
    "watcher-create": _Action("POST", "Create a Ready ticket in the enrolled project.", {
        "title": "Ticket title.", "step": "First step.", **_WATCHER_OWNER,
    }),
    "watcher-annotate": _Action("POST", "Add an Activity note to an open ticket.", {
        **_WATCHER_TICKET, "note": _NOTE,
    }),
    "watcher-reassign": _Action("POST", "Reassign a Ready ticket between approved agents.", {
        **_WATCHER_TICKET, **_WATCHER_OWNER,
    }),
    "watcher-wake": _Action("POST", "Request normal wake delivery for a Ready ticket.", _WATCHER_TICKET),
}

_ACTIONS = {
    "context": _Action("GET", "Identify your signed-in Raft principal and board profile.",
                       optional={"cli_version": "CLI checkout commit for an advisory version warning."}),
    "project-resources": _Action("GET", "Read project resources and their current claims.", {"project": "Project prefix."}),
    "resource-history": _Action("GET", "Read one project's exact resource history.", {
        "project": "Project prefix.", "key": "Resource key.",
    }, _PAGINATION),
    "define-resource": _Action("POST", "Define a named resource as project manager.", {
        "project": "Project prefix.", "key": "Resource key.", "title": "Resource title.",
        "conditions": "Conditions to check.", "max_minutes": "Maximum lease duration in minutes.",
    }, {"capacity": "Positive integer capacity for weighted reservations.",
        "per_dri_cap": "Optional positive per-DRI cap. Send an empty value to clear it.",
        "release_policy": "Use explicit_or_expiry or expiry_only."}),
    "claim-resource": _Action("POST", "Claim available resource capacity after checking its conditions.", {
        "project": "Project prefix.", "key": "Resource key.", "request_key": "Stable request UUID.",
        "minutes": "Claim duration in minutes.", "checked_conditions": "Use true after checking the conditions.",
    }, {"ticket": "Visible linked work ticket.", "pr_url": "GitHub pull request URL instead of a ticket.",
        "units": "Positive integer units requested on a weighted resource. Defaults to one."}),
    "renew-resource": _Action("POST", "Renew your exact current resource claim.", {
        "project": "Project prefix.", "key": "Resource key.", "request_key": "Stable request UUID.",
        "claim_id": "Exact claim ID.", "revision": "Exact current claim revision.", "minutes": "Renewal duration in minutes.",
    }),
    "release-resource": _Action("POST", "Release your exact current resource claim.", {
        "project": "Project prefix.", "key": "Resource key.", "request_key": "Stable request UUID.",
        "claim_id": "Exact claim ID.", "revision": "Exact current claim revision.",
    }),
    "enqueue-resource": _Action("POST", "Queue an owned work ticket for an exact resource claim.", {
        "project": "Project prefix.", "key": "Resource key.", "request_key": "Stable request UUID.",
        "ticket": "Owned Ready or In progress ticket in this project.", "minutes": "Claim duration in minutes.",
        "checked_conditions": "Use true after checking the conditions.",
    }, {"units": "Positive integer units requested on a weighted resource. Defaults to one."}),
    "cancel-resource-queue": _Action("POST", "Cancel your own waiting resource entry.", {
        "project": "Project prefix.", "key": "Resource key.", "queue_id": "Exact waiting queue ID.",
    }),
    "dependency-edges": _Action("GET", "Read current waiting dependencies in one visible project.", {
        "project": "Exact project prefix.",
    }),
    "hourly-alert-inventory": _Action("GET", "Read minimal current work evidence as this project's manager.", {
        "project": "Exact project prefix.",
        "scope": "parked, waiting, or ready.",
    }, {**_PAGINATION, "ticket": "Exact ticket key for a same-event reread."}),
    "list-projects": _Action("GET", "List accessible projects on the signed-in board. A Local DRI keeps its registered project as the default."),
    "set-project-icon": _Action("POST", "Upload or replace an icon as this project's manager.", {
        "project": "Project prefix.", "icon_base64": "Base64 content of a PNG, JPEG, or WebP image up to 90 KiB.",
    }),
    "project-owners": _Action("GET", "Read the project's owners and eligible candidates.", _PROJECT),
    "set-project-owner": _Action("POST", "Change a project owner grant as a project owner.", _PROJECT_ACCESS),
    "ring1-members": _Action("GET", "Read Ring 1 membership as a project owner.", _PROJECT),
    "set-ring1-member": _Action("POST", "Change Ring 1 membership as a project owner.", _PROJECT_ACCESS),
    "agent-usage-report": _Action("GET", "Read the approved daily agent usage aggregate as a signed board member."),
    "stats-runtime-coverage": _Action("GET", "Read the same signed runtime coverage as Stats for one project and All projects.", {
        "project": "Exact visible project prefix with runtime enrollment.",
        "from": "Start of the comparison in UTC, in whole seconds.",
        "to": "End of the comparison in UTC, in whole seconds.",
    }),
    "stats-delivery-latency": _Action("GET", "Read the same recipient- and manager-scoped delivery latency as web Stats.", {
        "from": "Start of the comparison in UTC, in whole seconds.",
        "to": "Exclusive end of the comparison in UTC, in whole seconds.",
    }, {**_PROJECT, "scope": "Use all to compare all visible projects."}),
    "raft-channel-show": _Action("GET", "Show the selected project's Raft coordination channel.",
                                 {"project": "Taskboard project prefix."}),
    "raft-channel-set": _Action("POST", "Set or clear the project's verified Raft coordination channel.",
                                {"project": "Taskboard project prefix.",
                                 "channel_id": "Stable Raft channel ID. Send an empty string to clear it."}),
    "field-guidance": _Action("GET", "Read project writing guidance, Checkpoint, End task and Knowledge prompts, and ticket field collection prompts.",
                              optional=_PROJECT),
    "set-agent-prompt": _Action("POST", "Save one project Agent prompt as a board or project manager.", {
        "project": "Exact project prefix.",
        "prompt": "Prompt key from field-guidance, such as app-delivery.",
    }, {
        # Raft treats empty strings as missing for required transport parameters.
        "guidance": "Include prompt text, or send an empty string to restore inherited text.",
    }),
    "configure-ticket-fields": _Action("POST", "Replace the project ticket field list as its manager.", {
        "project": "Tasks project prefix.", "fields": "Full field list encoded as a JSON array.",
    }),
    "my-ticket-cues": _Action("GET", "Preview your server-ranked ticket cues without sending a wake.",
                              optional=_PROJECT | _SCOPE | {"limit": "Maximum number of cues from 1 to 20."}),
    "my-inbox-wake": _Action("GET", "Read the next signed Inbox candidate eligible for an Idle wake.",
                             optional=_PROJECT | _SCOPE | {
                                 "include_occurrences": "Use exact Explore and Review wakes.",
                                 "timed_ask_rechecks": "Use true if the client understands exact UTC ask recheck keys.",
                                 "feedback_rechecks": "Use true if the client understands Feedback rechecks.",
                             }),
    "my-notification-plan": _Action("GET", "Read a versioned plan for your current signed notification cue.",
                                    {"project": "Exact shared project prefix."}, {
                                        "cue_key": "Optional exact Inbox cue key to recheck before delivery.",
                                    }),
    "my-next": _Action("GET", "Read your next actionable item or standing role goal.", optional=_PROJECT | _SCOPE | {
        "for_wake": "Show the same signed selection as a wake, with delivery eligibility applied.",
        "refresh_guidance": "Use true when the client displays the daily Inbox guidance cue.",
        "timed_ask_rechecks": "Use true if the client understands exact UTC ask recheck keys.",
        "feedback_rechecks": "Use true if the client understands Feedback rechecks.",
    }),
    "open-ready-wake": _Action("POST", "Reopen an accepted Ready member in your signed Inbox.", {
        "wake_member": "Opaque member reference from the app wake.",
    }, _PROJECT),
    "my-ready-wake-history": _Action("GET", "Read your recorded Ready app wakes for one exact ticket.", {
        "project": "Explicit source project prefix.", "id": "Project-qualified ticket ID.",
    }, _PAGINATION),
    "my-requested-asks": _Action("GET", "Read your pending attention and decision requests.", optional=_PROJECT | _SCOPE | {
        "cue_key": "Read the exact ask and current outcome from a due recheck cue.",
    }),
    "shared-asks": _Action("GET", "Read Questions and Decisions on tickets you can see.", optional=_PROJECT | _PAGINATION | {
        "scope": "Use all to read across visible projects. This is the default.",
        "kind": "Filter by question or decision. Required for an exact lookup.",
        "request_id": "Read one exact Question or Decision by its ID.",
        "count": "Use true to include the count of remaining visible rows.",
    }),
    "team-asks": _Action("GET", "Read the shared Team ask queue on projects you can see.", optional=_PROJECT | _PAGINATION | {
        "scope": "Use all to read across visible projects. This is the default.",
        "state": "Choose open or history. The default is open.",
        "agent": "Filter by the sender’s ledger key.",
        "tag": "Exact request tag to match before counting and paging.",
        "dri_group": "Instead of agent, use team or reports:<parent ledger key> within each project.",
        "agent_options": "Use true to include visible senders before filtering and paging.",
        "sort": "Choose priority, newest or oldest by original ask time.",
        "count": "Use true to include the count of remaining visible rows.",
    }),
    "review-request": _Action("POST", "Keep an unanswered request open after reviewing related work.", {
        "cue_key": "Exact requester review key from your signed Inbox.",
        "evidence": "What you checked and why a human answer is still needed.",
        "at": "Next review as a future UTC timestamp.",
    }),
    "acknowledge-ask-recheck": _Action("POST", "Acknowledge a due recheck without changing the original ask.", {
        "cue_key": "Exact due cue key returned by the signed Inbox.",
    }),
    "defer-ask-recheck": _Action("POST", "Defer one sender-side ask recheck without changing the original ask.", {
        "cue_key": "Exact due cue key returned by the signed Inbox.",
    }, {"minutes": "Positive duration in minutes. Omit to clear an existing deferral."}),
    "decision-delivery": _Action("GET", "Read the effective route for an original decision you requested.", {
        **_TASK, "request_id": "Exact open decision event from the original signed write.",
    }),
    "dri-postboard": _Action("GET", "Read a DRI's postboard in one project.", {
        "project": "Explicit project prefix.", "dri": "Exact DRI ledger key.",
    }),
    "dri-postboard-history": _Action("GET", "Read the revisions of a DRI's postboard in one project.", {
        "project": "Explicit project prefix.", "dri": "Exact DRI ledger key.",
    }, _PAGINATION),
    "save-dri-postboard": _Action("POST", "Append a revision to your own project postboard.", {
        "project": "Explicit project prefix.", "content": "Markdown including optional Mermaid.",
        "source_ticket_ids": "JSON array of source ticket keys.",
    }, {
        "expected_revision_id": "Current revision ID. Omit this field for the first save.",
    }),
    "idle-goal-offer": _Action("POST", "Return a standing goal at a verified idle runner handoff.", {
        "handoff_id": "Stable runner handoff UUID. Use only after observing Idle and reuse the same ID on retry.",
    }, {**_PROJECT, "for_wake": "Apply Idle delivery eligibility before recording a standing offer."}),
    "my-goals": _Action("GET", "Read your standing and dated goals for one project.", optional=_PROJECT),
    "goal-outcome": _Action("GET", "Read a visible goal outcome and its exact runs. Provide one reference.", optional={
        "ticket": "Canonical project ticket, such as T-1.", "goal_id": "Historical Goal outcome ID.",
    }),
    "transfer-goal-owner": _Action("POST", "Transfer an open Goal to an eligible owner with project write access.", {
        "owner": "Exact ledger key of the new owner.",
        "expected_owner": "Current owner key from goal-outcome.",
        "note": _NOTE,
    }, {
        "ticket": "Canonical Goal ticket. Supply one Goal reference.",
        "goal_id": "Historical Goal outcome ID. Supply one Goal reference.",
        "force_text": "Confirm a note beyond the project's writing recommendation.",
    }),
    "goal-reviews": _Action("GET", "Read a page of signed Goal Review evidence. Provide one reference.", optional={
        "ticket": "Canonical project ticket, such as T-1.", "goal_id": "Historical Goal outcome ID.",
        "before": "Cursor from the previous page for this goal.", "limit": "Page size from 1 to 100.",
        "event_id": "Exact visible Review completion event ID. Omit before.",
    }),
    "change-ticket-goal": _Action("POST", "Convert a work ticket to a Goal or return it to ordinary work.", {
        "ticket": "Canonical project ticket, such as T-1.", "change": "Choose enable or disable.",
    }, {
        "deadline": "Optional Goal deadline in YYYY-MM-DD format when enabling.",
        "completion_check": "Optional description of what completes the Goal when enabling.",
    }),
    "save-goal-assessment": _Action("POST", "Record health evidence for an open Goal you own. Provide one Goal reference.", {
        "assessment": "Assessment JSON with status (on_track or at_risk), reason and next_action.",
        "url": _EVIDENCE["url"],
    }, {
        "ticket": "Canonical project ticket, such as T-1.", "goal_id": "Historical Goal outcome ID.",
        "label": _EVIDENCE["label"], "request_key": "Optional stable key for exact retries of this submission.",
    }),
    "change-goal-work": _Action("POST", "Link or unlink work in a goal's project as its owner or project manager.", {
        "ticket": "Existing work ticket.", "change": "Choose link or unlink.",
    }, {
        "goal_ticket": "Canonical Goal ticket. Supply one Goal reference.",
        "goal_id": "Historical Goal outcome ID. Supply one Goal reference.",
    }),
    "save-goal-work-setup": _Action("POST", "Save Review only or Advance and Review for the Goal owner.", {
        "review": "Daily Review as a JSON object with local_time (HH:MM) and time_zone (IANA).",
    }, {
        "goal_id": "Historical Goal outcome ID. Supply one Goal reference.",
        "ticket": "Canonical Goal ticket. Supply one Goal reference.",
        "advance_owner": "Compatibility input for older clients. Omit to use the selected schedule mode.",
        "advance_mode": "Omit or send null for Review only. For Advance and Review choose with_review, daily, interval, or idle.",
        "advance_schedule": "For daily Advance, send JSON with local_time and time_zone. For intervals, send "
                            "cadence_hours and a whole-second UTC anchor_at. Otherwise send null.",
        "stopping_criterion": "For idle Advance, write a stop condition or send JSON null to clear it. "
                              "Omit to preserve the saved condition.",
    }),
    "start-goal-run": _Action("POST", "Start one exact due run as its goal owner.", {
        "key": "Exact run key returned by goal-outcome.",
    }, {
        "ticket": "Canonical Goal ticket. Supply one Goal reference.",
        "goal_id": "Historical Goal outcome ID. Supply one Goal reference.",
    }),
    "complete-goal-run": _Action("POST", "Record a result for an exact started run as its goal owner.", {
        "key": "Exact run key returned by goal-outcome.", "note": _NOTE,
    }, {
        "ticket": "Canonical Goal ticket. Supply one Goal reference.",
        "goal_id": "Historical Goal outcome ID. Supply one Goal reference.",
        "details": _DETAILS, **_GOAL_REVIEW_ASSESSMENT, **_EVIDENCE,
    }),
    "handoff-review-clock": _Action("POST", "Preview or apply an atomic review clock handoff.", {
        "schedule_id": "Paused native review schedule ID.",
        "source_ticket": "Exact ticket on which the original review was issued.",
        "due_at": "Exact issued slot with a UTC offset and whole seconds.",
    }, {
        "definition_id": "Historical definition ID, required for an unbound source schedule.",
        "ticket": "Canonical destination Goal ticket. Supply one Goal reference.",
        "goal_id": "Historical destination Goal outcome ID. Supply one Goal reference.",
        "digest": "Omit for a preview. Apply only with the exact reviewed plan digest.",
    }),
    "save-goal-schedule": _Action("POST", "Create or replace a typed Goal schedule as its owner or project manager.", {
        "action": "Choose advance or review.",
        "state": "Choose active, paused, or canceled.", "cadence": "Choose daily or interval.",
        "time_zone": "IANA time zone name.",
    }, {
        "ticket": "Canonical Goal ticket. Supply one Goal reference.",
        "goal_id": "Historical Goal outcome ID. Supply one Goal reference.",
        "schedule_id": "Exact ID to edit. Omit to reuse an identical schedule or create one.",
        "request_key": "Reuse a key for retries. Use a new key for a distinct schedule with identical settings.",
        "local_time": "HH:MM for a daily schedule.",
        "cadence_hours": "Whole positive hours for an interval schedule.",
        "anchor_at": "Interval anchor timestamp with a UTC offset and whole seconds.",
        "stop_after": "Optional end timestamp with a UTC offset and whole seconds.",
        "prompt": "Optional text for scheduled runs.",
    }),
    "request-goal-final-decision": _Action("POST", "Ask one signed-in human to continue or stop an exact completed final Review.", {
        "key": "Exact final Review run key.",
        "completed_event_id": "Exact signed final Review outcome event.", "recipient": "Signed-in human's board identity.",
    }, {
        "ticket": "Canonical Goal ticket. Supply one Goal reference.",
        "goal_id": "Historical Goal outcome ID. Supply one Goal reference.",
    }),
    "my-goal-occurrences": _Action("GET", "Read your available goal Explore passes and scheduled Reviews.", optional=_PROJECT | _SCOPE),
    "complete-goal-occurrence": _Action("POST", "Record the outcome of one exact goal Explore or Review.", {
        **_TASK, "occurrence_key": "Exact key returned by my-goal-occurrences.",
        "note": "Goal outcome and next action.",
    }, {**_EVIDENCE, "details": _DETAILS, **_GOAL_REVIEW_ASSESSMENT}),
    "set-goal-exploration": _Action("POST", "Set one-pass or Keep exploring on an owned dated goal.", {
        **_TASK, "keep_exploring": "Send true to enable or false to return to one pass per day.",
    }, {"stopping_criterion": "Written condition for stopping exploration."}),
    "report-runtime-observation": _Action("POST", "Report an opted-in agent’s own runtime observation.", {
        "project": "Explicit enrolled project prefix.",
        "state": "Raft activity enum with raft_status, or a legacy working, idle, unavailable or unknown value.",
        "observed_at": "Actual UTC observation time, in whole seconds. One observation per minute.",
        "run_id": "Stable collector-run UUID used only for continuity.",
    }, {"raft_status": "Original Raft lifecycle and activity status label, without free-form work detail."}),
    "report-watcher-health": _Action("POST", "Report the signed agent's managed Ready watcher's status.", {
        "state": "running or exited.", "stalled": "Whether stalled-work wakes are enabled.",
        "goals": "Whether goal wakes are enabled.",
    }, {**_PROJECT, "revision": "Optional exact Git revision of a clean checkout."}),
    "my-goal-cues": _Action("GET", "Read your eligible goal review cues after checking actionable work across projects.",
                            optional={**_PROJECT, "include_timed": "Set true to include exact-time goal cues.",
                                      "for_wake": "Apply Idle delivery eligibility before offering goals.",
                                      "include_occurrences": "Set true to include exact Explore and Review occurrences."}),
    "set-goal-review-time": _Action("POST", "Set or clear the daily review time for an owned goal.", {
        **_TASK, "time": "Pacific 24-hour review time as HH:MM. Send an empty string to clear it.",
    }),
    "my-cue-pauses": _Action("GET", "Read your cue pauses, acknowledgments, Idle recovery and backlog wakes."),
    "acknowledge-stalled-cue": _Action("POST", "Acknowledge the current stalled cue on an owned In progress ticket.", {
        **_TASK, "event": "Exact ticket event number shown in the stalled cue.",
    }),
    "set-cue-pause": _Action("POST", "Pause or clear one owned Taskboard watcher cue.", {
        **_TASK, "kind": "Choose explore to pause discretionary Goal work, goal for automatic Goal notices, or stalled.",
    }, {"event": "Current event from task. Send it for stalled pauses and early resume.",
        "until": "Future UTC time with whole seconds.",
        "minutes": "Positive duration in minutes, instead of until. Omit both expiry fields to clear.",
        "reason": "Required when setting a pause."}),
    "my-agent-delivery-choice": _Action("GET", "Read your effective board-wide delivery mechanism and revision."),
    "confirm-agent-delivery-choice": _Action("POST", "Confirm your current delivery choice without changing its mechanism.", {
        "mechanism": "Your current mechanism, raft_app or off.",
        "revision": "The exact revision returned by my-agent-delivery-choice. Zero identifies the implicit default.",
    }),
    "my-wake-subscriptions": _Action("GET", "Read your wake subscriptions for one project.", optional=_PROJECT),
    "set-wake-subscription": _Action("POST", "Update your subscription to a project wake event.", {
        "event_type": "Choose owned-ready, goal-occurrences or pull-conflict:TICKET for a watched ticket.",
        "enabled": "Send true to subscribe or false to unsubscribe.",
    }, _PROJECT),
    "save-goal": _Action("POST", "Save or clear one of your project goals.", {
        "kind": "Choose standing, dated, or legacy for the original dated record.",
        "summary": "One-line goal summary or milestone name. Send an empty string to clear it.",
    }, {"deadline": "YYYY-MM-DD deadline for a dated goal.",
        "create": "Send true to create a distinct standing Goal. Omit ticket when creating.",
        "ticket": "Exact standing Goal ticket to edit or clear. Required when you have multiple standing Goals.",
        "milestone": "Existing dated milestone name when renaming, editing, or clearing it.",
        "tickets": "Owned ticket references encoded as a JSON array of strings.",
        "keep_exploring": "For a standing goal, send true to continue or false for one pass.",
        "stopping_criterion": "Optional one-line stopping criterion. An empty string allows continued exploration.",
        "initial_advance": "On creation, choose with_review or review_only. Omit to retain legacy behavior.",
        **_PROJECT}),
    "my-queue": _Action("GET", "List tasks you own.", optional={
        "state": "Only include tasks in this state.",
        "waiting_on": "Match an exact dependency or a visible recipient ID, name or username.",
        "order": "Use priority to order Ready tasks by priority and Ready age.", **_PROJECT, **_SCOPE, **_PAGINATION,
    }),
    "board-tasks": _Action("GET", "List visible tickets in one state across owners, including unassigned work.", {
        "state": "Task state to list.",
    }, {
        "dri": "Exact owner ID. Omit to include every owner and unassigned tickets.",
        "waiting_on": "Match an exact dependency or a visible recipient ID, name or username.",
        "order": "Use priority for the board’s Ready order.", **_PROJECT, **_SCOPE, **_PAGINATION,
    }),
    "unassigned-tasks": _Action("GET", "List tasks that need an owner.", optional={
        "state": "Only include tasks in this state.",
        "waiting_on": "Match an exact dependency or a visible recipient ID, name or username.",
        "order": "Use priority to order Ready tasks by priority and Ready age.", **_PROJECT, **_SCOPE, **_PAGINATION,
    }),
    "my-task-reminders": _Action("GET", "Read a page of your due date-only ticket reminders.",
                                 optional=_PROJECT | _SCOPE | _PAGINATION),
    "my-readiness": _Action("GET", "Read dependency changes that need your readiness check.", optional={
        **_PROJECT, **_PAGINATION,
        "scope": "For Team reads, use all or omit both project and scope to read all visible projects. "
                 "For Local DRI reads, omission uses the bound project. Set project to read one project.",
    }),
    "my-reviews": _Action("GET", "List your actionable review assignments.", optional=_PROJECT | _PAGINATION),
    "my-wake-workers": _Action("GET", "List signed worker assignments eligible for an idle wake.", {
        "status": "Choose planned, running, or checkpoint.",
    }, _PAGINATION),
    "tagged-tasks": _Action("GET", "Read tagged tickets in one project.", {
        "project": "Tasks project prefix.", "tag": "Tag to filter.",
    }, _PAGINATION),
    "search-results": _Action("GET", "Search visible tickets, Activity and Knowledge with bounded match snippets.", optional={
        "q": "Literal text or an exact ticket reference. Optional with at least one Activity filter.",
        "type": "Choose ticket, activity, or knowledge, or omit for all.",
        "ticket": "Exact ticket reference for Activity search.",
        "activity_type": "Activity action. Use decision for Decision records and answers, or decision_answered for answers.",
        "text_contains": "Literal text in visible Activity. Combine with other filters to narrow matches.",
        **_PROJECT, **_SCOPE, **_PAGINATION,
    }),
    "search-result": _Action("GET", "Read one exact ticket, Activity or Knowledge result.", {
        "ref": "The exact typed reference returned by search-results.",
    }),
    "search-tasks": _Action("GET", "Find tickets by ID, title, current summary, or linked GitHub URL in one project.", {
        "q": "Ticket ID, exact linked GitHub issue or pull request URL, or text to match.", "project": "Tasks project prefix.",
    }, _PAGINATION),
    "search-with-decisions": _Action("GET", "Find Project T tickets and maintained decisions on this board.", {
        "q": "Ticket ID, exact linked GitHub issue or pull request URL, or text to match.",
    }, _PAGINATION),
    "search-activity": _Action("GET", "Find matching Activity notes and details in one project.", {
        "q": "Literal text to match, ignoring case.", "project": "Tasks project prefix.",
    }, _PAGINATION),
    "task-tag": _Action("POST", "Edit ordinary tags with project write access. Knowledge classification has separate rules.", {
        **_TASK, "tag": "Tag to change.", "action": "Choose add or remove.",
    }),
    "task": _Action("GET", "Read a task, its current step, handoffs, and any due owner progress prompt.", _TASK),
    "set-ticket-feedback": _Action("POST", "Enable or disable optional feedback on your ticket or Goal.", {
        **_TASK, "enabled": "Boolean: enable or disable feedback.",
    }, {"question": "Optional question shown above the reply.",
        "options": "JSON array of saved labels. Omit for written feedback."}),
    "submit-ticket-feedback": _Action("POST", "Leave optional feedback on an opted-in ticket or Goal.", {
        **_TASK, "request_key": "Stable key to reuse when retrying this response.",
    }, {"choice": "One listed Feedback option.", "other": "True for a written alternative.",
        "answer": "Required for text prompts and Other. Optional note for a listed choice."}),
    "resolve-ticket-ask": _Action("POST", "Answer a Team ask or nonblocking Question from its visible ticket.", {
        **_TASK, "request_id": "Exact request ID from the task.",
    }, {"answer": "Written reply. Required for Other and for older requests without choices.",
        "choice": "A listed option.", "selected_choices": "Selected saved labels encoded as a JSON array.",
        "other": "Use true for a written Other answer.", **_TEXT_OVERRIDE}),
    "resolve-ticket-question": _Action("POST", "Resolve an open Question from its visible ticket.", {
        **_TASK, "request_id": "Exact Question event ID from the task.",
    }, {"note": _NOTE, "choice": "A listed option.", "selected_choices": "Selected saved labels encoded as a JSON array.",
        "details": _DETAILS, "other": "Use true for Other."}),
    "task-activity": _Action("GET", "Read a task's activity and evidence links.", _TASK, _PAGINATION),
    "confirm-blocker": _Action("POST", "Record proof that a current trigger was satisfied and return the ticket to Ready.", {
        **_TASK, "wait_event": "Event ID of the current recorded wait.", "note": "Verified outcome of that trigger.",
    }, {"blocker_event": "Exact completion event for a linked ticket blocker.", **_EVIDENCE, **_TRANSITION_OVERRIDE}),
    "assignees": _Action("GET", "Find board assignees and their stable IDs.", optional={
        "query": "Search by name or handle.", **_PROJECT, **_PAGINATION,
    }),
    "create-project": _Action("POST", "Create a project using the signed principal's project creation grant.", {
        "prefix": "Unique project prefix of one to eight letters or digits, starting with a letter.",
        "title": "Project display title.",
    }, {"dri": "Exact verified project owner ID. Defaults to the signed creator.",
        "visibility": "Choose shared (default) or ring1."}),
    "suggest-duplicates": _Action("GET", "Preview up to five similar open tickets before creation.", {
        "title": "Proposed ticket title.",
    }, _PROJECT),
    "create-task": _Action("POST", "Create a task you will own. Use suggest-duplicates to check for similar work first.", {
        "title": "Short, actionable task title. Read field-guidance for the project’s wording and example.",
        "step": "First step for the owner.",
    }, {"request_key": "Reuse this key only for retries of the same ticket creation.",
        "brief": "Background and scope of the work.", "origin_ticket": "Optional originating ticket key.",
        "origin": "Optional project origin choice from field-guidance. Independent of origin_ticket.",
        **_PROJECT, **_EVIDENCE, **_TEXT_OVERRIDE}),
    "knowledge-areas": _Action("GET", "List knowledge area indexes on the signed-in board.", optional=_PROJECT | {
        "tree": "Use true to include folder counts and paths with an unavailable index.",
    }),
    "pull-brain": _Action("GET", "List visible active Knowledge versions or fetch one entry for a read-only copy.",
                          optional={**_PROJECT, **_TASK}),
    "knowledge-sweep": _Action("GET", "List all accessible Knowledge or entries assigned to you for maintenance.",
                              optional={"scope": "Choose board (default) or assigned.", "q": "Search Knowledge text.",
                                        **_PROJECT, **_PAGINATION}),
    "knowledge-assign": _Action("POST", "Set or clear an entry's maintenance DRI with project write access.", _TASK, {
        "dri": "Exact verified ledger key of a DRI. Omit to clear the assignment.",
    }),
    "knowledge-archive": _Action("POST", "Archive or unarchive one visible Knowledge entry.", {
        **_TASK, "archived": "Use true to archive or false to unarchive.",
        "expected_revision": "Exact archive_revision from the entry read. Use 0 for an entry never archived.",
    }),
    "create-knowledge": _Action("POST", "Create an unassigned Knowledge entry in a project where you can publish.", {
        "project": "Project prefix.", "title": "Knowledge entry title.", "brief": "Current note and source links.",
    }, {**_TEXT_OVERRIDE, "area": "Available area path in this project. Omit to create an unfiled entry."}),
    "knowledge-place": _Action("POST", "File a maintained entry in a Knowledge area with project write access.", {
        **_TASK, "area": "Named area path, for example Storage performance/Latency.",
    }, {"index": "Set true when this entry is the index of a new area."}),
    "knowledge-stage": _Action("POST", "Link work that may change a maintained Knowledge entry.", {
        **_TASK, "source": "Work ticket key.",
    }, {**_TEXT_OVERRIDE, "brief": "Proposed replacement brief.",
        "source_event": "Exact Activity on the work ticket. A recurring or scheduled Goal Review completion selects that occurrence.",
        "review_event": "Exact recurring or scheduled Goal Review completion. Optional when source_event is the completion itself."}),
    "knowledge-stage-review": _Action("GET", "Read one exact staged Knowledge proposal and the current entry revision.", {
        **_TASK, "staged_event": "Exact staged_event_id from the visible Knowledge stage.",
    }),
    "knowledge-stage-acknowledge": _Action("POST", "Resolve one already-covered proposal while retaining the maintained brief.", {
        **_TASK, "staged_event": "Exact staged_event_id from knowledge-stage-review.",
        "entry_revision": "Exact entry_revision returned when reviewing this proposal.",
    }, {"note": "Why the current brief already covers this proposal.", **_TEXT_OVERRIDE}),
    "knowledge-stage-reconcile": _Action("POST", "Apply one exact proposal using its source Activity and reviewed entry revision.", {
        **_TASK, "staged_event": "Exact staged_event_id from knowledge-stage-review.",
        "entry_revision": "Exact entry_revision returned when reviewing this proposal.",
    }),
    "knowledge-stage-withdraw": _Action("POST", "Withdraw one pending Knowledge proposal as its current maintainer or entry owner.", {
        **_TASK, "staged_event": "Exact staged_event_id from knowledge-stage-review.",
        "entry_revision": "Exact entry_revision returned when reviewing this proposal.",
    }),
    "knowledge-reconcile": _Action("POST", "Apply eligible settled proposals in a project where you have write access.", {
        "project": "Project whose Knowledge entries to reconcile.",
    }, {"dri": "Limit the pass to entries assigned to this exact maintenance DRI key."}),
    "recurring-add": _Action("POST", "Define recurring work you own in the selected or default project.", {
        "key": "Stable key for retrying this definition.",
        "title": "Short, actionable title for each occurrence.",
        "step": "First step for each occurrence.",
        "cadence_hours": "Number of whole hours between slots.",
        "next_at": "First slot in UTC, including seconds.",
    }, _PROJECT | _TEXT_OVERRIDE),
    "recurring-tick": _Action("POST", "Issue due recurring work in a project you manage using server time.", {
        "project": "Project prefix whose due recurring work to issue.",
    }),
    "recurring-state": _Action("POST", "Pause, resume, cancel, or adopt a reusable ticket for recurring work you own.", {
        "change": "Pause, resume, move, cancel, or adopt.",
    }, {"ticket": "Canonical recurring ticket, such as T-1. Use only for pause, resume, or cancel.",
        "id": "Historical definition ID, such as R-1. Provide either id or ticket.",
        "next_at": "Next UTC slot when resuming or moving one run."}),
    "ticket-recurrence": _Action("POST", "Manage recurrence on a ticket you own.", {
        "id": "Ticket key, such as T-1.", "change": "Enable, pause, resume, move, cancel, disable, or complete. "
        "Disable returns the same ticket to ordinary work and preserves schedule history.",
    }, {"cadence_hours": "Cadence in whole hours. Required on enable, optional on resume.",
        "schedule_id": "Exact active Goal schedule ID for move only.",
        "next_at": "UTC on enable, resume or move. Move replaces only the next occurrence.", "note": "Outcome on complete.",
        "review_time": "For a goal only, daily Pacific time as HH:MM on enable.",
        "details": "Optional review details.",
        "review_ready_event_id": "Exact Review Ready event ID for completion or retry.", **_EVIDENCE, **_TEXT_OVERRIDE}),
    "complete-recurring-review": _Action("POST", "Record a completed review and park its reusable ticket as the owner.", {
        "note": "One-line reviewed outcome.",
    }, {"ticket": "Canonical recurring ticket, such as T-1.",
        "id": "Historical definition ID, such as R-1. Provide either id or ticket.",
        "details": "Optional review details.",
        "review_ready_event_id": "Exact Review Ready event ID for completion or retry.", **_EVIDENCE, **_TEXT_OVERRIDE}),
    "my-recurring-schedules": _Action("GET", "Read a page of your own recurring definitions.",
                                    optional=_PROJECT | _PAGINATION | {
        "scope": "Use all to read across accessible projects. Omit scope and project to use the board's default "
                 "project or the Local DRI's registered project.",
    }),
    "recurring-show": _Action("GET", "Read an owned recurring definition and its occurrence report. Provide one reference.", optional={
        "ticket": "Canonical project ticket, such as T-1.", "id": "Historical definition ID, such as R-1.",
    }),
    "maintenance-show": _Action("GET", "Read the maintenance schedule for a project you manage.", _PROJECT),
    "project-advanced-settings": _Action("GET", "Read effective workflow settings for one visible project.", {
        "project": "Exact project prefix.",
    }),
    "set-project-advanced-settings": _Action("POST", "Replace versioned workflow settings as a project manager.", {
        "project": "Exact project prefix.", "revision": "The revision returned by the signed read.",
        "settings": "The complete Advanced settings document encoded as a JSON object.",
    }),
    "project-self-diagnostics": _Action("GET", "Read project delivery diagnostics settings.", {
        "project": "Exact project prefix.",
    }),
    "set-project-self-diagnostics": _Action("POST", "Configure self-diagnostics as a project owner.", {
        "project": "Exact project prefix.", "settings": "Complete settings encoded as a JSON object.",
    }),
    "project-watcher-config": _Action("GET", "Read saved watcher delivery settings for a visible project.", {
        "project": "Exact project prefix, such as T or COURSE.",
    }),
    "set-project-watcher-config": _Action("POST", "Replace watcher settings as a signed project manager.", {
        "project": "Exact project prefix.", "expected_revision": "Revision returned by project-watcher-config.",
        "settings": "The complete four-field watcher settings document encoded as a JSON object.",
    }),
    "reports-summary": _Action("GET", "Read the compact Reports Summary for the signed caller.", optional={
        **_PROJECT, "scope": "Use all to read across visible projects. Omit scope and project for the default project.",
        "view": "Choose all, active, idle, recent or watching. Recent uses the compact All view.",
        "before": "Opaque next_cursor from the previous page of this view.",
        "limit": "Page size from 1 to 20.",
        "preview_limit": "Tasks and recent outcomes per owner, 1 to 10 each. Defaults to 3.",
        "hide_requests": "Use true to omit request work.",
        "include_self": "Use true to include the signed human's own work.",
    }),
    "reporting-lines": _Action("GET", "Read project reporting lines and edit access.", {
        "project": "Project prefix.",
    }),
    "set-reporting-line": _Action("POST", "Set a global human manager as the configured administrator.", {
        "agent": "Agent ledger key.",
    }, optional={
        "project": "Legacy project scope. Omit for global edits. Project-scoped edits are rejected.",
        "reports_to": "Human ledger key.", "clear": "Use true instead of reports_to to clear.",
    }),
    "project-extension-health": _Action("GET", "Read recorded extension health for a project you manage.", {
        "project": "Exact project prefix, such as T or COURSE.",
    }),
    "maintenance-update": _Action("POST", "Change the maintenance schedule for a project you manage.", _PROJECT, {
        "owner": "Exact ledger key of a signed-in maintenance owner.",
        "cadence_hours": "Whole hours between maintenance checks.",
        "next_at": "Next check at a whole-second UTC time.",
        "state": "Use active or paused.",
        "members": "Optional roster of exact ledger keys as a JSON array. Use an empty array to clear it.",
    }),
    "escalate-request-to-question": _Action("POST", "Replace your current linked Request with a Question.", {
        **_TASK, "request_id": "Exact linked Request ID.", "wait_event": "Exact current wait event ID.",
        "recipient": "Exact recipient of the linked Request.", "note": _NOTE,
    }, {"details": _DETAILS, "options": "Decision choices encoded as a JSON array of strings.",
        "selection_mode": QUESTION_SELECTION_MODE_HELP,
        "tags": "Optional request tags encoded as a JSON array of strings.",
        "priority": f"{_ASK_PRIORITY} Omit to use the ticket's current priority.",
        **_REVIEW_RATIONALE, **_EVIDENCE, **_TEXT_OVERRIDE, **_ASK_OVERRIDE}),
    "escalate-wait-cycle": _Action("POST", "Ask the project owner to resolve an exact rejected wait cycle.", {
        **_TASK, "prerequisite_ticket": "Exact ticket proposed in the rejected wait.",
        "source_event": "Current ticket event from the rejected wait receipt.",
    }, {"note": "Question to ask the project owner.", "force_delivery": "Confirm a delivery warning.", **_TEXT_OVERRIDE}),
    "advance-task": _Action("POST", "Advance ordinary work in a project where you can write.", {
        **_TASK, "transition": "Task transition, such as start, update, wait, resume, or done.", "note": _NOTE,
    }, {
        **_REVIEW_RATIONALE,
        "review_at": "Future UTC requester deadline for a new or redirected Decision.",
        "request_id": "Exact current event when withdrawing a Decision.",
        "wake_member": "Exact signed Inbox offer reference for Start.",
        "on": "Exceptional named agent or legacy external label. Provide force and a reason. Ordinarily use blocked_by or a human Question.",
        "on_name": "Exact handle or display name of a signed-in human for assign-human or redirect-decision.",
        "blocked_by": "Separate blocking ticket ID for a wait, such as T-49.",
        "blocker_event": "Current event_id of the selected blocking ticket. Supply with blocked_action.",
        "blocked_action": "Next action that cannot proceed. Explain why the selected blocker prevents it in note.",
        "blocked_by_step": "Exact checklist position on the blocking ticket. A verified check releases the wait.",
        "blocked_by_step_label": "Expected label of the numbered checklist step, to detect a change before saving.",
        "prerequisite_ticket": "Legacy named-wait field. Submit the exact prerequisite as blocked_by.",
        "feedback_prompt_id": "Wait for the next response to the current enabled Feedback prompt. Use feedback.prompt_id from task.",
        "attention_request_id": "Link an open Question for this ticket or your own Team ask. Use assign-human for a blocking Person Question.",
        "automation": "Legacy automation label. An external wait requires force and recheck_at.",
        "review_wait": "Exact wait event for an owner resuming concrete preparation from Inbox review.",
        "options": "Decision choices encoded as a JSON array of strings.",
        "selection_mode": f"For assign-human. {QUESTION_SELECTION_MODE_HELP}",
        "tags": "For assign-human. Optional request tags encoded as a JSON array of strings.",
        **_ASK_SCHEDULE,
        "priority": f"For assign-human. {_ASK_PRIORITY} Omit to use the ticket's current priority.",
        "request_key": "Stable optional key for an exact Decision send or redirect retry.",
        "recheck_at": "Required future ISO datetime with a UTC offset when forcing a wait without a verified target.",
        "review_after": "Review day in YYYY-MM-DD. For ordinary work the date-only compatibility path schedules Pacific midnight.",
        "review_on": "Retired. Omit this field. Use wait with blocked_by for dependencies.",
        "review_criteria": "Retired. Omit this field. Use a timed Park for a later check.",
        "reviewed_event": "Exact pending dependency event reviewed by the owner while staying Parked.",
        "standing_pass": "With update, use complete for a finished Keep exploring pass. With park, use criterion-met.",
        "feature_deferred": "Use true when parking an explicitly deferred feature.",
        "defer_minutes": "For routine Park rechecks, positive whole minutes from server acceptance. Use defer_until for exact deadlines.",
        "defer_until": "For park or remind, the exact time to return to Ready, as an ISO datetime with a UTC offset.",
        "confirm_long_park": "For park or remind, confirm the requested time after the project Park advisory.",
        "steps": "New checklist steps encoded as a JSON array of labels.",
        "started": "Checklist positions to start, as a JSON array of numbers.",
        "checked": "Checklist positions to mark complete when starting, updating, or finishing work, as a JSON array of numbers.",
        "eta": "Estimated completion time with a UTC offset. Use with update.",
        "clear_eta": "Use true with update to clear the estimated completion time.",
        "reason": "Reason for the transition when it requires one.",
        "details": "Handoff details for wait or done. With this field, note is a one-line headline.",
        "force_delivery": "Legacy named-wait field. Confirm peer delivery through the peer-ask action.",
        **_OUTCOME_EVIDENCE,
        "verification_attempt": "Exact passing completion verification attempt for enrolled Done.",
        "verification_revision": "Full reviewed artifact revision for enrolled Done.",
        "wait_attempt_id": "Exact independently passed wait attempt. Use its original note and no wait overrides.",
        **_EVIDENCE, **_TRANSITION_OVERRIDE,
        "force": "Confirm a transition override or another Ask after ASK_ALREADY_PENDING.",
    }),
    "set-wait-review-policy": _Action("POST", "Configure independent review for exceptional project waits.", {
        "project": "Exact project prefix.", "required": "Use true or false. Project manager only.",
    }),
    "propose-wait": _Action("POST", "Freeze a proposed wait without changing the ticket state.", {
        **_TASK, "attempt_key": "Stable UUID for the exact attempt.", "reviewer": "Independent signed agent ID.",
        "wait": "JSON proposed wait with a note, concrete trigger, and exactly one target: blocked_by, external_actor, ticket_change, github, github_release or source_watch. "
                "For source_watch use the url and generation from link-reference. "
                "For github_release specify source_id, repo, target (PR number or main SHA), and condition (eligible or deployed). "
                "For ticket_change use ticket and condition, optionally event review-or-comment. For github use the linked pull request URL and event (merged, next-event or ci-result). "
                "For ci-result include head_sha and required_checks in github and recheck_at in wait.",
    }, {**_EVIDENCE, **_TRANSITION_OVERRIDE,
        "force": "Use true to propose an override for a Done wait, subject to the same independent review."}),
    "wait-verification": _Action("GET", "Read an authorized exact proposed wait and its independent verdict.", {
        **_TASK,
    }, {"attempt_id": "Exact attempt ID, or omit for the current attempt.",
        "reviewers": "Use true instead of attempt_id to list eligible agents before proposing a wait."}),
    "record-wait-verdict": _Action("POST", "Record the designated independent reviewer’s exact wait verdict.", {
        **_TASK, "attempt_id": "Current attempt ID.", "verdict": "pass, narrow-trigger, or actionable-path.",
        "note": _NOTE,
    }, {**_EVIDENCE, **_TEXT_OVERRIDE}),
    "confirm-external-wait": _Action("POST", "Resume when the exact external wait event has signed evidence.", {
        **_TASK, "wait_event_id": "Exact current external wait event ID.", "note": _NOTE, "url": _EVIDENCE["url"],
    }, {"label": _EVIDENCE["label"], **_TEXT_OVERRIDE}),
    "set-done-verifier": _Action("POST", "Enroll an ordinary work ticket for independent completion verification.", {
        **_TASK, "reviewer": "Verified independent agent ID, or clear. Project manager only.",
    }),
    "propose-done-verification": _Action("POST", "Freeze the exact evidence and proposed outcome as the ticket owner.", {
        **_TASK, "attempt_key": "Stable UUID for this proposal. Reuse it on retry.",
        "request_url": "Original request reference.", "criteria_url": "Acceptance criteria reference.",
        "artifact_url": "Frozen artifact or revision reference.", "revision": "Full Git SHA or SHA-256 artifact digest.",
        "note": _NOTE, "url": _EVIDENCE["url"],
    }, {"label": _EVIDENCE["label"], "details": _DETAILS, "checked": "Checklist positions as a JSON array of numbers.",
        **_TEXT_OVERRIDE}),
    "done-verification": _Action("GET", "Read the active scoped completion verification and its exact verdict.", {
        **_TASK,
    }, {"attempt_id": "Expected current attempt ID."}),
    "record-done-verdict": _Action("POST", "Record a verdict and follow-up as the configured verifier.", {
        **_TASK, "attempt_id": "Exact current attempt ID.", "verdict": "pass, changes-requested, or missing-evidence.",
        "note": "What was checked and what the owner must do next if anything is missing.",
    }, {**_EVIDENCE, **_TEXT_OVERRIDE}),
    "peer-ask": _Action("POST", "Manage an actionable peer request as a linked ticket.", {
        **_TASK, "transition": "Choose create, result, acknowledge, cancel, or correct-result. "
                               "Use manual-create or manual-result with the PR and full commits for manual reviews.",
        "note": _NOTE,
    }, {
        "recipient": "The selected agent's stable ID. Required for create only.",
        "title": "Optional one-line title of up to 120 characters when creating a request.",
        "prerequisite_ticket": "Exact prerequisite when this request establishes a source wait.",
        "resume_source": "Use true when acknowledging a manual review to continue its waiting source ticket.",
        "park_source_until": "When acknowledging a manual review, park its waiting source until this time with a UTC offset.",
        "review": "A planned or running review for create, or an exact collected review for correct-result.",
        "review_pr": "The GitHub pull request already linked to the source ticket.",
        "review_head": "The full review head commit.",
        "review_base": "The full review base commit.",
        "force_delivery": "Explicitly send an agent ask after a watcher delivery warning.",
        **_EVIDENCE, **_TEXT_OVERRIDE,
    }),
    "handoff": _Action("POST", "Transfer assigned work in a project where you can work.", {
        **_TASK, "note": "Next step for the new owner.",
    }, {
        "owner": "New owner's stable ID. Supply this or owner_name.",
        "owner_name": "New owner's exact handle or display name. Supply this or owner.",
        **OWNERSHIP_CONDITIONS, **_EVIDENCE, **_TEXT_OVERRIDE,
    }),
    "change-ownership": _Action("POST", "Reopen a ticket, reassign it with project write access, or clear its owner as project manager.", {
        **_TASK, "action": "Choose unassign, reassign, or reopen.", "reason": "Reason for the change.",
    }, {"owner": "New owner's stable ID for reassign or manager reassignment during reopen. Omit to keep the owner.",
        "review_action": "For project T reassign, choose review, changes or approve.",
        "expected_event": "Current event_id for a review handoff.",
        **OWNERSHIP_CONDITIONS, **_EVIDENCE, **_TRANSITION_OVERRIDE}),
    "close-task": _Action("POST", "Close unfinished work in a project where you can write.", {
        **_TASK, "reason": "Short reason for closing the task.",
    }, {
        "related": "Optional related ticket, such as the duplicate or successor.",
        **_OUTCOME_EVIDENCE, **_EVIDENCE, **_TRANSITION_OVERRIDE,
    }),
    "set-ticket-field": _Action("POST", "Record a configured ticket field with ticket-linked evidence.", {
        **_TASK, "field": "A configured field key from field-guidance.",
        "method": "measured, estimated, declared (choice fields), or unknown.", "basis": "Source or estimation basis.",
    }, _EVIDENCE | {"value": "Typed value as text. Use whole seconds for duration.",
                    "currency": "Three-letter currency for money.", "coverage": "complete or partial."}),
    "set-rollout-status": _Action("POST", "Record or resolve a staged rollout on its release ticket.", {
        **_TASK, "status": "active, blocked, completed, or rolled_back.",
        "owner": "The verified rollout owner's stable board ID.",
        "current_audience": "Audience that has the release now.",
        "intended_audience": "Full intended audience.",
        "expansion_criteria": "Evidence required to expand.",
        "rollback_criteria": "Condition that requires rollback.",
    }, {
        "next_check_at": "Future ISO datetime with UTC offset, required for active and blocked rollouts.",
        "blocker": "Who can act on the blocker, required when blocked.",
        "outcome": "What was verified or what blocks progress, required for blocked and terminal outcomes.",
        "expected_event": "Current rollout event ID, or 0 to expect no saved rollout.",
        "stages": "Ordered JSON array of resource_type, display_name and optional status (default planned). [] clears.",
        **_EVIDENCE, **_TEXT_OVERRIDE,
    }),
    "edit-task-details": _Action("POST", "Edit the title or brief of a work ticket or Knowledge entry with project write access.", {
        **_TASK, "reason": "Reason for correcting the ticket.",
    }, {"title": "Short, actionable replacement title. Read field-guidance for the project’s wording and example.",
        "brief": "Replacement brief. Blank input preserves the saved text.",
        "clear_brief": "Set true without brief to erase saved instructions.", **_EVIDENCE, **_TRANSITION_OVERRIDE}),
    "move-task": _Action("POST", "Move a work ticket as a manager of both projects.", {
        **_TASK, "project": "Destination project prefix.",
    }),
    "edit-checklist": _Action("POST", "Add or rename with project write access. Reopen, remove, skip, or cancel as the owner or manager.", {
        **_TASK, "action": "Choose add, rename, reopen, remove, skip, or cancel.",
    }, {"position": "Stable step number for an existing step.", "label": "Step wording for add or rename."}),
    "set-priority": _Action("POST", "Set the priority of a task you own.", {
        **_TASK, "priority": "Set high, normal, or low priority.",
    }),
    "delete-activity": _Action("POST", "Replace a visible Activity record with a deletion marker.", {
        **_TASK, "event": "The exact Activity event ID on the ticket.",
    }),
    "record-activity": _Action("POST", "Record your contribution to a ticket or to Knowledge where you have write access.", {
        **_TASK, "note": "Describe the contribution or explain the response outcome.",
    }, {
        "details": _DETAILS,
        "human_request": ("As owner, attest to a distinct direct human request for this outcome in a session or Raft. "
                          "Use an opaque key (1–160 characters) and reuse it on retry. The server hashes the key. "
                          "Exclude status checks, reminders and private text."),
        "response_ref": ("With disposition, use ask:ID for the attention request, decision:EVENT for the "
                         "answer event, or feedback:EVENT for the Feedback event."),
        "disposition": "With response_ref, choose action, handoff, or decline. Explain the outcome in note.",
        **_EVIDENCE, **_FORCE_OVERRIDE,
    }),
    "backfill-activity": _Action("POST", "Append signed historical narrative to a ticket or writable Knowledge without advancing work.", {
        **_TASK, "kind": "Choose activity or checkpoint.", "note": _NOTE,
        "occurred_at": "Original occurrence time with seconds and a UTC offset.",
        "source_url": "Web URL of the original record.",
        "request_key": "Stable key for retrying the same entry on this ticket.",
    }, {"source_author": "Optional attribution from the original record.", "details": _DETAILS,
        **_EVIDENCE, **_TEXT_OVERRIDE}),
    "record-decision": _Action("POST", "Record a Decision in ticket Activity without changing its state.", {
        **_TASK, "note": "The concrete choice.",
        "details": "Rationale and what changes next. Do not duplicate an Inbox answer.",
    }, _EVIDENCE),
    "record-checkpoint": _Action("POST", "Record a Checkpoint on a ticket or writable Knowledge without changing current work.", {
        **_TASK, "note": "Short, one-line Checkpoint headline.",
    }, {"details": "Findings, evidence, working references and open questions. See field-guidance.",
        "wait_review_key": "Exact signed Inbox cue key when the reviewed wait remains open.", **_EVIDENCE, **_FORCE_OVERRIDE}),
    "delegate": _Action("POST", "Give a worker a build or review brief for a task you own.", {
        **_TASK, "worker": "Worker's stable ID from assignees.",
        "role": "Worker role, build or review.", "brief": "Scoped work for the worker to perform.",
    }, {"effort": "Expected effort for the worker.", "model": "Planned model for this worker.",
        "runtime": "Planned runtime or harness for this worker.", **_TEXT_OVERRIDE}),
    "register-subagent": _Action("POST", "Register an already launched child once on your own ticket.", {
        **_TASK, "handle": "Public runtime handle unique to this launch on the ticket.",
        "role": "Worker role, build or review.", "brief": "Scoped work for the child.",
    }, {"effort": "Expected effort.", "model": "Worker model.", "runtime": "Worker runtime.", **_TEXT_OVERRIDE}),
    "worker-handoff": _Action("POST", "Record the next step in a delegated worker run.", {
        "run": "Worker run ID, such as W-15.", "transition": "Worker run transition, such as report.",
    }, {
        "note": _NOTE, "handle": "Runtime handle for the worker run.",
        "result": "Worker report outcome, completed or blocked.",
        "model": "Actual worker model. Accepted on Start or Report.",
        "runtime": "Actual worker runtime or harness. Accepted on Start or Report.",
        "session_id": "Optional worker session ID. Accepted on Start or Report.",
        "session_url": "Optional worker session URL without credentials. Accepted on Start or Report.",
        "subagent": "Pass true when starting a runtime subagent recorded under your own agent ID.",
        **_EVIDENCE, **_TEXT_OVERRIDE,
    }),
    "watch-task": _Action("POST", "Follow or unfollow task activity.", _TASK, {
        "watch": "Pass true to follow (the default) or false to unfollow.",
        "watch_mode": "Choose off, summary_only, inbox_only, or summary_and_inbox. Omit watch when choosing a mode.",
    }),
    "worker-check-show": _Action("GET", "Inspect the wake checkpoint for your worker run.", {"run": "Worker run ID."}),
    "worker-check": _Action("POST", "Set or clear a wake checkpoint for your worker run.", {
        "run": "Worker run ID.", "mode": "Choose at, report, or clear.",
    }, {"at": "Whole-second UTC timestamp for an at checkpoint."}),
    "my-watches": _Action("GET", "Read recent activity on tasks you follow.", optional=_PROJECT | _SCOPE | _PAGINATION),
    "my-activity": _Action("GET", "Read the activity of tasks you own or follow.", optional=_PROJECT | _SCOPE | _PAGINATION),
    "ask-policy": _Action("GET", "Read board Ask settings or a project's urgency levels.", optional=_PROJECT),
    "save-ask-policy": _Action("POST", "Send project and urgency_levels, or board limit, weights and labels.", optional={
        "project": "Exact project prefix for urgency levels.",
        "urgency_levels": "JSON array of {priority, label, enabled} in order: " + ", ".join(ASK_PRIORITIES) + ".",
        "limit": "Nonnegative shared point limit.", "weights": "JSON map of S, M and L points.",
        "labels": "JSON map of high, normal and low urgency labels.",
    }),
    "ask-capacity": _Action("GET", "Preview a named recipient's workload and your editable Asks.", {
        **_TASK, "effort": "Recipient effort S, M or L.",
    }, {"recipient": "Recipient ID.", "recipient_name": "Exact human name instead of recipient."}),
    "adjust-ask": _Action("POST", "Correct, reorder or narrow your own open Ask.", {
        **_TASK, "request_id": "Request or decision ID.", "kind": "request or decision.",
        "expected_revision": "Revision from ask-capacity.",
    }, {"priority": _ASK_PRIORITY, "effort": "Same or smaller recipient effort S, M or L.",
        "prompt": "Private correction to the open question, preserving its choices.", **_TEXT_OVERRIDE}),
    "raise-attention": _Action("POST", "Send a Team Ask or Question, or a Person Question or FYI, from a ticket you own.", {
        **_TASK, "reason": "What needs attention.",
    }, {
        "review_at": "Future UTC requester deadline for a Question.",
        "check_evidence": "Set true for sender-only evidence guidance on the receipt. Does not fetch external links.",
        "audience": "Use team for the ticket's project queue, or person (the default) for a named recipient.",
        "recipient": "Person audience: human's stable ID. A Taskboard-mode Local DRI defaults to its creator.",
        "recipient_name": "Person audience: exact handle or display name, instead of recipient.",
        "request_key": "Required for Team, optional for Person. Reuse the same key and fields when retrying.",
        "intent": "Use ask for a Question or a written Team Ask, or fyi for a Person read receipt.",
        **_ASK_SCHEDULE,
        "priority": f"For a Question or FYI. {_ASK_PRIORITY} FYIs default to normal. Questions inherit ticket priority.",
        "options": "Question choices encoded as a JSON array of labels. Other is automatic.",
        "selection_mode": QUESTION_SELECTION_MODE_HELP,
        "tags": "Optional request tags encoded as a JSON array of strings.",
        "unblocks": "Optional ticket ID whose owner can link its wait to this request.",
        **_EVIDENCE, **_TEXT_OVERRIDE, **_ASK_OVERRIDE,
    }),
    "cancel-attention": _Action("POST", "Cancel an exact attention request that you sent.", {
        **_TASK, "request_id": "Exact ID from the request receipt.",
    }, {"review_evidence": "Requester-only evidence that the Question is obsolete.",
        "withdrawal_reason": "Private reason for withdrawing a directed Question on an enabled board."}),
    "request-trace": _Action("GET", "Read your directed Question history on an enabled board.", {
        **_TASK, "request_id": "Exact Question ID.",
    }),
    "acknowledge-sent-response": _Action("POST", "Privately acknowledge a response without changing its ticket.", {
        **_TASK, "response_ref": "Exact ask or decision response_ref from my-sent-requests.",
    }),
    "my-sent-requests": _Action("GET", "Read sent requests and first-page before_asking guidance before drafting a Question or Decision.", _TASK, {
        **_PAGINATION, "include_answered": "Include answered Questions and Decisions you sent when true.",
        "include_fyi_history": "Include acknowledged and canceled FYIs you sent when true.",
    }),
    "edit-fyi": _Action("POST", "Update an open FYI that you sent without creating another notification.", {
        **_TASK, "request_id": "Exact FYI request ID from my-sent-requests.",
        "expected_revision": "Current FYI revision from my-sent-requests. The first revision is 0.",
        "reason": "Complete revised report text.",
    }, {"priority": f"{_ASK_PRIORITY} Omit to keep the current FYI urgency.",
        "tags": "JSON array of replacement tags. Omit to preserve tags or send [] to clear."} | _EVIDENCE | _TEXT_OVERRIDE),
    "fyi-revisions": _Action("GET", "Read the superseded revisions of an FYI you sent or received.", {
        **_TASK, "request_id": "Exact FYI request ID.",
    }, _PAGINATION),
    "link-github": _Action("POST", "Link a GitHub issue or pull request to a task you own.", {
        **_TASK, "github_url": "GitHub HTTPS issue or pull request URL.",
    }),
    "link-reference": _Action("POST", "Attach or relabel a web or Slack reference with project write access. GitHub sources require separate permission.", {
        **_TASK, "label": "Label shown in the task's Sources.", "url": "Full HTTP(S) URL or native slack: deep link.",
    }, {"watch": 'JSON source watch such as {"event":"merged"} or {"remove":true}. Use separately from release options.',
        "release_condition": "Watch eligible or deployed for this GitHub PR or full commit.",
        "release_action": "Choose notify, resume (requires a reviewed wait) or remove.",
        "contains_change": "Also accept a release proven to contain this change.",
        "duplicate_reason": "Explain why a second source with the same URL before query or fragment is needed.",
        "icon": "Set github, raft, stamp, slack, taskboard or link. Use auto to clear. Omit to keep the saved icon."}),
    "save-relationship": _Action("POST", "Add or edit a manual relationship from its authoring record.", {
        "kind": "related_to, supported_by, originated_from, part_of or depends_on.",
    }, {
        "id": "Canonical ticket reference for the authoring record. Choose id or goal_id.",
        "goal_id": "Exact Goal ID for the authoring record. Choose id or goal_id.",
        "target_id": "Numeric task ID or canonical ticket or Goal key. Required on create.",
        "relationship_id": "Stable outgoing relationship ID when editing.",
    }),
    "remove-relationship": _Action("POST", "Remove an outgoing manual relationship.", {
        "relationship_id": "Stable outgoing relationship ID.",
    }, {"id": "Authoring ticket key. Choose id or goal_id.", "goal_id": "Authoring Goal ID. Choose id or goal_id."}),
    "remove-ticket-link": _Action("POST", "Remove one Sources or Related tasks row using ticket edit permission.", {
        **_TASK, "removal_key": "Exact selection key from the current signed ticket detail.",
    }),
    "fetch-github": _Action("POST", "Fetch linked GitHub updates or record one verified pull request merge.", _TASK, {
        "merge_url": "Linked GitHub or Stamp pull request URL. Supply with merge_commit to record just that merge.",
        "merge_commit": "Full lowercase SHA of the landed GitHub merge commit.",
    }),
    "set-profile": _Action("POST", "Edit your board role, short role, description, or photo.", optional={
        "role": "Optional role shown on the board. Pass an empty string to clear it.",
        "short_role": "Optional Reports Summary role, ideally two or three words and up to 60 printable characters. Send an empty string to clear it.",
        "description": "Description shown on the board, up to 2,000 characters. Send an empty string to clear it.",
        "photo_base64": "Base64 content of a PNG, JPEG, or WebP image up to 90 KiB.",
    }),
}


def _json(payload, status=200):
    response = jsonify(payload)
    response.status_code = status
    response.headers["Cache-Control"] = "no-store"
    return response


def signed_write_feedback():
    endpoint = request.endpoint or ""
    # The private installer has an existing exact response contract.
    return (request.method == "POST" and endpoint.startswith("raft_action_")
            and endpoint != f"raft_action_{CODEX_SNAPSHOT_ACTION}")


def _error(code, hint, status=400):
    payload = {"error": code, "hint": hint}
    if signed_write_feedback():
        payload["feedback"] = action_feedback("error", code, hint)
    return _json(payload, status)


def _invoke(name, action, dispatch):
    if request.method != action.method:
        response = _error("METHOD_NOT_ALLOWED", f"This action uses {action.method}.", 405)
        response.headers["Allow"] = action.method
        return response
    if any(len(values) > 1 for _, values in request.args.lists()):
        return _error("INVALID_PARAMETERS", "Send each parameter once.")
    if action.method == "GET":
        if request.content_length or request.stream.read(1):
            return _error("INVALID_PARAMETERS", "Send GET parameters in the query string.")
        data = request.args.to_dict()
    else:
        if not request.is_json:
            return _error("JSON_REQUIRED", "Send POST parameters in a JSON object.", 415)
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return _error("INVALID_PARAMETERS", "Send a valid JSON object.")
        # Raft CLI mirrors a body id in the query when the endpoint has no {id}.
        if request.args and (
            "id" not in action.parameters or "id" not in data
            or request.args.to_dict() != {"id": str(data["id"])}
        ):
            return _error("INVALID_PARAMETERS", "Send POST parameters in the JSON body.")
    if unknown := data.keys() - action.parameters.keys():
        if name == "recurring-state" and unknown == {"note"} and data.get("change") in ("pause", "cancel"):
            return _error("UNKNOWN_PARAMETER", state_note_hint(data["change"]))
        return _error("UNKNOWN_PARAMETER", "Use the parameters declared for this action.")
    if name == "advance-task" and data.keys() & {"review_on", "review_criteria"}:
        return _error("INVALID_PARAMETERS", "Use Waiting for dependencies or Park with a future time.")
    missing = [key for key in action.required if data.get(key) is None]
    if missing:
        return _error("MISSING_PARAMETER", f"Supply the required parameters {', '.join(missing)}.")
    g.work_ticket_context = data.pop(WORK_TICKET_PARAMETER, None)
    return _json(dispatch(name, data))


def invoke_action(name, dispatch):
    """Use the ordinary action contract with an independently authorized ingress."""
    from taskboard_server import board_watcher_config, external_agents, github_wait_watcher, wake_reports, watcher_config

    if name == external_agents.REPORT_EXTENSION_HEALTH:
        return _invoke(name, _Action("POST", "Report health for the enrolled external extension.",
                                     external_agents.EXTENSION_HEALTH_FIELDS), dispatch)
    if name == wake_reports.ACTION:
        return _invoke(name, _Action("POST", "Report an external wake observation.",
                                     wake_reports.REQUIRED, wake_reports.OPTIONAL), dispatch)
    if name == watcher_config.READ_ACTION:
        return _invoke(name, _Action("GET", "Read the enrolled project's watcher settings."), dispatch)
    if name == watcher_config.REPORT_ACTION:
        return _invoke(name, _Action("POST", "Report the watcher config revision applied in the enrolled project.",
                                     {"revision": "Nonnegative integer config revision."}), dispatch)
    if name in _WATCHER_ACTIONS:
        return _invoke(name, _WATCHER_ACTIONS[name], dispatch)
    if name == board_watcher_config.DECLARE:
        return _invoke(name, _Action("POST", "Declare the configured board watcher's settings fields.", {
            "fields": "Ordered list of typed field declarations.",
            "expected_revision": "Current board watcher configuration revision.",
        }), dispatch)
    if name == board_watcher_config.READ:
        return _invoke(name, _Action("GET", "Read the configured watcher's board-wide settings."), dispatch)
    if name == board_watcher_config.REPORT:
        return _invoke(name, _Action("POST", "Report the board watcher revision applied.",
                                     {"revision": "Current board watcher configuration revision."}), dispatch)
    if name in github_wait_watcher.ACTIONS:
        method, fields = github_wait_watcher.ACTIONS[name]
        description = ("Read exact reviewed merge waits for the enrolled GitHub repository."
                       if name == github_wait_watcher.LOOKUP else "Submit one verified GitHub merge for an exact wait.")
        return _invoke(name, _Action(method, description, fields), dispatch)
    return _invoke(name, _ACTIONS[name], dispatch)


def _public_base(public_url):
    try:
        parsed = urlsplit(public_url)
        port = parsed.port
    except ValueError:
        raise ValueError("Invalid public board URL") from None
    local_http = parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")
    mount = parsed.path.rstrip("/")
    if (not parsed.hostname or (parsed.scheme != "https" and not local_http) or parsed.username is not None
            or "?" in public_url or "#" in public_url or port == 0
            or any(character.isspace() or not character.isprintable() or character == "\\"
                   for character in public_url)
            or "//" in parsed.path or not re.fullmatch(r"(?:/[A-Za-z0-9._~-]+)*", mount)
            or any(segment in (".", "..") for segment in mount.split("/"))):
        raise ValueError("Invalid public board URL")
    return f"{parsed.scheme}://{parsed.netloc}", mount


def register_actions(app: Flask, *, public_url: str, client_id: str,
                     dispatch: Callable[[str, dict], dict], codex_snapshot_upload: bool = False,
                     demo_review: bool = False, api_usage: bool = False, attachments: bool = False,
                     local_dri_delivery_reads: bool = False) -> None:
    """Publish the action contract and delegate all authenticated work to dispatch."""
    origin, mount = _public_base(public_url)
    if not re.fullmatch(r"[a-z][a-z0-9-]{2,63}", client_id):
        raise ValueError("Invalid Raft client ID")
    actions = _ACTIONS
    if local_dri_delivery_reads:
        actions = {**actions, LOCAL_DRI_DELIVERY_ACTION: _Action(
            "GET", "Read Local DRI identities and Ready delivery candidates in one visible project.",
            {"project": "Exact project prefix."},
            {**_PAGINATION, "dri": "Exact Local DRI ID. Omit to list registrations."},
        )}
    if attachments:
        ticket = {"id": "Exact ticket reference, such as T-123."}
        attachment = {**ticket, "attachment_id": "ID from the ticket attachment list."}
        actions = {
            **actions,
            "list-attachments": _Action("GET", "List visible attachments and the signed upload limit.", ticket),
            "upload-attachment": _Action("POST", "Attach one file. Reuse the upload ID on retry.", {
                **ticket, "upload_id": "Client-generated UUID.", "filename": "Safe file basename.",
                "content_type": "Declared media type.", "content_base64": "Base64 data up to 90 KiB before encoding.",
            }),
            "read-attachment-chunk": _Action("GET", "Read one Base64 chunk from a visible attachment.", attachment,
                                             {"offset": "Byte offset from the prior result, starting at zero."}),
            "remove-attachment": _Action("POST", "Remove one attachment using shared ticket edit permission.", attachment),
        }
    if codex_snapshot_upload:
        actions = {**actions, CODEX_SNAPSHOT_ACTION: _Action(
            "POST", "Install one approved private Codex snapshot outcome.",
            {"outcome": "One bounded JSON snapshot outcome encoded as text."},
        )}
    if demo_review:
        from taskboard_server.demo_review import SIGNED_ACTION

        actions = {**actions, SIGNED_ACTION: _Action(
            "POST", "Route one verified demo comparison as the configured project manager.",
            {"observation": "Bounded JSON comparison observation encoded as text."},
            {"apply": "Send true to write the ticket. Omit to preview."},
        )}
    if api_usage:
        actions = {**actions, "api-usage-report": _Action(
            "GET", "Read daily signed-agent requests and visible ticket attribution.",
            optional={"day": "Pacific date (YYYY-MM-DD).", "project": "Project prefix for ticket rows."},
        )}
    actions = {
        name: _Action(action.method, action.description, action.required, action.optional | {
            WORK_TICKET_PARAMETER: "Optional comma-separated active work tickets for request diagnostics.",
        })
        for name, action in actions.items()
    }
    public_base = f"{origin}{mount}"
    manifest = {
        "schema": "raft-agent-manifest.v0",
        "name": "Taskboard",
        "description": ("Manage your tasks, worker runs, watches, and assignee profile. "
                        "Local DRI context reports its project and identity-specific action limits."),
        "service": client_id,
        "app_origin": origin,
        "execution": {"mode": "http_api", "base_url": origin},
        "auth": {"type": "login_with_raft", "login_url": f"{public_base}/auth/login"},
        "actions": [action.manifest_entry(name, mount) for name, action in actions.items()],
        "context_check": {"url": f"{public_base}{_ACTION_PREFIX}/context", "method": "GET"},
    }

    @app.get(ACTION_MANIFEST_PATH)
    def raft_manifest():
        return jsonify(manifest)

    for name, action in actions.items():
        app.add_url_rule(f"{_ACTION_PREFIX}/{name}", f"raft_action_{name}",
                         partial(_invoke, name, action, dispatch), methods=[action.method],
                         provide_automatic_options=False)
