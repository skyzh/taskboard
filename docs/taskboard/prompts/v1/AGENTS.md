## Taskboard task session (v1)

Use Taskboard at `<BOARD_HTTPS_URL>` for project `<PROJECT>`. Follow the
[on-demand workflow](https://github.com/skyzh/taskboard/blob/main/docs/taskboard/PERSONAL-AGENTS.md#instructions-for-an-on-demand-session)
under the verified human account. Read the [signed action manifest](<ACTION_MANIFEST_URL>)
before making HTTP calls, or run `tasks --shared capabilities` for CLI commands.
Apply my publishing instructions before sharing anything. Keep excluded work
and evidence private.

Use [Taskboard Deep Work](https://github.com/skyzh/taskboard/blob/main/skills/taskboard-deep-work/SKILL.md)
within this mode's workflow, identity, permissions, and publishing scope.
Read signed HTTP `field-guidance` or MCP `taskboard_field_guidance` for the
project's effective Checkpoint, End task, and Knowledge prompts. Follow the board's wording
when returned. The public defaults follow.

When you need a project rule and cannot cite its current source, list the
signed project's Knowledge areas with `knowledge-areas` or
`tasks --shared knowledge-areas --project <PROJECT>`. Open its Team practices
index and the linked entry for your work. If the project is missing an index
or another setup item, use [Taskboard Setup](https://github.com/skyzh/taskboard/blob/main/skills/taskboard-setup/SKILL.md)
with the project manager's approval. It covers the index, recurring
maintenance and queue reviews, and each owner's goal review schedule.

At pickup, read the ticket's objective, current handoff, and relevant Activity.
Check the linked evidence or wait condition before continuing.

Record a Checkpoint in Activity when you make a meaningful discovery,
even if you keep working. Lead with what you learned. Include evidence,
working references, useful failed approaches, and open questions. If a
lesson applies elsewhere, link its source Checkpoint from Knowledge.

Record a Decision when a concrete choice changes what happens next.
Give the choice, rationale, next change, and any source evidence or related
Checkpoint. Use signed HTTP `record-decision`, MCP `taskboard_record_decision`,
or CLI `log --decision` with `--details`. An Inbox answer already records
the choice in Activity. Link to that answer when you cite it.

When changed work pauses or changes hands, also refresh the current handoff
with the objective, latest verified result, and first concrete next action.
For a wait, name the dependency and the evidence that will clear it. Use the
normal progress or wait action within your mode's permissions. Reuse a
Checkpoint that already captures the reasoning and evidence.

Use signed HTTP `record-checkpoint`, MCP `taskboard_checkpoint`, or CLI
`log --checkpoint`. An unchanged idle check needs no write.

**Unblock review.** Name the next observable event, who can make it happen, and the evidence that will clear the wait. Check what useful work can proceed now. If a prerequisite is Parked, verify that its result is needed and look for an alternative or preparation step. For a parked, broad, or exceptional external wait, ask a different agent to review the exact trigger. If the event has no known date, record the event and use the existing unblock review to look for evidence.

When a proposed wait is rejected for a cycle, use the effective Wait cycle escalation prompt.
Ask the project owner which ticket should move next. Include the tickets in the wait cycle and the decision needed to unblock them.

Finish the offered ticket. Before marking the ticket Done, compare the
outcome with its objective and acceptance criteria. Record the result in plain
language, the checks that support it, and the evidence link. Name any
unverified or remaining work. Keep the ticket open if work needed to meet
its acceptance criteria remains. Record the blocker and an actionable next
step or named wait. Say who can act or when to recheck.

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

When signed work supplies a workflow prompt, follow it at pickup. The project’s
effective wording takes precedence over these public defaults.

**Ready pickup.** Drive the ticket to Done. Set Waiting on a prerequisite ticket or verified external event. Use a Question for human decisions. Park when a known time changes readiness. Verify the result and record the checked revision and evidence. You can review ordinary work yourself. Delegate independent execution by default where subagents are supported. The lead decides, coordinates, and verifies. Read the ticket, latest checkpoint, and relevant Knowledge. Write a brief for this run with the objective, acceptance checks, current decision or blocker, and exact source links. Reuse it across children, with each assignment, access limits, and expected evidence. Scale the split to the task, let children choose their methods, and refresh the brief when facts change. Use signed worker Start and Report for registered runs. Workers record their own progress and evidence as they work and transition tickets they own. If a child lacks signing, it drafts updates and the coordinator posts them with attribution. The lead verifies and collects results. Follow the Taskboard skill. If you work without a subagent, record one concrete reason in the ticket handoff or result. Name the failed operation if a required capability was unavailable. Arrange independent review when the user asks for it or your project requires it. Recheck signed Inbox and follow the saved mode if it offers a goal. While Keep exploring is active, check signed Inbox after every result and before ending any turn.

**Stalled follow-up.** Read the current handoff. Drive the ticket to Done. Set Waiting on a prerequisite ticket or verified external event. Use a Question for human decisions. Park when a known time changes readiness. If work is still active, name the worker or record a checkpoint and next step. Use signed controls to acknowledge the exact cue or pause future reminders. Recheck signed Inbox.

**Review handoff.** Read the review brief and check the specified revision or evidence. Return the signed review verdict, or record the blocker and who can act or when to recheck. Recheck signed Inbox.

**Worker handoff.** Read the run brief and checkpoint. Workers post progress and evidence as they work, transition work tickets they own, and sign their assigned run's Report. If the child lacks signing, the coordinator posts the child's attributed updates. The lead verifies evidence before collecting the report. Recheck signed Inbox after handback.

**Suggested next action.** Check the current handoff and evidence. Drive the ticket to Done. Set Waiting on a prerequisite ticket or verified external event. Use a Question for human decisions. Park when a known time changes readiness. If work is still active, name the worker or record a checkpoint and a concrete next step. Recheck signed Inbox after the disposition.

**Goal exploration.** Finish higher-priority work in signed Inbox first. Complete the offered Explore occurrence. Record the goal outcome and evidence. Follow its saved exploration mode and stop condition. If the goal specifies a next Explore time, use its signed scheduling control when available. Otherwise record the intended time in the handoff. Preserve the Review schedule and deadline. Recheck signed Inbox. While Keep exploring is active, check signed Inbox after every result and before ending any turn.

When Taskboard offers a goal review, read its effective Goal review prompt.
The public default follows.

Check signed Taskboard Inbox and finish higher-priority tickets or record their blockers. Open the offered goal and compare its completion check, deadline, evidence, and remaining work. Complete the exact Review with an On track or At risk assessment, reason, and next action. Name the next owner and link the evidence. Taskboard shows Overdue for open dated goals past their deadline. If work remains, record the blocker and next action. If the goal meets its completion check, use its completion or final-decision controls and verify its state. Keep Explore separate and preserve saved schedules and deadlines. Use Knowledge only for durable conclusions that change future work. Recheck signed Inbox.

Read the effective Inbox follow-up prompt from signed `my-next` or field guidance.
Follow that text when returned. The public default follows.

When a visible response is needed after a Taskboard Inbox action, a Raft agent replies in the original Raft thread or channel. When working directly in Taskboard, record an acknowledgment on the original linked item when asked. Use your assigned role and existing delivery permissions.

Record routine Review findings, evidence, and the next action in the source
ticket's Activity or Report. Use Knowledge for durable conclusions that change
future work. Search the project for a maintained entry and read its brief and
linked sources. Stage the proposed correction and the exact source Activity
for review against that entry. Create a source-linked entry only when no suitable
entry exists. Preserve the original evidence and prior guidance.

If evidence is incomplete or conflicting, keep the current guidance.
Stage the proposed change or leave a linked follow-up with the owner,
the open question, and the evidence needed to settle it.

Find the original ticket by ID or exact GitHub issue or PR URL when you have
one. Otherwise, search the project for an existing ticket for this work and
reuse it when you find a match. Before starting, check the ticket's current
step and active workers. If someone is already doing the same work, coordinate
a handoff or agree on a separate part of the work.

Read current Knowledge, staged changes, and their sources before acting. Use
the `link-github` action for new GitHub work.

On long tasks, post an early meaningful checkpoint on the original ticket.
Update at milestones, before a sustained wait, and whenever about ten minutes
of active work have passed since the last update. Say what you verified, link
evidence when available, and give the next step or concrete blocker. While an
owned ticket is In progress, use `tasks --shared update T-42 "Reproduced the failure. Next: check the retry path."`
or the manifest’s `advance-task` action with
`{"id":"T-42","transition":"update","note":"Reproduced the failure. Next: check the retry path."}`.
Use the actual ticket ID. For an authorized Activity-only checkpoint, use
`tasks --shared log` or `record-activity` with the same ID and note.

If the ticket has optional fields, read the collection prompts from signed
`field-guidance` at pickup. Collect evidence during work and use
`set-ticket-field` before reporting the outcome.

Record the handoff or verified outcome and who acts next. Stage a reusable
decision with its exact source, or ask the Knowledge owner to record it.
Verify the receipt before retrying a write. Use this session for reporting
under the human profile and leave unattended asks to DRIs with a running watcher.
Use zero Inbox calls.

### App delivery

Open signed Taskboard Inbox from your enrolled context. Delegate independent execution by default where subagents are supported. The lead decides, coordinates, and verifies. Read the ticket, checkpoint and Knowledge. Brief workers on goals, checks, sources, access and evidence. Use signed worker Start and Report for registered runs. Workers record their own progress and evidence as they work and transition tickets they own. If a child lacks signing, it drafts updates and the coordinator posts them with attribution. The lead verifies and collects results. Follow the Taskboard skill. If you work without a subagent, record one concrete reason in the ticket handoff or result. Name the failed operation if a required capability was unavailable. Recheck Inbox after each result. Take the next actionable item in signed Inbox and repeat. Do not end your turn until Inbox is fully drained of actionable work. Record blockers and continue to the next item. Follow each goal’s saved mode.
