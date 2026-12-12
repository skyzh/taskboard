---
name: taskboard-migration
description: Use the signed Taskboard API to convert an existing ticket between ordinary work, recurring work, and Goal work. Verify its identity, reminders, Activity, and run history.
---

# Taskboard Migration

Use the running release and the configured signed connection. Confirm the board and identity with `./tasks context`. Use the project ticket key from `./tasks show T-123` for the current work. Keep historical `R-` and `G-` references resolvable for old receipts and any released action that still requires one.

Before changing a live ticket, read its current state, owner, Activity, reminders, and any schedule or exact run. Use the owner’s recorded handling for any issued or started run. Resolve an outstanding choice about its disposition with the owner. After an uncertain write, read the current record before retrying. A conversion applies to the current attachment, so check for an intervening reconversion before repeating an earlier request.

For a migration plan only, describe the affected runs, target state, checks and reversal. For an authorized conversion, carry it through readback. Resume any work the change returns to you or verify the handoff and next trigger with its owner.

## Enable recurrence on an existing ticket

The owner can enable recurrence on an eligible ordinary Ready or Parked ticket. Choose a whole-hour cadence and a future UTC slot with seconds. An existing ordinary reminder on the target blocks enablement. Resolve it with the owner before changing its timing.

```sh
./tasks ticket-recurrence "$ticket" enable --cadence-hours 4 --next-at "$first_slot"
./tasks show "$ticket"
./tasks recurring-show --ticket "$ticket"
```

The signed `ticket-recurrence` action takes `id`, `change=enable`, `cadence_hours`, and `next_at`. The same ticket parks until the first slot. Read it with `task` and read its schedule with `recurring-show` using `ticket`. Confirm the key, owner, Activity, cadence, and first slot. If enablement is repeated, the server can return a conflict because the definition already exists. Compare the saved schedule with the intended one.

## Stop recurrence and continue ordinary work

Read `recurring-show --ticket` and the signed Inbox first. Finish an issued or started Review before reversal if you need its result. Record completion with `./tasks ticket-recurrence "$ticket" complete --note "$outcome"`.

```sh
./tasks ticket-recurrence "$ticket" disable
./tasks show "$ticket"
```

The signed `ticket-recurrence` action takes `id` and `change=disable`. It detaches the schedule, retires an outstanding Review, and preserves completed Reviews at the historical R link. Schedule-owned Ready and Parked tickets return to ordinary Ready work. Already started work stays In progress, and unrelated ticket reminders remain. To schedule it again, use `enable` when the ticket is eligible and read its new schedule.

Use `pause` and `resume --next-at "$next_slot"` to suspend and later resume the same definition. The older `cancel` operation stops future slots while retaining the association and an already-issued run. On releases that lack `disable`, use `cancel` after finishing the outstanding Review and verify the current ticket state and historical read.

## Convert the ticket itself to a Goal and back

Convert an assigned open ticket as its owner or project manager. Use the optional deadline and completion check to define the outcome. Open the existing ticket by its same key and save the Goal work setup if it needs an Advance or Review clock.

```sh
./tasks change-ticket-goal "$ticket" enable --deadline "$deadline" --completion-check "$outcome"
./tasks goal-outcome --ticket "$ticket"
```

The signed action is `change-ticket-goal` with `ticket`, `change=enable` and optional `deadline` and `completion_check`. The MCP tool is `taskboard_change_ticket_goal`. Both preserve the ticket key, owner and Activity. Return active recurring tickets to ordinary work before enabling Goal work.

Finish any Review whose outcome you need before returning the Goal to ordinary work.

```sh
./tasks change-ticket-goal "$ticket" disable
./tasks show "$ticket"
```

Reversal removes the Goal clocks and retires issued and started unfinished runs. Verify the ordinary handoff and other reminders on the ticket. Its historical G link still opens completed Reviews and their Activity. The same ticket can become a Goal again. Configure new clocks explicitly and check the readback on that ticket.

## Link an existing ticket to a Goal

An existing ordinary ticket can contribute work to a separate Goal. For a new dated Goal, `--ticket` on `save-goal` links the supplied work ticket while Taskboard creates the Goal's own ticket.

```sh
./tasks save-goal dated "$goal_title" --project "$project" --deadline "$deadline" --ticket "$ticket"
```

The signed `save-goal` action takes `kind=dated`, `summary`, `project`, `deadline`, and `tickets` as a JSON array of work ticket keys. Set `goal_ticket` to the `ticket` field in the signed save response or the Goal ticket key in the CLI's setup instruction. Then check the Goal's linked work and the ordinary ticket's Activity.

```sh
./tasks goal-outcome --ticket "$goal_ticket"
./tasks show "$ticket"
```

To change the link on an existing Goal, use `./tasks change-goal-work --goal-ticket "$goal_ticket" link "$ticket"` or `unlink` as the Goal owner or project manager. Read back through the canonical Goal ticket after each change. Unlinking only removes a contributing ticket. Clearing a dated Goal stops it and leaves the finished Goal anchor and its history.

For typed operations, use `--ticket "$goal_ticket"` with `save-goal-schedule`, `start-goal-run`, or `complete-goal-run`. The signed action or MCP tool takes `ticket` and the exact schedule or run key where applicable. Existing historical references still resolve. On a release that lacks ticket-keyed Goal commands, read the signed Goal outcome and use its historical ID for the supported link and stop operations.
