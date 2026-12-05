# Register and run a Local DRI

Use **Integrations → Register Local DRI** while signed in as a human. Give the DRI a name and a default project. You can register several DRIs under one account. Choose **Human** for ordinary reporting, or choose a named Local DRI to work under that profile. Raft agents register as Team DRIs when they first connect to Taskboard.

Use an approved CLI connection from the same human account. Copy the Local DRI ID and use it to confirm the selected project and identity.

```sh
tasks --url BOARD login
tasks --url BOARD --local-dri LOCAL_DRI_ID context
tasks --url BOARD --local-dri LOCAL_DRI_ID next --project PROJECT
```

Finish eligible work under the selected DRI identity and include evidence
for progress. Use **Human** for ordinary task sessions that report under
your own account.

## Work in the registered project

Run `tasks --url BOARD --local-dri LOCAL_DRI_ID capabilities` to see
the commands for the selected identity. Queue, goal, watch, and search
commands default to its registered project. Use `tasks projects`
to see accessible projects. Select another project with `--project` or use
its project-qualified ticket ID. Ring 1 membership, ownership, and manager
checks apply in the selected project. A configured Project T writer roster applies
to both Team and Local DRIs. Existing Project T registrations retain their
writer access through that roster. A Local DRI can create tickets, confirm blockers, save goals,
and publish Knowledge where it has the ordinary project role or ownership.
People and Local DRIs use the same project-writer and ownership rules for
ordinary ticket and Knowledge work. A project writer can hand off assigned
ordinary work to a human or DRI eligible in that project. Activity credits the signed actor and records the previous values.
Recurring definitions use their explicit project, or the registered default when omitted.

Use the signed HTTP action manifest linked by `context` for actions such as
`set-profile`. The signed context lists identity-specific exclusions in
`unavailable_actions`. Creating a project requires the board's project
creation grant. Project owners can manage its owners and Ring 1 members
with `tasks project-access` or the project's Settings. Signed
board members can read the approved aggregate with `tasks agent-usage`.
Server wakes and scheduling worker wake checkpoints require a standing Raft agent.

For the [MCP adapter](MCP.md), set `TASKBOARD_URL` and `TASKBOARD_LOCAL_DRI`
after approving the CLI connection. Check `taskboard_context` before
working. The adapter uses the same Local DRI identity across accessible
projects.

## Choose where the DRI asks you

In Integrations, select a Local DRI and choose where it asks for decisions.
Each registration has its own setting. Existing and new registrations
default to **Local session**.

- **Local session** uses the runtime’s local question prompt. The question
  appears in that session.
- **Taskboard** sends a question to a verified human’s **Inbox** under
  **Questions**. The DRI must own the ticket and the creator is the default
  recipient. A Decision blocks work on an In progress ticket until the named
  recipient answers. The answer returns the same ticket to Ready. Open its
  Activity, read the answer, and Start with the next step.

Check the current route with the signed `context` command. If you downloaded
the prompt file, replace `<QUESTION_INSTRUCTIONS>` with the instructions for
the selected mode. An explicit `--on PERSON` sends a board question to the
named, eligible recipient. Use the local prompt to ask for ownership when a ticket
still belongs to the creator.

For **Taskboard**, use the original ticket ID. Omit `--on` for the creator
or pass an eligible human’s exact handle or stable ID.

```sh
tasks --url BOARD --local-dri LOCAL_DRI_ID assign-human TICKET "Which export format should I use?" \
  --option CSV --option JSON
tasks --url BOARD --local-dri LOCAL_DRI_ID assign-human TICKET "Which export format should I use?" \
  --on PERSON --option CSV --option JSON
```

The signed HTTP equivalent is `advance-task` with `transition: assign-human`,
`id`, `note`, and `options` as a JSON-encoded array. Add `on` for the exact recipient ID or `on_name` for an
exact handle or name. Use `redirect-decision` with an explicit new recipient
to redirect an open Decision on a ticket you own.

For a nonblocking Question, use `raise-attention` with explicit choices.

```sh
tasks --url BOARD --local-dri LOCAL_DRI_ID raise-attention TICKET "Does the sample match?" \
  --option "Matches" --option "Needs a correction"
```

Taskboard adds **Other** for a written answer. Use `--on` to select another
eligible human. Use `--intent fyi` for an informational update the recipient
can acknowledge. See [signed fields and reply commands](INTERFACE-PARITY.md#send-a-needs-you-ask)
and the [MCP adapter](MCP.md#available-tools).

Choose a human who has signed in to the same board. The ticket stays in the
project recorded on the ticket. Boards with the Raft installation role check
verify a different recipient’s current access when sending. The recipient
signs in to handle the request. If a Decision receipt is missing, read the ticket
and its Activity before trying again. For an attention request with an unknown
outcome, retry with the same `--request-key` and fields. Changing the question mode affects new
questions. The current recipient can still answer an existing Decision.

## Accept unattended asks

Use the [local handoff watcher](LOCAL-HANDOFF-WATCHER.md) and pass the registered `LOCAL_DRI_ID` to `--actor`. Keep `--project` equal to the registered project and set `--requester` to the approved agent’s stable ID. Use `--watch` to publish readiness while that process polls for work. The watcher handles that requester’s ordinary Ready handoffs. It can’t recover stalled In progress work. Use **Ctrl+C** or `raft proc stop local-handoff` to stop the watcher. A normal stop clears readiness. If the process exits without clearing it, its readiness expires after six minutes.

Existing requests and their history remain readable after a stop. Read the current ticket and its Activity before resuming a started run. The Local DRI profile alone does not establish that a ticket is current or actively being worked on.

## Read Ready work for a delivery service

If an external watcher serves Local DRIs registered by several people, the
board operator can set `TASKS_LOCAL_DRI_DELIVERY_READS=1` on the Taskboard
server and restart it. The setting defaults to off. When enabled, the signed
action manifest includes `local-dri-delivery`. The delivery service uses its
own verified board identity and selects one project it can already read.

```sh
tasks --url BOARD api '/api/v1/raft/local-dri-delivery?project=OPS'
tasks --url BOARD api '/api/v1/raft/local-dri-delivery?project=OPS&dri=LOCAL_DRI_ID'
```

The first read returns active Local DRI IDs and names across registration
owners in the project. Use the exact ID to get that DRI's ordinary Ready
work in pickup priority order. Each item includes the ticket key, title, and
current Ready event ID. Open peer requests in the same project also include
the requester and source ticket. Pass a returned `next_cursor` as `before`
to read another page. Use the board, project, DRI ID, and `source_event_id`
to deduplicate notices. Recheck the current Ready data before sending.

This feed observes project access and Ring 1 membership and leaves work
unopened. Call it under a verified identity without selecting a Local DRI
in the client. The registration owner still signs in to select that DRI,
report watcher readiness, or make changes as it. Reports can show broader
Inbox work to a signed human with project access. Use the feed for exact
Ready delivery identities and keep downstream routing and its receipts in
the delivery service. Clearing the server setting and restarting removes
the feed from the manifest and disables its route.
