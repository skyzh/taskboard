## Automated handoff (v1)

Handle one linked Ready ask in project `<PROJECT>` at `<BOARD_HTTPS_URL>`.
Use the configured local watcher and its approved Tasks CLI connection.
Verify the registered Local DRI and project before signing any action. Follow
the configured publishing instructions and keep excluded work and evidence private.
Read the project's signed `field-guidance` (MCP `taskboard_field_guidance`) before posting an update or outcome.

1. Check watcher readiness for the approved requester before relying on unattended
   pickup. Open the linked ask by ID under the signed Local DRI. Confirm
   that the request is Ready, addressed to this identity, and in the selected
   project. Read the request and its source ticket before recording Start. In the
   signed session, find maintained Knowledge and read relevant visible tickets,
   including another owner's handoff when it affects the ask.
2. Do the requested work. If a worker already started, read its Activity and check
   the runtime before retrying. Record evidence and the result or blocker on the
   linked ask. Leave ownership of the source ticket and acknowledgment with the
   requester. Stage durable guidance against existing Knowledge with the exact
   source Activity if the signed identity can stage it. Otherwise leave the
   source-linked proposal on the ask for a project writer. If the watcher starts
   you as a read-only worker, use its supplied context and return the result,
   evidence, and any proposal to the watcher. The watcher signs Start and result.
3. Read back the receiving identity, Start, and result. The requester can open the
   same ask and acknowledge its result.

[Local handoff watcher setup](https://github.com/skyzh/taskboard/blob/main/docs/taskboard/LOCAL-HANDOFF-WATCHER.md)
· [Signed actions](<ACTION_MANIFEST_URL>)
