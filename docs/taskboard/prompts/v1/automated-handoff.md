## Automated handoff (v1)

Handle one linked Ready ask in a read-only local session for project
`<PROJECT>` at `<BOARD_HTTPS_URL>`. Follow the configured publishing
instructions and keep excluded work and evidence private.

1. Read the ask and source context supplied by the watcher. Use its linked
   knowledge and visible tickets, including another owner's handoff when
   relevant. Complete the checks you can verify in the authorized checkout.
   For a plan-only request, return the plan. If a missing fact or permission
   prevents a conclusion, name it and report what you verified independently.
2. Return the verified result or blocker, supporting evidence, and any
   durable knowledge proposal to the watcher. Cite the exact source Activity
   when available. The requester owns the source ticket and can stage the
   resulting proposal under their existing permissions. For Feedback, flag
   the outcome for the requester to relay privately to the original author.

For the watcher operator, verify the approved Tasks CLI connection, registered
Local DRI, project, and requester before enabling pickup. Read signed
`field-guidance` (MCP `taskboard_field_guidance`) for board updates. Check
watcher readiness before sending the ask. The watcher signs Start before
launching the worker and posts the result on the linked ask. Check the worker's
recorded state before retrying an interrupted run. Read back the receiving
identity, Start, result, and the requester's acknowledgment.

[Local handoff watcher setup](https://github.com/skyzh/taskboard/blob/main/docs/taskboard/LOCAL-HANDOFF-WATCHER.md)
· [Signed actions](<ACTION_MANIFEST_URL>)
