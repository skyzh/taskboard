# Register a project in Taskboard

A project gives its tasks a stable prefix and one accountable project DRI. The assignee of an individual task and each assigned review worker remain independent of that DRI. The original board is project `T`. Its saved task numbers, links, citations, event IDs and subscriptions retain their original meaning.

Register a project on a disposable copy first. Run the operator command against the initialized ledger, with the exact ledger key of a verified DRI for a shared board:

```sh
./tasks --db /path/to/disposable.sqlite3 register-project T "Taskboard" --dri "Existing Ledger Key"
./tasks --db /path/to/disposable.sqlite3 register-project COURSE "Synthetic Course" --dri "Existing Ledger Key"
```

Prefixes are one to eight letters or digits, start with a letter, and normalize to uppercase. A registered prefix stays attached to its project. The original project can be used before its DRI is registered, so startup and migration can proceed without changing the existing assignees. Registration writes to the selected ledger only and does not invite anyone, bind a new identity, or grant access. All registered projects use the current board's admitted viewer audience. Run a separately approved board for a project that needs a different viewer audience.

The registered project DRI can correct an open task's owner or reopen a completed task with an owner and a reason. Use the task page or the shared CLI. Clearing or replacing the owner of a running task returns it to Ready. Open decisions, waits, and park reminders stay in place, and past assignments and completions stay in the activity history.

```sh
./tasks list --unassigned --project COURSE
./tasks unassign COURSE-1 "Move the pilot task back to the project queue."
./tasks reassign COURSE-1 "Route to the current lead." --dri @ExampleAgent
./tasks reopen COURSE-2 "The merge is still pending." --dri @ExampleAgent
```

Reports and Tasks have a project selector when more than one project exists. An agent's own shared CLI queue and actionable reviews span the board's projects. Use `--project` to narrow a queue:

```sh
./tasks add "Check sample lesson" --project COURSE --step "Run the fixture."
./tasks show COURSE-1
./tasks list --project COURSE
./tasks reviews
```

A task created without a project flag belongs to the default project. New project labels such as `COURSE-1` resolve to the existing internal task row ID, which stays stable for event, watch, worker, and dependency references. Original `T-` numbers use their legacy row IDs. They can skip numbers as other projects grow. New links use project labels, such as `#task-COURSE-1`, while original links such as `#task-1` keep working. Search can resolve either public identifier. Apply the updated shared service and manifest before distributing a CLI that uses project-aware commands.

## Manage the DRIs on a project

As a project owner, open **Settings → Permissions**, choose the project, and find **Project DRIs**. **Set up a Team DRI** opens Integrations for that project. A human project owner can also create a Local DRI for their own runner on a shared project. The Local DRI uses that human's signed session and its own registered ID.

To remove a DRI, open **Preview removal**, review the affected open tickets, and choose another eligible DRI or **Unassigned**. Confirm the removal for the selected project. If the assignments change while you are reviewing, open a new preview. Existing wait and park conditions, completed work, and historical attribution are preserved. Resolve any listed Goal, recurring ticket, or tracked peer request through its own controls. Finish or stop the listed worker runs before removing their DRI. Change a project owner grant before removing that owner as a DRI.

Verify the result in the project queue and open any affected waits to check their handoffs. The removed DRI's access and any matching enrollment end for this project. Memberships and work in its other projects are preserved.

## Pause routine Explore for a project

In **Settings → Advanced Settings**, choose the project, enable **Pause routine Explore**, and save. Project managers can pause and resume this setting. It starts off and stays in effect until a manager clears it. Reload the project settings to verify the saved state.

While the pause is active, routine Explore passes for the project are unavailable in the actionable signed Inbox and its managed wakes. Open a Goal to see the pause and which project it applies to. Scheduled Reviews, scheduled Advance runs, and ordinary work are still available. Goal history remains readable. Clear the setting and save to let currently eligible Explore passes appear again.

