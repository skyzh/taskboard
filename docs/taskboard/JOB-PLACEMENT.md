# Choose where board jobs run

For a fixed Raft board, enable the scheduler, managed sender, extensions and Stats
collector in one server process. SQLite requires this placement. Its jobs
and HTTP requests share bounded connections. A second planned server
cannot acquire the same process lock. PostgreSQL also supports a separate
watcher and individual job assignments.

With no plan, existing installations keep their current behavior. The plan
does not stop external units. Stop the previous owner before enabling the
same job in the server. Keep existing journals and assignments intact.

## Configure one board

Initialize the schema and bind the board through normal Raft server setup
first. Both hosts read the stored server ID before starting any jobs. A
missing or different ID, Marketplace marker or OpenID issuer prevents startup.
The runner never creates a binding. Use absolute paths and the same ledger on one
machine with local file locking. Keep the JSON plan in a writable private
directory (0700) and the file private (0600), owned by the service account.
For example, to run only scheduled work in the server, save this as
`/var/lib/taskboard/private/jobs.json` with your own values.

```json
{
  "ledger": "/var/lib/taskboard/board.sqlite3",
  "server": "12345678-1234-4123-8123-123456789abc",
  "slug": "example",
  "default": "server",
  "jobs": {"schedule": "default"}
}
```

Set `TASKS_JOB_PLAN=/var/lib/taskboard/private/jobs.json` in the normal
`taskboard-serve` environment. Waitress starts jobs with the server.
Gunicorn starts them inside workers after fork. The ledger and Raft server ID
must match the serving configuration. Schema commands do not start jobs.
Local previews, Marketplace and OpenID-only boards lack the fixed Raft
binding. Keep their existing operators.

For **PostgreSQL jobs**, set `"ledger": "postgres"` in the example
above and provide the existing board’s `TASKS_POSTGRES_DSN` in the private
service environment. Start the serving process with `--postgres` or use
the watcher below. Leave the connection string out of the plan. Use one
shared plan path on one machine for every candidate, including rotating
slots. Each PostgreSQL job holds a separate session advisory lock scoped
to the database, board table and job. Use a session-affine connection.
A disconnected session loses its lock. The host checks those sessions while
waiting and after it checks out a pooled connection for a job. Losing any
selected lock stops the whole group. A plan-based host returns to standby
and must win all its locks again before starting new work. The direct
`run-service` command exits with status 1 on lock loss, including when
`--scheduled-work` or `--shared-stats` is enabled. A fresh invocation
must acquire every selected lock before it can resume.
Before moving delivery between
machines, verify the original sender stopped and reconcile pending receipts. The scheduler checks the stored Raft
binding again in each write transaction. Verify one due Review in signed
Inbox after switching hosts. Stop the previous scheduler before switching
plans. For delivery, also set the private scope configuration’s ledger to
`postgres`. The board role must be able to read `pg_control_system()`.
Planned hosts share the board journal. On PostgreSQL the binding follows
the database identity across plan paths. A legacy file journal also includes
the resolved path. Stop its owner and import existing receipts offline before
switching. Preserve the original private files. Never initialize over pending
work or reuse receipts against another board. For direct managed sender
commands select `--shared-journal` explicitly instead of the legacy `--state`.

For PostgreSQL Stats, point each collector at the private scan configuration
directory via `TASKS_RUNTIME_SCAN_DIR`. The board stores minute claims.
Use these job settings only with the corresponding operator approval.

For an independent PostgreSQL watcher change the default to `watcher`. Launch
`taskboard-jobs --plan /var/lib/taskboard/private/jobs.json` under a
supervisor, or use `python tasks_managed_ready.py run-jobs --plan /var/lib/taskboard/private/jobs.json`
from a checkout. Web processes with no assigned work can omit the variable.
For a split deployment give both hosts the same plan. For example, keep
scheduling in the server and run delivery and Stats together in the watcher
by replacing the default and jobs entries and adding two options.

