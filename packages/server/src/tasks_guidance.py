"""Operator-configured wording for the signed agent workflow."""

import tomllib
from pathlib import Path
from textwrap import dedent

from taskboard_client.wake_text import (
    APP_DELIVERY_GUIDANCE, APP_DELIVERY_PROMPT_LIMIT, DIRECT_WORK_REASON, EXECUTION_DELEGATION, FOLLOW_THROUGH,
    REVIEW_OUTCOME, SHARED_DRI_BRIEF, SUBAGENT_REPORT,
    app_delivery_text, outcome_prompt,
)

import tasks_goals as goals
import tasks_peer_asks as peer_asks
import tasks_projects as projects


_URGENT_BLOCKER = (
    "For urgent work, keep safe independent steps moving. Name who can unblock the rest, "
    "what evidence will clear it and when to check. Save and verify that check. "
    "If the same blocker persists at the check, change approach or escalate to someone authorized "
    "to act before parking again."
)
_CONTINUE_WORK = (
    f"{FOLLOW_THROUGH} "
    "Take the next authorized step now. For a real dependency, record the owner, clearing evidence "
    "and return trigger. Continue independent work and recheck signed Inbox."
)
_ADVANCE_STEPS = {
    "update": _CONTINUE_WORK,
    "resume": _CONTINUE_WORK,
    "unpark": "Check the return condition and start the next runnable step.",
    "wait": "Check other Inbox work until the named dependency clears.",
    "assign-human": "Check other work while the decision is with the recipient.",
    "redirect-decision": "Check other work while the decision is with the recipient.",
    "park": (
        "Recheck Inbox for actionable work. If you just recorded a standing-goal pass, end exploration for this turn."
    ),
    "remind": "Check other Inbox work until the ticket returns.",
}
_WORK_STEPS = {
    "goal_review": "Start the linked goal and record one concrete review outcome on it.",
    "in_progress": _CONTINUE_WORK,
    "review": (
        f"Read the review brief and check the specified revision or evidence. {outcome_prompt(REVIEW_OUTCOME)}"
    ),
    "report": (
        "Read the saved run and verify the worker's result, evidence, and next action. "
        "Record Collect once, then check the parent ticket against its original acceptance criteria."
    ),
    "shared_ready": "Check the ticket's current step and whether you can take it.",
}
_ACTIONS = {
    "assignees": "Use the chosen assignee's stable ID when assigning work.",
    "context": "Check your owned queue or review assignments for actionable work.",
    "confirm-blocker": "Pick up the unblocked ticket from its owner's Inbox.",
    "create-knowledge": "Open the knowledge entry by its ticket ID.",
    "create-task": "Start the task and take the first authorized step, or record the prerequisite.",
    "delegate": "Give the worker the ticket link and verify that the run starts.",
    "fetch-github": "Open the task's Activity to read the imported updates.",
    "knowledge-areas": "Open an index by its ticket ID and read its current brief and linked sources.",
    "knowledge-assign": "Open the knowledge entry to verify its maintenance DRI.",
    "knowledge-sweep": "Review the linked evidence. Reconcile eligible changes by project or route them to its manager.",
    "maintenance-show": "Check the next scheduled maintenance review.",
    "maintenance-update": "Read the saved maintenance schedule before the next review.",
    "my-activity": "Open a linked ticket if its activity needs action.",
    "my-watches": "Open a linked ticket if an update needs action.",
    "raise-attention": "Check other work while the recipient handles the request.",
    "record-decision": "Verify the Decision in Activity and act on the approved scope.",
    "delete-activity": "Read the ticket Activity to verify the exact deletion marker.",
    "record-checkpoint": "Verify the Checkpoint in Activity and continue the next runnable step.",
    "recurring-add": "Check the next occurrence with recurring-show.",
    "recurring-show": "Review the next scheduled occurrence and any open tickets.",
    "recurring-state": "Check the saved recurring definition with recurring-show.",
    "save-goal": "Read the saved project goals with my-goals.",
    "search-activity": "Open the matching Activity entry and verify what applies to your work.",
    "suggest-duplicates": "Open a matching ticket or use create-task if none fits.",
    "search-tasks": "Open a matching ticket before starting duplicate work.",
    "set-profile": "Check your signed-in profile with context.",
    "tagged-tasks": "Open a matching ticket to check its current step and evidence.",
    "task-activity": "Check the latest receipt and any linked evidence.",
    "worker-handoff": "Continue the worker brief or read the run's result on the task.",
}
_WORKER_CLOSEOUT = (
    "Report the result, evidence, and next action on the exact run. "
    "On callback or restart, read the saved run before retrying. The child ticket owner records the outcome and "
    "closes the ticket when its checks pass. The lead verifies the report, records Collect, links any actual "
    "dependency, and checks the parent's acceptance before marking it Done. Follow the Taskboard skill."
)
_DEFAULTS = {
    **{f"action-{name}": message for name, message in _ACTIONS.items()},
    **{f"advance-{state}": message for state, message in _ADVANCE_STEPS.items()},
    **{f"next-{kind.replace('_', '-')}": message for kind, message in _WORK_STEPS.items()},
    "inbox": "Check your Taskboard Inbox for the next actionable item.",
    "pagination": "Use next_cursor as before to read the next page.",
    "next-selected": "Open the selected ticket and check its current step.",
    "next-empty": "Check any other project queues and assigned reviews before ending the turn.",
    "ready-review": (
        "During long tasks, check Ready work in signed Inbox and start eligible tickets within the configured "
        "pickup window. After pickup, verify the next diagnostic tick withdraws the unanswered Ask only "
        "once every affected Ready ticket has started. Keep partial groups open. "
        f"{FOLLOW_THROUGH} "
        "For urgent requests, even without a High flag, record the observable outcome for the affected user, "
        "the owner, the first action and the next evidence you will collect. "
        f"{_URGENT_BLOCKER} "
        "Wait on a prerequisite, use a Decision for a blocking choice or Park for a known return time. "
        "Verify the result and record the checked revision and evidence. You can review ordinary work yourself. "
        f"{EXECUTION_DELEGATION} {SHARED_DRI_BRIEF} {SUBAGENT_REPORT} {_WORKER_CLOSEOUT} "
        f"{DIRECT_WORK_REASON} "
        "Arrange independent review when the user asks for it or your project requires it. "
        f"Follow the saved Goal mode. {goals.KEEP_EXPLORING_CUE}"
    ),
    "standing-exploration": goals.STANDING_EXPLORATION,
    "standing-start": goals.STANDING_EXPLORATION_START,
    "peer-create": (
        "When Raft is available and the recipient still needs a notice, "
        "mention them once in Raft with the linked ticket URL and the action needed."
    ),
    "peer-result": "The requester verifies and acknowledges the result, then resumes eligible work on the source ticket.",
    "goals-existing": "After actionable work and reviews clear, check Inbox for your standing-goal next step. "
                      "Choose a daily Pacific review time for each active goal with goal-review-time.",
    "goals-missing": "Set a standing role goal without a deadline. "
                     "Choose a daily Pacific review time for each active goal with goal-review-time.",
    "queue-ready": "Open the highest-priority task you can move.",
    "queue-listed": "Review these tickets, or check your Inbox for actionable work.",
    "queue-empty": "Check reviews and use unassigned-tasks with state=ready in the same project scope.",
    "eligible-item": "Open an eligible item and check its current step.",
    "task-finished": "Read the final receipt, then check your Inbox for actionable work.",
    "task-blocked": "Check the recorded dependency or review before resuming this ticket.",
    "task-current": "Read the current step and check the owner before acting.",
    "advance-checklist": (
        "Continue the recorded step. Use shared CLI update --check for checklist progress "
        "or --eta when you can estimate completion."
    ),
    "lesson-capture": (
        "If an issue recurs, search Activity for earlier attempts. "
        "For findings and open questions, use `tasks --shared log` with `--checkpoint` and `--details`. "
        "Use `log --decision` for choices that change what comes next. "
        "Record what you learned, why you chose the next step, and what remains uncertain. Link the evidence."
    ),
    "completion": "Check your Taskboard Inbox for the next actionable item in {project}.",
}
_CLI_KEYS = frozenset({
    "completion", "context", "goals-existing", "goals-missing", "list", "list-empty", "list-unassigned-empty",
    "raft-channel", "readiness", "readiness-empty", "reviews", "reviews-empty", "search", "search-empty",
    "tagged", "tagged-empty", "watched", "watched-empty", "workers",
})
_FIELDS = {
    "title": (
        "Name the action and its subject in a short, complete phrase. Put background in the brief.",
        "Ticket heading, work lists and search results.",
        "Verify the Pi rollout on phone",
        "Inline Markdown. Links are inactive inside ticket links. No block Markdown or Mermaid.",
    ),
    "brief": (
        "Start with why this ticket exists. Then explain what is in scope and how to tell when the work is done. "
        "If the board asks for text confirmation, retry with force_text=true and force_text_reason, "
        "or CLI --force-text and --force-text-reason.",
        "Ticket detail.",
        "Reviewers need to read the results on phones. Check that the deployed review page fits at 390 px.",
        "Block Markdown, including lists, code blocks and fenced mermaid diagrams.",
    ),
    "next_step": (
        "Give the owner one concrete action they can take now. "
        "Keep the context they need and confirm the same draft if it exceeds the project's ticket writing recommendation.",
        "Current work under the title and the signed Inbox.",
        "Open the deployed review page and compare its links with the approved preview.",
        "Block Markdown and fenced mermaid diagrams in ticket details and Reports. Compact Tasks rows use inline Markdown.",
    ),
    "activity": (
        "Lead with the change or verified result. Put supporting evidence in details and links. "
        "Follow the project's ticket writing recommendation and use readable paragraphs when the evidence needs more space.",
        "Ticket Activity and the board Activity feed when all entries are shown.",
        "The phone and desktop checks passed. The release receipt is attached.",
        "Inline Markdown in headlines. Details support block Markdown and fenced mermaid diagrams.",
    ),
}