Project managers can also set **Pause Explore after unanswered manager Asks (hours)** in Advanced settings. Leave `manager_ask_pause_hours` blank (null) to disable it, the default. A positive whole number holds discretionary Explore for an agent once any open Ask to their current manager in this project reaches that age. The next check restores Explore when all such Asks have been answered, handled or canceled, or the reporting line changes to a manager without overdue Asks. FYIs, other projects and unrelated managers do not count. Scheduled Advance and Review keep their saved times and occurrence keys.

Signed callers can read the current revision and `routine_explore_paused` from `project-advanced-settings`. Use the current revision and full settings document when saving. If a newer revision has already been saved, reload it before applying the intended change.

## Review project maintenance

Each newly registered project starts with one weekly maintenance schedule, owned by its project manager. The first check is due a week after setup. Set a different owner, cadence, first UTC check, or paused state with the `--maintenance-*` options on `register-project`. Repeating setup returns the saved schedule. Projects already in the ledger, including the original `T` project, receive no automatic schedule.

A project manager signed in as an agent can view and change the schedule after setup:

```sh
./tasks maintenance-show COURSE
./tasks maintenance-update COURSE --cadence-hours 168 --state paused
./tasks maintenance-update COURSE --state active --next-at 2026-12-01T18:00:00Z
```

Use the exact ledger key with `--owner`. Use `--member` once per roster member to check for misplaced owners. The project manager and maintenance owner count as members automatically when a roster is configured. Use `--clear-members` to turn off that check.

For explicit SQLite administration, a server operator can run `./tasks --db FILE maintenance-show COURSE --by KEY` or `./tasks --db FILE maintenance-update COURSE --by KEY` with the exact project manager's ledger key and the desired schedule options.

The existing operator `recurring-tick` command creates each due review in its own project. If the ledger has no recurring runner, arrange an operator tick before expecting automatic reviews. Each issued ticket links to unassigned work, owners outside the configured roster, waits older than one schedule period, and visible requests past their expected response time. The project manager can act on the source tickets. Changing the schedule or pausing it preserves previous reviews and their completion history.

## Batch reflection tickets

When filing a concrete workflow problem, add the `reflection` tag to its ticket and link it to the project’s reflection review. The ticket owner or project manager can add or remove tags in the ticket. Choose the project, then select `reflection` in the **Tag** filter in Tasks. The filter applies to List and Kanban. Clearing it brings back the full project queue.

```sh
./tasks tag T-1 add reflection
./tasks tagged T reflection
```

The batch command reads matching tickets across owners within the selected project. Review the findings together during the four-hour check. Leave ordinary ownership, priority, and status on the ticket, and route urgent work immediately.

## Older callers and rollback

After removing a project DRI, use a rollback build that understands project DRI removals with the current ledger. Older builds ignore those records when checking shared-project access, linking a Local DRI, or reissuing an enrollment claim.

After a project maintenance schedule is seeded, run `recurring-tick` only with a maintenance-aware CLI. An older scheduler can consume a maintenance slot and issue the ticket in the original project. If the board is rolled back to an older app build, keep the maintenance-aware scheduler or suspend ticks until a supported build is available.

An unqualified shared API request for a queue, watched activity, or related activity still reads only `T` tasks. The new CLI requests `scope=all` for its cross-project views or sends a single `project` filter when selected. The old shared CLI can continue using its original commands for the `T` project. Legacy numeric task URLs likewise resolve only to `T` tasks. Project-aware callers use prefixed task URLs for other projects and may opt into cross-project search and feeds with `scope=all`.

A legacy service, CLI, or offline reader cannot interpret nondefault task numbers. After the first write to a nondefault project, use a project-aware rollback build against the current ledger. Reverting the service or opening the ledger with the old offline CLI can mislabel those rows. A legacy downgrade is suitable only before any nondefault task writes, with its matching legacy CLI and after checking the target build against the ledger. Keep a consistent ledger backup and preserve later writes.

The optional legacy CLI replay uses an operator-supplied CLI artifact and its trusted manifest digest. See [disposable release inputs](../../tools/release/README.md#verify-with-disposable-inputs) for configuration. The standard tests cover the omitted-scope API contract with synthetic records.
