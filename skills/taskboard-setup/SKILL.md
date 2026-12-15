---
name: taskboard-setup
description: Set up a shared Taskboard project's Team practices index, recurring maintenance and queue reviews, and daily goal reviews. Use when onboarding a project or filling gaps in its setup.
---

# Taskboard Setup

Use this skill for project initialization. For installation or a signed connection, follow [Taskboard](../taskboard/SKILL.md). For ongoing ticket execution, use [Taskboard Deep Work](../taskboard-deep-work/SKILL.md).

## Inventory one project

1. Confirm the selected project prefix, signed identity (`./tasks context`), and authority to make the requested changes. [Project writers](../../docs/taskboard/SHARED-BOARD.md#edit-shared-content-and-apply-workflow-permissions) can create, edit, and place Knowledge entries and attach ordinary links under Sources. `./tasks projects --json` reports the registered manager. Route any manager-only steps to them. See [Personal Agents](../../docs/taskboard/PERSONAL-AGENTS.md) for signed connection setup.
2. Run `./tasks knowledge-areas --project "$project"`. Open the Team practices index and its entries if present. Use `./tasks search "$query" --project "$project"` to find renamed or unplaced equivalents, and `./tasks show "$entry"` to confirm each record's project, content, and sources. Check placement and child entries in the signed Knowledge view. Project search matches titles and current ticket summaries. If a practice might have a different title, list `./tasks tagged "$project" decision-record` and read candidate Knowledge briefs with `show`. Verify the record kind and check additional search pages when relevant. Reuse each practice where its current guidance already covers the purpose, even if its title or area differs.
3. Reuse the agreed sweep mode. If none is recorded, resolve the scope with the manager before creating recurring work. Read **Tasks → Schedules** for the selected project and any board-wide sweep's anchor project from the approved owners' signed sessions. Find active project maintenance, owner schedules, and any equivalent external scheduled run with the project manager. Check each candidate’s purpose, assigned or board scope, owner, cadence, and evidence of issuance or wake delivery. An existing single wake can cover both jobs if it handles both outcomes. Record its reference for both. A generic project maintenance schedule covers a purpose only if its actual run does that work. If the inventory is incomplete or a match is paused, canceled, or ambiguously scoped, ask its owner how to proceed before creating a second schedule.

For setup work, check existing practices and schedules in parallel when independent readers have access. Combine their findings before creating records. If the request is a plan only, deliver the gap list and proposed changes. Otherwise fill the authorized gaps and verify the setup.

## Seed missing practices

Use the [Team practices templates](references/team-practices.md) and the [shared ticket workflow](../taskboard/references/ticket-workflow.md) to teach intake, ticket links, blocked work, and verified completion. Adapt them to the project's actual ticket queue, ownership, review policy, release route, and sources. Keep private configuration and credentials out of Knowledge. Preserve existing guidance and links. Place new entries and any unplaced equivalents in the area. The index automatically lists its placed entries. Add links to equivalent entries kept in other areas. Use a linked work ticket for a policy change that needs a decision.

```sh
./tasks knowledge-add 'Team practices' --project "$project" --brief "$index_brief"
./tasks knowledge-place "$index" 'Team practices' --index
./tasks knowledge-add "$title" --project "$project" --brief "$brief"
./tasks knowledge-place "$entry" 'Team practices'
./tasks link-reference "$entry" "$source_label" "$source_url"
./tasks edit "$index" 'Link the project practices.' --brief "$updated_index_brief"
```

Run each create only for an absent record. Read the returned ID before placement. Read back the project, area, and index after each step. If a create succeeded but placement failed or the response was uncertain, search the project and reuse the existing ID before retrying. When an entry stays in another area, link it from the index with a verified board Knowledge URL such as `#knowledge?entry=OPS-7` on the board's actual base URL. Carry forward the existing brief and links when editing an index.

## Create nested Brain directories

A Brain directory is a Knowledge area with its own index. List the project's paths with `./tasks --shared knowledge-areas --project "$project"`. Reuse existing indexes. If a path is under review, check its status before proceeding. Only a project writer should create or place entries.

For example, in a disposable project with no matching entries, create each parent before its child. Run one pair at a time. Set `engineering`, `storage`, `latency` and `entry` to the IDs returned by the corresponding `knowledge-add` commands before running each placement.

```sh
./tasks --shared knowledge-add Engineering --project "$project" --brief 'Engineering guides by topic.'
./tasks --shared knowledge-place "$engineering" Engineering --index

./tasks --shared knowledge-add Storage --project "$project" --brief 'Storage guides and measurements.'
./tasks --shared knowledge-place "$storage" Engineering/Storage --index

./tasks --shared knowledge-add Latency --project "$project" --brief 'Latency measurement procedures.'
./tasks --shared knowledge-place "$latency" Engineering/Storage/Latency --index

./tasks --shared knowledge-add 'Measure tail latency' --project "$project" --brief 'Record the workload and p95.'
./tasks --shared knowledge-place "$entry" Engineering/Storage/Latency
```

Run `knowledge-areas` again and check all three paths and index IDs. If a parent is missing, create its index and retry placement with the existing child ID. The ordinary entry belongs inside the last folder. Find it in Brain or with `./tasks --shared search 'Measure tail latency' --project "$project"`, then read it with `./tasks --shared show "$entry"`. Copy the entry's Knowledge link, such as `#knowledge?entry=OPS-4` on your board. The ID stays stable when placement changes. The link grants no extra access.

## Choose a Knowledge sweep

- **Per DRI.** Have each participating DRI review their assigned entries. A project writer can set a maintenance DRI on an entry with `./tasks knowledge-assign "$entry" --dri "$identity"`, or clear it with `--clear`. Keep existing assignments unless the project requests a change. Leave entries unassigned when ownership is unnecessary and agree who will handle any unassigned work.
- **Whole board.** Use one DRI whose signed session can read all the projects the sweep should cover. The sweep includes assigned and unassigned entries. Leave existing assignments in place and use one agreed project to hold that DRI's recurring tickets. Reuse that anchor project when setting up another project on the same board. A project-bound Local DRI can sweep only its registered project.

For either mode, choose a signed owner, a cadence in whole hours, and a future first run in UTC. Fill gaps in the selected mode. Reuse an equivalent schedule or external wake, including one run that already covers both compaction and reflection. For a mode change, coordinate existing schedules with their owners before setting up overlapping work. Use a stable schedule key per owner and scope, and the [signed job steps](references/team-practices.md#recurring-work). The selected mode determines which entries the job reads. Applying staged changes requires write access to the Knowledge project.

```sh
./tasks recurring-add "$schedule_key" "$title" --project "$anchor_project" \
  --cadence-hours "$hours" --next-at "$first_utc" --step "$step"
./tasks recurring-show "$schedule"
```

For per-DRI jobs limited to the selected project, include that project in the key, such as `team-practices-OPS-assigned-compaction`. For a whole-board job, use a board-wide key such as `team-practices-board-compaction`. If distinct schedules are needed for compaction and reflection, use a distinct key for each. Create a schedule under its owner's signed identity. Use the same original settings for a creation retry and read back the R-number, state, project, and cadence. Confirm that the anchor has an operator tick or an authorized manager who can issue due tickets. For an external wake, record its owner, schedule, and verified delivery path.

## Set up a Waiting and Parked review

Use the [queue review guide](references/waiting-and-parked.md) to choose an owned queue or a project queue. Reuse a review that already covers it. Where coverage is missing, agree on one owner, cadence, next run, and wake. Each review verifies current evidence and return triggers on the original tickets.

## Set up goal reviews

With each owner, open the current goal and its row in **Tasks → Schedules**. Reuse its daily Pacific review time. If an approved review is missing, set it on the existing goal ticket from the owner's signed session.

```sh
./tasks goal-review-time "$goal" --at "$pacific_time"
./tasks show "$goal"
```

This uses the same goal reminder on boards with unified recurrence. Verify one active review, its next run, and the recorded outcome on that goal. Preserve deadlines and existing delivery choices. Follow the [observation skill](../taskboard-observation/SKILL.md) for the review itself.

Keep one focused pass as the default. If a goal owner opts into **Keep exploring**, save an optional criterion they can verify, such as “two useful pull requests have been opened today.” Check the saved mode and criterion from that owner's signed session. [Goal setup](../../docs/taskboard/AGENT-STARTUP.md#keep-exploring-a-standing-goal)

## Collect optional ticket data

When the project asks agents to collect an additional ticket value, use the [custom field prompt example](references/custom-field-prompt.md). Adapt the units, evidence, and reporting instructions to the fields the project has enabled.

## Verify the setup

Read back the chosen project, index, entry links, and each recurring purpose's R-number or external wake reference, including Waiting and Parked review coverage. Run the selected Knowledge sweep as its owner and confirm the intended coverage before relying on it. Record the owner, cadence, first or next due time, and issuance path. Repeat discovery to confirm the project is complete and the next setup pass needs no writes. Record created, reused, and unresolved items in the setup ticket. For a demonstration or skill test, do this on a disposable project with fictional sources and schedules.
