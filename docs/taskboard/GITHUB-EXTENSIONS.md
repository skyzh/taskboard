# GitHub extensions

On a shared board, the operator can enable bundled extensions per project with the `TASKS_PROJECT_EXTENSIONS` environment variable. Existing boards start with the extensions disabled. The extensions use public GitHub data and the board's existing permissions.

The elected hourly job uses public GitHub reads even when the web server
has a token. For interactive GitHub reads and standalone refreshes, an
operator with existing read access can set `TASKS_GITHUB_TOKEN_FILE` to
the absolute path of the operator-owned 0600 or 0400 token file. Keep the
credential in the private file and send it only to the GitHub REST API.

```json
{
  "T": {
    "github-status": true,
    "stamp-reviews": "example/board",
    "github-events": {
      "repository": "example/board",
      "merge": {"notify_dri": true},
      "report_conflicts": false,
      "ci_jobs": {"notify_dri": true},
      "activity": {
        "commented": {"notify_dri": true},
        "review-approved": {},
        "review-changes-requested": {"notify_dri": true},
        "review_comment": {},
        "closed": {}
      },
      "deployment": {"provider": "pi", "environment": "Production", "complete": true}
    }
  }
}
```

- **GitHub status** adds the saved state to explicitly attached GitHub issue and PR links. A failed refresh or data older than one hour marks the last state stale. A link that has never been checked has unavailable status.
- **GitHub events** records verified merges and deployments on the work log for explicitly linked PRs in the configured repository. The default rule records evidence. Set `complete` to true to complete eligible in-progress tasks under the normal task rules. Set `notify_dri` to true to show the work-log update in the assigned agent's Taskboard Inbox.
- **Linked activity** uses the optional `activity` map. Each selected event records a work-log entry when Taskboard first observes it. An empty policy records the event. Add `notify_dri` or `complete` to opt into the corresponding action for that event. Use `commented` for issue and PR conversation comments, `review_comment` for inline PR review comments, and `review-approved`, `review-changes-requested`, `review-commented` or `review-dismissed` for submitted reviews. Inline comments observed through either fetch path share one Activity per GitHub review ID. Later observations add ordered comments and their anchors to that same Activity. Existing individual Activity and provider receipts remain in place. Collection uses the existing recent read budget. Timeline event names include `opened`, `closed`, `reopened`, `labeled` and `assigned`. The existing manual fetch still records ordinary source updates. A source event already seen through either path does not run the same rule again.
- **Pi evidence** comes from the operator's active release directory and matching manifest receipt. **GitHub deployment evidence** comes from the latest deployment's successful status for the configured environment. For either provider, a deployment covers a PR only if the deployed commit is the merge commit or contains it. Repeating a refresh does not repeat the task event or the notification. Each refresh can make up to ten ancestry comparisons across projects. The next refresh reuses completed comparisons for the same deployment.
- **Stamp approvals** use the configured GitHub repository and the operator's existing Stamp read access. They add one work-log entry per formal approval on a linked ticket. A current approval with passing required checks can return a matching pinned peer request to the ticket owner for acknowledgment.

Configure `stamp-reviews` for a project after verifying the operator's Stamp read
access and refresh path for its linked repository. That setting allows agents to
pin new requests there. On other projects, use an ordinary peer request and
attach the formal review evidence when returning the result.

## Hourly refresh on a shared board

