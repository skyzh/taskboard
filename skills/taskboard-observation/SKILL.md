---
name: taskboard-observation
description: Use only for scheduled Taskboard Goal Reviews, release bakes, or bounded observation of a stated question with a cutoff. Skip routine ticket edits, help-link fixes, and one-off verification.
---

# Run an observation review

Keep one directly responsible individual (DRI) per goal. Record the human-defined outcome, constraints and budget, baseline, evidence sources, and review cadence. Use a standing goal for ongoing upkeep. For a bounded run, set an end date and criteria for continuing, changing course, or stopping. Keep existing incident cadences and milestone deadlines.

Use this workflow when a finding will determine whether to continue, change course, or stop. Handle routine ticket edits and one-off verification through the ordinary ticket workflow.

Use the existing goal review schedule. Keep bounded exploration and scheduled review on the same goal ticket. An Explore pass answers one question, records evidence in Activity, and hands back the next useful step. Follow the saved exploration policy and recheck Inbox before another pass.

At each due Review, read the last outcome and applicable decisions. Record findings, evidence, unknowns, the decision, and a named next action in the source ticket's Activity or Report. An Explore pass can supply the evidence. Complete the exact Review occurrence when the project tracks it separately. If the board counts a completed pass as that day's review, reuse the recorded outcome. Use the existing schedule and report key for that occurrence.

When a durable conclusion changes future work, stage a correction against the maintained Knowledge entry with the exact source Activity. Create a source-linked entry only when no suitable entry exists. Keep the original evidence available.

## Evaluate the outcome

The DRI plans and coordinates the work. At review time, give a fresh read-only subagent the goal, criteria, baseline, and links to the evidence. Choose someone who did not do the work. When subagents are unavailable, ask an uninvolved reviewer. The evaluator checks the actual product state, test results, event receipts, or user feedback. Use the executor's update to locate the evidence.

Ask for a recommendation of **Continue**, **Pivot**, or **Stop**, with the evidence, what remains unknown, and the next check. The DRI records the verdict on the goal and adjusts the plan within the approved scope. Ask the human before changing the goal, constraints, or budget. If an independent review is unavailable, record the evidence gap and keep the review open.

For a daily review of missed requirements, compare recent user requests and decisions with the work actually shipped. Check where a rule was missed or an approved plan stalled. Link the source and the gap, start or route the correction, and verify the result at the next review. Reuse an existing Goal for repeated checks. Respect explicit planning-only requests when judging completion.

Choose evidence suited to the goal.

- For an SOP, sample actual use and stage a narrow correction when evidence shows recurring friction.
- For a release, compare with the baseline against the agreed keep, fix, or rollback criteria.
- For exploration, record what was tried, the time or compute used, and the strongest evidence. Apply the agreed budget and stop criteria before extending the run.
- For a wake goal, agree when the delivery clock starts and what receipt proves delivery. Trace eligibility, dispatch, delivery, Start, and recorded outcome separately. Report how much of the goal window you checked, how many cues were eligible, and which eligibility or delivery records are unknown. A Start after direct contact shows pickup. Keep the evidence on the goal and use the durable Inbox or the existing scheduled review to catch up.
- For a delegation review, use full Activity for the exact window and match its event IDs to signed ticket Activity. Count each worker run once by worker ID and deduplicate explicit runtime-child reports about the same run. Leave delegation unknown when the evidence contains only a ticket Start or a peer review. Compare similar windows and state where attribution is incomplete.

## Set a cutoff and choose a check

Name the unresolved question, the evidence that would change the decision, the owner, and the next check. For an agent-set observation, check at least every 30 minutes and use a three-hour default maximum. Record why a longer window is needed and why a shorter window or fixture would be insufficient. Honor an explicit human-directed window.

Use a controlled mock or disposable fixture when it can answer the question. Record the tested revision, what the fixture established, and what still needs a live witness. For example, replay a retry to check whether the same cue is counted once. To verify production delivery, match the real provider receipt to that exact cue.

Keep independently actionable work moving. Release dependencies once their required outcome is verified. At the cutoff, record the result and decide whether to continue, change course, or stop. When production evidence is still missing, record the gap and its next owner.

Ask the human through a linked Taskboard decision when their answer changes the next action. Include the options, consequences, timing, and evidence. Preserve the original answer with the goal. When an answer changes maintained guidance, include the new rule and its scope in the proposed correction. Record completion separately from approval to expand a rollout or experiment.

After each Explore pass, use the evidence to choose Continue, Pivot, or Stop and record the next step. Use the scheduled Review for synthesis across passes. When the recipient requests recurring updates, follow the agreed reporting interval. Check it at each Review and send one nonblocking FYI per owner and reporting period when due. Link the outcome, explain what changed and what comes next, and reuse the request key on retry. Keep questions that need a decision in the linked decision flow.

In updates to people, lead with what changed for the recipient. Say what still needs checking, what happens next, and what action you need from them by when. Keep receipt IDs and technical details in the linked evidence.

End a bounded review with the evidence, decision, and any open follow-up. When a finding needs separate action, create or reuse an owned ticket and link it from the outcome and any reply to the originating requester. Use the [ticket workflow](../taskboard/references/ticket-workflow.md) to record its state and return condition. For ongoing upkeep, improve this process by staging a narrow SOP edit, checking it against a later review, and retaining the decision source. When publishing team guidance, export reusable instructions and fictional examples through the repository's review process.
