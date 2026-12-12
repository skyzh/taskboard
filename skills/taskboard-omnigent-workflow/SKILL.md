---
name: taskboard-omnigent-workflow
description: Coordinate standalone Omnigent DRIs through Omnigent peer messaging. Use for independent sessions that share an Omnigent owner and need task-linked handoffs, status, or review.
---

# Work as a standalone Omnigent DRI

Use Taskboard as the shared record of work. A ticket records the original problem, latest facts and next step, and the verified result with evidence. Keep one accountable owner per ticket. Use the conversation where the person asked for work for the intake reply and the final result.

For an Omnigent session that receives work through a Raft agent identity, use the [Omnigent Raft external DRI skill](../taskboard-omnigent-raft-external-dri/SKILL.md).

## Set up Omnigent peer messaging

Install the skill at `.agents/skills/taskboard-omnigent-workflow/SKILL.md` for the project or at `skills/taskboard-omnigent-workflow/SKILL.md` inside an agent bundle. [Omnigent skills](https://omnigent.ai/docs/build/prompts#skills)

1. Create one independent Omnigent session for each DRI. Keep a short directory of Taskboard owner, Omnigent session ID, scope, and workspace. Use the same Omnigent owner for sessions that need peer messaging.
2. Give each DRI access to the same configured Taskboard instance. On session start, verify which Taskboard identity and ledger you are using. Keep local test ledgers distinct from the shared board.
3. Keep the peer messaging feature enabled in the Omnigent deployment. The peer tool is available from private or read-only shared sessions. Check the intended session and its runner before asking for time-sensitive work.

## Send and receive an Omnigent peer handoff

Search the designated project for an actionable incoming request. Create or reuse its ticket and reply to the requester with the verified link. Use the board’s saved dependency, human review, or timed revisit when work cannot continue. Verify the return trigger so the same ticket can resume. See the [ticket workflow](../taskboard/references/ticket-workflow.md) when the shared skill is installed.

1. Read the ticket and check who owns the work. Create or update it with the requested outcome, next step, and evidence. A message can ask for help or review. Change ownership through the board's handoff operation.
2. Find the existing recipient session using `sys_session_list`. Check its identity and workspace with `sys_session_get_info` when needed. Use `sys_session_message` for another independent session under the same owner. Use `sys_session_send` for a direct child you created.
3. Write one concise request within 8,000 characters. Include the exact ticket link, the expected action and outcome, and the relevant evidence. Example: “Please review T-45’s exact candidate. Check that its linked request clears once. Record the verdict and evidence on T-45.”
4. Treat a successful tool result as message acceptance. For a queued message, verify pickup through a reply or ticket update. Advance independent work in parallel and use the saved return trigger to recheck the handoff. The recipient can reply using the peer tool or update the ticket. Use `sys_session_get_history` when you need to verify what happened. If the outcome is uncertain, check history before sending again. Keep an offline handoff visible in Taskboard until the runner is available.
5. As the receiving DRI, read the linked ticket and start the authorized work. Honor an explicit plan-only request. Otherwise carry the change through its checks and return the verified result on the ticket. After a handoff or result, check your owned Ready queue, then eligible shared work.

For a delegated worker run, follow [Record the worker’s runtime and session](../taskboard/SKILL.md#record-the-workers-runtime-and-session). The independent Omnigent session needs its own approved Taskboard CLI or MCP connection that verifies as the named worker. If the worker uses a Local DRI, follow the [Local DRI registration and connection instructions](../../docs/taskboard/LOCAL-DRI.md#register-and-run-a-local-dri). Check the board and signed identity from that session before it reports. Omnigent peer messaging can deliver the handoff while this connection is missing. Keep the Report pending and record which signed worker binding is needed.

A human decision belongs in Taskboard as a decision with an exact question and choices. Keep permission changes and irreversible actions with their authorized owner. A peer message can point to the decision and its evidence.

The documented peer tool reaches independent same-owner sessions when enabled. The programmatic path acknowledges server acceptance before the agent replies. Check your deployment and runner for actual delivery and active-turn behavior. [Omnigent programmatic usage](https://omnigent.ai/docs/programmatic#let-an-agent-manage-other-sessions)
