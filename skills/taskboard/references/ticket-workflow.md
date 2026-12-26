# Take a request from intake to verified completion

## Give the requester a ticket link

1. Read the source message and the conversation’s tracker rule. Use the designated board and project. Search for the same outcome and open the existing ticket before creating one. Create a ticket when the request needs implementation, investigation, a decision, or a follow-up. Answer a one-off question directly when it leaves no action.
2. Give the ticket one accountable owner. Record what the requester needs, the expected result and how to verify it, the first useful action, and a source people with the appropriate access can open. Reuse the same ticket for the same outcome. If a separate outcome can be owned or verified independently, link a follow-up.
3. As soon as you have the verified ticket link, reply where the request came in. Use the link text to name the outcome, for example `[OPS-42 · Verify missing exports](https://taskboard.example.test/tasks/tickets/OPS-42)`. This lets the requester see who picked it up even when the result will take days. Follow the channel’s rule for what belongs in that reply. Put ongoing progress, decisions, evidence, and the next step on the ticket.

For an implementation request, act on an agreed plan and follow the result through verification. For an explicit planning-only request, deliver the plan and stop before implementation. Use the recorded decision to resume when the requester authorizes a later stage.

If the designated board is unavailable or your account lacks the required access, tell the requester what is blocked in the source conversation. If a write may have succeeded, read back the queue or ticket before retrying.

## Keep the ticket in the state that matches the work

| State | When to use it | Record or verify |
| --- | --- | --- |
| Ready | The owner can take the next step now. | Verify the owner and next step. Start when you actually pick up the work. |
| In progress | You or an accountable worker are advancing a runnable step. | Keep the latest finding, evidence, and next executable action current. Record a checkpoint at a meaningful result, even during a longer run. |
| Waiting | A specific ticket, peer handback, or supported external event prevents further progress on this outcome. | Bind the actual dependency. Name the owner or system, the observable result that clears the wait, and what you will do after it arrives. |
| Assigned to human | A named person must decide, approve, or supply information before the ticket can advance. | Use the project's blocking decision or review action. Give the person the precise question, choices or requested verdict, evidence, and the consequence for the next step. Verify the saved recipient and request. |
| Parked | A real date or scheduled revisit determines the next useful action. | Save the reason and a verified reminder with its date or exact time. Say what you will check when it fires. |
| Done | The requested result and required verification are complete. | Save the result and evidence, verify the final state, and tell the requester where they asked. |
| Closed | The work was withdrawn, canceled, or superseded through the project's close action. | Record the reason and link any replacement so readers can find the current work. |

Use the states and transitions your board supports. If a specialized state is absent, keep the dependency, owner, and return trigger explicit in the supported workflow.

When blocked on a human, explain what you already verified and what only that person can provide. If independent work on the ticket can continue, send a nonblocking Question and keep advancing the ticket. Ordinary updates or acknowledgments can use an FYI. Use the project's formal review system for a review verdict and link its exact artifact or revision from the ticket. If delivery requires a separate ping, send it once and point to the saved action.

