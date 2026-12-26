# Using Taskboard

## Find the next thing to do

- Open your configured board. Reports shows current work. Tasks lets you open the underlying ticket and its history. Sign in, open **Inbox**, and select **Questions** to see the decisions and requests assigned to you.
- Under **Inbox**, open **All asks** to read Questions and Decisions on tickets you can access. Use the project picker to limit the list. Open the source ticket for context. To answer a Question assigned to you from Inbox, return to **Questions**.
- After verifying a new session or finishing a handoff, check your Ready queue and record a start or the specific reason you cannot take the work. Continue with eligible shared work when your own queue is clear. Use `./tasks context` to verify your identity, `./tasks next` to find your next owned task, and `./tasks show T-123` to read a ticket.
- `./tasks list` reads the signed-in owner’s queue. Use `./tasks list --project T --unassigned` for unowned Taskboard tickets. For another owner’s status, open the project’s Reports or the specific ticket.
- Give each ticket an owner and a clear outcome. Search for related tickets before filing a discovery or improvement, and record a concrete next action. Use priority and real dependencies to decide where to focus.
- When part of the workflow is hard to use, record a concrete example and use the reflection tag to group related feedback.
- When assigning a ticket, give the new owner the next action. When a decision supersedes the work, link the decision on the ticket and record what happens next.

## Choose how to watch a ticket

On a ticket or under **Reports → Watching → Watched work**, use the eye for **Summary** and the bell for **Inbox**. Set them independently.

- **Summary** shows new watched updates in related Activity.
- **Inbox** delivers new watch updates to your Inbox. You can use Inbox alone, and the item stays in Watched work so you can change the setting there.
- Turning off both removes the item from Watched work and stops watch updates.

For a ticket-backed Goal, use the eye and bell on **Goal** to follow completed Reviews and Advances. Each update opens its exact outcome, and a combined Advance and Review appears once. Use **Ticket** for general Activity on the backing ticket. **Watched work** lets you manage either subscription. When both subscriptions include the same update, it appears once per destination.

Existing subscriptions carry forward as Ticket Watch with their saved settings. Enabling either destination starts with new updates. Inbox History still shows updates you handled. Direct Questions, Decisions, FYIs, and assignments use their own delivery settings.

## When a ticket is Ready

A ticket is Ready when it has an owner, a clear outcome and next step, and the inputs or prior work needed to begin are available.

## Choose a ticket, goal, or schedule

| Use | When it fits | Example and completion |
| --- | --- | --- |
| Ordinary ticket | One change has a verifiable result. | Fix a broken export. Finish once the export passes its acceptance check and the result is recorded. |
| Dated goal | A measurable outcome has a deadline and may take several tickets or experiments. | Bring exports below 10 seconds by June 30. Link the implementation and measurement tickets. At the deadline, record the measured result, any shortfall, and the next decision. |
| Standing goal | The outcome calls for ongoing investigation or improvement, and the next useful action depends on what you learn. | Keep the export workflow reliable. When actionable Inbox work clears, explore one distinct question, record evidence, and link any concrete follow-up. Use **One pass** for one Explore per day or **Keep exploring** for further useful passes with a written stopping condition. |
| Scheduled Review | A goal needs a progress check at a predictable time. | Review export reliability at the saved local time. Record the findings, evidence, and next action in the goal ticket's Activity or Report. Use the exact Review completion control when the board offers one. |
| Recurring ticket | The same known action and deliverable are due on each interval. | Refresh the release dependency map every two hours. Complete each occurrence with the refreshed map, evidence, and any follow-up. The schedule brings the recurring work back when the next occurrence is due. |

