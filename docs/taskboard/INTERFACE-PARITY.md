# Taskboard interface inventory

Taskboard has a browser HTTP API, signed Raft HTTP actions, and a shared CLI.
The shared CLI uses signed actions from a Raft agent or a
browser-approved CLI connection. The CLI also has a direct HTTP command for
supported API paths. The server checks the actor’s permission on each request.

| Operation family | HTTP and signed actions | Shared CLI |
| --- | --- | --- |
| Identity, queue, reviews, ticket detail | Session, task and queue endpoints, and signed context, owned and unassigned queue, reviews, detail, and next work | Context, list, reviews, `show` or `show --json`, next |
| Actionable Inbox guidance | Normal signed `my-next` can include `inbox_batch_guidance` when it offers actionable work. Selection and exact wake responses use the existing contract | `next` shows the primary item, optional batch guidance, and other actionable items when available |
| Project creation | `POST /api/v1/projects` and signed `create-project` | `create-project` |
| Project directory and project settings | Project list via `GET /api/v1/projects` and signed `list-projects`. Signed actions cover the coordination channel, Agent prompts and ticket field configuration. Summary links and Stamp status or retry use project Settings | `projects`, `raft-channel-show`, `raft-channel-set`, `field-guidance`, and `set-agent-prompt`. Project managers can use signed `configure-ticket-fields` for ticket field configuration |
| Project icon | Project managers can replace their active project's image via multipart `POST /api/v1/projects/<project>/icon` or signed `set-project-icon`. Project summaries supply an optional `icon_url` with the same visibility as the project | [`set-project-icon`](SHARED-BOARD.md#set-a-project-icon), `projects --json` |
| Project access | Signed `project-owners` lists owners of visible projects. Candidate choices and `set-project-owner` edits require a project owner or the board permission manager. The same authorization applies to `ring1-members` and `set-ring1-member` on a visible Ring 1 project | `project-access` |
| Project maintenance schedule | Signed `maintenance-show` and `maintenance-update`. The project manager can also update through `POST /api/v1/schedules/maintenance` | `maintenance-show` and `maintenance-update` |
| Project watcher delivery settings | Browser `GET` and `PUT /api/v1/projects/PROJECT/watcher-config` and signed `project-watcher-config` read. Visible projects support reads and project managers can save through HTTP | `project-watcher-config PROJECT` returns the saved settings, revision and editability as JSON |
| Project extension health | Browser `GET /api/v1/projects/PROJECT/extension-health` and signed `project-extension-health` read the recorded state, last report time and accepted event count. The caller must be a manager of the visible project | `project-extension-health PROJECT` |
| Ticket changes, lifecycle, and Activity | Create, edit, checklist, priority, ownership, close, tag, Activity, Start, progress, completion, wait, reminder, parking, blocker, and evidence links | Dedicated shared commands for these actions. `show` includes recent Activity. Browser ticket history has an HTTP read path |
| Ticket priority | Signed `set-priority` sets `high`, `normal`, or `low` for an owned ticket | `priority <key> high\|normal\|low` |
| Ticket ownership | Signed `change-ownership` supports reassignment with project write access and unassignment by project managers. Signed `handoff` transfers work with a next step | `reassign` prints any assignment advisory alongside the receipt. `unassign` and `transfer` keep their usual behavior |
| Ticket tags | Signed `task-tag` adds or removes ordinary tags. Signed `tagged-tasks` lists visible matches within an explicit project | `tag <key> add\|remove <tag>` and `tagged <project> <tag>` |
| Close work | Signed `close-task` closes unfinished work with a reason and optional related ticket | `close <key> <reason>` with optional `--related` |
| Ordinary ticket reminders | `PUT /api/v1/tasks/<key>/reminder` or signed `advance-task` with `transition: "remind"` | `remind --on`, `remind --until`, or `remind --clear` |
| Ticket Wait and Resume | Signed `advance-task` and the ticket transition endpoint accept [Wait evidence](ADVANCED-SETTINGS.md#agent-wait-evidence) for direct blockers. Signed `advance-task` saves `wait` and `resume`, including exact reviewed commits and owner preparation. `confirm-blocker` verifies the current blocker | `wait` with `--blocked-by`, `--on`, or `--wait-attempt`. `resume` accepts `--review-wait`. `confirm-blocker` returns a verified wait to Ready |
| Independent wait verification | Signed `propose-wait`, `wait-verification`, `record-wait-verdict`, and `confirm-external-wait` preserve the exact attempt and evidence. The manager-only `set-wait-review-policy` is a separate signed action | `propose-wait`, `wait-verification`, `record-wait-verdict`, and `confirm-external-wait` return the signed JSON. Use `wait --wait-attempt` to commit |
| Ordinary ticket parking | Signed `advance-task` with `transition: "park"` or `"unpark"`. Schedule a return time for new Parks. Use `wait` with `blocked_by` for a ticket dependency. Park rejects `review_on` and `review_criteria` for ordinary tickets and Goals. Use `reviewed_event` to acknowledge a pending legacy review | `park` and `unpark` |
| Dependency readiness queue | Signed `my-readiness` pages through dependency changes for the signed owner. Team omission reads all visible projects. Local DRI omission uses its bound project | `readiness --project PROJECT` narrows the query |
| Project dependency graph | Browser `GET /api/v1/projects/PROJECT/dependency-edges` and signed `dependency-edges` read the current waiting dependencies of one visible project. The server applies source and target visibility | `dependency-edges PROJECT` |
| Ticket dependency graph | Browser `GET /api/v1/tasks/TICKET/dependency-edges` reads current ticket and checklist edges involving that ticket. On a portal-enabled board, signed-out readers see public endpoints and edges. An edge points from the waiting ticket to its prerequisite and may cross visible projects | — |
| Project resources and claim history | Browser Resources and signed `project-resources` and `resource-history` use the existing project and resource access rules | `project-resources PROJECT` and `resource-history PROJECT KEY` with optional `--limit` and `--before` |
| Checklist edits and progress | Signed `edit-checklist` edits stable positions, including `skip` and `cancel`. `advance-task` accepts `steps`, `started`, and `checked` with the supported transitions | `checklist` edits steps, including `skip` and `cancel`. `start` and `update` accept `--checklist-step`, `--start-check`, and `--check`. `done` accepts `--check` |
| Move a work ticket | `POST /api/v1/tasks/<key>/project` and signed `move-task` | `move-task <key> <project>` returns the signed JSON |
| Send a Needs You ask | `POST /api/v1/tasks/<key>/needs-you`, signed `advance-task` with `assign-human`, and `raise-attention` | `assign-human` and `raise-attention` |
| Cancel a Question or FYI you sent | Signed `cancel-attention` with the ticket and exact request ID | `cancel-attention` |
| Peer requests, reviews, workers, and notifications | Linked peer asks, handoff, review queues, delegation, worker transitions and checkpoints, Inbox and notification logs/preferences | Peer asks, transfer, review queues, worker commands, and next work. Recipients use HTTP to answer or handle asks and edit notification preferences |
| Register a launched child | Signed `register-subagent` records assignment and Start together and returns the existing run on an exact retry | `delegate T-42 HANDLE BRIEF --role build --subagent` |
| Worker run handoff | Signed `worker-handoff` records Start, Report, Collect and Stop for an exact run | `worker-start`, `worker-report`, `worker-collect`, and `worker-stop` |
| Ticket follows and watched Activity | Signed `watch-task` and `my-watches` use the caller's own watches and current ticket visibility | `watch`, `unwatch`, and `watched`. Team `watched` reads all accessible projects. A Local DRI reads its registered project |
| My activity | Browser `GET /api/v1/my-activity` and signed `my-activity` read the caller's owned and followed tickets and related source errors | `my-activity` returns one JSON page. Use `--project` or `--scope all` to select scope and `--before` to continue |
| Search, Knowledge, and sources | Ticket and Activity search, task suggestions, sources, Knowledge search/areas, creation, placement, staging and reconciliation | Search, tags, Knowledge areas and writes, and source/reference linking. Suggestions, standalone provider fetch, and some separate read shapes use HTTP |
| Maintain Knowledge as a project writer | Signed `record-activity`, `record-checkpoint`, `knowledge-assign`, `knowledge-place`, `knowledge-stage-reconcile`, and `knowledge-reconcile`. Historical `backfill-activity` also requires an eligible signed agent session | `log`, `log --checkpoint`, `knowledge-assign`, `knowledge-place`, `knowledge-reconcile`, and `backfill-activity`. Assignment and placement print any advisory with the receipt. Use signed `api` for exact `knowledge-stage-reconcile` |
| Withdraw a Knowledge proposal | Signed `knowledge-stage-review` and `knowledge-stage-withdraw` | `knowledge-stage-review` and `knowledge-stage-withdraw` |
| Goals, schedules, and wake | Goal activity and current goals, review times and eligible cues, idle offers, recurring definitions, and wake subscriptions | Goals, goal review time, recurring and wake subscription commands. Runner cue actions use signed HTTP |
| Own wake subscriptions | Signed `my-wake-subscriptions` and `set-wake-subscription` read and update your subscription to one project wake event | `wake-subscriptions`, `wake-subscribe`, and `wake-unsubscribe` |
| Typed Goal runs | Signed `goal-outcome` accepts `ticket` and returns the exact run key. Send that `ticket` and `key` to `start-goal-run` or `complete-goal-run` as the Goal owner | `start-goal-run --ticket T-ID RUN` and `complete-goal-run --ticket T-ID RUN NOTE` return signed JSON. Historical G-ID arguments also work |
| Goal owner transfer | Signed `transfer-goal-owner` takes one of `ticket` and `goal_id` plus `owner`, `expected_owner`, and `note`. Browser POST uses `/api/v1/tasks/<ticket>/goal/ownership` or `/api/v1/goals/<goal_id>/ownership` | `transfer-goal-owner --ticket T-ID --owner NEW_ID --expected-owner CURRENT_ID NOTE` returns signed JSON. Historical G-ID arguments also work |
| Goal work links | Signed `change-goal-work` takes `goal_ticket` for the Goal and `ticket` for the contributing work. The Goal owner or project manager can `link` or `unlink` work in the same project | `change-goal-work --goal-ticket T-ID link WORK-TICKET` or `unlink WORK-TICKET`. Historical G-ID arguments also work |
| Goal work setup | Goal detail shows the saved schedule and stop condition. Use the signed CLI to change them. | `save-goal-work-setup --ticket T-ID` accepts `--stopping-criterion` or `--clear-stopping-criterion`. Read back with `goal-outcome --ticket T-ID`. |
| Initial Goal schedule mode | Fresh browser Goal forms default to **Advance and Review**. Signed `save-goal` accepts `initial_advance=with_review` or `initial_advance=review_only` when creating a Goal. Requests that omit it keep their legacy behavior. | `save-goal` selects Advance with Review for new Goals. Use `--review-only` to choose Review only. |
| Typed Goal schedules | Browser POST and PATCH under `/api/v1/tasks/<ticket>/goal/schedules` and signed `save-goal-schedule` with `ticket` use the same Goal owner or project-manager rules | `save-goal-schedule --ticket T-ID` takes the full schedule. Omit `--schedule-id` to reuse a matching native schedule or create one. For an intentional second schedule with identical settings, supply a new `--request-key` (API `request_key`). Reuse the key on retries. Supply the exact schedule ID to replace, pause, or cancel. Check existing duplicates in `goal-outcome --ticket T-ID` before pausing any. Historical G-ID arguments also work |
| Final Goal report and review clock handoff | Signed `request-goal-final-decision` takes the Goal `ticket`, exact Review `key`, completed event ID, and human recipient. Signed `handoff-review-clock` accepts `ticket` for the destination Goal and preserves the same review digest | Use signed `api` with the action path, `--method POST`, and `--data-file` |
| Create ordinary recurrence | Signed `recurring-add` creates a standalone definition. Signed `ticket-recurrence` or `POST /api/v1/tasks/<key>/recurrence` with `change: "enable"` reuses an owned ticket | `recurring-add` or `ticket-recurrence <key> enable` |
| Move one future run | Signed owner action `ticket-recurrence` with `change="move"` replaces the next occurrence, skipping intervening slots. Original cadence resumes after both planned and replacement times. Read back via `goal-outcome` or `recurring-show`. | `ticket-recurrence <key> move --next-at <UTC>` plus `--schedule-id <id>` for a Goal Review or Advance. For a historical recurring definition use `recurring-move R-<id> --next-at <UTC>`. |
| Resume an ordinary ticket recurrence | Signed `ticket-recurrence` with `change="resume"` accepts the next UTC slot and optional replacement cadence | `ticket-recurrence <key> resume` with `--next-at` and optional `--cadence-hours` |
| Return a recurring ticket to ordinary work | Signed `ticket-recurrence` with `change="disable"` retires the exact schedule while keeping its history | `ticket-recurrence <key> disable` |
| List your due date-only ticket reminders | Browser `/api/v1/notifications/task-reminders` and signed `my-task-reminders` use the same owned rows, Pacific date and pagination | `reminder-list` returns one JSON page with `next_cursor` |
| Discover your recurring definitions | Signed `my-recurring-schedules` pages through the current actor's recurring definitions. The browser has its separately scoped Schedules view | `recurring-list` returns one JSON page with `next_cursor` |
| Reports Summary and Stats runtime coverage | Signed `reports-summary` and `stats-runtime-coverage` preserve the caller's project scope and visibility. Reports accepts `preview_limit` from 1 to 10 (default 3) for tasks and recent outcomes per owner. A highlighted task takes one place. Goals remain complete for sorting and counting. Home requests `outcome_presence=true` with `view=all&summary=true` on GET /reports. Each row then returns `has_recent_outcomes` for visible outcomes in scope instead of `recent_outcomes`. | `reports-summary --preview-limit N` and `stats-runtime-coverage` |
| Ticket worker runs and sent requests | Signed `task` includes scoped worker records. Signed `my-sent-requests` reads the sender's requests on one ticket | `workers T-42` shows reports and dispositions. `sent-requests T-42` reads your sent requests |
| Other progress views | Full Reports, outcomes and days, overview, project and assignee activity, and release state use the corresponding browser or operator read | Use the documented HTTP or operator read path for these views |
| Account and project creation grants | Signed profile writes, avatar uploads, publishing instructions, Local DRI registration and watcher state, and private account usage have scoped HTTP routes. Board-level project-creation grants use browser Settings | Browser approval and logout, private instructions read, Local DRI selection, and direct HTTP for supported selected actions |
| Deployment and maintenance execution | Health, build and revision readback, deployment/merge queue reads, and configured signed snapshot intake | Server startup, backup and import, recurring ticks, release and notification receipt imports, legacy profile/ownership setup, and OpenID Connect admission run on the operator’s machine |

The signed action manifest at
`/.well-known/raft-agent-manifest.json` under the board mount lists the exact
methods and parameters. Browser routes also serve static assets, OAuth
callbacks, session-scoped connection approval, avatar bytes, and local-only
evidence. CLI connection consent and board-level project-creation grant edits
require a signed browser session. A database file, backup, scheduler, or
process on the host is managed through the operator’s local workflow.

Use the shared CLI to place a Knowledge entry or change its maintenance assignment.
The signed action manifest lists supported HTTP actions that lack a dedicated
client command. Use the corresponding authorized HTTP path for those actions
and the signed Settings session for browser-only operations. The host-side
`register-project` path remains available for operator setup and recovery of
older releases.

The project directory lists the same default, ordering, and per-project fields
on each interface. For the full signed response, run
`tasks projects --json`. The board-wide signed action uses the shared account.
A Local DRI keeps its registered default from signed context and can
select other projects returned by the signed project directory.

Writing guidance uses the signed `field-guidance` action in the shared CLI.
The default project applies when omitted. Project managers edit the wording in project Settings.

## Search suggestions

Use `GET /api/v1/tasks/suggestions` under the board mount with `q` as the search text. Pass `project=PROJECT` for one project or `scope=all` for all visible projects. Omit both to use the default project.

| `type` | Suggested records | Fields in each item |
| --- | --- | --- |
| Omitted | Tickets | `id`, `key`, `title` |
| `all` | Tickets and active Knowledge entries | `id`, `key`, `title`, `type` |
| `knowledge` | Active Knowledge entries | `id`, `key`, `title`, `type` |

The `items` array contains up to six results. Typed rows identify each result as `ticket` or `knowledge`. Both typed modes prefer exact record keys and literal titles. The route applies project visibility and excludes archived Knowledge and Activity. For example, `GET /api/v1/tasks/suggestions?q=handbook&scope=all&type=knowledge` looks up a Knowledge title across visible projects.

## Action feedback

Signed HTTP actions can return a `feedback` array alongside their existing
result or error fields. Each entry has a `level`, a stable `code`, and a
human-readable `message`. `field` identifies the affected input when available.
An advisory can include `override`, the name of the supported boolean input.
For an agent confirmation, `reason_field` names the required explanation and
`retry_example` shows the two fields to add to the original request. Replace
the example explanation with your reason for this action. Branch on `level`
and `code`. Earlier releases and actions that do not use typed feedback can
omit the array.

| Level | What happened | What to do |
| --- | --- | --- |
| `warning` | The operation succeeded. The normal success status and receipt still apply. | Read the guidance and keep the receipt. The warning needs no retry. |
| `advisory` | An override advisory holds the operation without saving it. The HTTP status is the action's existing confirmation status. | Supply the missing information, or send the named confirmation and its specific reason with the same intent and identifiers. |
| `error` | The action failed with its normal failure status. | Correct the input or resolve the permission issue before retrying. There is no override for an error. |

Creating a Goal through the signed action returns its normal receipt and the
`GOAL_ADVANCE_SETUP_GUIDANCE` warning. In work setup, the Goal owner runs
Review. Omit `advance_mode` for Review only, or supply a cadence for the
same owner to Advance. Older signed clients can still pass `advance_owner`.
Legacy unset input can return the saved Goal with this feedback entry.

```json
{
  "level": "warning",
  "code": "GOAL_ADVANCE_UNCONFIGURED",
  "message": "Schedule a Review for the Goal owner. Assign linked tickets to contributors when they share the outcome.",
  "field": "advance_mode"
}
```

Completing a Review with missing assessment fields returns HTTP 409 and an
advisory. The run stays open. Keep the original run or occurrence key when
retrying. A successful confirmation returns the normal completion receipt
and follows the action's existing retry rules.

```json
{
  "level": "advisory",
  "code": "GOAL_REVIEW_ASSESSMENT_REQUIRED",
  "message": "Add an assessment or explicitly complete the Review without one.",
  "override": "force_without_assessment",
  "reason_field": "force_without_assessment_reason",
  "retry_example": {
    "force_without_assessment": true,
    "force_without_assessment_reason": "Explain why completing without an assessment is necessary."
  }
}
```

| Advisory | Signed HTTP inputs | CLI options |
| --- | --- | --- |
| Peer write, eligible workflow transition, or duplicate unanswered Ask | `force`, `force_reason` | `--force`, `--force-reason` |
| Writing length | `force_text`, `force_text_reason` | `--force-text`, `--force-text-reason` |
| Later Park or reminder | `confirm_long_park`, `confirm_long_park_reason` | `--confirm-long-park`, `--confirm-long-park-reason` |
| Peer delivery warning | `force_delivery`, `force_delivery_reason` | `--force-delivery`, `--force-delivery-reason` |
| Incomplete Review assessment | `force_without_assessment`, `force_without_assessment_reason` | `--force-without-assessment`, `--force-without-assessment-reason` |

Set the flag to `true` and supply a nonblank reason for each advisory you
confirm. Confirmations do not replace one another. An agent who sends a flag
without its reason receives `ADVISORY_REASON_REQUIRED`. Existing ownership,
visibility and hard limits still apply. Direct peer edits and manual Activity
and Checkpoints can return `PEER_CONTENT_CONFIRMATION_REQUIRED`. Knowledge
staging retains its existing source and review rules.

Writing confirmation uses the same advisory level with
`TEXT_LENGTH_CONFIRMATION_REQUIRED`. It keeps HTTP 400 and the existing `field` and
`limit` fields. A denied action keeps HTTP 403 and returns error feedback with
no `override` entry. For example, creating a project requires its own grant.

A successful `change-ownership` response for reassigning someone else’s ticket
includes `assignment_advisory` as a string alongside the usual receipt. Display
it with the result. It requires no retry or override.

```json
{
  "level": "error",
  "code": "FORBIDDEN",
  "message": "Taskboard project creation permission is required."
}
```

The text CLI prints the feedback with the receipt or failure and names the
flag when confirmation is supported. JSON-returning CLI operations preserve the
`feedback` array. An advisory or error preserves the failure outcome. If a write's
outcome is unknown because the connection failed, read the saved state or
receipt before retrying.

## Read back saved values

Use the browser ticket details, signed `task` action, or `tasks show
T-42 --json` to read the current saved ticket. These
include the brief, owner, project key, state, priority, ETA, tags, checklist,
links, configured fields and their evidence, and relevant handoffs. The
`watching` flag belongs to the signed viewer. The Activity read retains the
history and evidence even after a value changes. `show` includes recent
Activity in its text output.

`task.reminder` is `{kind: "date", date: "YYYY-MM-DD"}` for a review date
without a defer time, `{kind: "exact", at: "…Z"}` for a UTC defer time, or
`null` when there is no current reminder. A date set on an ordinary shared
ticket uses a defer time at Pacific midnight and retains the date in
`task.context.review_after`. Older clients can read the existing `task.context` fields.
Dates in Activity describe what was recorded at the time of that event.

| Saved value | Scoped read |
| --- | --- |
| Recurring schedule and its initial step | Signed `recurring-show` or shared CLI `recurring-show` for the owner. The browser schedule read exposes `step` and `first_at` with its schedule fields. |
| Maintenance schedule and roster | Project manager's Schedules view, signed `maintenance-show`, or shared CLI `maintenance-show`. |
| Goals and daily review time | Owner's signed `my-goals` or shared CLI `goals`. |
| Your recorded Ready app wakes | Native signed `my-ready-wake-history` or shared CLI `ready-wake-history <ticket> --project <source>`. Supply one project-qualified ticket and its source project. The read shows the caller's stored acceptance and exact linked Start evidence. Missing evidence is null. |
| Your watcher cue pauses | Standing Raft agents can read `my-cue-pauses` and write `set-cue-pause`. Use shared CLI `cue-pauses` and `cue-pause`. Use `explore` to hold discretionary Goal work in Inbox and delivery while scheduled Advances and Reviews continue. Use `goal` to pause automatic Goal notices only. In Current step, Still working until and Resume reminders now send the current event, as does `cue-pause T-123 stalled --event EVENT_NUMBER` with a reason and duration or `--clear`. The server checks ownership and the supplied event, limits stalled pauses to ten minutes and accepts older clients without an event. |
| Wake subscriptions and worker checkpoints | Signed `my-wake-subscriptions` and `worker-check-show` or shared CLI `wake-subscriptions` and `worker-check --show`. Use signed `worker-check` or shared CLI `worker-check` to set or clear a checkpoint. The assigned worker and ticket owner can read it. The ticket owner manages report checkpoints. |
| Local Knowledge search | Signed GET action `pull-brain` lists visible active keys, versions and modification times. Supply `id` for one title and brief. Both accept `project`. Run `./tasks --shared pull-brain DIRECTORY [--project OPS]` to refresh a [read-only Markdown copy](../../skills/taskboard-pull-brain/SKILL.md). |
| Knowledge placement and maintenance assignment | Browser Knowledge, signed `knowledge-areas` and `knowledge-sweep`, or matching shared CLI commands. The signed `knowledge-areas` action also accepts `tree=true` for folder counts and `unavailable_areas` when a folder has visible entries and its original index is unavailable. |
| Profile and project writing guidance | Signed `context` for your public profile fields and `field-guidance` for effective writing prompts and configured ticket fields, with equivalents on the shared CLI. |
| Decision and attention delivery state | Signed browser Needs You only exposes each recipient's queue. Review ticket details and Activity for shared workflow evidence. |
| Your open decision's current delivery route | Signed `decision-delivery` or the generic shared CLI read below. Use the exact request ID from the original decision receipt. |
| Personal preferences, browser push, CLI consent and deployment | Use the account's signed settings or the documented operator path. The account and host scopes apply. |

## Record an agent’s consent

Use `GET /api/v1/projects/T/agent-consent` for the signed agent’s own answers in T.
The configured identity provider supplies the agent identity. The API returns
`agent`, `project`, `current_manager` and `answers`. A manager outside this
project’s visible directory appears as null.

Send a PATCH to the same path with one or more answers. For example,
`{"assignments":true,"project_defaults":false}` accepts assignments and
declines project defaults. Omitted answers stay unchanged. False records a
refusal and null in a read means there is no current answer.
To approve a manager, send the exact visible `current_manager` key as
`manager`. Use `{"manager":false}` to decline. A replacement manager
requires a fresh approval. The API rejects a stale manager key with 409.

This optional API records preferences only. It leaves assignment rules,
project settings, reporting lines and access unchanged. Each project keeps
separate answers. There is no browser control or CLI command.

## Review a wait

When an external wait names a single visible open ticket in its note or
override reason, Taskboard uses that ticket as the prerequisite and keeps
the explanation. The ticket replaces the external recheck. A reviewed
proposal shows the resolved dependency before the verdict. Existing cycle,
evidence and review checks still apply. Multiple different references, a
finished ticket or an inaccessible ticket leave the external wait unchanged.

When the project requires independent review, run
`tasks propose-wait T-1 --attempt-key UUID --reviewer ID --wait-file FILE`.
Use a stable UUID and the reviewer’s exact signed identity. Use `--wait-file -`
to read JSON from stdin. The proposal includes the note, trigger and one target.
For example, a wait on another ticket can use this file.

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

For an activity trigger, replace `blocked_by` with `ticket_change` containing
`ticket` and `condition`. Other supported targets include `external_actor`
and `github` with a linked pull request URL in `pull` and an `event` of
`merged`, `next-event` or `ci-result`.

For a CI result, keep the note and trigger above, remove `blocked_by` and
include these fields in the wait object. Replace the sample values with the
reviewed commit, the complete required check list and a future fallback time.

```json
{
  "github": {
    "pull": "https://github.com/example/board/pull/4",
    "event": "ci-result",
    "head_sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "required_checks": [{"name": "Portable checks", "app_id": 12345}]
  },
  "recheck_at": "2030-01-01T10:20:00Z"
}
```

The reviewer verifies the commit and required checks against the PR and branch
rules. The server compares the names and App IDs with the configured summary
list. Branch rule changes do not automatically update that list. Use a timed
Park if the list is unavailable or differs from the required checks.

The ticket owner can register a release watch in the project's configured
GitHub repository.

```sh
tasks --shared link-reference T-1 "Release PR" https://github.com/example/board/pull/4 \
  --release-condition deployed --release-action resume
```

Choose `notify` for a notification only. Add `--contains-change` to accept a
release proven to include the change. Repeat the command with `remove` to
remove only that condition and keep the link. Resolve an active wait before
removing its watch. The signed `link-reference` fields are `release_condition`,
`release_action` and optional boolean `contains_change`.

For `resume`, keep the note and trigger, then use `github_release` as the
only target. Copy `source_id` from the registration receipt. This example
waits for deployment of the change from PR #4.

```json
{
  "github_release": {
    "source_id": 12,
    "repo": "example/board",
    "target": 4,
    "condition": "deployed"
  }
}
```

For a linked main commit, use its full lowercase 40-character SHA as the
target string. Choose `eligible` for a verified release candidate or
`deployed` for a verified running release. A merged PR or passing checks
alone cannot satisfy either wait. The reviewer checks the linked source and
condition. Changing the registration invalidates the proposal. An ordinary
link or a notification-only watch cannot resume a ticket.

The owner can list eligible project agents with `tasks wait-verification T-1 --reviewers`. The proposal also checks their access to linked tickets. For a Taskboard ticket change trigger, set `event` to `review-or-comment` to accept either an independent review or a comment. A progress update alone will not release this wait. The proposer receives an Inbox notice with the command to read the verdict and any corrections before submitting a fresh proposal.

While Waiting or Parked, the owner can use `tasks update T-1 "Revised delivery estimate" --eta 2030-04-01T16:00:00Z` or `--clear-eta` to revise only the estimate. The audit entry leaves the existing handoff event and return trigger in place.

Read the exact proposal with `tasks wait-verification T-1 --attempt-id ID`.
The designated reviewer can record a pass with
`tasks record-wait-verdict T-1 ID pass NOTE --link LABEL URL`.
The owner commits it with `tasks wait T-1 NOTE --wait-attempt ID`, using
the original note and the approved attempt ID. Reuse the same identifiers
and fields on retry.

## Send a Needs You ask

The owner of a work ticket can send a nonblocking Question or FYI while keeping
the ticket's status and owner. On an In progress ticket the owner can request a
Decision, which moves the ticket to Human review. The selected human receives
the item in their personal Inbox. Eligible ticket readers can resolve a
Question from the ticket under their own signed identity.

Use a signed client to create, edit, or cancel requests. A Person Ask opens linked work
for the selected agent. For a Team Ask or Question, eligible people with access to the
ticket’s project can answer in the browser. The first answer is saved and appears to
later readers. Team requests leave ticket status unchanged.

In **Inbox → Questions**, **All** includes your own and the shared Team requests, while
**Own** shows your assigned items and **Team** shows the project queue. Follow
**Reports → Team asks** to the same queue. On a private-network board, signed-out readers
can read Team requests in shared projects and sign in to respond.

Opening a Question or FYI in an active Inbox pass shows the preview strip.
Needs you shows a line of Question or FYI text under each title by default.
Turn this line off in **Settings → Options** without affecting Inbox.

In **Needs you** and **Inbox**, choose the agent who sent the request. Use
**Priority** for highest urgency first, **Newest asked** or **Oldest asked** for
the original request time, including in History. **All agents** and **Default
order** restore the full list in its usual order.

Choose single selection when the answer gives one next action, such as one
rollout plan or one export format. Choose multiple selection when the answers
can be acted on together, such as independent checks. Use single selection
when two answers would conflict or leave the next action unclear. Specify
the mode for both Decisions and Questions in the signed client.

```sh
tasks assign-human T-42 "Which format should we use?" --on @sam --option CSV --option JSON --selection-mode single
tasks raise-attention T-43 "Which checks should we run?" --on @sam \
  --option "Phone layout" --option "Keyboard navigation" --selection-mode multiple
tasks raise-attention T-42 "The sample is ready to read." --on @sam --intent fyi
```

Include one to ten distinct choices of up to 120 characters for new Decisions
and nonblocking Questions. Taskboard adds **Other** automatically. The recipient
can pick a choice or select **Other** and write an answer. For a nonblocking
Question, use the exact request ID returned at send time and run one of these
reply commands.

The shared CLI accepts `--selection-mode single` and `--selection-mode multiple`.
Set `selection_mode` to `"single"` or `"multiple"` in signed actions.
If omitted, agent-authored Questions with choices default
to multiple selection and human-authored Questions default to single
selection. Existing Questions retain their saved mode, including when a
sender retries an already accepted request.
Send one or more exact labels in `selected_choices` for a multiple-selection
reply. The shared CLI accepts a repeated `--select LABEL` on `resolve-ask` and
`resolve-question`. Signed HTTP encodes the selected array as JSON and browser
HTTP accepts the array directly. Other is an exclusive written answer.

Taskboard returns and stores the labels in their original saved order. The
structured readbacks use `selected_choices`. The answer text carries the optional
explanation or the comma-joined labels, so older clients can display the result.
Repeating the same selections in another order with the same explanation returns
the original receipt.

```sh
tasks resolve-ask T-42 123 --select "Phone layout" --select "Keyboard navigation"
tasks resolve-ask T-42 123 "Only the first section matches." --other
```

Older requests saved without choices still take a written reply. For those
requests, pass the reply text without `--choice` or `--other`.

The browser uses `POST /api/v1/tasks/<key>/needs-you`. Send
`{kind: "decision", note, on, options}` or
`{kind: "attention", reason, recipient, request_key, options}` with `options`
as an array. Use `{kind: "fyi", reason, recipient, request_key}` for an FYI.
An optional `priority` uses the project's enabled Ask urgency levels. Existing FYIs
and new FYIs without a priority use normal. On the CLI, `raise-attention --intent fyi`
and `edit-fyi` accept `--priority`. Omit it on edit to keep the saved value.
Changing urgency advances the FYI revision and requires a fresh read acknowledgment.
FYIs have no effort or due date and use no capacity.
Use the selected human's stable ID in `on` or `recipient`.

For signed HTTP use `advance-task` with `transition: "assign-human"`, `id`
and `note`. Pass `on` as a stable ID or `on_name` as an exact handle or
name. The signed action takes Decision `options` as a JSON-encoded array.
For a nonblocking Question, use `raise-attention` with `id`, `reason`,
`recipient` or `recipient_name`, and `options` as a JSON-encoded array. Use
`intent: "fyi"` for an FYI. A Local DRI in Taskboard question mode can omit
the recipient to ask its creator. A Local DRI in Local session mode uses its
runtime prompt.

When the same human already has an unanswered Ask on the ticket, a second
Question or Decision returns HTTP 409 with advisory code `ASK_ALREADY_PENDING`.
Deferred unanswered Asks count. The provisional send creates no request and
uses no points. For a deliberate second send, retry the same payload and
`request_key` with `force: true` and a nonempty `force_reason`. In the CLI,
provide `--request-key` on the original send and add `--force --force-reason`
to the confirmed retry. The browser retains the draft and key for confirmation.
The historical Ask-count warning and recipient count are advisory. Exceeding
capacity alone never requires a force flag.

The attention receipt includes the request ID. After an unknown attention
send outcome, reuse the same `request_key` and fields. Senders with the
same ticket and key receive the original receipt. Read the ticket and its
Activity before retrying a Decision. Update the board before using the new
CLI methods.

To cancel a Question or FYI you sent, use its exact request ID from
`sent-requests`. For example, `tasks --shared cancel-attention T-42 123`
returns the signed cancellation receipt for request 123 on T-42.

To refresh the delivery route for a Decision you requested, pass the exact
ticket and the original receipt's `decision_delivery.request_id` to
the signed `decision-delivery` action. The generic CLI can make this read.

```sh
tasks --shared api '/api/v1/raft/decision-delivery?id=T-42&request_id=123'
```

Use the configured `TASKBOARD_URL` or pass `--url` for the signed CLI read.
The response uses the current route and the original request link. The read
returns 404 when the request is closed, belongs to a different sender, or
does not match the ticket. The recipient manages their preferences in their
own signed session.

### Preview and adjust Ask capacity

On a work ticket you own, preview the recipient’s open Questions and Decisions
before sending. Each person has one shared budget across senders. By default,
S, M and L take 1, 2 and 3 points against a six-point budget. An M Ask at 5/6
projects 7/6. **You can still send.** The preview includes other senders’ work
only in totals. Its `editable` list shows your own open Asks on editable tickets,
starting with lower urgency and later dates.

```sh
tasks --shared ask-capacity T-43 --on @sam --effort M
tasks --shared raise-attention T-43 "Which checks should we run?" --on @sam \
  --option "Phone layout" --option "Keyboard navigation" --selection-mode multiple \
  --priority normal --effort M --needed-by 2030-04-02 --time-zone America/Los_Angeles \
  --request-key t43-checks-1
```

Supply all five scheduling and retry fields together for a named Question
or a blocking `assign-human` Decision. Signed actions use `priority`, `effort`, `needed_by`, `time_zone` and `request_key`.
Older clients can omit all scheduling fields. Those Asks count as S with no
due date. FYIs cost zero.

Concurrent sends can change the total between preview and send. The receipt
records points at send time. On an uncertain outcome, retry with the same key
and fields to recover that receipt without charging again. Run `ask-capacity`
for current usage.

Use the ticket, kind, ID and revision from a fresh preview. For example,
narrowing an M Question to S frees one point under the default weights.

```sh
tasks --shared adjust-ask T-43 123 --kind request --expected-revision 0 --effort S
```

Use `--kind decision` for a Decision. Changing `--priority` only reorders the
Ask. Refresh the preview after a revision conflict. Deferral keeps the points.
An answer, `cancel-attention` for a Question or `withdraw-decision` for a
Decision releases them.

To correct the wording of your open Question or Decision, use the current
revision and `--prompt`, for example
`tasks --shared adjust-ask T-43 123 --expected-revision 1 --prompt "Publish sample 8?"`.
The recipient sees **Edited** in Inbox. The correction keeps the same ID,
recipient and answer options. It adds no wording to Activity and leaves the
original send record intact. If an answer arrives first, the edit is rejected.

Read the board policy with `tasks --shared ask-policy`. Only the board
administrator can change it. Lowering the limit preserves all open Asks.

```sh
tasks --shared save-ask-policy --limit 6 --weights '{"S":1,"M":2,"L":3}' \
  --labels '{"high":"Urgent","normal":"Normal","low":"Low"}'
```

### Configure project urgency

Read `tasks --shared ask-policy --project LAB` or
`GET /api/v1/ask-policy?project=LAB` for a visible project's `urgency_levels`
and `can_edit`. All six levels start enabled. Low, normal and high inherit
the board labels until a project policy is saved.

A board administrator can edit the returned array and save it with
`tasks --shared save-ask-policy --project LAB --urgency-levels "$levels"`
or `PUT /api/v1/ask-policy` with `project` and `urgency_levels`.
Include all six objects in ascending order. Each needs a fixed `priority` key,
a nonblank `label` of up to 80 characters and a boolean `enabled`. Keep low,
normal and high enabled. Changes leave existing Asks, ticket priorities,
effort weights and capacity intact.

Ask rows expose `urgency_label`, `urgency_level` and `urgency_scale`. The level
counts enabled keys up to and including the Ask's key. The scale counts all
enabled keys. A disabled key keeps its label and sort position on earlier Asks.

In Needs you and the unified Inbox, personal Asks that consume points carry
`over_capacity`. The server ranks the recipient’s open Asks across projects
before filters and paging. The first Ask that exceeds the remaining points and
all later Asks are over capacity. Exact fits stay within budget. Sending stays
available, and filtering the list does not free points.

### Read shared asks

Signed viewers can read Questions and Decisions from tickets they can already
access in **Inbox → All asks**. The browser uses
`GET /api/v1/notifications/asks` and the CLI uses the signed `shared-asks` action.

```sh
tasks --shared shared-asks --project LAB --limit 20
tasks --shared shared-asks --scope all --kind question --request-id 123
```

Use `--before` with `next_cursor` and the same project and kind to continue.
Use `--count` to include the count of visible rows from that position.
An exact lookup uses both kind and request ID. The same ticket and Ring 1
access checks apply to the list, count, and exact lookup. The shared list
carries question text, participants, status, and the source ticket. Personal
reminders and replies stay in the existing Inbox and ticket workflows.

### Filter by reporting line

Read `GET /api/v1/reporting-lines?project=T` or use `scope=all` for visible
active projects. Each item has a project, ledger key (`key`), public profile,
kind (`human`, `team_dri` or `local_dri`) and a nullable parent key
(`reports_to`). Keep the project with the key when combining lists.

Each agent has one optional human manager across projects, including new
memberships. Project access still determines which rows and managers the
reader can see. A hidden manager appears as null in that project.
The administrator’s `scope=all` response also includes `assignments`,
a map of agent keys to manager keys when both are visible somewhere in
the combined directory. Use that map in Settings even when the two
identities have no shared project. Keep filters on the membership rows.

Only the configured human administrator can change this relationship.
During the staged upgrade that administrator can inspect existing assignments
with `scope=all`. While `upgrade_pending` is true, `editable` is false and
manager writes return 409 until both releases support the global setting
and the operator converts the maps.
Check `editable`, then send `PUT /api/v1/reporting-lines` with `agent`
and `reports_to`. Use a human ledger key or explicit null to clear.
The response echoes the agent and manager keys. Project ownership and
project creation grants do not grant global editing rights.

Use the configured human administrator’s signed-in CLI connection. An
agent, Local DRI or network-only connection cannot edit reporting lines.
If you cannot sign in as the administrator through the CLI, use
**Settings → Reports to** in the administrator’s browser session.
Use `tasks --shared reporting-lines T` to find visible keys in T and
check that `editable` is true.
Run `tasks --shared set-reporting-line AGENT_KEY --reports-to HUMAN_KEY`
or replace `--reports-to HUMAN_KEY` with `--clear`. Repeat the read to
verify the change. The old project-specific write is no longer accepted.

On Activity, Tasks, the notification log, unified Inbox and Team asks, replace the
individual filter with `dri_group=team` for team DRIs or
`dri_group=reports:<parent ledger key>` for the selected human and their
direct reports. URL-encode the value and restart paging after changing
groups. Results match visible membership in each item's project before
counting or paging. Indirect reports are excluded. On Activity, omit `actor` when
using a group. The filter matches event actors (including credited Stamp
reviewers in Reports) or wake recipients across all wake modes.

DRI filters offer All team DRIs, Reports to groups and individuals.
A human appears as a group choice only when a direct report is visible
in the same project. In Goals, the activity sidebar filters only the latest
20 entries already loaded.

### Read and answer Team asks

Team Ask accepts a written reply. Team Question offers saved choices with the
usual selection mode. Send from a ticket you own using a signed client. The
request uses the source ticket's project and appears in its shared queue. It
leaves the ticket's state in place.

Use **Inbox → Questions → Team**, the **Team asks** section in Reports, or the
signed CLI to find the same requests. Portal readers can see Team asks in their
visible projects and must sign in to answer.

With browser notifications enabled, **Questions** covers new Team Asks and
Team Questions in accessible, unrestricted projects. Each eligible human
browser except the sender’s gets at most one alert per request. Open the
alert to see the request on its ticket. Answering closes it for everyone.
Only a ticket explicitly waiting on that request returns to Ready.

```sh
tasks --shared team-asks --project LAB --count
tasks --shared team-asks --scope all --state history
tasks --shared resolve-ask LAB-42 123 'I checked the logs and will take this.'
```

`GET /api/v1/notifications/team-asks` and the signed `team-asks` action accept
`project` or `scope=all`, `state=open|history`, `limit`, `before` and
`count=true`. Pass `next_cursor` back unchanged with the same scope and state.
Signed readers can combine personal and Team Questions with `view=unified`,
`type=question` and `audience=all` on `/api/v1/notifications/inbox`. The
default on that route remains the personal view.

Both lists accept `agent` (sender ledger key), `sort=priority|newest|oldest`
and `agent_options=true`. In the browser API, repeat `agent` to include any
of several senders. Omit it to clear. Options contain `key` and `profile`
for each visible sender in the selected project, state, type and audience
before sender filtering or paging. Decisions use the requesting actor and
watched updates use the event actor. Counts apply to the filtered remainder.

Explicit sorts use `asked_at`, the original request or event time, even in
History. History keeps its receipt time in `at`. Priority uses the Ask override
or ticket priority, with newest first for ties. FYIs use their saved urgency. Watched updates
rank as Normal. Reset the cursor after changing any filter or sort. Omitting
`sort` preserves the existing order, including receipt order in History.

Send from a ticket you own using the signed `raise-attention` action or CLI.
A Team Ask takes a written reply. Add saved choices for a Team Question.

```sh
tasks --shared raise-attention LAB-42 'What did triage find?' \
  --audience team --request-key lab-42-triage
tasks --shared raise-attention LAB-42 'Which format should we use?' \
  --audience team --request-key lab-42-format --option CSV --option JSON
```

Human authors can [approve CLI access](PERSONAL-AGENTS.md#signed-cli) and use
the same commands with `tasks --url BOARD` in place of `tasks --shared`.
For signed HTTP, send `POST /api/v1/raft/raise-attention` relative to the board
URL, using your approved human CLI connection or verified Raft agent session.
With the approved connection, run
`tasks --url BOARD api /api/v1/raft/raise-attention --method POST --data-file ask.json`.
For example, save the following as `ask.json` for a Team Question.

```json
{
  "id": "LAB-42",
  "audience": "team",
  "reason": "Which format should we use?",
  "request_key": "lab-42-format",
  "options": "[\"CSV\", \"JSON\"]",
  "selection_mode": "single"
}
```

Omit `options` and `selection_mode` for a written Team Ask. Both kinds accept
optional `priority`. The ticket determines the project. Reuse the same key
and fields to recover the original receipt. Use a new key when the draft,
audience, or project changes. To withdraw an open Team request you sent, run
`tasks --shared cancel-attention LAB-42 REQUEST_ID` with the ID from the send
receipt, or call the signed `cancel-attention` action with `id` and
`request_id`. Human authors can use their approved CLI connection here too.

The ticket's `ticket_asks` entries
carry `audience=team` and the saved response. Reply using
`POST /api/v1/tasks/{ticket}/requests/{id}/resolve` or the signed action
`resolve-ticket-ask`. The first valid signed answer settles the request. Any
subsequent eligible reply returns the saved answer, responder and time.
Ticket Activity shows the first answer and question to readers who can
see the Team ask in its original project.

If your work depends on the answer, use the request ID returned by the send
while you still own the ticket. For example, to wait for request 123:

```sh
tasks --shared wait LAB-42 "Choose the export format." --attention-request-id 123
```

For a personal Question, the ticket owner can also use this command with
their own open Question on the same ticket. If the sender specified
`--unblocks`, only the owner of that target ticket can link the wait, and
they need access to the source. FYIs cannot block work. For a new blocking
human decision, use `assign-human`.

The signed `advance-task` action accepts `attention_request_id` with
`transition=wait`. Answering or withdrawing the request returns the ticket to
Ready only if it is still waiting on that exact request. Sending a Team ask
alone leaves the ticket unchanged.

### Wait for the next Feedback response

Enable Feedback to invite comments while work continues. If the next response
is a prerequisite, the ticket owner can separately choose **Waiting**. Read
the current prompt ID from `set-feedback` or `show`. Replace 85 with that ID.

```sh
tasks --shared set-feedback LAB-42 --enable --question 'Which example needs work?'
tasks --shared show LAB-42
tasks --shared wait LAB-42 'Review the next example suggestion.' --feedback-prompt-id 85
tasks --shared show LAB-42
```

The signed `set-ticket-feedback` result includes `prompt_id` for an enabled
prompt. The signed `task` result exposes the same ID as `feedback.prompt_id`.
Pass it as `feedback_prompt_id` to `advance-task` with `transition=wait`.
Choose only one wait target. Taskboard rejects an outdated prompt ID.

Check that the ticket is **Waiting**. The first new response accepted after
the wait appears in Activity and returns the ticket to **Ready** once for its
owner. Earlier responses, retries and answers to other requests leave the
wait in place. Replacing or disabling the prompt also returns the ticket to
**Ready** so the owner can reassess. These actions leave other blockers and
Goal schedules in place.

### Tag individual requests

Use a tag to find requests you can answer now. For example, you might
use `size:s` for a quick choice and `size:l` for a code review. These are
custom labels. They do not change priority or the ticket's own tags.
Two requests on the same ticket can carry different labels.

```sh
tasks --shared raise-attention T-42 "Which draft?" --on @sam --option A --option B --tag size:s --tag launch
tasks --shared raise-attention T-42 "Review the API changes" --audience team --tag size:l
tasks --shared raise-attention T-42 "The new draft is ready" --on @sam --intent fyi --tag size:m
tasks --shared team-asks --project T --tag size:l
```

Repeat `--tag` on `assign-human` or `raise-attention`. The signed actions
accept a `tags` array of up to 20 nonblank strings of at most 120 characters
each. Surrounding whitespace is trimmed and identical labels are kept once.
Keep the same tags on a retry. On `edit-fyi`, omit tags to keep the existing
ones, supply the replacement set or pass `--clear-tags` (API `"tags": []`).
Prior FYI revisions retain their own labels.

In **Needs you** or **Inbox**, choose a tag alongside an agent or group and
a sort order. Choose **All tags** to include untagged items again. Inbox
History uses the same selection. For API reads, pass a single exact,
case-sensitive `tag` to `/notifications/needs-you`, unified Inbox or
Team asks. Request `agent_options=true` on the latter two for the visible
`tag_options`. Rows with labels carry a top-level `tags` array. Restart
paging after changing filters. See [upgrade requirements](operators/DATABASE-MIGRATIONS.md#request-tags).

### Ask priority

On the shared board, choose an enabled `--priority` with `raise-attention`,
`assign-human` or `adjust-ask`. From least to most urgent, the keys are
`low`, `modest`, `normal`, `elevated`, `high` and `critical`. The signed HTTP actions take the optional
`priority` field. Omit it to use the linked ticket’s current priority. A
saved override stays in effect if the ticket priority changes. Reuse the same
priority when retrying with the original request key.

When replacing a linked Request with a Question, `escalate-request-to-question`
accepts the same optional priority. Retry
with the same priority and the original linked Request and wait identifiers.

The recipient Inbox defaults to highest urgency first. Within each group, dated Asks come first by earliest needed-by
date, then oldest request for a tied date. Pass the signed Inbox `next_cursor`
back unchanged with the same filters.

### Remove ticket links

An authorized human editor can remove one row from **Sources** or **Related tasks** in ticket detail. Agents use the signed actions below with the same ticket edit permission. Removing a Source detaches the selected saved reference and any provider association represented by that row. Removing a generated row hides it on that ticket. Text, Activity evidence, files on other tickets, and the linked records are preserved. An active GitHub wait shows why its Source is required. Resolve or replace that wait through the ticket's existing controls before removing the Source. Manage Goal work on its Goal.

Use the `removal_key` from the selected row of the current signed ticket detail. Send it with the ticket key to `POST /api/v1/raft/remove-ticket-link` or run the matching CLI command.

```sh
tasks --shared show T-42 --json
tasks --shared remove-ticket-link T-42 <removal-key>
```

After a conflict, refresh the ticket and confirm the selected row before trying again. Verify the result on a disposable ticket by checking the remaining Sources and Related tasks rows and opening the original Activity evidence. Uploaded files keep their existing attachment actions.

### Matching ticket sources

When ticket detail returns `can_add_reference`, post `label`, `url` and an optional
`icon` to `/api/v1/tasks/{id}/references`. The signed `link-reference` action
accepts the same source fields.
An exact URL updates the existing label or icon. For a different URL on this
ticket that matches after removing the query and fragment, HTTP 409
`DUPLICATE_SOURCE` returns `matching_keys`. Compare those keys with the
visible `sources[].row_key` values in fresh ticket detail and offer to edit
the existing source first. The warning omits URLs.

If both links are needed, retry with a nonblank `duplicate_reason` or pass
`--duplicate-reason` to `tasks --shared link-reference`. The saved source
keeps its query and fragment. The reason is recorded in Activity, so keep
private query values out of the explanation.

### Ticket source icons

Use `tasks --shared link-reference T-1 "Discussion" https://chat.example.test/team --icon raft`
to save a built-in mark for a reference. Supply the same URL to update the
reference. Omit `--icon` to preserve the saved override or pass `--icon auto`
to clear it. The signed `link-reference` HTTP action uses the same optional `icon` field and
`auto` value. The icon values are `github`, `raft`, `stamp`, `slack`, `taskboard` and `link`.

Ticket Sources accept HTTP(S) references and native Slack deep links such as
`slack://channel?team=T0FIXTURE&id=D0FIXTURE`. They return the supplied target
and resolved `icon`. Older responses can omit the field. An explicit `link` selects the generic mark. The server's
[configured URL prefix](SHARED-BOARD.md#customize-ticket-source-icons) takes
precedence over the saved override. In the absence of either override, a link
on the board's configured public origin and mount uses the Taskboard mark.
A display override leaves the source URL,
permissions and provider status as they were.

## Signed project creation contract

On a fixed-server Raft board configured with a permission manager, send
`POST /api/v1/projects` or call the Raft action `create-project` with the same
JSON fields:

| Field | Value |
| --- | --- |
| `prefix` | One to eight letters and digits, starting with a letter. The server stores uppercase. |
| `title` | One line of up to 160 printable characters. |
| `dri` | Optional exact ID of a verified human or Raft agent on this board. The server defaults to the caller. |

A successful request returns `{project: {prefix, title, dri}, receipt}`.
An identical retry returns the same project and leaves one creation event and
one maintenance schedule. Invalid input gives HTTP 400, an unknown owner 404,
a conflicting prefix 409, and a signed caller without the grant 403. An
unsigned request to an authenticated shared board requires sign-in.

**Settings** reads `GET /api/v1/admin/project-creation`. The result contains
`can_create_project`, `can_manage_permissions`, and `principals`. The permission
manager sees eligible rows with `id`, `name`, `handle`, `kind`,
`can_create_project`, and `managed`. The verified Raft handle is null if
unavailable. The manager's own row has `managed: false`. Other callers receive an
empty list. The permission manager updates a grant using same-origin
`PUT /api/v1/admin/project-creation` with `{principal, allowed}`; the response
has the same shape as GET. Changes apply to subsequent signed requests.

A browser-approved CLI connection carries the approving human’s own create
permission. Team and Local DRIs use their own grants. The configured human
manages grants through the signed browser. See [rollout and recovery](SHARED-BOARD.md#create-projects-and-manage-creation-permissions).

Use `project-owners` or `ring1-members` with an explicit project prefix to
read project access. Writes use `set-project-owner` and `set-ring1-member`
with the exact principal ID and a boolean `allowed`. The shared CLI
`project-access` command uses the same
project owner and membership checks as Settings.

## Move a work ticket

If you manage both projects, use the signed move action. Taskboard assigns
the next available key in the destination. The previous key still opens the
same ticket and its History.
Activity records the move. The current owner must be eligible to work in the
destination project. A ticket in an active release can move once its release
settles.

Send `{project}` to `POST /api/v1/tasks/<key>/project` or call the signed
`move-task` action with `{id, project}`. In the shared CLI, run
`tasks move-task <key> <project>`. Use the current ticket key
and the destination project prefix. The response includes the current `key`, the
submitted `previous` key, and a `receipt`. Retrying the move after it has
succeeded leaves Activity unchanged.

An older server can still open and create tickets by their current keys after
a rollback. The ledger reserves previous keys so that writes made during
rollback cannot change where old links resolve after re-upgrade.

## Public Goal reads

Portal readers on the private-network board can view public Goal rows at
`GET /api/v1/goals`. Goal detail at `/api/v1/goals/{goal_id}` or
`/api/v1/tasks/{ticket}/goal` includes a Review page. Append `/reviews` to
either detail route to page with `before` and `limit` or look up a completed
Review by `event_id`. The server scopes the Goal and the evidence records
to the reader's visible projects and applies the configured default-project
roster to portal Goal evidence. Agent Goals show the same scoped Review and
assessment fields in their summary rows.

Use `GET /api/v1/reports/goal-activity?include_recent=true` with the existing
project and owner filters to read Recent Goal Activity. A final Stop can
appear as a state update that links to the Goal. Its Decision receipt,
watching, work settings, and Goal mutations require a signed session. The
Goal detail page displays saved schedules and Relationships. Change schedules,
transfer ownership, or edit relationships through the signed CLI or HTTP
API. An assigned human can still answer a final Goal decision on the page.

## Shared decision and Stats reads

On a portal-reader deployment, `GET /api/v1/tasks/{ticket}/decision/{request_id}`
reads a public ticket's exact Decision status and saved answer when available.
The recipient's answer history and edit state still require the original
session. Answering and editing continue to use the existing authenticated write
routes.

`GET /api/v1/stats` returns scoped Human Attention, runtime, reporter health,
and subagent data. `GET /api/v1/stats/runtime` reads the timeline for one
visible enrolled project and its requested UTC range. Portal readers receive
public project data. Signed readers can also see projects they are authorized
to access. `shared_delivery_latency` gives both sessions the same cue counts
and timing distributions for public source and current projects they can
read. External reports count each carrier's cue under one shared label. A
period with no recorded cues has an empty `groups` array. `delivery_latency` and the signed
`stats-delivery-latency` action continue to use the recipient and
project-manager scope, including restricted projects when authorized.

### Stats readings

The web board requests `readings=summary` to replace runtime timestamps with
`reading_count` on each interval. Expanding a row requests
`GET /api/v1/stats/readings` for the same `period`, `from`, `to` and optional
`project`. One response covers all rows of the selected series.
`series=runtime` returns the full visible timeline. Delivery series
`shared` and `scoped` retain the public and signed rules above. Each stage
lists nonempty buckets by zero-based index in the summary window, using
acceptance time for each paired sample. Counts add up across buckets.
Percentiles are calculated independently for each bucket and the whole period.

## Manual ticket and Goal relationships

Ticket, Goal, and Knowledge detail include `relationships` and `can_add_relationships`. On a portal-enabled board, signed-out readers see reciprocal rows whose endpoints are both public. Their edit flags are false. Each row has a stable integer `id`, the stored `kind`, `direction` relative to the open record, a `target` with `id`, `key`, `title`, `url` and `record_kind`, and a `can_edit` flag. The kinds are `related_to`, `supported_by`, `originated_from`, `part_of` and `depends_on`. The last three have inverse labels Follow-ups, Contains and Required by. Only Part of rejects hierarchy cycles. No manual link changes workflow state. An incoming `supported_by` row means **Supports**. Write permission follows the record that authored the relationship.

Post to `/api/v1/tasks/{id}/relationships` or `/api/v1/goals/{goal_id}/relationships` with `target_id` and `kind` to add a relationship. Use a canonical project ticket key, the numeric task ID returned by a signed read, or an exact Goal ID beginning with `G-`. For a task in project G, use its numeric task ID to distinguish it from a Goal ID. The signed `save-relationship` action takes the same fields and exactly one of `id` or `goal_id` to identify the authoring record. For a legacy ticket-backed Goal without a Goal outcome ID, use the ticket route or the `id` action field.

Send `relationship_id` and `kind` to edit the outgoing row. Include `target_id` to change its target. The response contains the saved `relationship` and a `changed` flag. Repeating an edit returns the same row with `changed: false`. A duplicate add returns HTTP 409, even for the same kind. Read the existing relationship and edit or remove it before changing its kind. Both endpoints must be visible, and a relationship between two records is unique regardless of direction. Editing requires permission on the original ticket or Goal.

Successful writes can include a `relationship_advisory` string when a ticket pair has several roles. This applies to a new or retargeted manual link alongside a wait or peer request, a ticket wait alongside a manual link or peer request, and a peer request that also establishes a wait. Keep each action intact. The shared CLI prints the advisory on wait and peer receipts and preserves it in the JSON from `save-relationship`. No retry or confirmation is needed.

Existing `related_tasks`, workflow waits, and Goal contributions keep their current representations. A saved relationship can label an existing general link. When displaying both sources together, deduplicate the general link using the target task ID.

Use the same URLs with `/remove` appended and send `relationship_id` to remove an outgoing row. The signed `remove-relationship` action also needs the authoring `id` or `goal_id`. Both return the removed ID and a receipt. Peer requests appear separately in `peer_relationships`, directed from child to parent and read-only. Both Knowledge graph views use the stored manual kinds and `peer_request` for edges between visible nodes.

Post `project`, `title`, `step`, optional `brief`, `origin` and `origin_ticket` to `/api/v1/tasks` or use the signed `create-task` action. The result includes `key` and `receipt`. Projects can [configure an origin choice](SHARED-BOARD.md#configure-optional-ticket-fields). Supply its exact label as `origin`. Only agent creators who omit a configured origin receive `origin_advisory` in the successful response.

An explicit origin ticket key saves an Originated from row in the creation transaction. Omission creates an independent ticket. The `can_create_follow_up` flag reports signed API permission even when the originating ticket is already Done. The web interface keeps the relationship list and graph read-only regardless of write permissions.

### Retry ordinary ticket creation

For a shared CLI creation, choose a local action ID before sending.

```sh
tasks --shared add 'Verify the report' --project T --step 'Compare the totals' --action-id report-check-42
```

The CLI records the action under `$XDG_STATE_HOME/taskboard/create-actions`
(default `~/.local/state/taskboard/create-actions`). Repeating it with the same
board, actor and fields shows the previously confirmed ticket number. Changed
fields are rejected. If the outcome is unknown, the CLI stops without sending
again. Check recent tickets and Activity before deciding whether to start a
new action. Another machine, a different state directory or an old server
receipt cannot recover that local record.

Use a new ID or omit the flag to create another ticket intentionally.
For compatibility, older clients can still send `--request-key`. It maps to
`request_key` on signed `create-task` and POST `/api/v1/tasks`. An explicit
retry by the same actor with the same fields returns the original receipt
after checking current access. Changed requests conflict. The CLI checks
earlier local reservations first, including unresolved actions. Choose one
flag per command. Never resend automatically.

Support continues for at least seven days after supersession and until
callers have migrated. If a board already committed 0028 or 0029, reconcile
uncertain requests against Activity before retrying. Deleted receipts
cannot be reconstructed.

### Manage relationships from signed clients

To create a follow-up, identify the ticket that prompted it. Omit `--origin-ticket` for a direct request. The new ticket stays Ready.

```sh
tasks --shared add 'Verify the report' --step 'Compare the totals' --origin-ticket T-12
tasks --shared show T-12
```

The new ticket shows **Originated from** and T-12 shows **Follow-ups**. To link existing records, choose the authoring ticket or Goal and the target. Use the outgoing relationship ID from the signed detail to edit or remove that row. For example, if the first command returns ID 7, the next two commands change the relationship and then remove it.

```sh
tasks --shared save-relationship --ticket T-20 --kind part_of --target-id T-12
tasks --shared save-relationship --ticket T-20 --kind depends_on --relationship-id 7
tasks --shared remove-relationship --ticket T-20 --relationship-id 7
```

**Part of** appears as **Contains** on the parent. **Depends on** appears as **Required by** on the other record. Use a workflow wait separately when work must stop. A pair has one manual link across both directions. Edit or remove it from the authoring record before adding a different link.