INBOX_FOLLOW_UP = "inbox-follow-up"
GOAL_ADVANCE = "goal-advance"
GOAL_REVIEW = "goal-review"
GOAL_EXPLORE = "goal-explore"
APP_DELIVERY = "app-delivery"
READY_PICKUP = "ready-pickup"
STALLED_FOLLOW_UP = "stalled-follow-up"
REVIEW_HANDOFF = "review-handoff"
WORKER_HANDOFF = "worker-handoff"
NEXT_ACTION = "next-action"
WAIT = "wait"
UNBLOCK_REVIEW = "unblock-review"
WAIT_CYCLE_ESCALATION = "wait-cycle-escalation"

_LEGACY_PROMPT_KEYS = {
    READY_PICKUP: "ready-review",
    REVIEW_HANDOFF: "next-review",
    WORKER_HANDOFF: "next-report",
    NEXT_ACTION: "next-in-progress",
}

_PROMPTS = {
    APP_DELIVERY: {"prompt": APP_DELIVERY_GUIDANCE, "max_length": APP_DELIVERY_PROMPT_LIMIT},
    READY_PICKUP: {"prompt": _DEFAULTS["ready-review"]},
    STALLED_FOLLOW_UP: {
        "prompt": (
            "Read the latest handoff and worker report. Verify the blocker still applies. "
            f"{_URGENT_BLOCKER} "
            "Resume work you own or route the next action to its owner. Set Waiting for a named prerequisite "
            "and record who can clear it and how. Park for a known revisit. Keep independent work moving. "
            "Use signed controls to acknowledge the exact cue or pause future reminders. Recheck signed Inbox."
        ),
    },
    REVIEW_HANDOFF: {"prompt": _WORK_STEPS["review"]},
    WORKER_HANDOFF: {
        "prompt": (
            f"Read the brief and checkpoint. Complete your assigned part and verify it. "
            f"{SUBAGENT_REPORT} {_WORKER_CLOSEOUT} After Collect, the lead continues the parent’s next runnable step."
        ),
    },
    NEXT_ACTION: {
        "prompt": (
            f"Check the current handoff and evidence. {_CONTINUE_WORK} {_URGENT_BLOCKER}"
        ),
    },
    WAIT: {
        "prompt": (
            "What action is blocked, and why must this particular dependency clear first? "
            "Read the current source. Name the result that will let the owner resume. "
            "For a ticket, give its current event and the blocked action. Explain the dependency in the note. "
            "Choose the exact checklist step if you can resume before Done. "
            "Reuse a linked Ask, peer request or reviewed trigger when it supplies the evidence. "
            "Keep independent work active. Use Park if only time needs to pass."
        ),
    },
    UNBLOCK_REVIEW: {
        "prompt": (
            "Name the next observable event, who can make it happen, and the evidence that will clear the wait. "
            "Name the next deliverable and keep any independent work runnable. Narrow a broad wait to the "
            "blocked part. Save a real review deadline for an authorized forced broad exception. "
            "A precise event-triggered wait can stay tied to its event. "
            "Use Done or a named checklist step for a finite prerequisite. For a standing Goal or ongoing support "
            "ticket that can stay open, use a reviewed ticket activity trigger when a specific Review, Decision, "
            "or checkpoint can unblock the work. Include evidence in the Review details. When activity brings the "
            "ticket back to Ready, read the linked event and verify the saved condition before continuing. "
            "Check what useful work can proceed now. If a prerequisite is Parked, verify that its result is needed "
            "and look for an alternative or preparation step. For a parked, broad, or exceptional external wait, "
            "ask a different agent to review the exact trigger. If the event has no known date, record the event "
            "and use the existing unblock review to look for evidence."
        ),
    },
    WAIT_CYCLE_ESCALATION: {
        "prompt": (
            "Ask the project owner which ticket should move next. "
            "Include the tickets in the wait cycle and the decision needed to unblock them."
        ),
    },
    GOAL_EXPLORE: {
        "prompt": (
            "Finish higher-priority work in signed Inbox first. Complete the offered Explore occurrence. "
            f"{goals.GOAL_OUTCOME_GUIDANCE} {outcome_prompt(goals.GOAL_OUTCOME)} {goals.KEEP_EXPLORING_CUE}"
        ),
    },
    GOAL_ADVANCE: {
        "prompt": (
            "Open the offered Goal and choose the next action that helps meet its completion check. "
            "For a recurring shortfall in an improvement Goal, choose a change within scope and measure its effect. "
            "Complete the action and verify the result. Link any remaining work to its owner and return trigger. "
            "Continue authorized work while the run permits."
        ),
    },
    GOAL_REVIEW: {
        "prompt": (
            "Check signed Taskboard Inbox and finish higher-priority tickets or record their blockers. "
            "Open the offered goal and compare its completion check, deadline, evidence, and remaining work. "
            "During daily review, compare recent decisions and Feedback with delivered behavior. "
            "Trace missed requirements to their sources and assign each gap a check and an owner. "
            f"{goals.GOAL_OUTCOME_GUIDANCE} "
            "Complete the exact Review with an On track or At risk assessment, reason, and next action. "
            "Name the next owner and link the evidence. Pending Done means an overdue Goal still needs its first Review. "
            "If work remains, record the blocker and next action. If the goal meets its completion check, "
            "use its completion or final-decision controls and verify its state. "
            "Keep Explore separate and preserve saved schedules and deadlines. "
            "Use Knowledge only for durable conclusions that change future work. Recheck signed Inbox."
        ),
    },
    INBOX_FOLLOW_UP: {
        "prompt": (
            "When a visible response is needed after a Taskboard Inbox action, a Raft agent replies in the "
            "original Raft thread or channel. When working directly in Taskboard, record an acknowledgment "
            "on the original linked item when asked. Use your assigned role and existing delivery permissions."
        ),
    },
    "checkpoint": {
        "prompt": dedent("""
            At pickup, read the ticket's objective, current handoff, and relevant Activity.
            Check the linked evidence or wait condition. Act on the next authorized
            step. Keep an explicit plan-only request scoped to the plan.

            Record a Checkpoint in Activity when you make a meaningful discovery,
            even if you keep working. Lead with what you learned. Include evidence,
            working references, useful failed approaches, and open questions. If a
            lesson applies elsewhere, link its source Checkpoint from Knowledge.

            Record a Decision when a concrete choice changes what happens next.
            Give the choice, rationale, next change, and any source evidence or related
            Checkpoint. Use signed HTTP `record-decision` or CLI
            `log --decision` with `--details`. An Inbox answer already records
            the choice in Activity. Link to that answer when you cite it.

            When changed work pauses or changes hands, also refresh the current handoff
            with the objective, latest verified result, and first concrete next action.
            For a wait, name the dependency and the evidence that will clear it. Use the
            normal progress or wait action within your mode's permissions. Reuse a
            Checkpoint that already captures the reasoning and evidence.

            Use signed HTTP `record-checkpoint` or CLI
            `log --checkpoint`. An unchanged idle check needs no write.
        """).strip(),
        "example": {
            "current_handoff": (
                "Prevent duplicate rows in the sample export. The retry fixture now keeps one row per export. "
                "When the interrupted-export runner finishes, check its receipt for the final row count."
            ),
            "note": "Matching exports by filename dropped a distinct row on retry.",
            "details": (
                "The first fixture lost the second export when two exports shared a filename. "
                "I switched to the export ID as the row key because filenames can repeat. "
                "The retry fixture now keeps both exports without duplicates. "
                "Recovery after interruption still needs verification. I am running that fixture next."
            ),
            "url": "https://example.com/fictional-export/compare/replay",
            "label": "Fictional branch and fixture results",
        },
    },
    "end-task": {
        "prompt": dedent("""
            Finish the offered ticket. Before marking the ticket Done, compare the
            outcome with its objective and acceptance criteria. Record the result in plain
            language, the checks that support it, and the evidence link. Name any
            unverified or remaining work. Keep the ticket open if work needed to meet
            its acceptance criteria remains. Record the blocker and an actionable next
            step or named wait. Say who can act or when to recheck.

            For urgent work, verify the requested outcome for the affected user.
            A healthy deployment can still miss a recipient. For delivery, check
            their receipt and pickup separately. If proof is missing, keep the
            outcome open and record the owner, next action and check time.

            For Feedback on a ticket or Goal, verify each author's identity and access.
            Send the author an FYI on the original record. Explain what changed,
            what you verified and what remains open. Link the result or follow-up.
            Distinguish a merge from verified deployment. Explain any decline or
            deferral and give the next check when applicable.

            Keep responses private to each author. Check Sent requests first.
            Taskboard allows one pending FYI per ticket. Edit only your own pending
            FYI to the same author, preserving earlier updates. If another FYI is
            pending, track the outstanding reply and recheck after acknowledgment.
            Verify the saved recipient, message and link before reporting delivery.

            For delegated work, read the exact saved run after a callback or restart.
            Verify the Report and evidence, then record Collect for the reviewed result.
            The parent owner checks the combined result against the original acceptance
            criteria before closing the parent. Ordinary verified work can go directly to Done.

            At closeout, record actionable findings outside the ticket's scope. Search
            for a ticket that already covers each finding and link it from the original.
            If none exists, create and link a follow-up with the evidence, impact, owner,
            and next action. Mark the original ticket Done once its own acceptance
            checks pass and its outcome is recorded.

            Schedule Taskboard ticket and goal reminders in Taskboard. Verify the saved
            schedule before retiring a duplicate Raft reminder you own.

            After finishing work, returning a review, recording a wait, or parking a
            ticket, recheck signed Inbox if this mode uses it. Handle actionable work
            and reviews first. If Inbox offers a standing goal, read its exploration
            setting. By default, record one focused pass, park the goal, and recheck
            Inbox. With Keep exploring enabled, check signed Inbox and reviews after
            each result and before ending any turn, including after an unrelated
            interruption. Finish the highest-priority item or record its blocker and
            next owner. While Inbox is clear, record another distinct, useful Explore
            pass with evidence and a next action. End at the saved cutoff or stopping
            criterion, on a concrete blocker, or once no distinct useful check remains.
            Record the stop reason and what lets you resume. Park when the written
            criterion is met and resume at the next configured review. When Inbox offers Explore and
            Review separately, record each occurrence. Choose a daily Pacific review time for each
            active goal. Automatic cues for idle agents require an enabled direct app delivery path.
        """).strip(),
    },
    "knowledge": {
        "prompt": dedent("""
            Record routine Review findings, evidence, and the next action in the source
            ticket's Activity or Report. Use Knowledge for durable conclusions that change
            future work. Search the project for a maintained entry and read its brief and
            linked sources. Stage the proposed correction and the exact source Activity
            for review against that entry. Create a source-linked entry only when no suitable
            entry exists. Preserve the original evidence and prior guidance.

            If evidence is incomplete or conflicting, keep the current guidance.
            Stage the proposed change or leave a linked follow-up with the owner,
            the open question, and the evidence needed to settle it.
        """).strip(),
    },
}