```json
{
  "default": "watcher",
  "jobs": {"schedule": "server", "delivery": "default", "stats": "default"},
  "scope_config": "/var/lib/taskboard/private/scopes.json",
  "stats_transfer": ["/var/lib/taskboard/private/assignment.json", "/var/lib/taskboard/private/release.lock"]
}
```

Omit disabled jobs and their options. Every enabled job takes exactly one
of `default`, `server` or `watcher`. The default must name a host. Duplicate
keys, unknown jobs and a watcher invocation with no work are errors.
Supply each host only the credentials and settings for its jobs.

| Job | Required setup and behavior |
| --- | --- |
| schedule | Copy the current roster and diagnostic settings. Run the full transaction at startup and each UTC minute. Release deferrals again on the half minute. A failed full run still attempts deferrals and retries full work next minute. The full tick includes pruning, expiry, recurrence, Goal Reviews, deferrals, diagnostics, resource grants and rollout checks. These share a commit and cannot be split. A deferral timer alone cannot issue reviews. |
| delivery | Set `scope_config` to the existing private board-wide sender config with matching ledger, server and slug. Preserve the original journals. Use private secret files or, for null secrets, the matching serving app client in the server or `--slot-credential CLIENT FD` in the watcher with a private inherited descriptor. Delivery polls every ten seconds. When colocated it briefly waits for scheduling at a boundary. A separate host sees newly committed work on the next poll. |
| stats | Follow the [shared directory setup](../../tools/release/README.md#host-stats-with-delivery), including the private scan plan, installation, server, complete enrollments and roster. Set `stats_transfer` to the same assignment and release lock paths in that order. In the serving process the private ordinary plan selects exactly which pairs to sample. Every planned pair must be enrolled, but serving access alone does not enable collection. A separate watcher still requires exact enrollment. An empty assignment leaves the pilot inactive. Minute claims survive restart and missed samples stay blank. |

Delivery and Stats require the verified Raft context on their host. Failed
startup identity checks retry every 30 seconds while scheduling can continue.
Placement grants no project access, subscriptions or pilot approval. The
existing signed permissions, project visibility, recipient checks and
per-board watcher settings still apply.

An authorized agent host can call `Host.add_ready_watcher` before startup
with its signed board client, owner and notification callbacks. The host
supplies the Goal wake store through its board connection and stops and joins
the watcher at shutdown. Check host health for a failed watcher. A server
plan alone supplies no agent identity. Keep the existing remote watcher
where no signed agent host is configured.

## Check ownership and roll back

SQLite acquires selected locks beside the resolved ledger in
schedule, delivery, stats order. A busy candidate drops partial locks and
tries again in two seconds. PostgreSQL candidates can take over after
the previous owner drains. Use the same private journal and scan locations
across restarts. Job locks alone cannot transfer pending receipts. Avoid hard links to the ledger.

Check the private file beside the plan with suffix `.server.status` or
`.watcher.status`. Match the PID to a running process and check fresh
job receipts. A crash can leave a stale file. A checkout or wheel without
a release manifest reports no build identity. Verify an actual due review
in signed Inbox, the original delivery journal and one claimed UTC minute
for every enrolled feed. A healthy web response alone proves none of these.

Before switching, fence automatic restarts, drain old owners and preserve
journals, assignments and scan claims. Include legacy recurring and deferral
timers and any standalone Stats owner. A recurring tick may still supply
ordinary feeds. Move those feeds together only after verifying coverage.
Start the selected hosts with matching plans and check receipts across a
restart. To revert, stop and drain the new owners, remove the web setting,
restore the prior configuration and restart only the original owners.
Do not replay ambiguous sends or backfill Stats.

For a managed SQLite upgrade, verify that the supervisor prevents old
owners from restarting and that their process groups have drained. A lock
alone cannot stop a legacy writer. If the new owner is already serving and
only the completion receipt is missing, the controller verifies the selected
release, owner and board health before recording completion. Missing proof
blocks recovery. Do not start a second sender or repeat migration manually.

## Observe completed deployments

This option is off by default. It applies only to an elected serving process
running both scheduling and board-wide delivery. After separate operator
approval, set `TASKS_COMPLETED_RELEASE` to a private read-only directory.
The operator projects two JSON documents from a completed checked-main
release outside the deployment path. Never mount the operator queue or
include credentials.

* `outcome.json` contains `status`, `release_id`, `commit`, `candidate`,
  `active` and `at` from the released result.
* `hosted.json` contains `github` with `repo`, `commit` and `main_tip`,
  `build` with `commit` and `candidate`, and UTC `preparation_started_at`.

The server checks both against its running release, completed scheduling
pass and fresh delivery status for every enrolled recipient. It retries
incomplete evidence independently of startup. Only a reviewed deployed
wait for that exact commit and registration generation can resume.
Both the registration and wait must predate the second preparation began. Verify one Ready
event and one accepted delivery on the waiting ticket. An owner restart
can replay the evidence without delivering twice. No PR or ancestor
matching, passive links or notification-only watches participate.

## Work outside the plan

| Source | Where it belongs |
| --- | --- |
| Signed manual ticks, GitHub callbacks and browser push | Request handlers or post-commit delivery. These depend on the caller or committed event. |
| PostgreSQL startup retry, trace cleanup, sampling deadlines and local session watchers | The process holding the connection, trace, sample or session. |
| Deployment checks and selection (Pi three-minute timer), slot restore at boot | An independent operator with release authority. It must recover a broken server or watcher before either can run. |
| Offline extension commands and snapshot imports | Keep operator credentials private. For recurring refresh and optional Project T CI intake, use the [hourly job](#hourly-project-refresh-and-protected-main-intake). Stop the old timer before handoff. |
| SSD logging | System service with host privileges. |

The Pi inventory also includes two web slots, notifications, a recurring
timer at second 15 and a deferral timer at seconds 00 and 30. The latter
two are legacy alternatives to scheduling here. Running this command does
not reconfigure the Pi.

## Hourly project refresh and protected-main intake

Add `"extensions": "server"` to the existing `jobs` map to run the hourly
refresh in the elected server process. Keep `TASKS_PROJECT_EXTENSIONS` in
that process. The job borrows a board connection and shares the ledger's
GitHub read budget. A Pi deployment rule checks the running release's
manifest against the active release metadata before CI intake. Each successful tick records its start time in
`board_settings`. A restart within the hour waits for the remaining time.
When several hours have passed, one refresh catches up from the saved cursor.
The private host status reports `extensions.status` and `extensions.at`
(Unix seconds). When the refresh measures both counts, `extensions.merge_coverage`
reports only `stale` and `unknown_age`. The sibling `merge_discovery_warning`
is `stale` if any links are stale, otherwise `unknown_age` if any ages are
unknown, otherwise `null`. Missing fields mean no measurement, including
after a restart that skips the refresh. Failures include the stage
`refresh`, `intake` or `checkpoint`. Failed and deferred ticks retain any
counts measured that tick and leave the completion time unchanged.

To preserve a separate scheduled check policy, set `TASKS_HOURLY_T_CI_JOBS`
to the former hourly rule’s `ci_jobs` JSON object, including any tracked checks.
The elected worker applies it to refresh and intake only for Project T with
an existing `skyzh/taskboard` binding. Leave `TASKS_PROJECT_EXTENSIONS`
unchanged for interactive requests. Omitting the override preserves the
shared policy. Invalid settings fail the refresh before intake.

For Project T, stop and fence the prior hourly service and timer before
enabling the job. Keep the Mac watcher off. Point `TASKS_MAIN_CI_STATE` at
the original private directory with `main-ci.json` and `grant.json`. Preserve
the owner, monitoring window, attempts, pending and incomplete runs. Never
create a new cursor. Without this variable only the project refresh runs.
After a successful refresh the job polls public GitHub with the remaining
budget. Rate limits use the existing ledger backoff. A retry reconciles
the original ticket before recording a new observation. Keep a single
owner of this directory across restarts and server changes.
