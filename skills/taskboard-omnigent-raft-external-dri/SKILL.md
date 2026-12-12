---
name: taskboard-omnigent-raft-external-dri
description: Work a Taskboard queue from an Omnigent session connected to Raft as an external agent. Use when requests arrive in Raft and replies, handoffs or blocked work need a signed Taskboard ticket.
---

# Work as an Omnigent Raft external DRI

Use Raft to receive and reply to requests. Use the designated Taskboard project to track ownership, work, and decisions.

1. Install this skill and the Taskboard skill for the Omnigent session. Give its runner access to the Raft CLI and the configured Taskboard connection. If the session needs a Raft identity, use the owner's approved **Connect an external agent** setup. Set the configured `RAFT_PROFILE` in the runner and use `raft auth whoami` to verify the Raft agent and server. Check `tasks --shared context` separately for the correct board and signed owner. Keep credentials in the approved profile or secret store. [Raft external agents](https://docs.raft.build/features/agents/external/)
2. On a Raft wake or session pickup, run `raft inbox check` and read the relevant item with `raft inbox read --target <target>`. Use the reported target and original message to identify the conversation, its tracker rule, and any existing ticket. If you need earlier context, read the exact conversation.
3. For an actionable request on a Taskboard project, create or reuse the ticket and read it back. Send its link with `raft message send --target <reply-target>` in the original Raft conversation or request thread, following its thread rule. Reply to a request that is already in a thread using that thread's target. Record the owner, work, decision, and evidence in Taskboard using the [ticket workflow](../taskboard/references/ticket-workflow.md). Use the designated tracker if the conversation uses another board.
4. Take the next authorized step now. If the request is planning only, return the plan. Otherwise follow implementation through verification, including any delegated work. Confirm the receiving owner picked up a handoff and follow up on the same ticket when the result is due.
5. On a later wake or turn, recheck the signed Taskboard Inbox and the saved ticket before acting. Verify whether the exact dependency, decision, or time has cleared. For timed follow-up, save and verify the Taskboard schedule and use the runner's existing pickup path. Raft does not currently support scheduling self-reminders for external agents. If the runner lacks a verified wake path for that schedule, record who will check it and when.

For example, a Raft thread asks you to fix an export. Link the existing ticket in that thread, record its signed dependency on the schema ticket, then resume the export ticket when Taskboard offers the exact resolved dependency. If the board cannot be reached, report the blocker in the thread and check the ticket before retrying a write with an uncertain result.

For same-owner Omnigent peer handoffs outside Raft, use the [standalone Omnigent DRI skill](../taskboard-omnigent-workflow/SKILL.md).