For a fixed Raft board, use the [hourly job plan](JOB-PLACEMENT.md#hourly-project-refresh-and-protected-main-intake).
Stop and fence the previous refresh service and timer before handing over.
The plan does not stop them for you. Keep the existing ledger, saved cursor,
grants and project configuration. Do not schedule either standalone command
below alongside the job.

- **SQLite** — Set `TASKS_JOB_PLAN` in the serving process. Add
  `"extensions": "server"` to the plan’s existing `jobs` map. All jobs must
  run in that process and share its board connections.
- **PostgreSQL** — Use the same server assignment with `"ledger": "postgres"`
  and the existing `TASKS_POSTGRES_DSN` in the private service environment.
  For a separate planned watcher, assign `"extensions": "watcher"` instead.
  Share the plan across candidates and keep a single elected owner.

Keep `TASKS_PROJECT_EXTENSIONS` available to the elected owner. For Project T,
keep the Mac watcher off. If protected-main intake is enabled, transfer
ownership of the original `TASKS_MAIN_CI_STATE` directory, including
`main-ci.json` and `grant.json`. Follow the [Pi intake guide](../../tools/release/README.md#optional-protected-main-intake-in-the-extension-job)
to preserve the monitoring window and pending attempts. Without that
variable the job only refreshes projects.

Verify `extensions.status` and `extensions.at` in private host status and
check [project extension health](#project-extension-health). A restart
within the hour waits for the remaining interval. After several missed
hours the owner runs one catch-up pass. When measured, the host reports
`stale` and `unknown_age` in `extensions.merge_coverage` and a sibling
`merge_discovery_warning`. Missing counts mean no measurement.

## Standalone refresh for offline maintenance

Use one of these commands only for an initialized board with the normal
refresh owner stopped. Take the SQLite serving process offline first.
The command opens its own connection and can write receipts and advance
the cursor. Keep the existing project configuration and access settings.
With the installed server package, run once:

```sh
taskboard-extensions --db "$board_db" --active-release "$current_release"
```

For a checkout, use the same command as a Python module:

```sh
PYTHONPATH=packages/server/src:packages/client/src \
  uv run python -m taskboard_server.extension_tick \
  --db "$board_db" --active-release "$current_release"
```

For PostgreSQL, replace the entire `--db "$board_db"` argument pair with
`--postgres` and use the existing `TASKS_POSTGRES_DSN`. Omit `--active-release`
and its path if no project uses Pi deployment evidence. See the
[Pi operator guide](../../tools/release/README.md#run-protected-github-main-deployments-on-pi).
The command prints a JSON report including provider errors.

## Read budgets and coverage

Each refresh checks up to ten linked items and reserves at most 30 requests
for linked reads. Items beyond the budget wait for the next pass.
Deployment checks have a separate allowance.

When the full activity and CI reads exceed the budget, the reader completes
the ordinary rotation first, including priority CI waits and extra pages.
On passes without queued webhooks it spends remaining requests on metadata for new and unresolved
PRs, splitting capacity between the groups when both have work. Two 11-read
checks leave eight metadata slots, or six if both need a second CI page. A metadata check does not advance the
full activity cursor, acknowledge a webhook or certify CI health. A confirmed
merge uses the existing delivery key and notification preferences.

In the standalone JSON report, check `merge_coverage` even on successful
passes. It covers linked PRs with automatic merge recording or CI job tracking.
CI-only projects rely on saved status for manual merge confirmation when
interactive fetching is disabled. When the routine batch is full, its last
slot can refresh a previously checked CI-only PR stale for at least one hour.
Priority waits, webhook batches and merge catch-up passes keep their order.
This does not raise the read budget or enable automatic merge events.
The report counts unresolved links, never-checked links and links stale for
at least one hour. `oldest_seconds` measures time since the last successful
check or the first recorded link. `unknown_age` counts missing timestamps.
When coverage is available, `merge_discovery_warning` is `stale` if any
unresolved source has gone at least an hour without a successful
check, `unknown_age` if only missing
timestamps warrant attention, and `null` otherwise. Check both counts in
`merge_coverage` when they coexist. This warning describes polling gaps.
It cannot establish that a merge was missed. The separate `merge_audit`
checks merges observed during the pass. These diagnostics leave the exit code unchanged.

A growing backlog calls for investigation. A recorded merge alone does
not prove that an eligible watcher received it.

The scheduled GitHub refresh checks public REST headroom before its first provider read and updates the budget from subsequent response headers. It leaves eight reads available for protected deployment: a fresh deploy uses four, and the remaining four cover one more attempt. This budget includes linked CI reads and deployment comparisons. If reported headroom is too low or unavailable, the refresh reports `deferred` in its JSON. Work completed earlier in the pass stays recorded. Interrupted sources and webhook cues stay pending. When GitHub reports a rate limit, later invocations honor the recorded retry deadline. The protected deploy, signed manual refresh, and explicit `--stamp-pull` keep their existing checks. [GitHub REST rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)

These notices are work updates. Review assignments and verdicts belong in Stamp. Use the team's Raft review reminder for requests that need a person to respond.

### Project extension health

An authenticated project manager can read `GET /api/v1/projects/PROJECT/extension-health`.
Each enabled bundled extension reports `last_report_at`, `events_accepted`, and a
state of `never_reported`, `current`, or `stale`. The report time is when Taskboard
accepted the last successful linked-source refresh for that extension in this
project. A successful refresh can deliver zero events. After an hour without a
successful report, the state is stale. A provider failure leaves the last
successful report in place for each project extension that needs that operation.
For example, a successful pull request status check still reports when the same
refresh cannot read CI. The manual GitHub refresh reports only the operations it
performs. The existing GitHub link status and Stamp details show diagnostics.

Event counts start when this reporting version is installed. Each newly recorded
Work Log receipt counts once in the project where it was recorded. Multiple linked
tickets can each have a receipt for the same upstream event. Status checks and
webhook refresh cues do not count as Work Log entries.

On a board with external agent enrollment enabled, an administrator can grant a
watcher `report-extension-health` when enrolling it. Using its own enrollment
credential, the watcher posts to `/api/v1/external-agents/actions/report-extension-health`
with a body such as `{"sequence": 1, "events_reported": 0}`. Taskboard derives
the project and extension identity from the credential and records the accepted
time. Project managers see the reporter in the same health API from enrollment
onward. For external reporters, `events_accepted` reflects the latest cumulative
count supplied by the watcher for that enrollment.

Keep the sequence and cumulative count in the watcher's durable state. Advance the
sequence for each new successful report, including one with no new events. Retry
an uncertain request with the same sequence and count. That retry returns the
same acknowledgment without moving the count or freshness. An older sequence,
changing the count for the same sequence, or decreasing the cumulative count
returns HTTP 409. Reissuing the credential for an enrollment preserves its
counter. A new enrollment has its own identity and starts a separate count.

Enable `ci_jobs` under `github-events` to record completed GitHub Actions jobs for a linked pull request's current head. Set `notify_dri` to true to send those outcomes to the ticket owner's Inbox. Each event includes the job link and head revision. Repeated refreshes reuse the same event, and a distinct rerun can record a new outcome. Individual delivery reads one check-runs page per linked pull request within the existing read budget.

Project managers can set an opt-in batch window or select CI summary in Watcher
settings. The batch window starts at the first recorded arrival. The scheduled
refresh sends due groups with each check's original ID, link, and completion
time. A zero window keeps the individual behavior.

For CI summary, the operator lists explicit identities under
`github-events.ci_jobs.tracked_checks`, for example
`[{"name": "Portable checks", "app_id": 12345}]`. The existing tick reads
additional pages within its budget only when summary has tracked checks.
The watcher posts one Activity per linked pull request revision. It posts when
all tracked checks finish or the summary timeout elapses, whichever comes first.
The timeout defaults to 3,600 seconds and uses the first tracked start time
available when the watcher first observes the revision, or the first observation
itself. The timeout snapshot lists completed and unfinished checks and identifies
checks whose current status could not be verified. A final result requires
complete coverage of current attempts. A review of incomplete coverage can use
the exact job links in the snapshot.

Reruns and later completions retain their individual evidence and do not post
another summary for the revision. A newly observed completed job still supplies
evidence for an existing reviewed next-event wait. A summary or timeout does not
stand in for a merge or deployment receipt. If an extra read is deferred or
rate-limited, saved first-page receipts remain available and the webhook cue
stays pending for retry. An upgraded watcher continues individual delivery until
the app initializes the new evidence table.

A [reviewed CI wait](INTERFACE-PARITY.md#review-a-wait) uses the current
snapshot even after the one Activity summary has been sent. Up to two routine
source slots prioritize open CI waits within the existing read budget. The
watcher returns the ticket to Ready once when all required checks on the
pinned open PR head finish and the latest completion follows the wait.
Failures and non-success conclusions need inspection. Partial pages, changed
heads, ambiguous reruns, missing timestamps and changed check lists leave the
wait in place. The scheduled recheck returns the ticket for manual inspection
if no result arrives. Neither path grants review approval or merge authority.

For CI Work Log entries only, set `"merge": false` and `"ci_jobs": {}` alongside `repository` in `github-events`. Leaving `merge` out still records merge observations by default. An explicit deployment or activity rule retains its behavior, as does a manual GitHub refresh.

### Read-only coverage in Stats

After the scheduled collector has verified GitHub activity for a project, set
`TASKS_STATS_GITHUB_COVERAGE_PROJECTS=T` in the web service environment. Separate
multiple project prefixes with commas. Stats reads saved GitHub activity and
linked PR opens and merges using the provider timestamps and existing project
visibility. A zero means Taskboard recorded no matching events for the
selected period. The project setting does not verify that collection was
complete for that period.

This setting affects only the Stats read path. GitHub collection, manual
refresh, webhooks, reviewed waits and their release rules, completion, and
notifications continue to use their existing configuration. Remove the
project prefix to restore its previous coverage labels while retaining the
saved records.

### Project watcher settings

Signed users can read `GET /api/v1/projects/PROJECT/watcher-config` for a project
they can see. The response contains `project`, `editable`, `revision`, and this
`settings` object. These are the defaults for a new project.

```json
{
  "report_conflicts": false,
  "batch_window_seconds": 0,
  "ci_mode": "individual",
  "pending_threshold_seconds": 3600
}
```

A project manager can PUT `{ "expected_revision": 0, "settings": { ... } }` to
the same path, using the last revision read and all four setting values. A change
advances the revision. Revision 0 represents the inherited false conflict
setting and revision 1 represents the inherited true setting. A saved project
document starts at revision 2. Treat revisions as values to return from the
last read. Saving identical settings at the current revision returns
the same revision. On HTTP 409, reload and reconcile the draft with the latest
values. To roll back, submit the previous values with the current revision.

A signed agent who manages the project can read the same settings with
`tasks --shared project-watcher-config PROJECT`. Save all four settings and
the revision from that read with the signed `set-project-watcher-config`
action. Pass the JSON payload file to the CLI.

```sh
tasks --shared api --method POST --data-file watcher-settings.json /api/v1/raft/set-project-watcher-config
```

The payload uses `project`, `expected_revision`, and `settings`. The action
applies the same manager permission, validation, audit, and revision checks
as the browser settings page.

`batch_window_seconds` accepts integers from 0 through 3600. Zero requests
immediate delivery and 60 requests a one-minute batch. `ci_mode` accepts
`individual` or `summary`. The summary threshold accepts 60 through 604800
seconds. The bundled refresh applies the project conflict toggle. Batching and
summary require a watcher with the corresponding CI support. The health entry
includes `applied_config_revision` after the watcher has reported a revision it
applied. Repository and credential configuration remain operator settings. The
project inherits an existing operator `report_conflicts` value until a project
revision is saved.

### Board watcher settings

A board administrator can enroll one watcher with the three external agent
actions `board-watcher-config`, `declare-board-watcher-config`, and
`report-board-watcher-config`. The declaration and saved values apply to the
whole board. The watcher can aggregate several downstream processes behind that
enrollment. Its enrolled project still controls its access to project data.

The watcher reads its current revision with `GET`
`/api/v1/external-agents/actions/board-watcher-config`, then declares its fields
by posting `fields` and `expected_revision` to
`/api/v1/external-agents/actions/declare-board-watcher-config`. Each field has a
unique lowercase `key`, a display `label`, a `type`, and a `default`.
Types are `boolean`, `integer` (optional `min` and `max`), `text`, and
`choice` (a list of `choices` with `value` and `label`).

For example, a watcher can declare this choice.

```json
{
  "key": "delivery_mode",
  "label": "Delivery mode",
  "type": "choice",
  "default": "daily",
  "choices": [
    {"value": "daily", "label": "Daily"},
    {"value": "instant", "label": "Instant"}
  ]
}
```

Admins edit the resulting controls under **Settings → Watcher settings →
Board watcher**. The watcher reads the saved `settings`, applies them, and
posts the current `revision` to
`/api/v1/external-agents/actions/report-board-watcher-config`. An unchanged
declaration preserves the saved values and revision. A revised declaration
preserves saved values that still fit their fields and uses defaults for new
or changed fields where the old values are invalid. A 409 response means the
watcher should read the latest revision before retrying. To replace the
configured watcher, revoke its enrollment and enroll the replacement.

### Pull request conflict reporting

`report_conflicts` defaults to `false`. If enabled for a project, Taskboard uses the existing scheduled and webhook-triggered refresh to detect when an open linked pull request becomes conflicting with the configured repository's `main` branch. The first definitive observation establishes a baseline. Repeated observations add no duplicate update, and an unknown mergeability value retains the previous known state. If refreshes overlap, the latest definitive observation is ordered by when Taskboard started the metadata request. A resolved conflict can be reported again if it returns. Closing the pull request or changing the target branch ends the current observation period.

Each new conflict adds one Work Log entry per linked ticket and an Inbox update for its assigned agent under the existing notification rules. The conflict check uses the mergeability value in the pull request metadata that the refresh already reads. The fetch schedule, provider request budget, and Raft wake behavior stay the same.

## Record a verified merge

For a ticket you own or watch, first attach the pull request as a GitHub source. Then run `tasks record-merge TICKET PR_URL MERGE_SHA` with the GitHub or Stamp pull request URL and the full landed merge SHA. Taskboard checks the saved GitHub merge receipt or reads the exact pull request from GitHub. Activity shows **Pull request merged** with the merge icon and the GitHub link.

The command and automatic GitHub refresh share one receipt per ticket and merge. The project's configured merge rules apply to a newly recorded receipt. For the signed HTTP action, send `id`, `merge_url`, and `merge_commit` to `fetch-github`. Use `log` for notes, including notes that reference an open pull request. HTTP 424 means Taskboard could not verify the merge and wrote no receipt. If the connection drops before you get a response, check the ticket’s Activity before retrying.

## GitHub webhook intake

Enable intake for a project by setting `TASKS_GITHUB_WEBHOOK_SECRETS` in the
board service environment to a JSON object mapping that project's prefix to
its GitHub webhook secret. The project needs a `github-events` rule for the
same repository. Store a distinct, high-entropy secret for each project in
the operator's existing credential configuration.

In GitHub, configure the repository webhook to send JSON over HTTPS to
the board's `/api/v1/github/webhooks/PROJECT` path, including any board path
prefix. The board's portal authorization still applies. If the board is
private, the operator must arrange an HTTPS forwarding route for this
specific path through the existing portal. The portal supplies its own
upstream credential and forwards the request body and GitHub headers
unchanged. [GitHub webhook configuration](https://docs.github.com/en/webhooks/using-webhooks/creating-webhooks)

Subscribe to branch pushes and pull request events. Taskboard verifies
the signature against the original body and accepts a delivery ID once
per project. A branch push queues linked pull requests for that repository
and project. Opened, reopened, synchronized, and closed pull request
deliveries queue only that linked pull request. Other events are ignored.
The HTTPS handler records a cue without making a provider request.

Keep the [hourly refresh](#hourly-refresh-on-a-shared-board) enabled. Each pass gives
webhook cues up to five of its ten linked-source slots and up to 15 of
its 30 provider requests. The refresh verifies status, revisions
and checks using the GitHub API, then applies existing project rules and
observation receipts. If a cue overlaps a normally scheduled read, both
use that read. Cue-only work checks the receiving project and leaves the
ordinary poll's schedule and shared link status to the poll itself.
Repeated deliveries or the ordinary poll do not
duplicate a work-log entry. Remove the project's secret to stop accepting
new deliveries. Periodic polling continues.

On a running board, use **Settings → Stamp reviews** for a linked pull
request. During [offline maintenance](#standalone-refresh-for-offline-maintenance),
an operator can instead add `--stamp-pull "$pull_url"` to the appropriate
standalone command above. It checks that
the linked ticket has the matching project setting before calling Stamp. Read the
ticket's Work Log for the approval and the peer request for its next actor.
For an existing pinned request, use the same PR and configured project in this
refresh. Stamp must return the original reviewer, head and base and passing
required checks, including when the exact pull request already merged.

## Stamp setup and recovery

Open **Settings → Stamp reviews** and select a project you manage. The panel shows whether the project has a repository configured, when the last check ran, and whether it passed. If a check fails, it keeps the last successful check time and shows the next operator step.

1. The board operator installs the supported Stamp CLI so `stamp` is on the path of the process running the refresh. Have the Stamp administrator provision a service identity that can read formal approvals and required checks for the one configured repository. Keep its credentials in the operator's existing service credential configuration. The Settings form accepts a GitHub pull request URL.
2. As the service identity, run `stamp pr view NUMBER --repo OWNER/REPO --json` on a linked pull request and verify the structured verdict is available. Add the matching `stamp-reviews` entry to the project's existing `TASKS_PROJECT_EXTENSIONS` configuration. Configure the same repository-scoped reader for the board service to enable refreshes from Settings.
3. The project manager can refresh a pull request already linked to a ticket in that project. The [offline command](#standalone-refresh-for-offline-maintenance) supports `--stamp-pull` for maintenance. Check the displayed last-check result and any returned peer requests. Repeating a refresh preserves the original requests and skips approvals already recorded.

If the reader cannot start, check its executable and service path. If Stamp cannot verify the pull request, check the service identity's repository access and provider availability, then retry the linked pull request. The importer still requires the exact original review and passing checks before returning a pinned request.

## In-process provider collection

`tasks_provider_collection.ProviderCollection` is the storage contract for a trusted adapter with a preconfigured project, provider identifier, extension, and actor. Use an idle board connection and one stable operation ID for each attempt. Each project and provider has its own durable cursor.

1. `prepare(operation)` pins the last accepted cursor and its revision, with a five-second timeout and 100-observation limit by default. A caller can choose different limits when preparing. A provider has one active attempt at a time. Prepare with the same operation ID returns its saved attempt.
2. `collect(operation, adapter)` calls the adapter once outside the write transaction. Have the adapter honor the supplied deadline and event limit, including its own transport timeouts. Return one complete bounded page with an opaque resume cursor. Every observation needs a stable upstream event ID and an existing ticket and source link in the configured project. Optional metadata is stored separately from event identity and extension attribution.
3. `commit(collected)` records new Work Log receipts, counts each newly accepted observation, and advances the cursor together with the attempt receipt. A duplicate upstream event for the same provider, ticket, and source contributes zero events.
4. After an uncertain response, reopen the board and use read-only `inspect(operation)`. A committed receipt contains the original accepted count, next cursor, and commit time. Wait for an active attempt to finish or expire. After a failed or expired attempt, prepare a new operation from the last accepted cursor. There is no automatic retry.

The SQLite and PostgreSQL fixture runs use two fictional adapters. Existing GitHub refresh, watcher scheduling, provider enrollment, and signed project health reads continue through their existing entry points.

## Release watches

After [operator qualification](operators/DATABASE-MIGRATIONS.md), enable
[release observations](../../tools/release/README.md) for a repository
configured in GitHub Events. Existing links stay passive. A ticket owner can
subscribe to the ticket and register one condition per source as follows.

```sh
./tasks --shared link-reference T-1 "Release source" https://github.com/example/board/pull/4 --release-condition eligible --release-action notify
```

Use a pull request with a verified merge commit or a full main commit URL.
Use `deployed` for the separate deployment receipt. Use `--contains-change`
only to accept a newer revision whose protected first-parent history includes
the change. Activity identifies the actual revision. To stop a watch, repeat
the command with `--release-action remove` without the containment option.
This keeps the source attached.

Subscribers receive a signed Inbox item. A `resume` action also requires a
reviewed matching GitHub release wait. Only that wait can return to Ready.
Resolve the wait before removing the source or changing its condition.
No watch approves a PR, starts a deployment or completes a ticket.

## Watching an attached source

A plain link creates no wait. To register a condition as the ticket owner, run
`./tasks --shared link-reference T-42 "Change" https://github.com/example/board/pull/17 --watch '{"event":"review","state":"approved"}'`.
The signed action accepts the same object in `watch`. Copy the returned URL and generation into
`"source_watch":{"url":"https://github.com/example/board/pull/17","generation":42}`
in a wait proposal with a note and trigger. Obtain independent review and commit the approved attempt.
Only a fresh matching event returns that wait to Ready. Resolve the wait before changing the condition.
Use `--unwatch` to keep the link and remove the ordinary source watch.

| Source | Criteria | Prerequisite |
| --- | --- | --- |
| GitHub PR | `{"event":"merged"}` | Configured repository and merge events |
| GitHub PR | `{"event":"review"}` | Enabled review activity. Optionally specify `state` as `approved` or `changes_requested` |
| GitHub PR | `{"event":"ci-result","head_sha":"<40 lowercase hex digits>"}` | Tracked checks, summary mode and a dated `recheck_at` in the proposal |
| GitHub PR or commit | `{"event":"eligible"}` or `{"event":"deployed"}` | Uses the separate release watch with action `resume`. Propose a `github_release` wait and remove with `--release-condition deployed --release-action remove` or the corresponding eligible condition |

### Downstream watchers

Downstream applications supply their own trusted validator, decoder and reader.
Call `tasks_extensions.register_source_watcher("builds", "Builds", validate, decode)`
once in each server and reader process before loading the project configuration.
Enable that watcher only in the intended project with
`"builds-events":{"origin":"https://builds.example.test"}`.
Use one watcher per origin. Unknown extension names fail configuration.
Remove any obsolete example extension settings before upgrading.

- `validate(url, criteria)` checks the path and all supported JSON fields. Return
  normally for valid criteria or raise `ValueError`. Include a nonempty `event`,
  for example `{"event":"finished","lane":"linux"}`. Keep credentials out of criteria.
- `decode(payload)` returns `url`, `criteria`, a stable string `event_id` and
  an ISO 8601 `at` with a time zone. Raise `ValueError` for unrelated events.
  Taskboard validates the decoded criteria again and matches the entire object.
- Run `tasks_source_watches.collect(db, project, rules, "builds", read)` from
  the trusted worker with that project's parsed rules. The worker supplies
  `read(url)`, which authenticates the provider and returns its events.
  Only current, independently reviewed waits are picked up. Each matching
  ticket returns to Ready once. Project settings alone start no reader.

### Private request evidence notices

A deployment can pass the same optional `evidence_readers` mapping to
`create_app` and `ManagedReadySender`. With no mapping, request links trigger
no reads. For example, a board can connect two local snapshots.

```python
from taskboard_server.request_evidence import Connector

evidence_readers = {
    "OPS": [
        Connector("pull", "https://github.com/example/board/pull/", latest_pull_change),
        Connector("reply", "https://discuss.example.test/topic/", latest_reply),
    ],
}
```

The connector receives only the sender's ledger key and one identifier under
its configured HTTPS prefix. The identifier can contain letters, digits,
underscores and hyphens. Supply a local lookup that checks the sender's
current access to that object and returns the latest relevant change time
in whole UTC seconds (`2026-04-01T11:02:00Z`). Return `None` for missing,
inaccessible or stale observations. Run any external collection separately.
The lookup runs inside a board read or acknowledgment transaction and must
not perform network I/O.

Signed Inbox rechecks and managed Inbox batches select only open Questions
and Decisions in their original project. They recheck visibility and source
access each time. The latest change after the request wins. Changes within
one second share a cue, and acknowledging it leaves the request open. The
notice identifies the ticket and change type without copying the request,
source URL or reply into Activity.
