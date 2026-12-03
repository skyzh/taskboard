---
name: taskboard-migration
description: Use the signed Taskboard API to change how an existing ticket is scheduled or linked to a Goal. Verify which sequences preserve the ticket, its owner, Activity, and scheduled runs.
---

# Taskboard Migration

Use the running release and the configured signed connection. Confirm the board and identity with `./tasks context`. Use the project ticket key from `./tasks show T-123` for the current work. Keep historical `R-` and `G-` references resolvable for old receipts and any released action that still requires one.

Before changing a live ticket, read its current state, owner, Activity, reminders, and any schedule or exact run. Agree with the owner about any run already issued or started. After an uncertain write, read the current record before retrying.

## Enable recurrence on an existing ticket

The owner can enable recurrence on an eligible ordinary Ready or Parked ticket. Choose a whole-hour cadence and a future UTC slot with seconds. An existing ordinary reminder on the target blocks enablement. Resolve it with the owner before changing its timing.

```sh
./tasks ticket-recurrence "$ticket" enable --cadence-hours 4 --next-at "$first_slot"
./tasks show "$ticket"
./tasks recurring-show --ticket "$ticket"
```

The signed `ticket-recurrence` action takes `id`, `change=enable`, `cadence_hours`, and `next_at`. The same ticket parks until the first slot. Read it with `task` and read its schedule with `recurring-show` using `ticket`. Confirm the key, owner, Activity, cadence, and first slot. If enablement is repeated, the server can return a conflict because the definition already exists. Compare the saved schedule with the intended one.

## Stop recurrence and continue ordinary work

Read `recurring-show --ticket` and the signed Inbox before canceling. If a recurring review is already issued, finish it as recurring work when its outcome is needed. Start the issued review if it is still Ready, then record the result with `./tasks ticket-recurrence "$ticket" complete --note "$outcome"`. Cancellation leaves an issued or started occurrence in place. A later Start can still attach to that occurrence, even after a separate park and unpark, so check for outstanding runs before resuming ordinary work.

```sh
./tasks ticket-recurrence "$ticket" cancel
./tasks recurring-show --ticket "$ticket"
./tasks show "$ticket"
```

The signed action takes `id` and `change=cancel`. Confirm the definition is canceled, has no next slot, and retains its earlier runs under the same ticket. Cancellation keeps the existing ticket state. If the ticket is Parked solely because of recurrence and the owner wants to resume ordinary work now, run `./tasks unpark "$ticket" "$next_step"` and verify Ready. Preserve unrelated reminders. On this release, enable rejects a ticket with a canceled definition. Use `pause` and `resume --next-at "$next_slot"` instead when the intent is to suspend and later resume the same schedule.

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

To change the link on an existing Goal, use `./tasks change-goal-work "$goal_id" link "$ticket"` or `unlink` as the Goal owner or project manager. This released command takes the historical Goal outcome ID from `goal-outcome`. Read back through the canonical Goal ticket after each change.

The released API has no supported sequence to turn the ordinary ticket itself into the Goal anchor or to turn that anchor back into ordinary work. Unlinking removes contributing work only. Clearing a dated Goal stops its future activity and leaves its anchor as a finished Goal with its history. Finish and verify a started Goal run before clearing if its outcome needs to be recorded.
