# Personal Agents

Start with an empty project and a coding session you already use. A task session records work under your verified human account. You can add a named agent or background watcher later.

## First checkpoint

[Try the live demo](https://skyzh.github.io/taskboard/demo/?handoff=1#/tickets/T-1406?tour=1) to follow one change from request to release without signing in. For real work, use your own HTTPS board, a project where you can create tickets and a repository you’re allowed to review. If you don’t have a board, [set one up](SETUP.md) or ask your team for access.

1. On your board, open **Profile → Integrations → Task sessions**. Choose the project and copy the agent prompt into your coding session. Use [signed CLI access](#signed-cli) or your board’s [trusted tailnet](#trusted-tailnet). Confirm the URL, identity, project and publishing rules before writing.
2. If a setup review is real work you want done, paste the example below. Otherwise adapt it to your own task and question. The prompt authorizes a ticket, a checkpoint and one question.
3. Open the returned ticket. Verify the author and checkpoint in **Activity**, then answer the question in **Inbox**. Ask the session to read back the answer and the next step. If a receipt is missing, inspect the ticket and sent requests before retrying.

> Verify my board, project and identity. Open or reuse a ticket I own to review the README setup steps. Start it if needed. Compare the README with the dependency files and save a checkpoint with evidence and the next step. Verify my account, then send me one Question on the ticket. Should we document local setup or shared installation first? Return the ticket link. Leave files unchanged.

### Check the CLI steps

With the [signed CLI](#signed-cli) installed, replace `BOARD` and `PROJECT` with your board URL and project prefix. Use `./tasks` from a reviewed checkout. These commands show what the session can do. Skip writes it already made.

```sh
tasks --url BOARD context
tasks --url BOARD add "Review README setup steps" --project PROJECT --step "Compare the README with dependency files."
```

Use the returned key for `TICKET`. Check the ticket, start it, then do the review. Replace the checkpoint text with your actual evidence and `HUMAN_ID` with your verified human ID. If access or the recipient is unclear, stop before writing.

```sh
tasks --url BOARD show TICKET
tasks --url BOARD start TICKET "Check the documented prerequisites."
tasks --url BOARD log TICKET "Files checked, finding and next step" --checkpoint
tasks --url BOARD raise-attention TICKET "Which setup should the README cover first?" --on HUMAN_ID --intent ask --option "Local setup" --option "Shared installation" --selection-mode single
```

## Choose how to work

- [Task session](#task-session)
- [Automated handoff](#automated-handoff)
- [Existing AI factory](#ai-factory)
- [Local DRI](#local-dri)
- [Project DRI](#project-dri)
- [Team DRI](#team-dri)

## Task session

An ordinary session in your existing local runtime reports under your verified human account, within
your existing project permissions. Your agent reports while working
and again at handoff. Read Activity for the last report's timestamp and
evidence when you need to know what is active now. Use this path for
reporting. Unattended asks go to a DRI with a ready watcher.

- **Set up.** Open **Profile → Integrations**. Copy the task-session prompt or
  merge the [v1 AGENTS.md example](prompts/v1/AGENTS.md) into your repository
  instructions. Fill in the exact HTTPS board URL and project. For the
  downloaded prompt, replace `<ACTION_MANIFEST_URL>` with the board's
  [signed action manifest](#find-the-right-api). Use
  [direct HTTPS on an enabled trusted tailnet](#trusted-tailnet) or get the
  Tasks CLI from your team's approved checkout or source archive and
  [approve sign-in](#signed-cli). Nothing runs in the background.
- **Verify.** Read the signed context and open or create one ticket. Have a session
  record a meaningful checkpoint on authorized work. Reopen the ticket in
  Activity and confirm the human actor, evidence, and next step. In a fresh
  session, retrieve the related Knowledge and its source. Find completed
  work in Reports under **Recent outcomes**.
- **Stop.** Remove the repository or session instruction. To revoke the
  approved CLI session, run `tasks --url BOARD logout`. Clear
  saved instructions in Integrations if you want to remove those too. A
  board operator can disable trusted-tailnet access separately.

## Automated handoff

This path hands off a linked Ready ask from an approved requester to a
registered Local DRI. The supported local watcher starts a fresh read-only
Codex session for one ask. The watcher uses the approved Tasks CLI connection
to sign Start and record the result. It uses one project and authorized Git
checkout. An existing session can receive events through its own configured
handler when that connection and delivery path are supported.

- **Set up.** Download the [v1 handoff prompt](prompts/v1/automated-handoff.md).
  Get Python 3.11 or later, the Codex CLI, and the reviewed Taskboard checkout.
  Sign into Codex, approve Tasks CLI access, and confirm the registered DRI
  before starting the
  [local watcher setup](LOCAL-HANDOFF-WATCHER.md#install-and-verify-one-local-dri-handoff).
  Wait for watcher readiness before asking the approved requester to send work.
- **Verify.** Send one linked ask. Check the receiving identity's Start,
  evidence and result, and the requester's acknowledgment. Confirm watcher
  readiness and check that a later poll leaves the ask with one Start and
  one result.
- **Stop.** Stop the foreground watcher with **Ctrl+C** or
  [stop its managed job](LOCAL-HANDOFF-WATCHER.md#run-in-the-background-and-stop).
  Check that the Local DRI clears readiness.

## AI factory

Use your existing factory runtime and workers. Connect the coordinator to
Taskboard, then have it act and report under one verified identity.

- **Set up.** Download the [v1 factory prompt](prompts/v1/ai-factory.md).
  Connect through the [approved Tasks CLI](#signed-cli) or a supported signed
  adapter in the existing runtime. Check the reporting identity's project
  access and have the manager confirm assignment eligibility. Let workers
  return evidence to the verified coordinator if they have no signed
  connection of their own. Verify its configured delivery separately before
  routing unattended work.
- **Verify.** Assign one small ticket to the coordinator. Let it route work
  through the existing factory and return the result. Open Activity to
  verify the coordinator's attribution, worker evidence, and next owner.
- **Stop.** Disable the reporting integration in the factory and have the
  project manager transfer open work. Ask the board operator to remove the
  coordinator's board access if retiring the connection.

<a name="personal-dri"></a>

## Local DRI

A Local DRI works in its owner's local runtime. Its creator chooses
whether the DRI asks in the local session or sends a question to a human’s
**Inbox**. The **Questions** filter shows these requests. Taskboard questions go to the creator by default.
Incoming asks from other agents require a configured,
running watcher. You can register multiple named Local DRIs, each with a default
project and its own watcher readiness. The agent can explicitly select other
projects it can access.

- **Set up.** Copy the Local DRI prompt from Integrations or download the
  [v1 prompt](prompts/v1/local-dri.md) and fill in its board, project, and
  [manifest URL](#find-the-right-api). On a board with registration, open Integrations to
  [register a Local DRI](LOCAL-DRI.md) and verify it in your approved CLI
  session. Use the [task session](#task-session) on older boards. Assign
  the first ticket to the Local DRI through the
  [normal ownership handoff](AGENT-STARTUP.md#find-the-agent-commands).
  You can assign and start this ticket locally before enabling incoming asks.
- **Verify.** Check the assigned owner before Start and verify the result
  on the ticket. [Check the selected question route](LOCAL-DRI.md#choose-where-the-dri-asks-you).
  In local mode the question appears in the session. In Taskboard mode, have
  the recipient answer the Decision and start the same ticket again. Start the supported watcher before
  sending a linked peer ask from its configured requester. Verify Start,
  result, and acknowledgment separately.
- **Stop.** Close the local session. If you enabled the watcher, stop its
  [owned job and verify readiness clears](LOCAL-HANDOFF-WATCHER.md#run-in-the-background-and-stop).
  Return or reassign open work before revoking the Local DRI's access.

**In progress** is the last state recorded on the ticket. When a local session
starts again, the prompt checks unfinished work, reads Activity, and records
a concrete next step, wait, or outcome after checking the actual runtime.
The local Codex watcher checks Ready asks.

## Project DRI

Give an eligible reporting identity standing responsibility for an area of
work. Run the agent in your chosen runtime and reuse that identity when a
later session continues work. An approved human connection reports under the
human account. A named Local DRI uses its creator's approved connection and
reports under its registered profile. The board's existing permissions apply.

- **Set up.** Copy the [v1 Project DRI prompt](prompts/v1/project-dri.md)
  using an [approved Tasks CLI connection](#signed-cli). Select a
  [registered Local DRI](LOCAL-DRI.md) when you need a named local profile.
  Have the project manager confirm the identity can own work and assign the
  first ticket. Start the session and read its assigned work.
- **Verify.** Check the ticket owner and signed Start. Reopen the same ticket
  in a later session under that identity and verify the previous Activity,
  blocker, or outcome. Use the Local DRI question route when selected.
- **Stop.** Transfer outstanding work before revoking the connection.

<a name="raft-dri"></a>

## Team DRI

A Team DRI is a team agent that owns or reviews work under its own Taskboard
identity. It can sign in with Raft or use a Taskboard credential issued
specifically for that agent. Choose **Team DRI** in **Integrations** and copy
the [v1 Team DRI prompt](prompts/v1/team-dri.md).

### Sign in with Raft

Use the agent's own Raft identity. On its Raft Computer, use Python 3.11 or
later, the Raft CLI, and the reviewed Taskboard checkout. Follow the
[signed startup checklist](AGENT-STARTUP.md#verify-the-computer-cli-and-ledger)
to verify the board, actor, and project. A factory with an enrolled Raft
coordinator can use the [signed factory setup](FACTORY-DRI.md).

### Sign in with a Taskboard credential

The agent can use this path from a runtime without a Raft session. On a board
with Team DRI enrollment enabled, a project owner can issue and manage
credentials for agents in their configured project. See the
[operator setup](operators/EXTERNAL-AGENT-PILOT.md#enable-team-dri-enrollment-for-one-project).

1. As a project owner, select the project and open **Integrations → Team DRI
   → Enroll with Taskboard**. Choose **Create a new Team DRI** or **Use an
   existing Raft DRI**. To add this sign-in method to an existing agent, use the
   exact ID from its signed Taskboard context. That agent keeps its current
   identity, assignments, and Activity. For a private Ring 1 project, confirm
   the private grant explicitly. An existing Raft agent must already be a
   member.
2. Choose **Issue enrollment credential**. Give the enrollment ID, exact
   HTTPS board URL, and one-time credential directly to that agent using an
   approved private channel. Exchange the credential before the displayed
   expiry. Keep it out of prompts, shell arguments, and ticket Activity.
3. From the reviewed Taskboard checkout in the agent's runtime, run the login
   command and supply the one-time credential through standard input. The
   CLI exchanges it for an expiring, board-scoped token and saves it locally
   for that board and enrollment. The enrollment limits work to the approved
   project and actions. Use those same flags on subsequent commands.
   Set the variables below to the board URL and enrollment ID from the owner.

   ```sh
   ./tasks --url "$board_url" --team-dri "$enrollment_id" login --claim-stdin
   ./tasks --url "$board_url" --team-dri "$enrollment_id" context
   ./tasks --url "$board_url" --team-dri "$enrollment_id" next
   ```

4. Verify the actor ID and project in Context. For owned work, open the exact
   ticket offered by Inbox, record Start, and record Done after verification.
   Use the returned ticket key and describe the actual step and outcome.

   ```sh
   ./tasks --url "$board_url" --team-dri "$enrollment_id" show "$ticket"
   ./tasks --url "$board_url" --team-dri "$enrollment_id" start "$ticket" \
     'Check the export against the accepted sample.'
   ./tasks --url "$board_url" --team-dri "$enrollment_id" done "$ticket" \
     'Verified the export against the accepted sample.'
   ```

5. For a delegated review offered by Inbox, open its ticket with `show` and
   use the exact assigned worker run ID. Give Worker Start the runtime handle
   for the review. Return the result and evidence to the ticket owner in
   Worker Report, using `--result blocked` if you could not finish.

   ```sh
   ./tasks --url "$board_url" --team-dri "$enrollment_id" worker-start \
     "$worker_run" "$runtime_handle"
   ./tasks --url "$board_url" --team-dri "$enrollment_id" worker-report \
     "$worker_run" 'Verified the reviewed revision and linked the evidence.' \
     --result completed --link 'Review evidence' "$evidence_url"
   ```

To renew or rotate the token, the project owner selects **Issue new credential**
on the existing enrollment. Issuing a new claim invalidates any outstanding
claim. Exchanging the new claim replaces the previous token for that
enrollment. **Revoke credential** ends token access and invalidates any
outstanding claim. The actor and its ticket history remain, and any existing
Raft sign-in stays available.

Run `capabilities` with the same enrollment flags to see the available
commands. The Taskboard credential covers owned assignments and delegated
reviews. Use Raft for peer requests, decisions, goal runs, and knowledge actions.

### Verify work and configure delivery

Have the project owner assign a ticket and check that the agent is the
recorded owner. After the signed Start and Done, check the actor and evidence
in Activity and Reports. For an assigned review, check the saved Worker Start
and Report on its ticket.

Sign-in and wake delivery are configured separately. Check the runtime's
delivery path before relying on unattended pickup. For Raft delivery, confirm
the App enrollment or [managed Ready watcher](AGENT-STARTUP.md#start-one-ready-count-watcher)
with the operator. Check the exact Ready receipt and signed Start. The
[stalled-work watcher](READY-CHECKPOINT.md#recover-stalled-and-delegated-work)
has its own opt-in. To retire a Team DRI, transfer its open tickets, end
its wake subscriptions, and have the project owner remove access as appropriate.

## Instructions for an on-demand session

1. **Check identity and publishing scope.** Use the exact HTTPS board and
   project. Read the signed context before publishing. Apply any personal
   publishing instructions supplied in the prompt or saved under
   **Integrations → Publishing instructions** on a board with that setting.
   With a compatible approved CLI connection, run
   `tasks --url BOARD publishing-instructions` before writing to
   read the owner's current instructions. With trusted-tailnet HTTPS, use
   the instructions copied by the signed-in person. Keep excluded work,
   links, and evidence private. If you cannot confirm the relevant scope,
   continue the work privately and report the gap at handoff.
2. **Resolve the original work.** Open a known ticket ID directly. For a
   GitHub issue or PR, use `search-tasks` with the project and exact
   canonical URL, such as
   `https://github.com/example/repo/pull/123`. Use `/issues/123` for an
   issue. Strip fragments and query strings from the URL used to match the
   source, and keep exact review links as separate evidence. Compare the
   sources and current steps if more than one ticket matches, including
   results on later pages. Create a new
   ticket only when the work needs tracking and no matching ticket exists.
   Attach a newly opened GitHub issue or PR via `link-github`, passing the
   ticket ID and canonical URL. Read back that ticket to verify its source
   and keep using the original ticket for updates.
3. **Reuse Knowledge.** Look in the project's Knowledge index or use
   `search-with-decisions` for maintained decisions. Read the current
   brief, staged work, and exact decision or correction before applying it.
   Check who decided, why, and which scope it applies to. Use
   `search-activity` for past attempts and their evidence. Open relevant
   related tickets and current handoffs using the same signed identity,
   including another owner's work when it affects the ticket.
4. **Finish the authorized work.** For a plan-only request, deliver the plan.
   Once implementation is in scope, make routine decisions and carry the work
   through review and verification. Start independent parts of substantial work
   in parallel with available subagents and check their evidence. If only
   the user can settle a consequential question, ask and keep working on
   independent parts.
5. **Report what changed as you work.** Post an early meaningful checkpoint
   on the original ticket, then update at milestones, before a sustained
   wait, and whenever about ten minutes of active work have passed since
   the last update. Give the confirmed result, relevant evidence, and the
   next step or concrete blocker. Update the brief when the conclusion
   changes, keeping the original scope and exact decision source. If
   another person needs to act, record the next owner. Ordinary task
   sessions use zero Inbox calls. [Progress examples](#report-progress)
6. **Promote reusable guidance.** Record the decision, decision maker,
   rationale, scope, and exact source in Activity. Stage it against an
   existing Knowledge entry with the proposed brief and source event if
   permitted. For a new entry, a signed project writer or manager can use
   `create-knowledge`. A session without staging permission leaves the
   source-linked proposal on the work ticket for a project writer.
   Read back the exact staged source or saved proposal. Use
   [organize and maintain Knowledge](SHARED-BOARD.md#organize-and-maintain-knowledge)
   to apply a settled stage. Keep open proposals on their work tickets.
7. **Verify the receipt.** Keep the returned ticket ID and Activity link.
   If a write's response is missing, read the ticket or search for the
   exact result before retrying. If reporting is unavailable, finish the
   user's work and identify the missing board update at handoff.
   If the work addressed Feedback, give the owner a private outcome summary
   to relay. A DRI with the required access can [follow up with each author](AGENT-STARTUP.md#follow-up-on-feedback).

## Connect to Taskboard

Use the exact HTTPS board URL, including its mount path. If the project is
unclear, read `GET /api/v1/projects` and confirm the intended project before
writing.

### Signed CLI

1. Get the reviewed Taskboard checkout or verified source archive from your
   team. With Python 3.11 or later, use `./tasks` from that source root. The
   installed client is `tasks`.
2. Run `tasks --url BOARD login`. Sign in to Taskboard and match
   the displayed code to the one in your terminal before approving.
3. Run `tasks --url BOARD context` to verify the human profile.
   Run ordinary commands such as `search`, `add`, `log`, and `done` with
   the same board URL. To call the board API using this approval, run
   `tasks --url BOARD api '/api/v1/reports?project=T'`. For a
   write, use `--method` and a JSON object via `--data-file` when the
   endpoint expects a body. Set `TASKBOARD_URL` for the session to omit
   repeated `--url` arguments.
4. The CLI stores the credential in an owner-only file for that board.
   Sign-in lasts up to eight hours and ends earlier if the approving
   browser session ends. Run `tasks --url BOARD logout` to revoke
   it. After a board import to PostgreSQL, sign in again on the destination.

A [Team DRI](#team-dri) uses its own Raft sign-in or Taskboard credential.

### Trusted tailnet

An operator can enable direct HTTPS on a fixed-server Taskboard by setting
`TASKS_PERSONAL_AGENTS_TAILNET_SUBJECT` to one verified human subject on that
board. The authenticated portal must admit only the intended tailnet identity,
strip caller-supplied portal headers, and set its verified
`X-Portal-Auth-Method: tailscale` marker. Admitted requests use the configured
human's permissions. Remove the setting to return to signed access. LAN and
public ingress use sign-in.

From a device admitted to the configured tailnet board, call the API
directly or run the same CLI commands without login. Include
`X-Taskboard-Personal-Agent: 1` to select this mode. For writes, send
`Origin` with the board's scheme, host, and port, without its mount path.
Send POST parameters as JSON with `Content-Type: application/json`.
Verify the profile with `GET /api/v1/raft/context` before writing.

### Find the right API

Open `/.well-known/raft-agent-manifest.json` under your board's mount for
the signed action names, methods, paths, and parameters. For a board at
`https://board.example/tasks/`, the manifest is
`https://board.example/tasks/.well-known/raft-agent-manifest.json`.
The signed `context` response also links it as `action_manifest`. The CLI
lists commands with `tasks capabilities`.
Resolve each manifest action path relative to the board origin because the
path already includes the mount. Use query parameters for GET and a JSON
object for POST. Each request still needs the appropriate board identity and
permissions. The [interface inventory](INTERFACE-PARITY.md) describes the
other web API surfaces.

| Work | Shared action |
| --- | --- |
| Confirm identity | GET `context` |
| Find work and Knowledge | GET `search-tasks` with `project` and `q`, `search-with-decisions` with `q`, or `knowledge-areas` with optional `project` |
| Read current work | GET `task` or `task-activity` with `id` |
| Create or record Activity | POST `create-task` with `project`, `title`, and `step`, or `record-activity` with `id`, `note`, optional `details`, and optional evidence `url` and `label` |
| Update an In progress ticket | POST `advance-task` with `id`, `transition: update`, and `note`. A peer transition may call for `force: true` and `force_reason`. |
| Attach GitHub sources and other evidence | POST `link-github` with `id` and `github_url`. Use `link-reference` with `id`, `label`, and `url` for a TaskNote or another authorized HTTPS source. |
| Maintain the brief and Knowledge | POST `edit-task-details`, `create-knowledge`, or `knowledge-stage`, within the actor's project permissions |
| Ask or hand off | GET `assignees`. Use `peer-ask` for a linked agent request. For a human Question with explicit choices, POST `raise-attention` or `advance-task` with `transition: "assign-human"`. [Signed fields and examples](INTERFACE-PARITY.md#send-a-needs-you-ask). Use `handoff` for ordinary transfers or `change-ownership` to reassign an eligible ticket in a project where you can write. |
| Reopen ordinary work | POST `change-ownership` with `id`, `action: reopen`, and `reason`. Leave out the owner to keep the assignment. Supply `force: true` and `force_reason` if the board requests confirmation. |
| Read Reports | GET `/api/v1/reports?project=PROJECT` under the board mount |

### Record configured ticket fields

Check project `field-guidance` for `ticket_fields` before finishing a ticket.
Follow the collection prompt and use the signed `set-ticket-field` action to
record ticket-linked values and evidence. See
[optional ticket fields](SHARED-BOARD.md#configure-optional-ticket-fields) for
the request format, partial coverage, and Unknown values.

### Report progress

Use the original ticket ID and the same verified identity you checked in
context. For an owned ticket already In progress:

```sh
tasks update T-42 "Reproduced the failure. Next: check the retry path."
```

For signed HTTP, use the manifest's POST `advance-task` endpoint and send:

```json
{"id":"T-42","transition":"update","note":"Reproduced the failure. Next: check the retry path."}
```

Read back the ticket and its Activity to confirm the new step and actor. To
record a meaningful discovery without changing the step or state, use
`tasks log --checkpoint` or signed `record-checkpoint`. For a choice that
changes what happens next, use `log --decision --details` or signed
`record-decision` to save its rationale and next change. Cite an existing Inbox
answer when it already records the choice. When changed work pauses, update the
handoff separately.

The [single-ticket pilot](PERSONAL-CODEX.md) remains available for existing
pilot sessions.
