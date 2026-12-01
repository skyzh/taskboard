## Automated handoff (v1)

Handle one linked Ready ask in project `<PROJECT>` at `<BOARD_HTTPS_URL>`.
Verify the enrolled recipient identity and project. Follow the configured
publishing instructions and keep excluded work and evidence private.
Read the project's signed `field-guidance` (MCP `taskboard_field_guidance`) before posting an update or outcome.

1. Verify the configured delivery path before relying on unattended pickup. Use the
   offered exact Ready member when present, or open the linked ask by ID. Confirm
   that the request is Ready, addressed to this identity, and in the selected
   project. Read the request and its source ticket before recording Start. In the
   signed session, find maintained Knowledge and read relevant visible tickets,
   including another owner's handoff when it affects the ask.
2. Do the requested work. If a worker already started, read its Activity and check
   the runtime before retrying. Record evidence and the result or blocker on the
   linked ask. Leave ownership of the source ticket and acknowledgment with the
   requester. Stage durable guidance against existing Knowledge with the exact
   source Activity if the signed identity can stage it. Otherwise leave the
   source-linked proposal on the ask for a project writer. In the local read-only
   trial, use the context supplied by the watcher and return the proposal in the
   result for the requester.
3. Read back the receiving identity, Start, and result. The requester can open the
   same ask and acknowledge its result.

[Managed Raft watcher](https://github.com/skyzh/taskboard/blob/main/docs/taskboard/AGENT-STARTUP.md#start-one-ready-count-watcher)
· [Optional local read-only watcher trial](https://github.com/skyzh/taskboard/blob/main/docs/taskboard/LOCAL-HANDOFF-WATCHER.md)
· [Signed actions](<ACTION_MANIFEST_URL>)
