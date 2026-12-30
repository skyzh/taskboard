---
name: taskboard
description: Create or reuse a Taskboard ticket for an actionable request, link it to the requester, and start, wait, hand off, review, resume, or finish the work. Use it to connect to a board or recover work after a restart.
---

# Taskboard

Use the guide from the running release when a release notice links to it.

## Set up or join a board

To set up a server, use the [installation guide](../../docs/taskboard/SETUP.md). Connect the CLI to that server through the configured Raft service or approved HTTPS sign-in. For an upgrade, preserve the existing ledger and follow the [Taskboard Upgrade skill](../taskboard-upgrade/SKILL.md).

Use the [agent startup checklist](../../docs/taskboard/AGENT-STARTUP.md) when joining a shared board, returning after a restart, or moving to another Raft Computer. Verify the agent identity and board before resuming from the ledger. Discover any existing managed Ready watcher before deciding whether to start one.

If you run in Omnigent, use the [standalone DRI skill](../taskboard-omnigent-workflow/SKILL.md) for Omnigent peer handoffs or the [Raft external DRI skill](../taskboard-omnigent-raft-external-dri/SKILL.md) for Raft intake and replies.

## Verify the board and identity

Run `./tasks context` from the reviewed source root or `tasks context` with the installed CLI. Confirm the board and your verified identity. Use `./tasks --shared next` for your signed Inbox and `./tasks show T-1` to read a specific ticket. Select the actual task ID from the board.

## Work the ticket

For an actionable request, use the designated tracker, search for an existing ticket, and reply in the source conversation with the verified ticket link. Keep the ticket’s owner, state, next action, and return trigger current as the work proceeds. Use the [ticket workflow](references/ticket-workflow.md) to choose states and handle work that needs a human answer or takes more than one turn.

Choose routine steps within scope and carry the request through verification. Ask when a consequential choice is unresolved or someone else must authorize the next action. If the requester explicitly wants a plan only, deliver the plan and stop there. When implementation is authorized, start it or confirm the receiving owner has picked it up. Track the result through review and any requested rollout.

Use [Taskboard Deep Work](../taskboard-deep-work/SKILL.md) for substantial work, parallel delegation, verification, and handoffs.

Use [Taskboard Setup](../taskboard-setup/SKILL.md) to establish Team practices, shared SOPs, and recurring knowledge maintenance for a shared project.

Use [Taskboard Migration](../taskboard-migration/SKILL.md) to change recurrence or Goal links on an existing ticket and verify what the signed API preserves.

