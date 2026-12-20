# Choose where board jobs run

On a fixed Raft board with an existing SQLite ledger, run enabled jobs in
the main server or one watcher. Both use the same scheduler, sender and
directory collector. With no plan, existing installations keep their current
behavior. The plan does not start or stop any external unit.

Use **one watcher on the Pi** so a web slot rotation can leave polling and
issuance running. The existing managed notification worker can already host
all three jobs through its [release settings](../../tools/release/README.md#run-scheduled-work-with-delivery).
Keep that launch path when the release operator manages its status and
restart. The commands below are an alternative for downstream installations.
Never launch them alongside another owner of the same work.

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

For **PostgreSQL scheduling**, set `"ledger": "postgres"` in the example
above and provide the existing board’s `TASKS_POSTGRES_DSN` in the private
service environment. Start the serving process with `--postgres` or use
the watcher below. Leave the connection string out of the plan. Use one
shared plan path on one machine for every candidate, including rotating
slots. PostgreSQL schedules lock beside that plan. Separate copies or
machines do not share the lock. The scheduler checks the stored Raft
binding again in each write transaction. Verify one due Review in signed
Inbox after switching hosts. Stop the previous scheduler before switching
plans. Delivery and Stats still require the SQLite plan and journals.

For one independent watcher change the default to `watcher`. Launch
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
| stats | Follow the [shared directory setup](../../tools/release/README.md#host-stats-with-delivery), including the private scan plan, installation, server, complete enrollments and roster. Set `stats_transfer` to the same assignment and release lock paths in that order. The shared scan preserves ordinary feeds. An empty assignment leaves the pilot inactive. Minute claims survive restart and missed samples stay blank. |

Delivery and Stats require the verified Raft context on their host. Failed
startup identity checks retry every 30 seconds while scheduling can continue.
Placement grants no project access, subscriptions or pilot approval. The
existing signed permissions, project visibility, recipient checks and
per-board watcher settings still apply.

## Check ownership and roll back

SQLite candidates acquire their selected locks beside the resolved ledger in
schedule, delivery, stats order. A busy candidate drops partial locks and
tries again in two seconds. Multiple workers and rotating slots sharing a
plan elect one active owner per job. A standby can take over when that
owner drains or exits. This does not elect across machines or enforce
agreement between different plans. Avoid hard links to the ledger.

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

## Work outside the plan

| Source | Where it belongs |
| --- | --- |
| Signed manual ticks, GitHub callbacks and browser push | Request handlers or post-commit delivery. These depend on the caller or committed event. |
| PostgreSQL startup retry, trace cleanup, sampling deadlines and local session watchers | The process holding the connection, trace, sample or session. |
| Deployment checks and selection (Pi three-minute timer), slot restore at boot | An independent operator with release authority. It must recover a broken server or watcher before either can run. |
| Hourly Project T CI check, extension ticks and snapshot imports | Separate operator actions with their own provider grants, cursors or input. Do not give board workers these operator credentials. |
| SSD logging | System service with host privileges. |

The Pi inventory also includes two web slots, notifications, a recurring
timer at second 15 and a deferral timer at seconds 00 and 30. The latter
two are legacy alternatives to scheduling here. Running this command does
not reconfigure the Pi.