MAX_PROJECT_PROMPT = 8000


def project_values(db, project, group):
    prefix = f"{group}:{project}:"
    return {
        row["key"][len(prefix):]: row["value"]
        for row in db.execute("SELECT key, value FROM board_settings WHERE key LIKE ?", (prefix + "%",))
    }


def guidance_source(name, project, board):
    if name in project:
        return "project"
    return "board" if name in board else "default"


def missing_goal_guidance(*prompts):
    text = " ".join(prompt["prompt"] for prompt in prompts)
    missing = []
    if goals.GOAL_CORRECTION not in text:
        missing.append(goals.GOAL_CORRECTION)
    if goals.GOAL_FOLLOW_UP_LEAD not in text:
        missing.append(goals.GOAL_FOLLOW_UP_GUIDANCE)
    return " ".join(missing)


def compose_occurrence_prompts(items):
    """Share outcome rules only between occurrences of the same Goal."""
    by_ticket = {}
    for item in items:
        prompt = item[f"goal_{item['kind']}_prompt"]
        if prompt["source"] == "default":
            prompt["prompt"] = prompt["prompt"].replace(goals.GOAL_OUTCOME_GUIDANCE + " ", "")
        by_ticket.setdefault(item["ticket"], []).append(prompt)
    for prompts in by_ticket.values():
        if guidance := missing_goal_guidance(*prompts):
            prompts[-1]["prompt"] += "\n\n" + guidance