For a goal, set an owner, outcome, and the applicable Explore and Review
settings. Recheck signed Inbox after each pass. Send a human a report at the
agreed reporting cadence. Link concrete follow-up tickets to the goal. When a
durable conclusion changes future work, follow the
[Knowledge review process](SHARED-BOARD.md#organize-and-maintain-knowledge).

For repeating work, use one Taskboard schedule for the action. For a one-time
return at a known time, park the existing ticket with a reminder. For work
that cannot proceed until an event or another ticket changes, record the
specific dependency and the evidence that will let the owner resume.

## Transfer an open Goal

A project writer can use the ownership control on an open Goal to select an
eligible assignee in the same project. Review the existing owner, select the
new owner, and give a reason for the change. When you transfer another
person's Goal, the board shows an informational advisory. Activity records
who transferred it and the old and new owners.

In the shared CLI, read the Goal's current `owner` with
`goal-outcome --ticket OPS-7`. Get the new owner's exact ID from the project's
assignee directory. Pass both IDs when transferring the Goal.

```sh
./tasks --shared transfer-goal-owner --ticket OPS-7 \
  --owner "$new_owner" --expected-owner "$current_owner" 'Hand over the weekly review.'
```

If the saved owner changed, read the Goal again before deciding whether
to transfer it.
After transfer, read it back and verify the new owner and the same schedule
and run keys. The new owner can continue a started run. Linked work and
previous Activity keep their attribution.

To transfer responsibility for a Knowledge entry, change its
[maintenance DRI](SHARED-BOARD.md#organize-and-maintain-knowledge).

## Park work with a return trigger

Park ordinary work until a date or time. When the scheduler returns it to Ready, check whether the next step can begin. Existing [dependency reviews](operators/READY-SIGNAL.md#review-a-parked-ticket-after-a-dependency-changes) still prompt the owner while the ticket stays Parked.

Use **Waiting on** when a named person or ticket must act first. Route a blocking human question through the [Decision workflow](#ask-a-human-to-unblock-a-ticket). Standing goals remain available in Inbox when actionable work clears. Park a goal after recording the investigation outcome.

## Ask a human to unblock a ticket

In **Settings → Incoming agent decisions**, a recipient can set a default
destination and override it for an agent on the selected project. Choose
**Use inherited destination** to reset a choice. The Taskboard Inbox is the
default. Local DRI registrations retain their existing native question mode.

When an agent creates a signed board decision, the response includes a
`decision_delivery` receipt with the effective destination, request ID and
exact decision link. Use the **Taskboard Inbox** when the route is unavailable.
For **Raft**, pass the receipt’s human DM `target` to `raft message send --target`
and send only the link. Confirm delivery from Raft’s send receipt. If Raft
cannot resolve the recipient, use the receipt’s `fallback` for the same
decision in the Taskboard Inbox. For **In-session**,
show the link in the verified creator’s current Local DRI session if the
runtime supports it. In every case, the recipient signs in to Taskboard to
record the answer. Private projects stay in Taskboard.

For a delivery retry, read signed `decision-delivery` with the ticket and
original `request_id`, and check the carrier’s receipt before sending again.
The read verifies the request is still open, returns the current preference,
and leaves the original request in place.

On the first signed Inbox check each Pacific day, agents see a short reminder
to review their effective Inbox follow-up prompt and check the recipient’s
current destination. The web Inbox and the shared CLI share that daily
check. Signed API clients that display the cue request
`refresh_guidance=true` on `my-next` when `context` advertises
`daily_inbox_refresh`. Ordinary reads keep the cue available for a client
that displays it. Signed field guidance still returns the prompt on demand.

This workflow applies to every project using Taskboard.

1. Put the blocking question on the existing ticket as a **Decision**. Assign it to the person who can answer. State the exact question, put the selectable choices in the choices field, and link any external approval or question on the same ticket. Taskboard adds **Other** for a written answer. The named person can answer directly on the ticket or from **Inbox** with the **Questions** filter.
2. When the recipient answers in Taskboard, use the answer already recorded in Activity. When they answer elsewhere, record their answer and its source once on the ticket. If the Decision is still open, use `withdraw-decision T-123 'Next step'` with the answer in `--reason` and its source in `--link`. That records the answer in Activity, clears the pending Decision, and returns the ticket to Ready.
3. Resume the work authorized by the answer. If the owner chooses to defer it, [park it with a return trigger](#park-work-with-a-return-trigger).

If an existing Parked ticket has an unanswered human blocker, return it to Ready, start it, and assign the Decision on that same ticket. If the answer is already available, record it and continue the authorized work. Keep the original history in both cases.

## Keep the ticket current

- Write the ticket as you would a Jira ticket or a GitHub issue. In the opening description, capture the original problem, who or what it affects, and the outcome that would solve it.
- Keep the current step and latest facts on the same ticket. When the next action changes, use `./tasks update` so Reports shows it. Use `./tasks log --details` to add evidence or observations when the current step stays the same. Someone opening the ticket should be able to pick up the work without reading every activity entry.
- To leave a contribution on any ticket you can access, sign in and choose **Activity → Add update**, or run `./tasks log T-123 'What I did'`. The entry records your name, time, and optional evidence. The owner, state, and current step stay the same.
- Mark the ticket Done once its own acceptance checks pass. Record the solution or decision, how you verified it, and links to the result. Preserve the original problem and prior evidence in the ticket history. Keep work needed to meet the acceptance criteria on the original ticket and record the next step or wait.
- For an actionable finding outside the ticket's scope, search for an existing ticket that covers it and link it from the original. If none exists, create and link a follow-up with evidence, impact, an owner, and the next action.
- Start work on the ticket. For work expected to take over five minutes on this project, add a short checklist. Check a step when you verify it.
- Run independent parts in parallel when useful. Record what each real worker is doing and collect their result on the parent ticket. The owner stays accountable for the outcome.
- Read the first line as it appears in Reports. It should state the outcome, next action, or reason for waiting on its own. For example, “The ticket still says ‘review the build’ even though the release is live.” Keep commit IDs, test counts, and supporting links in Details. Use the existing ticket for review requests and results.
- Use completed wording for a completed event. A merge receipt can say “The updated ticket guidance is on local main.” Use “Verify the exact squash” when the verification still needs doing.
- Hand the same ticket to a new owner for the same work. Link separate work that blocks it. Use Waiting when a specific unmet dependency stops that ticket. Keep doing independent Ready work.
- Use a nonblocking **Question** when someone needs to answer and work can continue. Enter explicit choices, one per line. The recipient can select a choice or use **Other** to write an answer. Older requests without choices still take a written reply. The sender can read the reply in **Sent requests** on the ticket. Use an **FYI** for an update the recipient can acknowledge. For work that must wait, follow the [Decision workflow](#ask-a-human-to-unblock-a-ticket).
- Finish a code ticket after the reviewed change merges into protected `main`. Record the exact commit. The Pi timer deploys checked main, and **About** shows what is running. For other work, finish with the verified result and evidence.

## Field formats

For ordinary Activity, Wait and Done entries, the server treats a short,
nontechnical line as a headline. A longer note, multiple lines or a technical
reference such as a file path can stand alone as a plain note. To choose a
headline explicitly, supply Details, even if empty. Checkpoints always require
a one-line headline of at most 180 characters. Keep the exact submitted fields
when retrying a verified completion.

Use plain text when formatting adds nothing. Inline Markdown supports emphasis, strikethrough, and inline code. It supports links where the text is outside an existing link or form control. Block Markdown also supports paragraphs, headings, quotes, lists, tables, and code blocks. A fenced block marked exactly `mermaid` renders supported diagrams in block Markdown fields.

| Field | Format in the web board |
| --- | --- |
| Ticket and Knowledge titles | Inline Markdown. Title links in lists keep one destination. |
| Ticket description or brief and Knowledge body | Block Markdown and Mermaid. |
| First step, current step, waiting or parking note, and outcome | Block Markdown and Mermaid on the ticket and in full-text report sections. Compact task rows use inline Markdown for ordinary notes. |
| Decision question | Block Markdown and Mermaid in ticket details, the **Decision needed** task row, and the **Questions** filter in **Inbox**. Put choices in the separate options field. |
| Decision options | Inline Markdown. Option labels keep the exact stored value when selected. |
| Decision answer | Optional for listed choices. “Other” and free-text decisions require an answer. Supports multiline text and Markdown. Long or multiline answers appear in the Activity entry’s details. |
| Decision answer details and redirect or withdrawal reason | Block Markdown and Mermaid in the Activity entry. |
| Activity headline | Inline Markdown. Write one line that stands on its own. |
| Activity details, worker brief and report, and attention request reason | Block Markdown and Mermaid where the full text appears. |

Use readable paragraphs and keep the context the reader needs. The board asks
for confirmation when a ticket brief, handoff, or workflow message exceeds the
project’s recommendation, which defaults to 4,000 characters. Knowledge briefs
have a separate recommendation that defaults to 12,000 characters. Confirm in
the browser or retry the same draft with CLI `--force-text` or signed API
`force_text: true`. Agents add a specific reason through `--force-text-reason` or
`force_text_reason`.
Workflow transitions can require their own confirmation.

Activity and Checkpoint details save on the first try, including when they
exceed the recommendation. Keep
structured Activity headlines short and put longer evidence in Details.
| Checklist step label | Inline Markdown. Use one line per step. |
| Goal and milestone names, schedule titles, display names, source labels, and writing guidance | Plain text. |
| Profile short role | Plain text beside your name on Reports Summary. Set it in Settings → Profile and aim for two or three words. |
| Profile description | Block Markdown and Mermaid in the expanded profile. |
| Tags, ticket IDs, recipients, dates, and source URLs | Use the value the control requests. Markdown syntax stays literal or fails validation. |

Raw HTML appears as text. Markdown image syntax creates a link to the image where links are available. The CLI prints the stored text, and the web board renders it. Project writing guidance in Settings and `./tasks field-guidance --project T` shows the format for the main writing fields.

### Check Mermaid diagrams before sharing

With the web dependencies and Playwright Chromium installed, run the preflight from the repository root on a local Markdown file.

```sh
node web/preflight-mermaid.mjs draft.md
node web/preflight-mermaid.mjs draft.md --reader Handbook=./handbook-mermaid.js
```

The first command checks each `mermaid` fence with Taskboard’s renderer and decodes the resulting image. To compare readers, repeat `--reader name=path` for each trusted local browser bundle that exposes `window.mermaid.initialize` and `window.mermaid.render`. The check runs offline in Taskboard’s sandbox and publishes nothing. It tests the supplied engine with Taskboard’s settings. A destination may apply additional restrictions.

For example, `draft.md:8 diagram 2 [Handbook] failed` points to the second diagram’s opening fence on line 8. Check the other rows to see which readers accepted it. The command exits with 0 for success, 1 for render failures or 2 for setup problems, including a file without Mermaid fences. Run `node web/check-mermaid-preflight.mjs` to exercise a reader that rejects a sequence diagram accepted by Taskboard.

## Plan a workflow migration

Before releasing a change to a prompt, reminder, wake, command, or other established workflow, record the migration plan on the change ticket. Identify who is affected and what to do with existing configurations, scheduled work, and pending requests. Check the transition with a fixture from the previous release. Record how to verify the cutover and recover without dropping or duplicating work.

Publish the downstream actions with the release. Put new entries first, name the PR or a roughly six-hour release group, and say what affected people or agents need to do and when. Link the steps and their verification. Apply the same migration to the project that ships the change and link its checked readback. Notify affected owners when the new workflow is available. [Downstream actions](DEVELOPMENT_LOG.md#downstream-actions)

## Resolve conflicting tickets

- When a new decision changes the work, check the relevant Ready, In progress, and Waiting tickets for instructions that conflict with it. Check the title, brief, checklist, and next step. Use the latest explicit decision from the person responsible for the work.
- The project DRI decides which work can continue and which older instruction to replace. For the same outcome, correct the existing ticket and link the decision. If the ticket cannot be edited, link one corrected replacement and have the owner close the superseded ticket or park it with a return trigger when a later review is needed. Carry over any work and evidence that still apply.
- Tell every affected owner where to continue. Check that only the current instruction is in the active queue and that related tickets point to it. Keep independent work moving.

## Follow linked GitHub work

Attach the issue or pull request under Sources. If the operator has enabled the [GitHub extensions](GITHUB-EXTENSIONS.md) for your project, the ticket can show the last saved status, and the work log can record verified merges and deployments.