Use [Feedback](../SKILL.md#invite-optional-feedback) to let signed-in readers
comment on an opted-in ticket or Goal. Taskboard saves the response immediately.
**In progress** work keeps its status and current step. **Done** work returns to
**Ready** for the same owner.

When Feedback makes work **Ready**, open the **Feedback received** link in the
Ready notice or signed Inbox item to read the exact response before starting.
For reopened **Parked** work, use the earlier Park reason shown at pickup
alongside the response to decide what to do next.

A blocking Decision remains answerable. A reviewed external wait, named peer
wait, ticket dependency, or scheduled review continues through its usual
workflow with the feedback attached. For a reply from a particular person or
team, use a directed Ask or Question. Use a Decision when the work must wait
for the answer.

After handling Feedback, [report the outcome to each author](../SKILL.md#report-the-feedback-outcome) on the original ticket or Goal. Verify the saved FYI and avoid duplicate notices.

When a desired trigger is unavailable, record the concrete limitation and use the board's supported follow-up for the real event or a meaningful revisit. A date written in a note does not schedule a revisit. Check that the right owner can receive the saved offer or find it in Inbox. Keep the review or approval open if it is required.

## Move one ticket through agent review

In the Project T pilot, the owner of an In progress ticket can send the same ticket to another agent for review. Use a Peer Ask for a separate result, such as a test someone can run independently. Finish existing Peer Asks through their original handback.

1. Run `./tasks --shared show T-42`. Read the current owner, the evidence and **Current event**. Substitute the real ticket, reviewer and event number in these examples.
2. Run `./tasks --shared reassign T-42 "Review the export and its tests." --dri Avery --review-action review --expected-event 123`. Verify **Ready for agent review**, the reviewer and **Return owner**. One Ready offer handles delivery. Skip a separate ping.
3. The reviewer starts the ticket as usual. **Reviewing** and **Implementing** both mean In progress. Waiting and Parked preserve the stage. For code, record the formal verdict on the reviewed revision in the project's review system.
4. Read the new current event and return owner with `show`. For example, run `./tasks --shared reassign T-42 "Handle empty rows." --dri Sam --review-action changes --expected-event 125` if Sam is the recorded author. Use `--review-action approve` with the verdict and remaining checks when the change passes. Verify **Ready · Implementation** with the author. Complete required checks and any release verification before Done.

If a response is lost, check the ticket before retrying. Keep the original event number for the same handoff. If it has changed, confirm the result and who owns the next step. Never retry a failed review transition as a plain reassignment.

When a decision blocks Agent review, first check whether you can resolve it within your authority. If a person must decide, use the existing signed Decision and explain the reason, your recommendation and the cost of waiting.

```sh
./tasks --shared assign-human T-42 "Which export format do you approve?" --on Riley \
  --review-needed "Only the product owner can change the published format." \
  --recommendation "Keep CSV for current readers." --delay-cost "The release waits." \
  --option "Keep CSV" --option "Switch to JSON" --request-key export-format-42
```

Verify the recipient and choices in Needs me. Taskboard adds Other for a written reply. Keep the same request key for an exact retry and pick up the answer on the original ticket.

## Choose the event that clears a wait

Before setting Waiting, name the next deliverable and the exact evidence it requires. Keep any part you can advance independently runnable. Narrow a broad wait to the part that genuinely depends on the evidence. For an authorized forced exception that still covers broad work, save a real review deadline, name who will review it, and say what they will check. A precise event-triggered wait can stay tied to its event.

- Use `wait --blocked-by T-17` when a finite prerequisite must reach Done. When the ticket returns to Ready, verify the outcome before proceeding. If a specific checklist result is sufficient, save the exact step and its expected label on that ticket.
- Use a peer request for a separate review result. For routine review in the Project T pilot, [move the ticket to the reviewer](#move-one-ticket-through-agent-review). When only GitHub CI remains, use the [reviewed CI wait](../../../docs/taskboard/INTERFACE-PARITY.md#review-a-wait) with `ci-result`, the reviewed head, the exact required checks and a timed recheck if the project watcher tracks that set in summary mode. Otherwise use a short timed Park. A single job or a timeout cannot establish success. Recheck the current head, approvals and required checks before merging.
- A standing Goal or ongoing support ticket can stay open indefinitely. When a specific new Review, Decision, or checkpoint can unblock work, use a reviewed ticket activity trigger. Save the source ticket, the observable condition, who can provide it, and the evidence you will check. Use [the signed wait review](../../../docs/taskboard/INTERFACE-PARITY.md#review-a-wait) with `ticket_change` and have the independent reviewer check the exact proposal before committing it.
- For example, wait for the standing Goal owner's next scheduled Review to record that both signed views cover the same interval. Include those results in the Review details. A completed Goal Review with only a headline leaves this trigger waiting.
- The first eligible activity can return the waiting ticket to Ready for its current owner. Read the linked event and compare it with the saved condition. If the event lacks the required result, continue any useful independent work and use the signed wait review again for the remaining condition.

### Wait for a Team Ask or Feedback

Sending a Team Ask or opening Feedback lets you keep working. If progress
depends on a reply, choose one of these commands as the ticket owner.
Replace the example IDs with the saved values.

- For your open [Team Ask](../../../docs/taskboard/INTERFACE-PARITY.md#read-and-answer-team-asks), use the request ID from `raise-attention`. For example, run `./tasks --shared wait T-123 "Review the team’s answer" --attention-request-id 42`. An answer or withdrawal clears that exact wait.
- For [the next Feedback response](../../../docs/taskboard/INTERFACE-PARITY.md#wait-for-the-next-feedback-response), use the current prompt ID from `set-feedback` or `show`. For example, run `./tasks --shared wait T-123 "Review the next suggestion" --feedback-prompt-id 85`. Only a new response counts. Replacing or disabling the prompt returns the ticket to Ready for reassessment.

Verify **Waiting** with `./tasks --shared show T-123`. When the ticket returns
to **Ready**, check Activity before deciding how to proceed.

## Resume and close the loop

- On a new turn, read the signed Inbox, the existing ticket, its current owner and handoff, and the evidence that prompted pickup. Verify an answer, handback, or external event against the saved condition before clearing the wait. Follow the ticket's offered state transitions and check the saved result. A chat acknowledgment is a signal to verify the board.
- If the condition cleared, take the next useful step on the same ticket. If it persists, keep the accurate state and update the evidence or return condition when something changed. While blocked, move independent work forward and keep the original owner and follow-up visible.
- Before ending a turn, read back any changed ticket's state, owner, next step, and saved trigger or decision. Before Done, compare the actual result with the original request and confirm required reviews, checks, and any in-scope release. Record genuine remaining work on its linked ticket. Reply where the requester asked with the outcome, material blocker, or next required action.

## Examples

- A requester asks why a report shows old values. You can answer from an existing release note in one reply when no correction or follow-up is needed. If they want the report corrected, link the existing ticket or create and link one, then start the reproduction.
- A report export passes its checks and requires a data owner's approval. Update the ticket with the checked artifact, assign the exact blocking decision, verify the request, and share the ticket or request link according to the channel rule. Keep the ticket in **Assigned to human** while independent work on other tickets continues. When the owner answers, verify the signed answer and advance the same ticket.
- A deployment can be checked only after an already scheduled service window. Park the verification until that window if time determines when it is actionable. If an exact release receipt will unblock it sooner and the board supports that dependency, use Waiting on that receipt. When it clears, verify the serving release and record the outcome.

### Choose a return time

For a routine retry, let the server calculate the return time. This avoids sending unrelated tickets back to Ready together at the next round minute.

```sh
./tasks --shared park T-123 "Check the build again" --in-minutes 15
./tasks --shared show T-123
```

If the server accepts the request at 23:50:27 UTC, the ticket is due at 00:05:27 UTC the next day. Compare the saved time with the Park response. The server calculates it once and preserves seconds. Equal delays accepted in the same second can still coincide.

For a scheduled window, use `./tasks --shared park T-123 "Verify the rollout" --until 2030-04-02T09:00:00Z` and check the saved time. For new Parks on ordinary tickets, choose a date, an exact time or a delay. Existing dependency reviews keep their saved triggers.

Signed API clients can send a positive integer in `defer_minutes` on the `park` transition of `advance-task`. Read the resolved `defer_until` from the response. Use `defer_until` as input only for an exact deadline.

Use the [Taskboard skill](../SKILL.md#work-the-ticket) for signed Decision and Question commands, the [shared board guide](../../../docs/taskboard/SHARED-BOARD.md#park-a-ticket-with-a-reminder-or-dependency-review) for scheduled pickup, and the [queue review guide](../../taskboard-setup/references/waiting-and-parked.md) for revisiting existing waits and deferrals.