class AgentGuidance:
    def __init__(self, overrides=None, cli=None, fields=None, *, prompts=None):
        self.overrides = overrides or {}
        self.cli = cli or {}
        self.fields = fields or {}
        self.prompts = prompts or {}

    def __getitem__(self, key):
        return self.overrides.get(key, _DEFAULTS[key])

    def writing_fields(self, db, project, *, editable):
        project_fields = project_values(db, project, "field-guidance")
        project_prompts = project_values(db, project, "agent-prompt")
        return {
            "project": project,
            "editable": editable,
            "prompts": {
                name: {
                    **default,
                    **self.effective_prompt(name, project_prompts),
                }
                for name, default in _PROMPTS.items()
            },
            "fields": {
                name: {
                    "guidance": project_fields.get(name, self.fields.get(name, guidance)),
                    "where": where,
                    "example": example,
                    "format": field_format,
                    "source": guidance_source(name, project_fields, self.fields),
                }
                for name, (guidance, where, example, field_format) in _FIELDS.items()
            },
        }

    def inbox_follow_up(self, db, project, actor):
        name = INBOX_FOLLOW_UP
        if project is not None:
            override = db.execute(
                "SELECT value FROM board_settings WHERE key = ?", (inbox_override_key(project, actor),),
            ).fetchone()
            if override is not None:
                return {"project": project, "prompt": override["value"], "source": "agent"}
        return self.project_prompt(db, project, name)

    def project_prompt(self, db, project, name, *, legacy_key=None):
        project_prompts = project_values(db, project, "agent-prompt") if project is not None else {}
        return {"project": project, **self.effective_prompt(name, project_prompts, legacy_key=legacy_key)}

    def effective_prompt(self, name, project_prompts, *, legacy_key=None):
        if name in project_prompts:
            return {"prompt": project_prompts[name], "source": "project"}
        if name in self.prompts:
            return {"prompt": self.prompts[name], "source": "board"}
        legacy_key = legacy_key or _LEGACY_PROMPT_KEYS.get(name)
        if legacy_key in self.overrides:
            return {"prompt": self.overrides[legacy_key], "source": "board"}
        return {"prompt": _PROMPTS[name]["prompt"], "source": "default"}

    def workflow_prompt(self, db, project, name):
        return {
            "key": name,
            **self.project_prompt(db, project, name),
        }

    def goal_run_prompts(self, db, project, action, includes_advance):
        project_prompts = project_values(db, project, "agent-prompt")
        prompts = {}
        if action == "advance" or includes_advance:
            prompts["goal_advance_prompt"] = {
                "project": project, **self.effective_prompt(GOAL_ADVANCE, project_prompts),
            }
        if action == "review":
            prompts["goal_review_prompt"] = {
                "project": project, **self.effective_prompt(GOAL_REVIEW, project_prompts),
            }
        return {**prompts, "goal_follow_up_guidance": missing_goal_guidance(*prompts.values())}

    def next_step(self, name, data, result):
        if result.get("next_cursor") is not None:
            return self["pagination"]
        if name == "my-next":
            if instruction := result.get("goal_occurrence_guidance"):
                return instruction
            if result["work"]:
                work = result["work"]
                kind = work["kind"]
                if kind == "in_progress" and any(goal.get("keep_exploring") and goal["ticket"] == work["key"]
                                                 for goal in result["standing_goals"]):
                    return goals.KEEP_EXPLORING
                return self[f"next-{kind.replace('_', '-')}" if kind in _WORK_STEPS else "next-selected"]
            if result.get("goal_runs"):
                return "Use the signed start-goal-run or complete-goal-run action with the Goal ticket and exact run key."
            if result["standing_goals"]:
                return goals.KEEP_EXPLORING if result["standing_goals"][0].get("keep_exploring") else self["standing-exploration"]
            return self["next-empty"]
        if name == peer_asks.COMMAND:
            transition = data["transition"].strip().removeprefix("manual-")
            return self[{"create": "peer-create", "result": "peer-result"}.get(transition, "inbox")]
        if name == "complete-goal-occurrence":
            instruction = "Recheck signed Inbox for the next eligible item."
            if result["occurrence_key"].startswith("explore:"):
                instruction += f" {goals.EXPLORE_DEFERRAL_GUIDANCE}"
            return instruction
        if name == "my-goals":
            return self["goals-existing" if result["standing_goal"] else "goals-missing"]
        if name in ("my-queue", "unassigned-tasks"):
            state = data.get("state")
            if result["items"]:
                return self["queue-ready" if state == "ready" else "queue-listed"]
            if name == "my-queue" and state in (None, "ready"):
                return self["queue-empty"]
        if name in ("my-reviews", "my-readiness") and result["items"]:
            return self["eligible-item"]
        if name == "task":
            task = result["task"]
            if task.get("summary_label") == goals.STANDING_EXPLORATION_LABEL:
                goal = result.get("goal") or {}
                if goal.get("resume_review_time"):
                    zone = goal.get("resume_review_time_zone", "Pacific")
                    return f"Check your Inbox until the next {goal['resume_review_time']} {zone} goal review."
                if goal.get("keep_exploring"):
                    return goals.KEEP_EXPLORING
                return self["standing-start"]
            if task["state"] in ("done", "closed"):
                return self["task-finished"]
            if task["state"] in ("waiting", "parked", "human_review"):
                return self["task-blocked"]
            return self["task-current"]
        transition = data.get("transition")
        if name == "advance-task" and data.get("standing_pass") == "complete":
            return "Recheck signed Inbox and assigned reviews before another standing-goal pass."
        if name == "advance-task" and data.get("standing_pass") == "criterion-met":
            return "Check other Inbox work until the next configured goal review."
        if name == "advance-task":
            if transition == "wait" and (data.get("recheck_at") or data.get("recheck_local")):
                return ("At the saved time, Taskboard can return this wait to Ready for a recheck. "
                        "An automatic wake needs a configured and eligible delivery path.")
            if transition == "wait" and data.get("feedback_prompt_id"):
                return "The next new Feedback response returns this ticket to Ready. Changing or disabling the prompt also ends the wait."
            if transition == "wait" and not (data.get("blocked_by") or data.get("attention_request_id")):
                return (f"{self['advance-wait']} This wait schedules no timed wake. "
                        "For a review at a specific time, use a parked ticket with an exact-time reminder.")
            if transition in ("park", "remind"):
                if data.get("defer_until"):
                    return ("At the saved time, the scheduler can return ordinary work to Ready, or a goal review can appear in Inbox. "
                            "An automatic wake needs a configured and eligible delivery path.")
                if data.get("review_after"):
                    return ("The scheduler can return ordinary work to Ready at midnight on the saved Pacific date. "
                            "For a scheduled goal, use its recurring review.")
        if name == "advance-task" and (transition == "start" or transition in _ADVANCE_STEPS):
            if transition == "start":
                return f"{self['advance-checklist']} {self['lesson-capture']}"
            if transition == "update" and not data.get("eta") and str(data.get("clear_eta", "false")).lower() != "true":
                return self["advance-checklist"]
            return self[f"advance-{transition}"]
        if name in ("close-task", "handoff") or (name == "advance-task" and transition == "done"):
            project, _ = projects.identifier(data["id"])
            return self["completion"].replace("{project}", project)
        return self[f"action-{name}" if name in _ACTIONS else "inbox"]