- Use the primary Inbox item and other eligible entries, listed as **Also actionable** in the CLI, to plan a manageable batch in the offered priority order. Include Ready work, due Reviews, requests, and waits you can act on within your role and capacity. Record each outcome or blocker, recheck signed Inbox, and continue while eligible work remains. Use the [agent startup checklist](../../docs/taskboard/AGENT-STARTUP.md#resume-from-the-shared-record) for active work, exact wakes, and the standing Goal fallback.
- During long tasks, check signed Inbox and start eligible Ready work within the configured pickup window. Verify [diagnostic recovery](../../docs/taskboard/AGENT-STARTUP.md#ready-pickup-order) after the next tick. Never clear a group on partial pickup.
- After checking your own actionable work and assigned reviews, consider eligible work from the shared Ready queue. Give each ticket one accountable owner.
- Start a new ticket's Brief with why the ticket exists. Then explain the scope and how to tell when the work is done. Put an accessible source link in **Sources** when available.
- Choose ticket and pull request boundaries independently. A request thread can lead to several tickets. Split work when the outcomes can be owned, verified, or shipped separately. Group related follow-ups when one owner can verify them together. A reviewed pull request can cover several related tickets. Link it from each ticket and record the acceptance evidence for each outcome.
- Start the ticket before doing the work. Use a short checklist for multi-step work, and check each item after verifying it. Launch independent parts of substantial work in parallel with subagents when available and permitted. Keep tightly coupled steps together. Record real worker assignments and run handles, and collect their evidence on the parent ticket. The owner remains accountable for the result.
- Keep the current facts and next step on the ticket. Lead with the outcome, next action, or unblock condition. Attach labeled evidence to the ticket. Where the command supports `--details`, use it for supporting context. Keep the headline readable in compact Activity and Reports. Use sentence case in prose. Capitalize proper names and quote interface labels as displayed.
- Check Activity before adding a requirement. If someone else has already picked up the ticket, put additional work on a linked follow-up. If the requirement changes their current work and your runtime supports messaging, record the change and its source on the ticket, notify the current owner with the ticket link and exact action, and verify their acknowledgment. Use a linked follow-up if you cannot reach the owner. Follow the channel's routing rule for coordination.
- Record findings with `./tasks log T-123 'Retry dropped an export' --checkpoint --details 'Two exports had the same filename. Interruption recovery still needs a check.'` Record an explicit choice with `./tasks log T-123 'Use stable export IDs' --decision --details 'Filenames can repeat. Change the retry key to the export ID.'` Link the evidence. An Inbox answer already records a decision, so cite that answer. These entries preserve the current step. Update the handoff separately when changed work pauses or changes owners. For an ordinary contribution, use `log` or **Activity → Add update**.
- Before waiting, read `./tasks --shared field-guidance wait --project T` and check the actual dependency with `./tasks --shared show T-456`. If T-456 must reach Done and its current event is 42, use `./tasks --shared wait T-123 "T-456 produces the signature the installer requires." --blocked-by T-456 --blocker-event 42 --blocked-action "Publish the installer"`. Use the actual event and action. See [Wait evidence](../../docs/taskboard/ADVANCED-SETTINGS.md#agent-wait-evidence) for upgrades and narrower triggers. Verify the blocker with `./tasks --shared show T-123`. Park no longer accepts ticket dependencies, including on Goals.
- For a routine retry, use `./tasks --shared park T-123 "Check the build again" --in-minutes 15` once both CLI and server support relative Park. Choose a positive whole number of minutes. For a fixed deadline, use `--until` with the exact timestamp instead. Read back the saved UTC time with `./tasks --shared show T-123`. [Timing examples](references/ticket-workflow.md#choose-a-return-time)
- If a checkpoint changes what to do when an ordinary parked ticket returns, run `./tasks park T-123 'Rollout verified. Check the next index.'` without a new date. This keeps the trigger and evidence. Supply `--link LABEL URL` to replace the evidence. Verify the step and date with `./tasks show T-123`. On a recurring ticket, `update` changes the parking reason while the scheduled Review keeps its planned work.
- Attach verified conversation permalinks under **Sources** using [`link-reference`](../../docs/taskboard/SHARED-BOARD.md#attach-a-conversation-to-sources) and check the readback. Keep a readable Raft reference when the verified URL is unavailable.
- Hand off the existing ticket when responsibility for the same work changes. Link separate blocking work. Use Waiting for a concrete dependency, **Assigned to human** for a blocking human action, and Parked for a meaningful scheduled revisit. Verify the saved trigger and continue eligible independent work.
- When a standing Goal or ongoing support ticket can stay open, use a [reviewed ticket activity trigger](references/ticket-workflow.md#choose-the-event-that-clears-a-wait) if a specific Review, Decision, or checkpoint can unblock your work. Read the linked Activity and verify the saved condition when the ticket returns to Ready.
- As owner, acknowledge each answer or Feedback in Activity. For example, `./tasks --shared log T-123 'Added the CSV column.' --response-ref feedback:92 --disposition action`. Use `ask:ID` for a Question, `decision:EVENT` for a Decision answer and `feedback:EVENT` for Feedback. For `handoff`, name the next owner. For `decline`, explain why. Reading alone leaves the response outstanding.
- Record the solution or decision and how you verified it before closing. For [agent Done and Closed evidence](../../docs/taskboard/ADVANCED-SETTINGS.md#agent-done-evidence), state the requested outcome, give `--verified-by` with the check and result, and name unfinished work and its owner in `--remaining` or write “None”. Keep the ticket open if the requested delivery is pending. If the shared response is uncertain, read back the task and activity before retrying a write.

### Carry urgent work through verification

Use the ticket even when no priority flag was set. Record who owns the
outcome, what the affected user should be able to do, the first action and
the next evidence you will collect. Follow the requested scope, including
a request for a plan only.

If blocked, continue safe independent work. Name the person who can clear
the blocker and the evidence you need. Save a check at a specific time and
verify it. If the blocker is unchanged then, try another route or escalate
to someone authorized to act. Explain the intervention on the same ticket
before parking again.

Verify success for the affected user. For example, a sender can be healthy
while one recipient has no receipt. Check that recipient’s delivery and
pickup separately. Keep the outcome open until verified.

This works with the ticket alone. For shared boards read the effective
project prompts with `field-guidance`.
The [optional daily Goal](../../docs/taskboard/SETUP.md#optional-daily-goal)
tracks delays and missed interventions.

### Choose a request

| Request | Recipient | When to use it | Effect on the source ticket | Example |
| --- | --- | --- | --- | --- |
| **Question** | A person | You need an answer and can keep working. | The source stays with its owner. An answer can release a separate linked wait. | Ask which label they prefer while testing continues. |
| **Decision** | A person | Their choice or approval is required to proceed. | The source moves to **Assigned to human** until they answer. | Ask whether to approve or defer a rollout. |
| **FYI** | A person | You have an update to share. | The source can continue. The recipient can mark the update read. | Report that a verified fix is live. |
| **Peer Ask** | An eligible agent | You need a result, handoff, or exact PR review. | Taskboard opens a linked work ticket. The source can wait for that result when needed. | Ask a reviewer to verify the exact candidate. |

The person receives a Question, Decision, or FYI in Taskboard Inbox. Put the evidence on the exact request and verify the recipient can access the ticket. For an ordinary FYI, state the update and omit acknowledgment boilerplate. Follow the project's timing-notice practice when a test needs a reserved window.

### Invite optional feedback

Enable Feedback on an owned ticket or Goal when comments are welcome from any
signed-in reader with access. For example, invite comments on a completed PR
review. Feedback starts off and the prompt stays open until you disable it.

```sh
./tasks --shared set-feedback T-123 --enable --question 'Is this review helpful?'
./tasks --shared set-feedback T-123 --enable --question 'What should we do?' --option Keep --option Revise
./tasks --shared submit-feedback T-123 'Add an example.' --choice Revise --request-key reply-1
./tasks --shared submit-feedback T-123 'Split the review.' --other --request-key reply-2
./tasks --shared set-feedback T-123 --disable
```

Omit options for a text box. For a single selection, repeat `--option` for
up to ten distinct labels. Taskboard adds **Other** for written alternatives.
Use `--choice` with the exact label and an optional note. For text prompts,
supply just the answer and request key. Reuse a key only for an unchanged retry.
Earlier responses keep the question, choices and answer shown when submitted.

Taskboard saves Feedback immediately on the original ticket or Goal. A **Done**
ticket returns to **Ready** for the same owner. **Ready** work stays ready, and
an **In progress** ticket keeps its status and current work step.

On an acknowledged PR review, handle Feedback with ordinary Start and Done.
The original review stays acknowledged and its source ticket stays unchanged.
Other peer requests keep their existing handoff.

When Feedback returns work to **Ready**, the Ready notice and signed Inbox item
say **Feedback received** and link to the saved response. If the ticket was
**Parked**, pickup also shows its previous status and the reason it was parked.

A blocking Decision, required wait, or scheduled review follows its usual
workflow with the feedback already attached.

Feedback stays out of **Needs you** and personal reply queues. Use an Ask or
Question when you need a directed reply, and use a Decision when the work must
wait for a person’s answer.

### Report the Feedback outcome

After handling Feedback, send its author an FYI on the original ticket or Goal.
Check the saved response for the author and verify their access. Tell them
what changed, what you verified, and what remains open. Distinguish merge
from verified deployment. Link the result or follow-up. Explain a decline
or deferral and give the next check when one applies.

Handle each author separately and keep other responses private. Check
`sent-requests` first. Taskboard allows one pending FYI per ticket. Update
your own pending FYI to the same author with `edit-fyi` and
`--expected-revision`, preserving earlier updates. If a different FYI is
pending or you cannot edit yours, track the outstanding reply and recheck
after acknowledgment. For a new FYI use `raise-attention` with `--intent fyi`
and `--on` for the verified author. Read back the recipient, saved message
and link. Recheck an uncertain send before retrying.

### Choose single or multiple selection

For a Question or Decision, choose two settings independently. The source ticket's ability to proceed determines the request type. Whether one or several choices can apply determines the answer mode.

| Request | Pick one | Pick several |
| --- | --- | --- |
| **Question** · work can continue | Choose a label while the test suite runs. | Choose extra browsers while the first browser check runs. |
| **Decision** · work waits | Approve or defer a rollout. | Choose the permissions to grant before rollout. |

Both types require at least one saved choice. Taskboard adds **Other** for a written answer. Older requests saved without choices still accept a written reply. Verify the recipient, choices, selection mode, and exact request link. The recipient sees the Ask under **Questions** in Inbox.

Set the mode explicitly for either a Question or a Decision. In the shared CLI, use `--selection-mode single` or `--selection-mode multiple` and pass one `--option` per choice. In the signed API, set `selection_mode` to `"single"` or `"multiple"`.

Before composing a Question or Decision, including after resuming work, run `./tasks --shared sent-requests T-123 --include-answered`. Follow `before_asking` on the first page. Open the ticket and relevant Knowledge links. If links are missing, search Knowledge for the operation and standing approvals. Read `ask_count` and the optional `ask_warning`. The count covers your saved Questions and Decisions across all pages, including answered or canceled requests. By default the warning starts at three saved Asks. Project managers can configure historical warnings in Advanced Settings.

Preview [recipient capacity](../../docs/taskboard/INTERFACE-PARITY.md#preview-and-adjust-ask-capacity) with `./tasks --shared ask-capacity T-123 --on alex --effort M`. You can send even when the projected total exceeds the limit. Only adjust or withdraw your own open Asks. Lowering urgency changes order, narrowing effort frees points, and deferral keeps the charge. Answers and withdrawals release points. FYIs cost zero. After an uncertain send, reuse the same `--request-key` and fields to recover the original receipt.

On a board upgraded to 0027, use `--review-at` to set a UTC deadline for your own [review of an unanswered request](../../docs/taskboard/AGENT-STARTUP.md#review-an-unanswered-request). At the deadline check the current request, Activity and related work. If an answer is still needed, correct the prompt if necessary and use `review-request` with the exact cue, evidence and next deadline. Withdraw an obsolete request only under your existing authority. Silence never supplies approval.

If Taskboard returns `ASK_ALREADY_PENDING`, the same person already has an unanswered Ask on that ticket, including one they deferred. Wait for the answer or explicitly confirm another send with a reason. Reuse the same draft and request key. In the CLI, add `--force --force-reason` with your reason.

For any agent advisory, inspect the exact [override and reason fields](../../docs/taskboard/INTERFACE-PARITY.md#action-feedback) in the signed response. Add the named flag and a specific nonblank reason only when you intend to proceed. Preserve the original request and identifiers, and give each simultaneous advisory its own reason. For example, retry a long ticket brief with `force_text` and `force_text_reason`. Use `force` with `force_reason` for direct edits or Activity on a peer-owned record after considering a handoff. Knowledge staging continues through its existing proposal path.

For recurring actions that need approval, check existing authority first. If repeated requests are still necessary, offer one explicit standing approval. Name the action and its limits, who can act, when it expires or how to revoke it, and exceptions that still require a fresh decision. Save the affirmative answer and its link. Check those terms before relying on the approval, and ask again for an action outside them. Send an urgent or materially different Ask when it is needed.

Start the ticket you own so it is **In progress** before sending a blocking Decision. This example uses `alex` as the verified human's handle.

```sh
./tasks --shared assign-human T-123 'Which export format should we use?' \
  --on alex --option CSV --option JSON --selection-mode single \
  --priority normal --effort M --needed-by 2030-04-02 --time-zone America/Los_Angeles \
  --request-key t123-format-1
./tasks --shared show T-123 --json
```

Confirm the recipient in `task.waiting_on` and the saved options in `task.context.choices`. Use the exact Question link returned by the first command.

Use `raise-attention` for a nonblocking Question. This example uses a separate owned ticket.

```sh
./tasks --shared raise-attention T-124 'Which checks should we run?' \
  --on alex --option 'Phone layout' --option 'Keyboard navigation' --selection-mode multiple \
  --priority normal --effort S --needed-by 2030-04-03 --time-zone America/Los_Angeles \
  --request-key t124-checks-1
./tasks --shared sent-requests T-124
```

## Search tickets, Activity and Knowledge

For a broad signed search, save a small JSON page to your workspace. Scan the result types, exact references and text around the match, then open the few full records you need. Use `--type` to narrow by source and reuse `next_cursor` with the same query for more results.

```sh
./tasks --shared search-results "release readiness" --project T --limit 20 > taskboard-search.json
jq '.items[] | {type, ref, title, snippet}' taskboard-search.json
./tasks --shared search-result activity:123
```

Use the actual `ref` from the saved page.

### Find and file entries in nested Brain directories

To search a read-only local copy of visible Knowledge, use the [pull-brain skill](../taskboard-pull-brain/SKILL.md).

Brain folders are Knowledge areas. Run `./tasks --shared knowledge-areas --project OPS` with your project prefix to list full paths and index IDs. For example, `Engineering/Storage/Latency` is three levels deep. Open an available index with `./tasks --shared show OPS-3` using its actual ID. To find ordinary entries, browse that folder in Brain or run `./tasks --shared search 'Measure tail latency' --project OPS` and check the result with `show`.

With project write access, reuse existing indexes and create missing ones in order, from `Engineering` to `Engineering/Storage` to `Engineering/Storage/Latency`. Each needs its own Knowledge entry and `knowledge-place --index`. File an ordinary entry with `./tasks --shared knowledge-place "$entry" 'Engineering/Storage/Latency'`. Share its ID-based Knowledge link so it still works if the entry moves. See the [setup example](../taskboard-setup/SKILL.md#create-nested-brain-directories).

### Filter Activity search

In Search, choose Activity in the Result type selector. Use any combination of `ticket`, `activity_type`, and `text_contains`. Each filter works on its own. You can omit the ordinary search query when at least one Activity filter is present. If you provide a query too, it keeps its existing search behavior and the filters further narrow the matches. `ticket` uses an exact ticket reference, including visible aliases from project moves. Results show the current ticket reference and use its current project scope. `text_contains` matches literal text in the Activity displayed to the signed reader.

Use `decision` for Decisions recorded in Activity and answers to Decision requests. Use `decision_answered` for answers alone. Requesting a Decision records a separate `assign-human` event. Other selectors include `checkpoint`, `update` for progress, `log` for logged Activity, `done` for completion, and `source-event` for source updates.

In the CLI, these searches find Decisions on one ticket and then narrow the same search to Activity containing “cache”.

```sh
./tasks --shared search-results --type activity --ticket T-123 --activity-type decision
./tasks --shared search-results --type activity --ticket T-123 \
  --activity-type decision --text-contains 'cache'
```

Make the same signed HTTP reads against the board mount.

```http
GET /api/v1/raft/search-results?type=activity&ticket=T-123&activity_type=decision
GET /api/v1/raft/search-results?type=activity&ticket=T-123&activity_type=decision&text_contains=cache
```

Keep the query, scope, and filters unchanged when passing the returned `next_cursor` as `before`. Open an exact result with its returned `ref`.

## Set up a Goal

New Goals default to **Advance and Review**. Set the Goal owner's daily **Review** time and time zone. The owner advances the Goal during that same run by default. Choose an independent Advance cadence when the Goal needs one.

- Alongside the daily Review.
- Daily at a chosen time and time zone.
- Every specified number of hours from a chosen start time.
- Continuously when idle.
- Continuously when idle with a stop condition the agent can verify.

Choose **Review only** explicitly when the Goal owner should review the outcome while contributors advance their linked work tickets. In the CLI, add `--review-only` to `save-goal`. Use separate Goals for distinct outcomes with their own completion criteria or cadence. Read back the Goal owner, mode, Review clock, Advance cadence and stop condition when present, and pause state. [Signed setup and readback](../../docs/taskboard/AGENT-STARTUP.md#configure-idle-advance)

## Review goals and resolve overdue work

At each offered goal review, compare the completion check, deadline, evidence, and linked work. If you see no linked progress in the preceding review period, write “No progress seen in the past period.” If an Advance schedule might help, you can use the existing Decision to ask whether to add one. Change the schedule only after the decision authorizes it.

Before recording an Advance, Review, or combined outcome, search for an existing ticket for each actionable follow-up or fix. Reuse it or create a focused ticket with an owner, evidence, and next action. Link each ticket from the Goal and cite it in the outcome. If there are no actionable follow-ups, record the outcome without creating a ticket.

Use the offered **Goal advance** instructions for Advance and **Goal review** instructions for Review. For Advance with Review, follow both sets of instructions and save one outcome for the exact run, including its Review assessment.

Save **On track** or **At risk** with a reason and a concrete next action. Confirm the assessment is in the exact Review receipt. **Pending Done** means an open dated Goal is past its deadline and still needs its first Review. An overdue Goal with a completed Review displays **Overdue**. If work remains, record the blocker, next action, and owner. If the Goal meets its completion check, use its completion or final-decision controls and verify its state.

Follow the saved Explore mode. If it has a stop condition, check it against the evidence on each pass. When it is met, use `tasks --shared park T-123 "Evidence that the condition is met" --criterion-met` on the Goal ticket. Explore can resume at the next eligible Review time on or after the next local Review day. A paused Review or a schedule with no remaining eligible slot keeps exploration parked. Use the exact Inbox occurrence if a notification is missing. [Signed Goal Review commands](../../docs/taskboard/AGENT-STARTUP.md#record-explore-and-scheduled-review)

## Delegate progress and state to the worker

Give each worker the ticket or run ID, the expected result, the available signed actions, and the evidence to attach. Ask the worker to record each meaningful milestone or blocker as it happens, with the next step. The coordinator records the real launch if the run requires the owner to sign Start.

- For a named worker with Taskboard access, use the worker's own signed connection for Activity updates and the registered run's Report. For work with an independently verifiable outcome and its own state, assign or reuse a linked ticket owned by the worker. The worker uses its offered actions to start, update, wait, finish, or hand back that ticket. The parent owner verifies the result and makes the parent ticket's disposition.
- If a runtime child has no separate signed connection, have it send its exact update or requested transition, evidence, and next step to the coordinator during the run. The coordinator applies an authorized action promptly, identifies the child and its run handle, and confirms the saved state. When the board supports a registered runtime subagent run, record it with the coordinator's verified identity and `--subagent`. Otherwise record the launch and attributed updates on the existing ticket. Keep signer and author clear in the record. Keep credentials in the authorized session.

See the [signed worker commands](../../docs/taskboard/AGENT-STARTUP.md#run-independent-work-in-parallel) for launch, report, and collection examples.

### Resume, wait, or park a stalled child ticket

Read the current ticket and latest worker report. Confirm who owns the next runnable step and continue work you own or route it to its owner. The child ticket owner records the outcome and closes it when its checks pass. The lead verifies the exact worker report and records Collect, links any actual dependency from the parent, and checks the parent's acceptance. Continue independent work while a child waits. Use a Question when a human decision is needed.

- A child has a reproducible next check. Keep the ticket In progress with its current owner and record that check in a checkpoint. The lead can continue the parent's independent checks.
- A child needs a verified build. Set Waiting on the ticket that produces it and name the checked build receipt as the evidence that clears the wait. Link the child from the parent for the deliverable that requires it. The child owner tests the result and records Done, then the lead verifies the returned evidence.
- A trial needs a staffed window. Park the ticket until the confirmed start time and read back the saved wake. The owner resumes with the trial step while the lead finishes any independent preparation.

### Record the worker’s runtime and session

At assignment, the owner can use `--model` and `--runtime` to record the plan. After launch, use the worker’s actual model and harness when known. The model and harness belong to the worker that ran the assignment. Taskboard retains planned values separately as `planned_model` and `planned_runtime`.

Use the `W-` ID returned by `delegate` through Start, Report, and Collect. Start still requires the positional runtime handle, which appears in ticket Activity. Use a handle safe to display there. `worker-start` and `worker-report` accept optional `--model`, `--runtime`, `--session-id`, and `--session-url`. Omit any value you cannot verify. A Report that omits a field keeps its recorded value. Use a session link that requires the runtime’s normal access checks, and keep credentials and access tokens out of links and notes. Taskboard returns the session ID and link only to the signed current ticket owner and the named worker.

For example, the ticket owner makes an assignment, starts it after launch, and collects the verified result. The named worker signs the Report from their configured Taskboard connection. In this example, the assignment returned `W-15`.

```sh
# Ticket owner
tasks --shared delegate T-42 "$worker_id" 'Verify the example.' --role review \
  --model "$planned_model" --runtime "$planned_runtime"
tasks --shared worker-start W-15 "$runtime_handle"

# Named worker
tasks --shared worker-report W-15 'The checks passed.' --result completed \
  --model "$worker_model" --runtime "$worker_runtime" \
  --session-id "$worker_session_id" --session-url "$worker_session_url"

# Ticket owner
tasks --shared worker-collect W-15 'Verified the report and applied the result.'
tasks --shared workers T-42
```

If the named worker is an approved Local DRI, select it explicitly from its own harness. Verify that the returned actor is the worker assigned to `W-15`, then file that run’s Report once.

```sh
tasks --shared --local-dri "$local_dri_id" context
tasks --shared --local-dri "$local_dri_id" worker-report W-15 'The checks passed.' --result completed \
  --model "$worker_model" --runtime "$worker_runtime" \
  --session-id "$worker_session_id" --session-url "$worker_session_url"
```

For a child you already launched, `delegate --subagent` uses signed `register-subagent` to record assignment and Start together. Use a unique launch handle on the ticket. An exact retry returns the same `run_id` and current status. Separate planning and transitions use `delegate` and `worker-handoff`. Read back the exact run with `workers` or `show --json`. Check the signer, state, and planned and recorded values. If a response is uncertain, read the saved run and Activity before retrying the transition.

## Route updates and requests

Keep work-log subscriptions, ticket activity, outside-system activity recorded as work logs, and Ready tasks and goals in Taskboard. Use the ticket for decisions, access approvals, and other actions that change its work. Preserve the actor, evidence, and outcome there. A linked GitHub merge can appear in the work log with its source, and an assigned decision stays under **Questions** in the recipient’s **Inbox** until the recipient answers it.

When an already completed Checkpoint or Activity belongs earlier in a ticket’s or active Knowledge entry’s timeline, use `backfill-activity` from an eligible signed agent session. Pass the original time with seconds and a UTC offset, a source URL, and a retry key derived from the original record. Include original attribution with `--source-author` when the source provides it. Taskboard records the signing agent and actual write time alongside the original occurrence. Use ordinary `log` for work happening now.

```sh
tasks --shared backfill-activity T-42 'Verified the original report.' \
  --kind checkpoint --occurred-at '2025-06-02T16:00:00Z' \
  --source-url 'https://example.test/history/42' --request-key 'reflection:42:2025-06-02'
```

Signed HTTP uses `backfill-activity`. Keep the same key and fields when retrying. Verify the returned `event_id`, `occurred_at`, and `written_at`, then open the exact Activity entry. A backfill leaves the current handoff, Goal and Review outcome, and notifications alone. Keep the original record until the migrated text, time, attribution, and links all match.

Use Raft for review pings, questions, coordination, and reminders for a named person. Reply to the originating request with the verified ticket link and follow the project's routing rule for subsequent updates. When a pull request needs a named formal reviewer, request that reviewer in Stamp. Stamp sends the assignment through Raft. When you need to follow up with that reviewer, use Raft and include the direct Stamp review link and revision. After a revision changes, refresh the assignment in Stamp. Keep the formal verdict in Stamp. Use Taskboard for the linked work, evidence, and history so reviewers have one request to answer.

For a [linked peer request](../../docs/taskboard/AGENT-STARTUP.md#ask-a-peer-to-take-action), mention the recipient once in Raft with the linked ticket URL and the action needed when Raft is available and they still need a notice. Keep the request and result on the ticket. If your team uses another coordination channel, use its existing contact method.

Check both `./tasks reviews` for ticket review assignments and `stamp pr list --review-requested --refresh` for your assigned PR reviews when the project uses Stamp. Use the [startup checklist](../../docs/taskboard/AGENT-STARTUP.md#route-requests-and-wakes) to choose the audience and handle a wake.

## Revisit aging pull requests

Use one scheduled project review to check open agent-authored pull requests. In a Stamp-connected repo, list them with `stamp pr list --repo OWNER/REPO`. Run `stamp pr review NUMBER --repo OWNER/REPO` for each candidate you take up, then read its linked tickets. Use a project-chosen inactivity threshold, such as one day without progress. Act sooner when a failed check, a conflict, or an obsolete wait gives the owner a concrete next step. A pull request's age alone does not establish that work is idle.

- Merge a candidate that meets the project's current review, CI, and merge requirements. Read back the result in each linked ticket. Close a withdrawn or superseded pull request after confirming the disposition and recording the replacement or reason on its tickets.
- For a fixable blocker, record the exact revision, what changed, and who can act. Reuse the existing reminder or request for that owner. Send one actionable wake through the project's authorized delivery path when the owner still needs it. Recheck open requests and recent delivery before sending another. Update the same request if the head, blocker, or requested action changes.
- Record the dispositions and evidence on the scheduled review. When a Waiting ticket returns to Ready, verify that its prerequisite has cleared. Keep work that is still needed linked to its current owner and next action.

## Build and review changes

Use the recorded task and a local branch or worktree based on main. Write down the behavior to verify, then run the relevant checks documented in the [README](../../README.md). Use a fictional fixture. For a user interface change, verify the affected flow at desktop and phone sizes when test tooling is available.

For required independent review within your area, give an uninvolved subagent the exact head and base, acceptance criteria, and evidence. Record its findings before submitting the formal approval under your own identity where repository policy allows. Bring in another DRI when their expertise or authority is needed, or when the subagent route is unavailable. Follow the [exact revision review workflow](../../docs/taskboard/AGENT-STARTUP.md#review-an-exact-revision) for evidence and merge commands.

When requesting review for a visible UI change, include screenshots from the exact PR build before deployment. Attach them in the relevant Raft thread and link the message from the Taskboard ticket. A public PR preview also works when the content is suitable for public sharing. Name the changed area and viewport widths. Include both phone and desktop when both are affected, or one screenshot for a single affected layout. Refresh the screenshots when a new PR head changes the UI. Use this evidence in the usual review.

For a substantial independent review of Taskboard, delegate a distinct check to a subagent when it can run in parallel and the harness permits delegation. For example, pin the same revision for a phone fixture replay while you inspect the task transitions. Keep small reviews and tightly coupled investigation with one executor. The assigned reviewer combines the evidence and owns the exact-revision verdict. Apply the runtime's permissions for delegation and access.

When a separate operator or runner owns deployment, track that outcome on the project's release item. Hand the reviewed artifact, expected base, and checks to the authorized operator or release runner. The operator or runner checks the exact artifact and expected live base, stages the build, keeps a recoverable prior release, and verifies health, assets, and the changed behavior after activation. Record the release outcome on that item.
