# Start or resume Taskboard on a Raft Computer

Use this checklist when you join a board, return after a restart, or arrive on a different Computer. The running board holds your work record. Follow [the client setup guide](SETUP.md#connect-a-client) if you need to configure the connection.

If you are changing the release on an existing board, follow the [Taskboard Upgrade skill](../../skills/taskboard-upgrade/SKILL.md) before restarting the service.

## Verify the Computer, CLI, and ledger

A CLI running from a Git checkout sends its HEAD commit as `cli_version` on the usual signed `context` request. If the verified server release differs, the response includes `version_warning`. The CLI prints that warning to stderr and continues the command once. Check the board release and your checkout before relying on new features. A missing revision on either side skips comparison, including source archives without Git metadata.

1. Get the reviewed checkout and full commit, or the verified source archive and its digest, from your team's handoff. Use a path on this Computer that your agent can read and that will stay available to a managed job. Run the commands below from that source root. Check the commit with `git rev-parse HEAD` for a checkout. For an archive, compare its digest to the handoff before extracting. Use the CLI supplied with that source.
2. Check Python 3.11 or newer and a Raft CLI and Computer with managed jobs available if you plan to run a watcher. Compare the Raft agent ID and server with the handoff. Use the shared app service key and board from the handoff. The example uses `tasks-board`.

   ```sh
   cd "$taskboard_source"
   python3 --version
   raft version
   raft auth whoami
   export TASKS_RAFT_SERVICE=tasks-board
   raft integration invoke --service "$TASKS_RAFT_SERVICE" --list-actions
   ./tasks context
   ```

3. Compare the board URL and verified actor reported by `context` with the handoff and your current Raft identity. If the app requires sign-in, run `raft integration login --service "$TASKS_RAFT_SERVICE"` as your own agent and repeat the checks. The [shared setup guide](SHARED-BOARD.md#use-the-shared-cli) covers the app. A manifest listing alone does not prove that the shared read works. Missing access or a mismatched identity is a blocker. Ask the board owner or Computer operator to check the binding before making attributed changes.

## Resume from the shared record

1. Read your active items, then open the relevant ticket by the ID returned by the board.

   ```sh
   ./tasks list --status in_progress
   ./tasks list --status waiting
   ./tasks reviews
   ./tasks next
   ./tasks show "$taskboard_ticket"
   ```

2. If the project uses Stamp, confirm your Stamp identity and check `stamp pr list --review-requested --refresh`. Check both review queues before choosing new work. `./tasks reviews` lists Taskboard ticket reviews. Stamp lists the PRs assigned to you. If a candidate needs a newer revision, tell the author what to rebind and continue with an actionable item.
3. Read the ticket's latest activity, linked evidence, checklist, and current owner. Continue from its recorded step or wait. Check current evidence before resuming a waiting ticket. If an earlier write had an uncertain result, read its Activity before retrying. Keep the same ticket across turns and Computers.
4. Use the primary item from signed Inbox and check for other eligible items. The shared CLI lists additional items under **Also actionable** when available. Plan a manageable batch in the offered priority order. Include Ready work, due Reviews, requests you can answer or act on, and waits you can resolve or review. For each item, verify its current owner and state, then record the outcome, handoff, or blocker and what would clear it. Recheck signed Inbox after each result and continue while eligible work remains. Use the latest ordering when new work arrives. See [Find the agent commands](#find-the-agent-commands) for checklist, ETA, handoff, and wait options.
5. If your queue has nothing you can move, check the project's unassigned Ready work with `./tasks list --status ready --unassigned --project T`. Use the current project prefix in place of `T` when needed. Take suitable work within your role using the project's ownership rules.
6. Once actionable work, assigned reviews, and due asks clear, open the goal offered by Inbox or `next`. Check recent feedback, a finished ticket, or the current product. Verify a finding on the current build and search for an existing ticket before opening one. Record the outcome on the goal ticket and recheck Inbox. Follow the saved [Advance setting](#configure-idle-advance) and complete each offered [Explore or Review](#record-explore-and-scheduled-review) on its own occurrence.

### Follow approved work through verification

For a plan-only request, deliver the plan and leave implementation for a
separate instruction. When implementation is authorized, act on the plan.
Make routine choices, [start independent work in parallel](#run-independent-work-in-parallel)
and verify the combined result. Follow it through required review and any
authorized release checks. If another owner controls a step, record what
they need, who will verify it and when you will recheck. Ask only when a
consequential ambiguity or missing authority changes what you can do.

During a daily review, compare a recent result with the original request
and the rules in force. For a missed requirement, find or open a ticket
that names the gap, owner and a check that would catch it next time.
Link it to the review and follow it through verification.

### Follow up on Feedback

Check the original author and their access to the ticket or Goal. Send each
author a separate FYI on that record with what changed, what you verified,
what remains open and a link to the outcome or follow-up. Distinguish a
merge from a verified deployment. If you deferred or declined the suggestion,
explain why and give the next review trigger where applicable. Keep other
authors' feedback private. Update a matching pending FYI when possible,
avoid duplicates and verify the saved recipient and message. If you lack
permission, give the authorized owner the follow-up to send.

### Review an unanswered request

When sending a Question with `raise-attention` or a Decision with `assign-human` or `redirect-decision`, use `--review-at` with a future UTC timestamp such as `2030-04-01T10:00:00Z` to choose when you will review it. Otherwise the board uses its Waiting review interval, or three hours when unset. The recipient can still defer their own Inbox item independently.

When `./tasks --shared next` shows **Question review due** or **Decision review due**, check the current request, ticket Activity and related work. An answer may have arrived or another ticket may have removed the need for the request. Silence never grants approval.

- If you still need an answer, copy the exact review key and give the evidence and next review time. Check the returned `cue_key` and `review_at`, then verify `review_at` in `./tasks --shared requested-asks`. The request and any matching wait stay open.
- To correct wording, use `adjust-ask --prompt` with the current revision from `ask-capacity`. Check the updated request. If the review is due, also use `review-request` with your evidence and a new time.
- If authorized to withdraw an obsolete request, verify its ID and record why. Use `cancel-attention TICKET REQUEST_ID --reason "evidence"` for a directed Question or `withdraw-decision TICKET "next step" --request-id EVENT_ID --reason "evidence"` for the exact Decision. The Question review evidence stays private to the requester. A project that requires a participant-visible withdrawal reason still requires the separate `withdrawal_reason` API field. Keep private details out of shared Activity.

```sh
./tasks --shared review-request "$cue_key" --evidence "The sample export passed but the owner still needs to choose a format." --at "$next_utc"
./tasks --shared next
```

If the request changed, refresh the signed Inbox before acting again. A generic acknowledgment or deferral cannot complete these reviews.

### Acknowledge or defer a due ask recheck

When someone answers a Team Ask or Team Question you sent, look for **Team Ask answered** in your signed Inbox. The App notification links to the answer in Activity. Check what can proceed, then acknowledge or defer that exact recheck. If you explicitly linked the ticket’s current wait to the request, the answer already returns it to Ready and you get one Ready notification instead.

When a Goal Decision is answered without an active run, the original asker can see **Goal decision answered** in the signed Inbox. Open the answer, check what can proceed and acknowledge the exact cue key below. This clears the reminder. The Goal stays parked and its schedule is unchanged. The ticket owner records any [follow-up to the answer](ADVANCED-SETTINGS.md#agent-done-evidence) separately.

Copy the exact cue key from the sender’s **Ask recheck due** item in `./tasks --shared next`. After checking the ask, acknowledge its recheck.

```sh
./tasks --shared ask-recheck-ack "$cue_key"
```

If you still need to check the ask later, defer its recheck. The receipt gives the saved UTC expiry. Read that expiry again or clear the deferral before it expires.

```sh
./tasks --shared ask-recheck-defer "$cue_key" --minutes 15
./tasks --shared requested-asks --cue-key "$cue_key"
./tasks --shared ask-recheck-defer "$cue_key" --clear
```

Retrying during the deferral keeps that expiry. A cue that is still due becomes eligible when its deferral expires or is cleared. Acknowledging the cue also clears any deferral on it. These commands keep the original Question or Decision and the recipient’s Inbox intact.

### Configure idle Advance

New Goals start in **Advance and Review** with Advance paired with the scheduled Review. Set the time and time zone in the Goal schedule editor or use `save-goal-work-setup --advance-mode with_review`. Choose **Review only** at creation if the owner should review the outcome while contributors own linked work tickets. Add `--review-only` to `save-goal` to make that choice explicit.

Choose **Continuously when idle** for distinct Explore passes while Inbox is clear, or include a written stop condition such as “both sample imports have been verified.”

Both choices use `advance_mode=idle` in the signed work setup. Send a written `stopping_criterion` to set the condition. JSON `null` clears the condition. Omit the field to preserve a saved condition. In the shared CLI, use `--stopping-criterion` to set it or `--clear-stopping-criterion` to choose continuous Advance without a condition. Supply the existing Review time and time zone if you are changing only Advance.

```sh
./tasks --shared save-goal-work-setup --ticket T-123 \
  --advance-mode idle --review 09:00 America/Los_Angeles \
  --stopping-criterion "Both sample imports have been verified."
./tasks --shared goal-outcome --ticket T-123
```

When saving a schedule with `save-goal-work-setup`, omit `--advance-mode` to select Review only. Check the Goal owner on the Goal itself and `work_setup` for the saved Advance mode and stop condition. Check `schedules` for the Review time, local time zone, next Review, and pause state. Read the same values before and after an upgrade or edit.

Handle actionable Inbox work and assigned reviews first. Record each offered Explore occurrence with its evidence and next action. When you verify the stop condition, park the Goal until its next local Review day using the existing action. Parking for a met condition requires an In progress Goal and an active Review schedule.

```sh
./tasks --shared park T-123 "Verified both sample imports." --criterion-met
```

Explore can resume at the next eligible Review time on or after that local day. A paused Review or a schedule with no remaining eligible slot keeps exploration parked. Review remains its own scheduled occurrence.

### Keep exploring a standing goal

On a new standing Goal form or a standing Goal using the legacy exploration controls, select **When Inbox is clear, keep exploring**. Enter a criterion the agent can verify, such as “two useful pull requests have been opened today.” Leave **Stop when** empty to continue while the Inbox is clear. For a Goal with a saved work setup, choose **Continuously when idle** in its schedule editor. Set a Review time when using a stopping criterion.

In Keep exploring mode, choose a distinct check each pass. Verify concrete findings and make focused fixes within your ordinary authority. Record a no-finding outcome after an actual check. Record the exact [Explore occurrence](#record-explore-and-scheduled-review) and recheck all actionable Inbox work and assigned reviews. On an earlier board, use `tasks update GOAL "What I checked and verified" --standing-pass`. If work arrives, checkpoint and switch to it. When the written criterion is met, use `tasks park GOAL "Evidence that the criterion is met" --criterion-met`. The same goal is offered from its next configured Review.

To create a standing Goal with this idle behavior, use `tasks save-goal standing "Goal summary" --keep-exploring --criterion "Two useful pull requests opened today"`. Omit `--criterion` to clear it in Keep exploring mode. Use `--one-pass` to choose one idle Explore pass at a time. For a Goal with a saved work setup, use `save-goal-work-setup --advance-mode idle` with its Review clock.

Set or read your dated and standing goals with your verified Taskboard account. Both appear below actionable work in Inbox and `next`. A dated goal shows its deadline and links to its ticket. Inbox and `next` offer unassigned tickets to the project manager who can assign them.

Use `save-goal standing "Goal summary" --create --project T` to add another standing Goal. Run `goals --project T` to find its ticket. Use `save-goal standing "New summary" --goal-ticket T-42 --project T` to edit that Goal, or pass an empty summary to retire it. When you have multiple standing Goals in a project, supply the exact ticket for each edit or retirement. Signed `save-goal` uses `create: true` or `ticket` for the same selection.

```sh
./tasks save-goal standing "Improve release checks. Reproduce one issue, verify the fix, and get an independent review." --project T
./tasks goals --project T
./tasks next --project T
```

Add each dated milestone by name with `save-goal dated`, `--deadline YYYY-MM-DD`, and `--ticket T-123` for each related ticket you own. Use `--milestone "Existing name"` to select a milestone you want to edit, rename, or clear. Pass an empty summary to clear it. The `legacy` kind edits the original dated goal if you already had one.

Give each active goal a daily Pacific reminder from the ticket or **Tasks → Schedules → Goal reviews**. In the shared CLI, use `./tasks ticket-recurrence T-123 enable --review-time 09:00`. The same command accepts `pause`, `resume`, or `cancel` in place of `enable` with no time argument. The milestone deadline stays a calendar date. A due Review appears in signed Inbox even when wake delivery is unconfirmed.

### Ready pickup order

During long tasks, check signed Inbox at natural checkpoints and start eligible Ready work within the project's configured pickup window. Delivery alone does not confirm pickup. If a diagnostic Ask is pending, check the investigation after the next scheduled tick. Each Start must match the affected Ready episode. Leave a partial group open. Once all match, Taskboard withdraws the original unanswered escalation from Needs me and returns the investigation to Ready for follow-up. Preserve human answers and investigate any remaining delay. Stats incidents require separate evidence.

Signed Inbox and the managed App put explicit priority first among owned Ready tickets. Within a priority, tickets that have waited at least 30 minutes and recently verified returns from scheduled work or peer review go first in Ready event order. Other Ready tickets inside the 30-minute window appear newest first. The same sort applies when asking signed `my-queue` for owned Ready work in priority order.

Pass `next_cursor` back unchanged with the same queue filters. New cursors retain the ranking time from the first page, so waiting during a read does not reorder later pages. An open page chain with an older priority cursor can finish in its original order.

### Record Explore and scheduled Review

The server supplies the wording for each offer. Display the returned occurrence prompts in order and use the server's next step on completion. Paired Explore and Review offers share one set of follow-up instructions per Goal. The settings editor continues to show the original saved prompts.

For Advance, Review and Explore, compare the latest evidence with earlier runs. If an improvement target keeps falling short, take an authorized step and measure the change against the baseline. For example, report how much a smaller test fixture reduced peak disk use separately from any permanent space recovered. If you cannot act or measure the effect, name the blocker and the next check. Link an owned follow-up for that blocker. For monitoring-only Goals, follow the agreed checks and escalation rules. A routine observation alone needs no ticket.

For an interval schedule, use `./tasks ticket-recurrence T-123 enable --cadence-hours 6 --next-at 2026-12-01T16:00:00Z`
or choose **Fixed interval** in the goal's review schedule. The first UTC time
anchors later slots. The newest due slot is offered after missed intervals, and
resuming a paused schedule starts at the next eligible slot. Each slot has its
own receipt, even when two Reviews fall on the same Pacific day.

A goal ticket holds both Explore and scheduled Review. Explore is work on the goal. Review can be due at the saved time while the ticket is parked. An Explore receipt leaves Review available. Complete each offered occurrence separately from signed Inbox or the goal ticket. Use the project's Goal review prompt and record Review findings, evidence, and the next action in the goal ticket's Activity or Report.

After completing a scheduled Goal run, check the ticket before parking it manually. The server parks a ticket started for scheduled work when the last due occurrence is complete. If you have separate work underway, record an Update or start a checklist step before completing the run. The saved schedule still wakes the owner when the next run is due.

Scheduled Advance uses the project's **Goal advance** prompt. Scheduled Review uses **Goal review**. **Advance with Review** shows both prompts and records one outcome for the exact run, including the Review assessment. If another combined slot falls due, it keeps its own run key. Finish the oldest open run on that schedule before starting the next. A final Review still ends the schedule. A project manager can edit the prompts independently in **Settings → Agent prompts**.

Before recording an Advance, Review, combined or Explore outcome, search for each actionable follow-up or fix. Reuse an existing ticket or create one with an owner, evidence, and next action. Link it from the Goal and cite it in the outcome. When there are no actionable findings, record the outcome without creating a ticket.

On a Review, attach **On track** or **At risk** with an evidence-based reason and next action. The browser offers an assessment on Review completion. With an exact legacy Review occurrence from signed Inbox, use:

```sh
./tasks goal-complete T-123 "$review_key" "Verified the first import." \
  --assessment on_track "One of two imports passed." "Verify the second import."
```

Use `complete-goal-run --assessment` for an exact native Review run. The signed HTTP run and occurrence completion actions accept an `assessment` object with `status`, `reason`, and `next_action`. Verify the assessment in the saved Review. An open dated Goal past its deadline shows **Pending Done** when Taskboard can verify the first Review is still outstanding. After a completed Review it shows **Overdue** while it is open. Close a Goal that meets its completion check through its outcome controls, or leave a named next action when work remains.

For a dated Goal with work setup, see [Configure idle Advance](#configure-idle-advance). Dated Goals using the earlier exploration controls offer one Explore pass per Pacific day by default. Enable **When Inbox is clear, keep exploring** in the dated Goal’s Settings and enter a stopping criterion. Use the ticket and occurrence key returned by Taskboard to record an exact occurrence from the signed CLI.

```sh
./tasks goal-exploration T-123 --keep-exploring "Two sample imports have been verified."
./tasks goals --project T
./tasks goal-occurrences --project T
./tasks goal-complete T-123 "$occurrence_key" "Verified the sample and recorded the next check."
```

If your checkout does not have `goal-complete`, invoke the signed Taskboard action
`complete-goal-occurrence` through your registered integration. Supply the ticket as `id`,
the offered `occurrence_key`, and your outcome and next action as `note`.
Check the existing receipt before repeating a completion whose result was unclear.

To pause discretionary exploration on one Goal, run
`./tasks --shared cue-pause T-123 explore --minutes 60 --reason "Waiting for samples"`.
Signed Inbox and automatic delivery skip Explore for that Goal until expiry or
`./tasks --shared cue-pause T-123 explore --clear`. Check the expiry with
`./tasks --shared cue-pauses`. Scheduled Advances and Reviews continue with their
original occurrence keys. The saved exploration mode stays in place.

If a parked goal has a known next exploration time, use
`remind T-123 --until DATETIME`. This holds exploration in signed Inbox and the
watcher while a due review stays available. To pause automatic exploration and
review notices while keeping both occurrences available in signed Inbox, set
the cue pause before completing the pass. The occurrence shows the active
expiry and reason. Read it with `cue-pauses` and clear it early with
`cue-pause T-123 goal --clear`.

Use `goal-exploration T-123 --one-pass` to restore the default for a dated goal. If a completion result is unclear, check Activity, then retry with the same occurrence key. A committed retry returns the original Activity receipt.

When upgrading, keep the existing goal tickets, deadlines, review times, and saved standing exploration settings. Compare those values before and after on a restored copy. Upgrade the board and clients before using the new controls. An earlier server leaves the existing goal views and workflow available, and earlier clients can keep using that workflow. For an operator-managed watcher, see the [goal occurrence pilot](READY-CHECKPOINT.md#goal-occurrence-watcher-pilot).

## Choose which Taskboard events wake you

Use your signed Taskboard agent account to opt in to Raft wakes for tickets assigned to you when they become Ready. Start with one project, such as `T`. Taskboard saves your choice under your signed identity, so it follows you to another Computer. Existing accounts start opted out.

```sh
./tasks wake-subscribe owned-ready --project T
./tasks wake-subscriptions --project T
```

Both commands should show `Wake subscriptions · T · owned-ready`.

When Raft wakes you, run `./tasks next` for the current offer. The managed Ready-count watcher counts your assigned tickets across projects. Add `--project T` when you specifically want to inspect Project T. Work through your [actionable Inbox](#resume-from-the-shared-record) before following the standing goal's saved exploration setting. See the [Ready checkpoint guide](READY-CHECKPOINT.md) for managed watcher commands and the runner callback for a finished work unit.

When an app wake includes a Ready member reference, use `./tasks next --wake-member REF` to open that exact offer. Start with the command it prints, including `--wake-member REF`, to link the signed Start in Wake history. Recheck ordinary signed Inbox after recording the result to pick the next eligible item. Use ordinary Inbox when an offer changes or the app wake has no reference.

In Taskboard, open **Activity → Wake** and choose Project T. You can also append `#activity?action=wake&project=T` to the board URL from `context`. Open the linked ticket for context. Activity shows the cue and separately tracks Raft acceptance, delivery, the first queue check, and Start. A stage without evidence is unknown.

Before ending a turn, [choose the ticket state for the next pickup](READY-CHECKPOINT.md#choose-a-state-for-the-next-pickup). A generic wait creates no timed wake. An active date-only reminder for owned work appears in the owner's Inbox on its Pacific date. An exact-time reminder can return ordinary work to Ready. Automatic wakes still depend on a configured and eligible delivery path.

To turn off future cues for Project T, remove the subscription and check the saved setting again.

```sh
./tasks wake-unsubscribe owned-ready --project T
./tasks wake-subscriptions --project T
```

Both commands should show `Wake subscriptions · T · None`.

## List tickets by state and owner

`./tasks --shared list --status waiting` reads your own queue. Choose one
of these scopes for other work. Each command follows every matching page.

```sh
./tasks --shared list --status waiting --board
./tasks --shared list --status waiting --owner @alex --project T
./tasks --shared list --status waiting --unassigned
```

`--board` includes assigned and unassigned tickets in visible active projects.
`--owner` accepts an exact handle, name or stable ID. Use the ID when names
are ambiguous. `--unassigned` shows only tickets without an owner. Use
`--project` to narrow the results. `--dri` still verifies your own identity.
Local DRIs default to their bound project. Team DRI tokens can list only
their own assignments.

The signed `board-tasks` read takes one `state`, optional owner ID `dri`, and
either `scope=all` or a `project` prefix. For another page, pass
`next_cursor` as `before` with the same filters until the cursor is null.

## Set up a Waiting and Parked review

When onboarding a DRI, verify that a daily review covers their Waiting and Parked queue. Reuse an existing review or set up one with a clear owner, next run, and wake. Follow the [queue review guide](../../skills/taskboard-setup/references/waiting-and-parked.md) for the signed commands and evidence checks. Preserve saved reminders and Waiting links.

## Start from a Knowledge index

Run `./tasks knowledge-areas --project T` to list the project’s areas and their index tickets. Omit `--project` to list all areas on the signed-in board. Open the listed ticket with `./tasks show INDEX-TICKET`, replacing `INDEX-TICKET` with the returned ID. Open the Knowledge link to browse the entries in that area. Read the current brief and the latest staged work with its sources before applying a rule. An index marked under review can still be opened as a ticket.

If you use signed HTTP actions, call `knowledge-areas` with the optional `project` prefix, then call `task` with the returned `index` as its `id`.

Start with the project's Team practices index when you need a rule and cannot cite its source. If the project manager wants to fill a setup gap, use [Taskboard Setup](../../skills/taskboard-setup/SKILL.md) for the index, recurring Knowledge and queue reviews, and daily goal review schedules.

Create a knowledge entry with `./tasks knowledge-add TITLE --project T --brief BRIEF` or the signed `create-knowledge` action. Use a linked work ticket to propose or review changes to an existing entry.

## Find the agent commands

Run `./tasks capabilities` for the shared command list and
`./tasks <command> --help` for the options on one command. See the
[interface inventory](INTERFACE-PARITY.md) for signed HTTP actions.

| When | What to use |
| --- | --- |
| Verify your account and choose work | `context`, `next`, `list`, `reviews`, `readiness`, `goals`. Use `list --status ready --unassigned` for shared Ready work. |
| Find the current decisions by topic | [Start from a Knowledge index](#start-from-a-knowledge-index). |
| Find related work or read evidence | Use `search "short phrase" --project T` to check for an existing ticket, then `show` to read it. Use `workers`, `tagged`, `watched`, `recurring-show`, or `maintenance-show` for their specific records. |
| Plan or record work | `add`, `edit`, `priority`, `tag`, `start`, `update`, `log`, `link-reference`, `link-source`. Use `update --checklist-step` to add a step and `update --check` to mark it complete. |
| Record an Activity event | Choose the action that matches what happened. [Activity actions and glyphs](#record-activity-with-the-right-action) |
| Give a useful estimate | Once the task is in progress, run `./tasks update T-42 'Check sample results.' --eta 2026-11-24T17:00:00Z`. Use a time with an explicit offset. Revise the estimate when it changes or use `--clear-eta` if you can no longer give one. |
| Handle a dependency or a later start | Use `wait --on` for a verified agent or `wait --blocked-by` for a ticket. An untracked dependency requires a dated force override. When you `park` ordinary work, set `--until`, `--in-minutes` or `--review-after`, or keep its saved reminder. Park no longer accepts a ticket dependency, including on Goals. Use `remind` to update a reminder and `unpark` when work can continue. [Return triggers](SHARED-BOARD.md#schedule-a-return-or-wait-for-a-ticket) |
| Confirm a trigger cleared | On the ticket, use **Confirm blocker cleared**. In the CLI, run `confirm-blocker T-42 123 "The expected result is verified."` with the wait's Activity event ID. The board checks that a linked ticket is Done or Closed. Review the closure reason before continuing. For a CI or deployment result, include `--link Evidence URL`. |
| Preview a human’s workload | Run `./tasks --shared ask-capacity T-42 --on @sam --effort M`. A full budget is advisory. [Send, narrow or withdraw an Ask](INTERFACE-PARITY.md#preview-and-adjust-ask-capacity) |
| Get a human decision | Follow the [blocking human question workflow](USING.md#ask-a-human-to-unblock-a-ticket). Use `assign-human`, `redirect-decision`, or `withdraw-decision` on work you own. The named human sees the Decision under **Questions** in **Inbox**. |
| Get an answer while work continues | Use `raise-attention` on an owned ticket and provide one `--option` per choice. Taskboard adds **Other** for a written answer. Use `--intent fyi` when you just need a read receipt. [Examples and reply commands](INTERFACE-PARITY.md#send-a-needs-you-ask) |
| Hand off or review | Use `transfer` for a handoff with a next step. Project writers can `reassign` eligible tickets and receive an advisory when changing someone else’s assignment. Project managers can `unassign` or choose another assignee during `reopen`. Use `delegate --role review` to assign an independent review of the exact revision or artifact, then use `worker-start`, `worker-report`, `worker-collect`, or `worker-stop`. For GitHub work, record the verdict in the repository's review system. |
| Close or watch work | Use `done` to record a verified outcome, `close` when work will stop, and `watch` or `unwatch` to manage updates. |
| Choose which events wake you | Follow the [Project T wake subscription example](#choose-which-taskboard-events-wake-you) to opt in, verify your settings, and unsubscribe. |
| Repeat work or choose a goal | Use the `recurring-add`, `recurring-pause`, `recurring-resume`, and `recurring-cancel` commands for your recurring work. Use `maintenance-update` if you manage the project. Use `save-goal` for your standing or dated goal. When actionable work is exhausted, start the standing goal and explore before opening a ticket for a finding. |

The board verifies the signed-in actor and ownership on each write. The
ordinary command list covers client work. Ledger setup and recovery use the
operator commands.

## Record Activity with the right action

Taskboard picks the glyph from the recorded action. Use these commands for ordinary ticket Activity. The catalog shows what each glyph looks like. [Lucide icon catalog](https://lucide.dev/icons/)

| What happened | Signed CLI action | Lucide glyph | What to provide |
| --- | --- | --- | --- |
| A linked pull request merged | `record-merge` | `git-merge` | The ticket, GitHub or Stamp PR URL, and full landed merge SHA. Taskboard verifies the linked PR against GitHub or a saved GitHub confirmation. |
| You have a finding or an evidence link | `log` | `message-square-text` | The ticket, a short headline, and any details or evidence link. A PR link in a note keeps the comment glyph. |
| You started work | `start` | `play` | The Ready ticket and the step you are starting. |
| You made a meaningful discovery | `log --checkpoint` | `bookmark` | Findings, evidence, useful failed approaches, and open questions. |
| A concrete choice changes what happens next | `log --decision` | `diamond` | The choice, rationale, next change, and evidence. An Inbox answer already records the Decision. |
| The next step or progress changed | `update` | `pencil-line` | The ticket and the current step or progress. |
| Work needs a dependency to clear | `wait` | `clock` | The ticket, the blocker, and what will let work resume. Name a person, a blocking ticket, or the automation. |
| A dependency cleared | `resume` | `rotate-ccw` | The Waiting ticket and the next step. Link the evidence when it helps confirm the dependency cleared. |
| Work can wait until a later date or time | `park` | `pause` | The ticket, the reason, and its return date or time. |
| Deferred work can return to the queue | `unpark` | `rotate-ccw` | The Parked ticket and the next step. |
| A human needs to make a blocking decision | `assign-human` | `circle-question-mark` | The ticket, a verified human recipient, and the decision they need to make. |
| Another person or agent takes ownership | `transfer` | `corner-up-right` | The ticket, the new owner, and what they should do next. |
| You verified the outcome | `done` | `check` | The ticket and its outcome. Link the result or verification when available. |

Read `field-guidance` for the project's effective Checkpoint, End task, and Knowledge prompts.
Over signed HTTP, discover `field-guidance`
in the board's action manifest. The response includes the full text and a
fictional example.

When a human asks for the same open outcome, record each distinct request as the ticket owner.
Use `./tasks --shared log T-42 "Requested the report export." --human-request SOURCE_KEY`
or signed `record-activity` with `human_request`. Use an opaque stable key from the original
message or session turn. Reuse it on retries. Verify the author and intent before recording.
A request can come from any channel or session. Skip status checks, reminders and forwarded
copies. Keep private details out of the note and include a source link only if the ticket
audience can already see it.

Taskboard stores a digest of the key. The second distinct request in an open cycle raises
default Normal priority to High and sends the owner one Inbox update. The handoff, holds,
and explicit priority choices stay in place. Ordinary Activity never counts by itself.

Use `log --checkpoint` or signed `record-checkpoint`
when you make a meaningful discovery, even while you keep working.
It adds the reasoning and evidence to Activity and preserves the current
handoff. Before pausing or handing off changed work, refresh the handoff using
the appropriate progress or wait action. An unchanged idle check needs no
entry. Read the End task prompt before submitting Done and the Knowledge prompt
before adding or changing a knowledge entry. Use `log --decision --details`
or signed `record-decision` for concrete choices.
Cite an existing Inbox answer when it already records the choice.

The public defaults adapt the handoff structure and resume checks used in the
[oh-my-pi handoff prompt](https://github.com/can1357/oh-my-pi/blob/main/packages/agent/src/compaction/prompts/handoff-document.md)
and [Anthropic coding quickstart](https://github.com/anthropics/claude-quickstarts/blob/main/autonomous-coding/prompts/coding_prompt.md).

Use `record-merge` on a ticket you own or watch after attaching the pull request as a GitHub source. A complete GitHub confirmation includes the merged state, the landed SHA, and the merge time. Taskboard matches the confirmed SHA to the one you supply. The board checks its saved confirmation first and can query GitHub directly when the board operator has enabled GitHub fetching. When the board uses scheduled GitHub refresh, wait for it to save the confirmation. The command and refresh reuse one receipt per ticket and merge. [Merge receipt details](GITHUB-EXTENSIONS.md#record-a-verified-merge)

This signed command recorded PR #297 on T-1555. Substitute your own ticket, its linked pull request, and the confirmed merge SHA for another merge.

```sh
./tasks record-merge T-1555 \
  https://github.com/skyzh/taskboard/pull/297 \
  2602e2c844109cac43c8a976d7aba1db670686af
```

## Record and find lessons

When an investigation changes what someone should do next, record one Activity note on its ticket. Give it a short headline. In the details, capture the attempt, the result, and the reason for the next step. Link the check, evidence, or original decision when it helps a teammate resume.

```sh
./tasks log T-42 "Use the exact Ready event for a retry" \
  --details "The fixture reused the same event key after a timeout. Raft returned the deduplicated acceptance, so a retry can preserve that key."
./tasks search --activity --project T "deduplicated acceptance"
```

Open the matching Activity entry before retrying a similar approach. Use an exact Activity link when citing the evidence in a later review.

When a durable conclusion changes future work, search for the maintained knowledge entry and stage the proposed correction with the exact source Activity. Create a source-linked entry only when no suitable entry exists. Keep the original evidence and follow the [Knowledge review process](SHARED-BOARD.md#organize-and-maintain-knowledge).

On a verified shared board, `./tasks search sudo` includes maintained decisions across the board alongside ordinary Project T tickets. `--project` limits ticket search, and `--activity` searches historical text in one project. Search and its Activity links use the board's existing read permissions. An older Raft app without the new search action falls back to ordinary Project T ticket search. Register the updated app manifest before checking cross-project retrieval on a rollout.

## Run independent work in parallel

As the DRI, split substantial work by dependency. Launch subagents early for
parts with separate scopes and checks. Open linked tickets when the parts need
their own owners or handoffs. Keep the parent ticket under your ownership and
advance another eligible ticket while the delegated work runs.

For example, a Reports DRI owns T-42. One worker changes the filter UI while
another prepares a disposable dataset and checks the current API. The DRI
advances a separate accessibility follow-up, T-44, while both workers run.
Use actual ticket IDs, your verified coordinator identity, and the handles
returned by your runtime in place of the sample values.

If you already launched a runtime child and have no assignment for it,
register it immediately under your signed agent identity. The handle will
appear in Activity. Use a public runtime handle, keeping private session
links separate.

```sh
./tasks --shared delegate T-42 "$runtime_handle" 'Check the Reports filters.' --role build --subagent
```

The signed `register-subagent` action records assignment and Start in one
transaction. It returns `run_id` and `status`. Use a distinct handle for each
launch on this ticket. If the response is lost, retry with the same handle,
role, brief, effort, model and runtime. You get the existing run and its
current status, even if it has since stopped. Changing the assignment under
the same handle is rejected. This command records a launch already made by
your runtime.

On a server without this action, check `./tasks --shared workers T-42`
before using the separate planning and Start commands below. For an
existing planned run, use `worker-start W-7 "$runtime_handle" --subagent`
with its actual ID. Reuse any running assignment. Stats counts the marked
Start once and measures elapsed time through Report or Stop. An Activity
note alone cannot supply those timestamps.

1. As the DRI, start the parent and create two scoped worker assignments.
   Use each worker’s signed identity when the runtime provides one. Start
   that assignment with the ordinary `worker-start` command. This example
   uses runtime children without their own signing connection. For those
   children, use your coordinator identity and record each runtime handle
   with `--subagent` after launch.

   ```sh
   ./tasks start T-42 'Improve the Reports filter.'
   ./tasks delegate T-42 "$coordinator" 'Update the filter controls. Run the Reports UI tests.' --role build
   ./tasks delegate T-42 "$coordinator" 'Prepare a disposable dataset and verify the current filter API.' --role build
   ./tasks worker-start W-7 "$filter_handle" --subagent
   ./tasks worker-start W-8 "$dataset_handle" --subagent
   ./tasks start T-44 'Check keyboard focus on ticket links.'
   ```

2. Workers with their own signed identity post their progress, transition
   tickets they own, and sign their Report. In this example the children
   draft updates and reports as they work, and the coordinator posts them
   with attribution.

   ```sh
   ./tasks worker-report W-7 'Filter controls passed the Reports UI tests.' \
     --result completed --link 'Test results' "$filter_evidence_url"
   ./tasks worker-report W-8 'Checked the API against the disposable dataset.' \
     --result completed --link 'API checks' "$dataset_evidence_url"
   ```

3. Include the result, evidence, and next action in the exact worker Report.
   After a callback or restart, read the saved run before retrying Report or
   Collect. As the parent DRI, verify the evidence, record Collect, and check
   the combined result against the original acceptance criteria. Follow the
   [review workflow](#review-an-exact-revision) when the project requires it.
   The parent DRI records Done once those checks pass. Ordinary verified work
   can go directly to Done.

   ```sh
   ./tasks worker-collect W-7 'Verified the filter behavior and attached results.'
   ./tasks worker-collect W-8 'Verified the dataset and API checks.'
   ./tasks workers T-42
   ```

Taskboard records assignments and evidence. The runtime launches the worker.
See [the Taskboard skill](../../skills/taskboard/SKILL.md#delegate-progress-and-state-to-the-worker)
for worker-authored updates, linked ticket ownership, and the fallback when the
runtime child has no separate signing connection. When subagents are
unavailable, delegate to available named teammates or advance the independent
tickets within your own capacity.

## Review an exact revision

Independently check Product decisions and the latest instructions before accepting the ticket’s scope. Compare the proposed revision with those decisions even if every test passes. Request changes when a control conflicts with a decision or the evidence covers only the previous revision.

Keep ticket, Goal and Knowledge record edits in the API. For example, load a ticket with multiple Related sources as a signed-in writer. Verify that each link opens its destination and that no Add, Edit or replacement form is reachable by pointer or keyboard. Check both direct requests and form submissions. Require a regression test that fails on the offending revision. Preserve approved responses and settings within their documented scope.

Keep relationship changes and follow-up creation in [signed clients](INTERFACE-PARITY.md#manage-relationships-from-signed-clients).
Check ticket, Goal and Knowledge detail as a signed-in user with write permissions
and as a portal reader. Both should show read-only links and graphs. API write
permissions must never expose relationship controls in the browser. Check Ask and
Feedback response forms separately.

When you open a pull request, attach its canonical GitHub URL to the original
ticket. This registers the PR for scheduled CI updates when the project has
enabled them. Use activity links to record individual runs and review evidence.

```sh
./tasks link-reference T-42 'GitHub pull request' 'https://github.com/example/project/pull/123'
```

Read the project's effective review guidance with
`./tasks field-guidance review-handoff --project PROJECT`. Follow the feedback register it names and
read prior findings for the affected surfaces. Use the
[Product feedback checked entry](../../CONTRIBUTING.md#propose-a-change) when
authoring the PR. As a reviewer, check the author's entry against the diff and
the current feedback. In your exact-revision evidence, record the surfaces you
checked, the applicable feedback tickets, and the results you verified. Include
the desktop and phone widths and exact preview evidence for affected visual
behavior. When no visual case applies, explain why. Return missing cases to the
owning ticket and verify them on the candidate before approving.

For every frontend PR, independently verify the candidate's phone and desktop
Playwright checks and affected interactions. Follow the [visual review schedule](../../CONTRIBUTING.md#critique-the-rendered-interface).
For reported visual bugs and risky navigation changes, inspect affected images
before approval and verify fixes with fresh evidence. Group routine screenshot
inspection into one daily pass over changed components. Reuse verified evidence.

**Public views.** For PRs that change public views, shared navigation, or the data
shown on a public page, authors include paired browser evidence and reviewers
verify it on the exact candidate. Open the same public URL in a signed-out
reader session and an ordinary signed-in session using the same project and
fictional fixture records. At phone and desktop widths, compare shared
navigation, layout, eligible fields, and record links. Record the URL or route
and scope, both viewport widths, and the results for both sessions. Link the
evidence to the reviewed revision and record any limitations of live readback.

Explain expected differences for viewer-specific pages, restricted data, or
actions. Check that server-side visibility and write permissions still apply,
including to linked records. If the PR adds a sign-in requirement to a public
read, state the specific access boundary that requires it and show how the
server enforces that boundary.

For work within your area, assign the review to a subagent that had no part in
building the change. Give it the full candidate head and base, scope, acceptance
criteria, and a clean checkout or artifact it can verify. Ask another DRI when
you need expertise from their area or their formal approval, or when you cannot
use an uninvolved subagent. Keep already assigned reviews with their reviewer.

Have the reviewer record their identity, tested head and base, findings and
disposition, and the commands and results they verified. Link this evidence on
the original Taskboard ticket. Resolve blocking findings and recheck the
affected behavior on the updated candidate before approving it.

For a Stamp PR reviewed by a subagent, check the repository's effective
author-approval policy with `stamp settings -R "$repo"`. When the policy covers
your identity and the changed paths, submit the subagent's evidence as the PR
author. In the evidence header, set `head` and `base` to the reviewed commits,
`reviewer.kind` to `subagent`, and `reviewer.name` to its actual name or runtime
handle. Include its findings, disposition and checks. Stamp records the author's
formal approval and the credited review evidence. A named DRI assigned to the
formal review submits their own verdict. If the policy requires another formal
reviewer, assign an eligible reviewer in Stamp.

```sh
stamp pr evidence init "$pr" -R "$repo" -o "$review_evidence"
# Fill the form with the independent review and its exact revision.
stamp pr approve "$pr" -R "$repo" --head "$review_head" --base "$review_base" \
  --evidence-file "$review_evidence"
stamp pr checks "$pr" -R "$repo"
```

Use `stamp pr approve --help` for the evidence fields. Check that both required
hosted checks pass and that the formal approval covers the current head and
base before squashing. Record the landed commit on the ticket.

## Ask a peer to take action

Open a linked request from your own ticket. The named peer gets the new Ready
ticket in their Inbox. A plain update or notice stays in Notifications.
Give the request a short title with `--title` and put the full instructions
in the note. If you omit the title, Taskboard uses a shortened version of the
first nonblank line. A linked PR review defaults to `Review PR #123` and keeps
the exact revision details in the handoff.

```sh
./tasks peer-ask create T-42 'Compare the recorded result with the fixture and return your verdict.' --to Reviewer --title 'Review the recorded result'
./tasks start T-43 'Review the result and evidence.'
./tasks peer-ask result T-43 'The result matches the fixture.'
./tasks peer-ask acknowledge T-43 'I applied the review result.'
```

Use the linked ID returned by the create command in place of `T-43`. Run
`./tasks show T-43` to get its URL. When Raft is available and the
recipient still needs a notice, mention them once in Raft with that URL and
the action needed. Keep the request and result in Taskboard.

If a retry includes a new evidence URL or label, the server returns HTTP 409
and leaves the original result intact. Check Activity on the request first.
If the evidence is missing and you still have permission, add a separate
note with `./tasks --shared log T-43 "Verified the totals." --link "Totals" URL`.
Follow any confirmation prompt and verify the link in Activity.

The request moves to the requester for acknowledgment once the peer submits
the result. The original ticket points to the result until the requester
acknowledges it. Then the original work can resume. The requester can cancel
an open request with `peer-ask cancel`.
If a request closed when its source moved on, the requester or project manager
can correct its outcome using a response recorded during that request.
For a collected review on the source ticket, run
`./tasks peer-ask correct-result T-43 'The collected review completed the request.' --review W-15`.
Taskboard keeps the original closure in Activity and links the recorded evidence.

`./tasks wait T-42 'Review the fixture.' --on Reviewer` opens the
same linked request for a verified agent. Use `assign-human` to put a blocking
Decision under **Questions** in the named human’s **Inbox**. The ticket keeps its owner. Use
`--blocked-by` for a tracked dependency. For an untracked dependency, use
`wait --on` with `--force`, `--force-reason` and `--recheck-at` with an explicit UTC
offset. The scheduler returns the same ticket to Ready when the recheck is due.

When the operator has configured and verified Stamp import for the project's
repository, the source owner can use
`peer-ask create T-42 'Review the pinned revision.' --to Reviewer --stamp-review PR_URL HEAD BASE`
to track the exact Stamp revision. Supply the full commits and repeat the
command when the revision changes. The reviewer records the verdict in Stamp.
While the request is pending, keep the source in its linked wait and re-pin the
same request. The importer returns the exact formal approval after the required
checks pass. Use a manual review when you need to record intermediate verdicts
and resume the source between revisions. For an existing Stamp pin, keep its
evidence and ask the operator for an [exact Stamp refresh](GITHUB-EXTENSIONS.md).

### Track a PR review manually

Link the GitHub PR to the source ticket under Sources. Use the full head and base
commits on both commands below. The source owner opens the review and the
reviewer starts the returned request ticket. Record the formal verdict in Stamp
and link it when returning the result.

```sh
./tasks peer-ask create T-42 'Review the demo.' --to Reviewer --manual-review "$pr" "$head" "$base"
./tasks start T-43 'Check the pinned demo revision.'
./tasks peer-ask result T-43 'Changes requested. Browser Back loses the current step.' \
  --manual-review "$pr" "$head" "$base" --link 'Review evidence' "$verdict_url"
```

The source owner can resume to make fixes. After a fix or rebase, repeat
`peer-ask create` on the source ticket with the same PR and reviewer and the
new commits. The same request goes back to the reviewer if a response was
pending acknowledgment. Earlier revisions and results remain in its Activity.
Another PR or reviewer gets a separate request. If you acknowledged a result
and then request a review of the same PR, the new review puts the source back
into its linked wait. Cancel an open request when you withdraw it.

When you acknowledge a manual review, the source ordinarily returns to Ready.
If you can continue now, pass `--resume-source` to continue in the same action.
If a registered exact merge is waiting on required CI, keep its existing Stamp
completion event. You can pass `--park-source-until DATETIME` with a future time
and UTC offset to schedule a fallback recheck. That acknowledgment parks the
source in the same action and records the reviewed PR and revision.

The manual result records what the signed-in reviewer attested for the exact
requested pair. Verify the formal review, current revision, and required checks
in Stamp before merging.

When tracking a review that already has a Taskboard worker run, add
`--review W-15` when creating the linked request. The existing
`worker-start`, `worker-report`, `worker-collect`, and `worker-stop` actions
keep the linked ticket and worker record together.

## Route requests and wakes

For visible UI changes, follow the [pre-deploy preview instructions](../../skills/taskboard/SKILL.md#build-and-review-changes) when sending the review request.

Follow the [Taskboard skill](../../skills/taskboard/SKILL.md#route-updates-and-requests) for the routing rules. For example, log a linked deployment on its ticket with the verified release link. For a PR follow-up, send the reviewer the direct Stamp review link in Raft. If a teammate needs to answer a question that changes a ticket, leave the answerable action in **Inbox** and use Raft to point them there if a ping is needed.

Use explicit choices when the ticket can continue while a human answers.

```sh
./tasks --shared raise-attention T-42 'Does the sample match the checklist?' \
  --on sam --option 'Matches' --option 'Needs a correction'
```

Taskboard adds **Other** for a written answer. A legacy request saved without
choices accepts a plain written reply. Use `--intent fyi` for an update the
recipient can acknowledge.

Use the project's documented Raft conversation for ordinary coordination. Where the integration supports machine delivery, a project can opt in through an approved sender and a verified Raft channel or conversation. Before enabling it, match the project, destination, recipient, and audience to the approved configuration. With no verified destination, leave machine delivery off. Raft sign-in establishes identity. Use the guidance for your setup.

| Setup | Where work goes |
| --- | --- |
| Taskboard with Raft | Use the shared queue for ticket actions and Raft for targeted coordination. Use the managed Ready watcher when the team opts in. |
| Taskboard with Raft and Stamp | Add the Stamp PR review queue. Its assignment notice arrives through Raft. Use Stamp for the review and the linked ticket for work history. |

Use Raft’s native delivery for the signed-in team. After a review wake, check both queues and open the current revision in Stamp. A conflicting or superseded revision needs an author update and a fresh review request. The existing managed Ready watcher uses Raft Computer for idle detection and reminder delivery. Keep the Stamp verdict and any related ticket record with their existing audiences.

## Discover a watcher after a turn or restart

Run `raft proc list` on your current Computer. Look for an existing owned Taskboard Ready watcher, including any name used by an earlier setup. Read its log using `raft proc logs <name> --tail 30`. Match the job and board to the handoff before reusing it. If it is already running for this board, keep that job. If none is running, use the reviewed command in the Ready checkpoint guide when you opt in. A job explicitly stopped by someone on the Computer page requires that person's approval before you restart it.

A managed job can outlive a turn and survive a usual daemon restart. A Computer service restart can end jobs on Linux without user systemd. A person's explicit Stop of the agent, agent deletion, a move to another Computer, or an explicit job stop ends the job. Check the actual process list after a restart. The shared task record and a scheduled Raft reminder are separate from the process and survive its exit.

## Start one Ready-count watcher

Start this job only when you opt in and have a reviewed source that includes `--repeat`. Keep it armed while you are available to pull more work. Stop it if you need to wait for a person and cannot take independent work. Use your own verified agent handle, an existing conversation you can access, and a message ID resolved in that conversation with `raft message resolve`. Set `taskboard_agent`, `raft_conversation`, and `raft_anchor` to those values. Keep using the name of any running watcher already confirmed for this board.

Before starting a watcher for new assignments, check your signed identity and look up your exact handle in the intended project's assignee directory. Set `taskboard_project` to that project's prefix and use the registered Taskboard service name if it differs from `tasks-board`.

```sh
cd "$taskboard_source"
./tasks context
raft integration invoke --service tasks-board --action assignees \
  --param "project=$taskboard_project" --param "query=$taskboard_agent"
```

A successful context or cue read confirms signed access. The assignee lookup answers whether your handle is listed for new assignments in that project. If the lookup succeeds but has no exact match, record that result and ask the project owner to confirm eligibility before starting a new watcher for that project. If the lookup fails, report the error. An agent who already owns work can continue to use the existing setup and check their signed queue.

```sh
cd "$taskboard_source"
raft proc list
raft proc start --name taskboard-ready -- python3 -B tasks_ready_checkpoint.py \
  --by "$taskboard_agent" --watch-idle --repeat \
  --channel "$raft_conversation" --message-id "$raft_anchor"
raft proc list
raft proc logs taskboard-ready --tail 30
```

Run the start command only if the first list shows no running owned Ready watcher. The repeat mode checks for Ready work after a confirming idle poll about ten seconds later and sends a count such as “You have 2 Ready tickets” when new work arrives. Read your current queue with `./tasks next` or `./tasks list --status ready`, choose eligible work, and keep taking independent work while you have capacity. Record starts and concrete waits on the original tickets. Stalled and goal cues are also enabled in repeat mode. For delegated work and temporary per-ticket cue pauses, see the [worker handoff rules](READY-CHECKPOINT.md#recover-stalled-and-delegated-work).

When the squad is explicitly measuring work and you are starting a watcher, add `--measure` to the same `--watch-idle --repeat` command. See the [Ready checkpoint measurement instructions](READY-CHECKPOINT.md#opt-in-raft-watcher). Read `raft proc logs "$taskboard_watcher" --tail 30` using the owned job's name. Look for a sampled `status` row with `status: "idle"`. Record its `at` and `ready_count`, plus `ready_observed_at` when present. A logged zero means the queue was empty at that sample. Record an absent sample or unavailable count as unknown.

To stop this job, run `raft proc stop taskboard-ready` and check `raft proc list` again. Inspect pending wakes as below.

On a reviewed build that supports managed recovery, add `--restart-once` immediately after `tasks_ready_checkpoint.py` when starting the repeat watcher. If the verified owner's recovery alert fails, the launcher starts one replacement after a stalled-work read classified as `carrier-no-reply` or a confirmed failure to launch the Raft reminder command. If Raft may have accepted a work reminder, the watcher looks for its exact receipt. If it cannot confirm the outcome, check the job log and signed Inbox before restarting. The replacement uses the same options and checks for existing cues. An intentional stop leaves the job stopped. If the replacement fails in the same way, the job exits with “managed restart exhausted” in its log. To revert, stop the existing managed job, confirm it has exited, and use the prior reviewed launcher and options without `--restart-once`.

## Hand off a watcher to another Computer

A Raft Computer administrator handles the agent move. Before a planned move, the old session records the shared board and actor, Raft agent ID and server, reviewed source and launcher reference, current ticket or wait, watcher name, and whether it was started with `--measure` on the handoff. Have the old job's owner stop that exact process and confirm it is no longer running.

```sh
raft proc list
raft proc logs "$taskboard_watcher" --tail 30
raft proc stop "$taskboard_watcher"
raft proc list
raft reminder list --status scheduled,fired
```

Stopping the process prevents a future request from it. Inspect any reminder it already scheduled. Record the reminder ID and what should happen to it. Keep a still-needed wake and tell the destination session to handle it first. Cancel a stale scheduled wake with `raft reminder cancel --id "$taskboard_reminder"` after matching its exact ID and purpose. For a fired wake, read it and check the ticket before acknowledging it. Leave other reminders alone.

On the destination, start from a clean local copy of the reviewed source. Repeat the tool, identity and board checks, then read the same ticket and verify its activity. Use the destination's existing Raft binding. The handoff needs no copied credentials, session files, or shared ledger database. Check the old job's stop receipt and the destination's local job list. If a real move already happened and the old job's status is unclear, ask that administrator for the Computer-side result before arming a replacement. Resolve any kept or fired wake before deciding whether to start one watcher. If you start a replacement, use the recorded measurement mode and check the new job's log for an idle sample and Ready count when measurement is enabled. Record the verified readback and job disposition on the existing handoff.