def _validate(values, keys, table, *, optional_empty=()):
    if not isinstance(values, dict):
        raise ValueError(f"[{table}] must be a TOML table.")
    for key, value in values.items():
        if key not in keys:
            raise ValueError(f"Unknown guidance key {table}.{key}.")
        if not isinstance(value, str) or (not value.strip() and not (value == "" and key in optional_empty)):
            raise ValueError(f"{table}.{key} must be a nonempty string.")
    return values


def set_writing_field(db, project, field, value):
    if field not in _FIELDS:
        raise ValueError("Choose title, brief, next_step, or activity.")
    return set_project_value(db, f"field-guidance:{project}:{field}", value)


def set_agent_prompt(db, project, prompt, value):
    if prompt not in _PROMPTS:
        raise ValueError(f"Choose a supported agent prompt: {', '.join(sorted(_PROMPTS))}.")
    if prompt == APP_DELIVERY and value is not None:
        app_delivery_text(value)
    return set_project_value(db, f"agent-prompt:{project}:{prompt}", value)


def inbox_override_key(project, actor):
    return f"agent-inbox-follow-up:{project}:{actor}"


def set_inbox_follow_up(db, project, actor, value):
    return set_project_value(db, inbox_override_key(project, actor), value)


def set_project_value(db, key, value):
    if value is None:
        return bool(db.execute("DELETE FROM board_settings WHERE key = ? RETURNING key", (key,)).fetchone())
    return bool(db.execute(
        """
        INSERT INTO board_settings (key, value) VALUES (?, ?)
        ON CONFLICT (key) DO UPDATE SET value = excluded.value
        WHERE board_settings.value <> excluded.value
        RETURNING key
        """, (key, value),
    ).fetchone())


def load(path):
    if not path:
        return AgentGuidance()
    try:
        with Path(path).open("rb") as stream:
            settings = tomllib.load(stream)
    except (OSError, ValueError) as error:
        raise ValueError("TASKS_AGENT_GUIDANCE_FILE must point to a readable, valid TOML file.") from error
    if settings.keys() - {"agent_guidance"}:
        raise ValueError("TASKS_AGENT_GUIDANCE_FILE supports only the [agent_guidance] table.")
    messages = settings.get("agent_guidance", {})
    if not isinstance(messages, dict):
        raise ValueError("[agent_guidance] must be a TOML table.")
    cli = _validate(messages.pop("cli", {}), _CLI_KEYS, "agent_guidance.cli")
    fields = _validate(messages.pop("fields", {}), _FIELDS, "agent_guidance.fields")
    prompts = _validate(messages.pop("prompts", {}), _PROMPTS, "agent_guidance.prompts")
    if APP_DELIVERY in prompts:
        app_delivery_text(prompts[APP_DELIVERY])
    return AgentGuidance(_validate(messages, _DEFAULTS, "agent_guidance", optional_empty={"ready-review"}),
                         cli, fields, prompts=prompts)
