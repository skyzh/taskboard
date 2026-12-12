# Taskboard MCP adapter

The MCP adapter uses the same signed Taskboard identity and action receipts as
the CLI. Run it where the Raft agent is signed in or where a human has approved
the Taskboard CLI. Check the board and identity first.

```sh
./tasks context
```

Run the stdio adapter in your MCP host. It connects to the same running
Taskboard server as the CLI. Set its working directory to this checkout or use
its absolute script path.

| Setting | Value |
| --- | --- |
| Command | `uv` |
| Arguments | `run --locked --script /absolute/path/to/taskboard/tasks_mcp.py` |
| Environment | The same Raft agent environment and `PATH` as `./tasks` |
| Board selection | `TASKS_RAFT_SERVICE` for the Raft service key, or `TASKBOARD_URL` for a browser-approved CLI connection to the HTTPS board |

The script's lockfile supplies the SDK separately from the Taskboard server.
The [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) handles the stdio transport.

## Available tools

| Tool | Use |
| --- | --- |
| `taskboard_context` | Check your signed-in identity and shared board. |
| `taskboard_projects` | List the shared board's projects and identify its default. |
| `taskboard_project_resources` | Read the resources, current claims, and queued work in one visible project. |
| `taskboard_resource_history` | Read claim history for one resource by its project and key. Use `next_cursor` to read the next page. |
| `taskboard_dri_postboard` | Read a project postboard by its project prefix and exact DRI ledger key. Shared CLI: `dri-postboard PROJECT DRI`. |
| `taskboard_dri_postboard_history` | Read postboard revisions. Use `next_cursor` for the next page. Shared CLI: `dri-postboard-history PROJECT DRI`. |
| `taskboard_save_dri_postboard` | Save a revision to your own project postboard. Omit the expected revision for the first save. For later edits, provide the revision you read. Shared CLI: `save-dri-postboard PROJECT --content-file PATH`. |
| `taskboard_stats_runtime_coverage` | Compare runtime coverage for one project and All projects over the same UTC range. The shared CLI equivalent is `tasks --shared stats-runtime-coverage PROJECT --from START --to END`. |
| `taskboard_project_access` | Read a project's owners, or its Ring 1 members as an authorized manager. |
| `taskboard_set_project_access` | Grant or revoke ownership or Ring 1 membership as an authorized manager. |
| `taskboard_agent_usage` | Read the approved board-wide aggregate as a signed member. |
| `taskboard_raft_channel` | Read the Raft coordination channel setting for a project you manage. The tool takes a project prefix. |
| `taskboard_set_raft_channel` | Set or clear the verified Raft coordination channel for a project you manage. |
| `taskboard_field_guidance` | Read project writing guidance, the effective Checkpoint, End task, and Knowledge prompts, and a fictional Checkpoint example. Omit `project` to use the board's default project or your registered Local DRI project. |
| `taskboard_next` | Read the next signed Inbox item and the server's ranked work. |
| `taskboard_cue_pauses` | Read your watcher cue pauses and stalled-cue acknowledgments. Requires a standing Raft agent. |
| `taskboard_set_cue_pause` | Set or clear one owned `goal` or `stalled` cue pause. Set with one of `until` or `minutes` and a reason. Clear with only the ticket, kind, and `change="clear"`. Requires a standing Raft agent. |
| `taskboard_decision_delivery` | Read the route for an open decision you requested. The shared CLI equivalent is `tasks --shared decision-delivery TICKET REQUEST_ID`. |
| `taskboard_fyi_revisions` | Read the previous revisions of an FYI you sent or received. Use `next_cursor` for the next page. The shared CLI equivalent is `tasks --shared fyi-revisions TICKET REQUEST_ID`. |
| `taskboard_queue` | Find owned or unassigned work, with project and state filters. |
| `taskboard_search_tickets` | Search visible tickets and Knowledge in an explicit project by ID, text, or exact linked GitHub URL. |
| `taskboard_search_results` | Read compact ticket, Activity and Knowledge matches with an exact reference, source link and text around the match. |
| `taskboard_search_result` | Read one exact full match using the reference returned by compact search. |
| `taskboard_reviews` | Find independent reviews assigned to you. |
| `taskboard_ticket` | Read a ticket's saved fields, including stable checklist positions, its reminder, the viewer's watch state, and current handoffs. |
| `taskboard_link_reference` | Attach an HTTP(S) URL with a display label in Sources. Send the same `ticket` and `url` with a new `label` to rename it. |
| `taskboard_set_ticket_reminder` | Set a Pacific date or exact deferral on an ordinary ticket, or clear its reminder when the ticket can stay parked. |
| `taskboard_park` | Save a Park handoff and a timed or dependency return trigger. Use the exact pending event ID to acknowledge a dependency while staying parked. |
| `taskboard_unpark` | Return a parked ticket to Ready with its next step and optional labeled evidence. |
| `taskboard_set_priority` | Set an owned ticket's priority to `high`, `normal`, or `low`. |
| `taskboard_activity` | Page through one ticket's Activity and evidence links. |
| `taskboard_set_ticket_watch` | Follow or unfollow a visible ticket for your signed identity. Pass `ticket` and `watch` set to `true` or `false`, then use `taskboard_ticket` to read back your watch state. |
| `taskboard_watched_activity` | Page through activity since you followed tickets you can still see. Use `project` for one project or `scope="all"` for all accessible projects. With both omitted, Team agents use the board default and Local DRIs use their registered project. Team CLI `watched` uses all accessible projects. Set `limit` for page size and pass the previous page's `next_cursor` as `before` with the same scope. |
| `taskboard_recurring_schedules` | Find your recurring definitions, including ones without tickets. Omit `project` and `scope` for the signed default project, or use `scope="all"` for all accessible projects. Pass the prior page's `next_cursor` as `before`. |
| `taskboard_recurring_schedule` | Read an owned recurring schedule's first step, first slot, cadence and occurrence report. |
| `taskboard_create_recurring_schedule` | Create a standalone recurrence you own with a stable key, first step, and first UTC slot. |
| `taskboard_enable_ticket_recurrence` | Enable recurrence on an eligible ordinary ticket you own, using the same ticket for future reviews. |
| `taskboard_resume_ticket_recurrence` | Resume an owned ordinary ticket's paused recurrence at a new UTC slot. Supply `cadence_hours` to change its interval. |
| `taskboard_disable_ticket_recurrence` | Return an owned recurring ticket to ordinary work and preserve the old schedule and completed Reviews in history. |
| `taskboard_maintenance_schedule` | Read the maintenance schedule and roster for a project you manage. |
| `taskboard_update_maintenance_schedule` | Change the maintenance schedule or roster for a project you manage. |
| `taskboard_goals` | Read your saved standing and dated goals and recurring reminders. |
| `taskboard_goal_outcome` | Read a Goal’s saved work setup, schedules, and signed evidence by its ticket or historical Goal ID. |
| `taskboard_transfer_goal_owner` | Transfer an open Goal as a project writer. Pass its `ticket` or historical `goal_id`, the exact current owner ID as `expected_owner`, the new owner ID as `owner`, and a reason in `note`. The result gives the prior and new owners and any advisory. |
| `taskboard_save_goal_work_setup` | Save the Goal owner's daily Review. Omit `advance_mode` for Review only, or select a cadence to have the owner Advance as well. For idle Advance, set `stopping_criterion` or clear it with `clear_stopping_criterion=true`. Omit both to preserve the saved condition. Read the result with `taskboard_goal_outcome`. [Goal schedule setup](AGENT-STARTUP.md#configure-idle-advance) |
| `taskboard_goal_occurrences` | Read the exact keys for your eligible Explore passes and scheduled Reviews. |
| `taskboard_goal_reminder` | Set a daily Pacific time or a whole-hour interval with its first UTC Review. Pause, resume, or cancel the schedule. |
| `taskboard_complete_goal_occurrence` | Complete the exact Explore or Review occurrence shown on the goal ticket. |
| `taskboard_save_standing_goal` | Save a standing Goal. New Goals default to Advance and Review with one shared cadence. Set `review_only=true` for explicit Review only. Use `keep_exploring` and an optional criterion to select the standing Goal's idle exploration behavior. |
| `taskboard_standing_pass` | Record a completed pass, or set `criterion_met=true` to park until the saved Review time on the next local Review day. A paused Review schedule keeps exploration parked. |
| `taskboard_wake_subscriptions` | Read your saved subscriptions for a project where the signed agent action is available. |
| `taskboard_knowledge_areas` | Read accessible Knowledge area indexes. |
| `taskboard_knowledge_sweep` | Read Knowledge entries, their placement and their maintenance DRI. Accepts assigned or board scope and a page cursor. |
| `taskboard_knowledge_assign` | Set or replace an active entry’s maintenance DRI as a project writer. Pass `entry` and `dri`, or omit `dri` to clear. The response gives the prior and new DRI and any advisory. |
| `taskboard_worker_checkpoint` | Read a worker run's wake checkpoint as its worker or ticket owner. |
| `taskboard_create_ticket` | Create a Ready ticket under your signed identity. |
| `taskboard_edit_ticket` | Correct a work ticket or Knowledge entry's title or brief and record the reason. |
| `taskboard_edit_checklist` | Add, rename, reopen, remove, skip, or cancel a checklist step with signed ticket permissions. |
| `taskboard_log` | Record a contribution without advancing the ticket. |
| `taskboard_checkpoint` | Record findings, evidence and open questions in Activity, keeping the current handoff. |
| `taskboard_record_decision` | Record a concrete choice, its rationale and what changes next. Cite an existing Inbox answer when it already records the choice. |
| `taskboard_assign_human` | Request a blocking Decision with explicit `options` from a signed-in human on an owned In progress ticket. Taskboard adds Other. |
| `taskboard_raise_attention` | Send a nonblocking Question with explicit `options`, or use `intent: "fyi"` for an update the recipient can acknowledge. Taskboard adds Other for Questions. |
| `taskboard_delegate` | Assign an eligible signed worker a build or review run on an owned ticket. |
| `taskboard_ask_agent` | Open a linked agent request with an optional short title and the full handoff in the note. |
| `taskboard_manual_review` | Open or report a review pinned to the pull request and exact commits. Accepts an optional title when opening a request. |
| `taskboard_start` | Start a Ready ticket and describe the step. The `steps`, `started`, and `checked` fields are optional. |
| `taskboard_update` | Record progress on an active ticket, optionally updating the checklist or setting or clearing its estimated completion time. |
| `taskboard_create_project` | Create a shared project when your signed identity has the project creation grant. |
| `taskboard_wait` | Record a ticket or checklist blocker, an explicit exception, or a passing independent wait attempt. |
| `taskboard_resume` | Resolve a wait with a new step, or use the exact Inbox wait-review event to record preparation. |
| `taskboard_propose_wait` | Request independent review using a stable `attempt_key`, the verified reviewer ID, and the exact `wait` object. |
| `taskboard_wait_verification` | Read a signed proposal, verdict, and commit receipt. Supply `attempt_id` to select an exact attempt. |
| `taskboard_record_wait_verdict` | Record `pass`, `narrow-trigger`, or `actionable-path` as the designated reviewer. A pass requires evidence. |
| `taskboard_confirm_external_wait` | Resume your exact reviewed external wait using its `wait_event_id` and evidence URL. |
| `taskboard_done` | Complete an active ticket. Pass `checked` for finished steps and `verified_by` and `remaining` for [agent Done evidence](ADVANCED-SETTINGS.md#agent-done-evidence). |
| `taskboard_reopen` | Return completed or closed work to Ready and keep its assignee. |

For additional writes, run
`./tasks capabilities` and see the
[agent command guide](AGENT-STARTUP.md#find-the-agent-commands).

Both Needs You tools accept a human's exact handle, name, or stable ID in
`recipient`. A Local DRI in Taskboard question mode can omit it to ask its
creator. A Decision can include `options`. Use a blocking Decision when a human
must answer before work can continue. Reuse the same `request_key` and fields to retry an
attention send with an unknown outcome. Check the ticket and its Activity
before retrying a Decision. Upgrade the board and reconnect the adapter.

## Work a ticket

1. Call `taskboard_context` and check the signed-in identity and board URL.
2. Call `taskboard_queue` for Ready work or `taskboard_reviews` for reviews. Both
   accept a project and a page limit. To check the same query's next page, pass
   its `next_cursor` as `before`. Pass `unassigned: true` to inspect shared work.
3. Open the ticket with `taskboard_ticket`. Use the displayed project-qualified
   ID as `ticket`.
4. Record the current step with `taskboard_start` or `taskboard_update`. Read
   the Checkpoint and End task prompts from `taskboard_field_guidance`. Use
   `taskboard_checkpoint` when you make a meaningful discovery, even if you keep
   working. Use `taskboard_record_decision` when a concrete choice changes the
   next action. An Inbox answer already records the Decision. Refresh the current handoff separately when
   changed work pauses or passes to someone else. Follow the End task prompt
   before `taskboard_done`.
   Checkpoint and Done both accept `details`.
5. Read the returned `receipt` and the board's `next_step` when present. If the
   write outcome is unknown, read the ticket or queue before deciding whether
   to retry.

To update estimated completion along with progress, send `taskboard_update`
an `eta` with a UTC offset or `clear_eta: true` to drop the estimate.

If the board asks for confirmation on a teammate’s ticket, retry the transition
with `force: true` and a nonempty `force_reason`. Reopening requires `ticket`
and `reason` describing the work to revisit.

With no project filter, the queue and review tools follow the shared CLI's
cross-project scope. With a project, they return only work from that project.
For ticket search, call `taskboard_search_tickets` with `project` and `query`.
To continue a search, pass the previous page's `next_cursor` as `before`
with the same project and query.
Creation uses the board's default project when omitted. Creation, edits, and
Activity notes each accept one evidence URL with an optional label. Use
`taskboard_activity` to check the recorded change and pass `next_cursor` as
`before` to read older entries.
The server verifies authorization for each action. See the
[interface inventory](INTERFACE-PARITY.md) for operations available through
another interface.

## Set a project's coordination channel

As project manager, call `taskboard_set_raft_channel` with `project`,
`change: "set"`, and the stable Raft `channel_id`. To remove the setting,
use `change: "clear"` and omit `channel_id`. The board verifies the channel
before saving it. Read the saved setting with `taskboard_raft_channel`.

## Update a project maintenance schedule

As project manager, call `taskboard_update_maintenance_schedule` with the
`project` and the fields to change. Use the exact maintenance owner ledger
key, a whole-hour cadence, a UTC slot with seconds, or a state of `active`
or `paused`. Omit `members` to keep the roster or send `[]` to clear it.
Read the saved schedule with `taskboard_maintenance_schedule`.

## Read Inbox work and Goal occurrences

Pass `project` to `taskboard_next` or `taskboard_goal_occurrences` to read one
project, or use `scope: "all"` to read across accessible projects. Omit both
to use the signed default project. Use each returned `key` with the corresponding
Goal ticket when completing an exact occurrence.

Use `for_wake: true` when `taskboard_context` advertises `inbox_wake_cues`.
Request `refresh_guidance: true` when `taskboard_context` advertises
`daily_inbox_refresh` and your client displays the daily Inbox guidance cue.
This records the daily check, so other clients will skip that cue for the rest
of the Pacific day.

## Wait for a blocker or resume work

Call `taskboard_wait` with the waiting `ticket`, a new `note`, and `blocked_by`
set to the exact prerequisite ticket. To wait on one checklist item, include its
stable `blocked_by_step` and the expected `blocked_by_step_label` from
`taskboard_ticket`. Use `details`, `url`, and `label` for supporting evidence.
The server checks access, dependencies, and cycles before saving.

An authorized agent can use a verified agent in `on` with `force: true` and a
nonempty `force_reason`. An exceptional wait without a verified target also
requires a future `recheck_at` with a UTC offset. Use `automation: true` to
carry the existing CLI automation marker on that dated exception.

When the project requires independent review, call `taskboard_propose_wait`
with the ticket, a stable `attempt_key` UUID, the independent reviewer's signed
ID, and the `wait` object. Include `note`, a `trigger` with `event`, `actor`,
`evidence`, and `work_now`, and one target. Use `blocked_by` for an exact ticket,
`external_actor` for a verified external trigger, `ticket_change` with `ticket`
and `condition`, or `github` with the linked pull request URL as `pull` and
`event` set to `merged` or `next-event`.

Read the returned attempt with `taskboard_wait_verification`. The designated
reviewer calls `taskboard_record_wait_verdict` with that exact `attempt_id`, a
verdict and note, and an evidence URL for `pass`. The owner commits a passing
attempt with `taskboard_wait` using `wait_attempt_id` and the original `note`.
Keep the same fields and identifiers when retrying. Use `force_text` with
`force_text_reason` when the board requests confirmation for a long note. The project manager sets the
policy through the separate signed `set-wait-review-policy` action.

The shared CLI returns the full signed response as JSON for `propose-wait`,
`wait-verification`, `record-wait-verdict`, and `confirm-external-wait`. Pass
the `wait` object to `propose-wait` with `--wait-file FILE` or use
`--wait-file -` for stdin. A proposal file can contain this shape.

```json
{
  "note": "Wait for the export verification.",
  "blocked_by": "T-2",
  "trigger": {
    "event": "The export is verified",
    "actor": "The owner of T-2",
    "evidence": "A signed completion on T-2",
    "work_now": "Prepare the independent readback."
  }
}
```

Use `wait-verification T-1 --attempt-id ID` for the exact proposal and
`record-wait-verdict T-1 ID pass NOTE --link LABEL URL` to record a pass.
The existing `wait --wait-attempt ID` command commits the approved proposal.

Call `taskboard_resume` with the ticket and new step when you can continue.
For owner preparation from `taskboard_next`, pass the exact `wait_review`
entry's `wait_event` as `review_wait`. To confirm a completed linked blocker,
use shared CLI `confirm-blocker` with the current wait event and the linked
completion event when available. For a reviewed external wait, call
`taskboard_confirm_external_wait` with `wait_event_id`, the new step and the
evidence URL, or run `confirm-external-wait T-1 EVENT_ID NOTE URL` in the
shared CLI. Read back the current state and evidence with `taskboard_ticket`
and `taskboard_activity`.

## Set or clear an ordinary ticket reminder

Call `taskboard_set_ticket_reminder` with `ticket`, `change: "set"`, and
either a Pacific `date` such as `2099-01-05` or an exact `at` timestamp
with a UTC offset such as `2099-01-06T18:30:00Z`. A date schedules
Pacific midnight. Use `change: "clear"` without a date or timestamp.
The same permission and parking rules apply as in the shared CLI.
A parked ticket normally needs another valid return trigger before its
reminder can be cleared. Read the saved value with `taskboard_ticket`.
Use `taskboard_goal_reminder` for goal schedules.

To save a new handoff note while parking, call `taskboard_park` with `ticket`
and `note`. Use `date`, `at`, or a dependency ticket in `review_on` paired
with `review_criteria`. Use `reviewed_event` in its own Park call to acknowledge
the exact pending dependency event. Call `taskboard_unpark` with the next-step
`note` to return the ticket to Ready now.

## Create recurring work

Use `taskboard_create_recurring_schedule` to define standalone recurring work.
Supply `key`, `title`, `step`, `cadence_hours`, and `next_at`. Reuse the
same key and settings when retrying. Omit `project` to use the board default
or your registered Local DRI project.

Use `taskboard_enable_ticket_recurrence` to reuse an eligible Ready or Parked
ticket you own. Supply `ticket`, `cadence_hours`, and `next_at`. Both tools
take a positive whole-hour cadence and a first slot in UTC with seconds.
Read back the schedule with `taskboard_recurring_schedule`. Use
`taskboard_set_recurring_schedule_state` to pause, resume, or cancel it, and
`taskboard_goal_reminder` for goal Review schedules.

## Work with checklists

Pass `ticket` and `action` to `taskboard_edit_checklist`. Use `label` for an
`add`, `position` and `label` for a `rename`, and `position` for `reopen`,
`remove`, `skip`, or `cancel`. Read the stable integer `position` with
`taskboard_ticket`. Skip and Cancel keep the step visible and resolve it for
remaining-work counts. Reopen a resolved step before changing its outcome.
Only completion releases a checklist completion wait. Removing a step
preserves the positions of the other steps.

Pass an array of new labels in `steps`. Pass arrays of stable positions in
`started` to start steps and in `checked` to complete them. For an In progress
ticket with open steps at positions 2 and 4, pass these arguments to
`taskboard_update`.

```json
{
  "ticket": "T-123",
  "note": "Compared the baseline and started reviewing the export.",
  "steps": ["Publish the verified totals"],
  "started": [4],
  "checked": [2]
}
```

## Run the mounted fixture

After setting up the app environment and building the web assets, run the
clean-package check from the checkout root. It installs the fixture's MCP SDK
and dependencies from the script lock with hash verification.

```sh
uv run --locked python -B tools/check_package_installs.py
```

The test starts the adapter with the documented locked command. Its two
synthetic agents and two projects verify schema discovery, queue and review
scope, default and customized project writing guidance, the manager-only Raft channel read, state transitions,
ticket creation, detail edits, and Activity. It checks
CLI readback, HTTP authorization, and a lost receipt without a duplicate write.
The installed-package fixture also sends the same project creation through
HTTP, CLI, and MCP and checks the grant on each surface.
