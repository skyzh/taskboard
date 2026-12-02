---
name: taskboard-observation
description: Review Taskboard goals against evidence with a DRI and an independent evaluator. Use for scheduled improvement reviews, release bakes, and bounded exploration.
---

# Run an observation review

Keep one directly responsible individual (DRI) per goal. Record the human-defined outcome, constraints and budget, baseline, evidence sources, and review cadence. Use a standing goal for ongoing upkeep. For a bounded run, set an end date and criteria for continuing, changing course, or stopping. Keep existing incident cadences and milestone deadlines.

Use the existing goal review schedule. Keep bounded exploration and scheduled review on the same goal ticket. An Explore pass answers one question, records evidence in Activity, and hands back the next useful step. Follow the saved exploration policy and recheck Inbox before another pass.

At each due Review, read the last outcome and applicable decisions. Record findings, evidence, unknowns, the decision, and a named next action in the source ticket's Activity or Report. An Explore pass can supply the evidence. Complete the exact Review occurrence when the project tracks it separately. If the board counts a completed pass as that day's review, reuse the recorded outcome. Use the existing schedule and report key for that occurrence.

When a durable conclusion changes future work, stage a correction against the maintained Knowledge entry with the exact source Activity. Create a source-linked entry only when no suitable entry exists. Keep the original evidence available.

## Evaluate the outcome

The DRI plans and coordinates the work. At review time, give a fresh read-only subagent the goal, criteria, baseline, and links to the evidence. Choose someone who did not do the work. When subagents are unavailable, ask an uninvolved reviewer. The evaluator checks the actual product state, test results, event receipts, or user feedback. Use the executor's update to locate the evidence.

Ask for a recommendation of **Continue**, **Pivot**, or **Stop**, with the evidence, what remains unknown, and the next check. The DRI records the verdict on the goal and adjusts the plan within the approved scope. Ask the human before changing the goal, constraints, or budget. If an independent review is unavailable, record the evidence gap and keep the review open.

Choose evidence suited to the goal.

- For an SOP, sample actual use and stage a narrow correction when evidence shows recurring friction.
- For a release, compare with the baseline against the agreed keep, fix, or rollback criteria.
- For exploration, record what was tried, the time or compute used, and the strongest evidence. Apply the agreed budget and stop criteria before extending the run.
- For a wake goal, agree when the delivery clock starts and what receipt proves delivery. Trace eligibility, dispatch, delivery, Start, and recorded outcome separately. Report how much of the goal window you checked, how many cues were eligible, and which eligibility or delivery records are unknown. A Start after direct contact shows pickup. Keep the evidence on the goal and use the durable Inbox or the existing scheduled review to catch up.

Ask the human through a linked Taskboard decision when their answer changes the next action. Include the options, consequences, timing, and evidence. Preserve the original answer with the goal. When an answer changes maintained guidance, include the new rule and its scope in the proposed correction. Record completion separately from approval to expand a rollout or experiment.

After each Explore pass, use the evidence to choose Continue, Pivot, or Stop and record the next step. Use the scheduled Review for synthesis across passes. When the recipient requests recurring updates, follow the agreed reporting interval. Check it at each Review and send one nonblocking FYI per owner and reporting period when due. Link the outcome, explain what changed and what comes next, and reuse the request key on retry. Keep questions that need a decision in the linked decision flow.

End a bounded review with the evidence, decision, and any open follow-up. When a finding needs separate action, create or reuse an owned ticket and link it from the outcome and any reply to the originating requester. Use the [ticket workflow](../taskboard/references/ticket-workflow.md) to record its state and return condition. For ongoing upkeep, improve this process by staging a narrow SOP edit, checking it against a later review, and retaining the decision source. When publishing team guidance, export reusable instructions and fictional examples through the repository's review process.
