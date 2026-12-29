# Upgrade the Taskboard database

Ordinary shared SQLite and PostgreSQL startup applies the pending core
Alembic chain under one backend transaction lock before serving. A failure
stops startup. Check the committed revision before retrying. If the target
is already recorded, startup validates it without replaying the revisions.
The alternate Goal relationship store has no path into the main revision
chain and keeps its existing compatibility checks.

Stop other writers before upgrading. Database locks serialize migration
participants only. Verify backup parity and rehearse recovery on a separate
copy. Use the target service environment for each operation.

- `check` and validate-only startup inspect the recognized revision.
- The configured `app-upgrade` command applies the pending chain before
  launching the service. An optional `--app-from REVISION` requires that
  exact source under lock. Reserve `--app-from fresh` for an empty configured
  installation. A portal without a TOML requires an existing ledger.
- The explicit `upgrade` command keeps the intermediate operator steps
  documented below. Use validation-only readers between these steps.
- Snapshot imports and extension revisions have separate procedures.

## Require existing extension notification history

For one existing shared board, independently verify the ledger, its expected
notification recipients and the deployment configuration before enabling
this check. Set `TASKS_REQUIRE_NOTIFICATION_SCHEMA=main` for SQLite. For
PostgreSQL set it to the exact, case-sensitive name of the expected schema.
It must equal `current_schema()` and contain the visible table. Empty and
space-padded settings fail. Use the same environment for every serving
process and configured migration command. Restart to change the expectation.

An unset option preserves existing behavior. Preparation can recreate a
missing `extension_notifications` table empty. Leave it unset for deliberate
fresh setup or an independently verified predecessor that never installed
the table. Never clear it to get past a refusal. The separate
`TASKS_REQUIRE_MEMBER_SCHEMA` protects Inbox delivery history. When both
are set, both checks must pass.

Run the configured migration check first. Automatic and validate-only
service startup and configured check, upgrade preview and upgrade inspect
the table before login or preparation. A missing or unsupported table
stops setup. If **only** the recipient index is missing, check and
validate-only refuse. Preview leaves it unchanged. After verifying history
and excluding other writers, run the configured upgrade and check again.
Automatic preparation can also repair that index.

If inspection cannot reach PostgreSQL, verify connectivity and restart.
A notification refusal during a PostgreSQL startup retry stops that retry
loop. Stop setup and verify the selected ledger, schema and known history
before retrying. Later refusals can follow session initialization or a
SQLite journal change.

**This check cannot recover history.** It checks the catalog. Empty tables
and tables containing orphaned rows can pass. Verify recipient pairs and
referential integrity independently. Keep the database, SQLite path,
configuration and search path under continuous control through handoff.
Exclude replacements, older initializers and competing schema changes.
Neither a schema version nor a relation identifier proves board identity.

Marketplace, local preview and retained validation reject this option.
It does not protect bare migrations, imports, restores, extension tools,
older releases or services already running.

## Require existing Inbox delivery history before service preparation

For an existing single shared board whose operator has independently verified
that `inbox_wake_members` belongs to this ledger, set
`TASKS_REQUIRE_MEMBER_SCHEMA=main` for SQLite. For PostgreSQL use the exact
expected schema name from the deployment inventory. Verify the database and
search path independently. The name must equal `current_schema()` and the
visible table must be in that schema. Empty or padded values are errors.

Use the same environment for `taskboard-migrate --config` (check
and upgrade) and every `taskboard-serve --config` process (automatic and
validate-only startup). Run check first. With the setting omitted, defaults
stay unchanged and preparation can recreate a lost table empty. Leave it
unset for verified fresh initialization or a verified predecessor that never
installed this table. Use provisioning or release records to confirm which
case applies before allowing creation. A missing table alone cannot
distinguish a new board from a damaged one.

**SQLite preflight.** On an existing WAL ledger, an advisory schema check
or validate-only startup can read a snapshot while ordinary receipt writes
continue. A pass describes only that snapshot. An older server can recreate
a missing table empty while validation still sees the previous table.
Before relying on a check for cutover, exclude older initializers, schema
tools, destructive changes and database or configuration swaps through
handoff. Verify ledger identity and receipt continuity independently.

**Writable startup or upgrade.** Stop other writers and retain exclusive
control of the ledger, path and configuration. SQLite uses `BEGIN IMMEDIATE`
and may time out waiting for a writer. For SQLite, first preserve a
consistent recovery copy of the database with its journal and any `-wal`
and `-shm` sidecars. Record the journal mode and a verified history baseline.

With the requirement set, startup inspects the selected board before opening
persistent login sessions. An unavailable PostgreSQL database at this step
requires a restart once connectivity returns. This early check does not make
session storage and subsequent ledger preparation one transaction.

The check requires an ordinary table with the expected base columns, key
and references. Missing additive presence columns can still be upgraded.
Custom layouts can fail. A matching table, even an empty replacement, does
not establish identity or completeness. The guard cannot exclude other
writers, protect a swapped file, or undo a journal mode change before a
later refusal. It does not monitor running servers. Do not rely on it for
snapshot import, restore, direct SQL, membership administration, extensions,
Marketplace, local previews, bare migrations or older binaries.

**On refusal or abort**, stop writes and preserve the original database,
journal and sidecars together. Do not delete sidecars or force a checkpoint.
Even when index repair rolls back and rows are unchanged, SQLite may have
switched from DELETE to WAL. Before retrying, verify the selected ledger,
schema, journal mode and receipt history against the baseline and backups.
Account for legitimate intervening commits. Escalate unexplained changes
for operator review. Do not unset the requirement to retry, fabricate a
table or assume rebuilding an index recovers missing deliveries.

See the [configured guard tests](../../../tests/integration/test_member_history_guard.py)
and [installed login startup checks](../../../tools/ci/member_history_login.py).

## Before the first project lookup

The migration coordinator installs `board_settings` on an empty database under
the writer lock, in the same transaction as preparation and upgrade. This step
precedes project lookup and does not change the Alembic revision chain.
Existing ledgers must already have a text primary key and a required text value.
If settings are missing, stop and restore a verified backup. A pre-service
ticket alone cannot prove that the database was never bound. Preserve the
original for operator review and confirm provenance before any explicit
adoption. Do not recreate the table or infer a server from the current configuration.

Only explicit PostgreSQL snapshot import accepts the predecessor destination
containing just the placeholder projects table. The import checks for an empty
table or the recognized default row and rolls back other contents. Normal
startup rejects this destination. The SQLite source must still have a valid
`board_settings` table. Import verifies it before opening the destination.

## Check watched reminder storage

For an existing `watched_notification_deferrals` table, keep the stock columns,
foreign keys and primary key on `(recipient, event_id)`. Constraint names can
differ. SQLite accepts comments, quoted or unquoted BINARY collation and
INTEGER or BIGINT event IDs. PostgreSQL uses bigint. Ordinary nonunique column
indexes are supported. Redundant unique indexes must match the full primary
key in order, sorting and comparison semantics. On PostgreSQL they must also
be valid and immediate with the same operator classes. PostgreSQL unique
indexes with extra `INCLUDE` columns can fail validation even when those
columns do not change uniqueness.

Checks, upgrades and SQLite snapshot import reject custom CHECK constraints,
user triggers, partial or expression indexes, and incompatible uniqueness.
Even harmless CHECK constraints and user triggers fail validation because
the checker cannot prove that they preserve every valid date and UTC timestamp.
Preserve the ledger and review unsupported definitions with the operator
before upgrading. Do not drop reminder data or reset the revision. These
checks do not change installation or recovery for missing tables.

## Check Goal indexes

The schema check requires `goal_outcomes_project` on `(project, goal_id)`
in that order and `goal_outcome_runs_completion` on `(completed_event_id)`
with the predicate `WHERE completed_event_id IS NOT NULL`.
An upgrade installs missing indexes after their parent tables in the same
transaction. A snapshot may omit either index. Import creates both on
a fresh PostgreSQL destination without changing the source.

If a name is already used by a conflicting object, inspect the named
definition and resolve the discrepancy before retrying. The migration
will not drop or replace it.

## Check Inbox delivery history

Ledger migrations own four nonunique indexes on `inbox_wake_members`.
The receipt lookup `inbox_wake_members_receipt` uses
`(receipt_ref, recipient, source_event_id)`. The history lookup
`inbox_wake_members_recipient_history` uses
`(recipient, project, observed_at, id)`. Ready matching uses
`inbox_wake_members_ready_match` on `(recipient, source_event_id, cue_kind)`.
Goal matching uses `inbox_wake_members_goal_match` on
`(recipient, task_id, cue_key)`. Keep each column order intact.

If the table and delivery records are intact but an index is missing,
run a schema upgrade before validate-only startup. Automatic startup also
rebuilds missing indexes. Snapshot import builds all four on the destination
and leaves the source unchanged. If any name is in use by another
definition, preserve the ledger and inspect the conflict.

If the table itself is missing, stop and verify delivery history against a
backup before startup, upgrade or snapshot import. These paths can create
an empty table. Rebuilding an index cannot restore missing delivery records.

## Preserve imported reviews

Keep `goal_recurring_review_imports` with the original recurring runs, events
and Goal history. An empty table is valid when no imported runs exist.
If a binding is missing, contradictory or attached to a duplicate completion,
restore a verified backup before upgrading or copying the snapshot.
Do not infer the destination Goal from the current project of the source ticket.

Fresh ledgers and verified layouts before revision 0005 without imported
runs can install the table. Revision 0005 spans the first mapping writer.
A missing table at that revision or later requires recovery even if empty.
Readers omit unresolved imports from history and pagination. Moving the
source outside the Goal project hides the review but preserves its binding.

## Preserve interval review history

Keep `goal_interval_review_history` together with the board settings and
wake receipts. When someone moves a review time, an interrupted review
can have a delivery receipt even though it was never missed. An empty
replacement table can make that review appear missed.

Revision 0005 shipped before and after interval history was introduced.
If upgrade or import cannot establish that a board predates the table,
preserve the original ledger and restore a verified backup. Never remove
the revision stamp or create an empty table to bypass the check. If an
older release genuinely lacked this table, retain its release details
for a separate adoption decision.

## Preserve review clock handoffs

A handoff pauses a recurring review and activates its replacement Goal
schedule. Its receipt prevents the old clock from resuming. Keep the
complete ledger, including the original event and occurrence, together
when backing up or restoring a board.

Revision 0005 shipped both before and after the first handoff. If
`review_clock_handoffs` is absent on an ambiguous or newer board, stop.
Preserve the original and restore a verified backup. For an older board
without a stamp or one at 0005, verify the originating release and its
history before a separate adoption decision. Removing the stamp or
creating an empty table can leave two active clocks.

Startup and import compare each receipt with the original event plan,
including the definition, due time, Goal, schedule and request digest.
Later edits to the schedule are preserved. If a pair is incomplete or
inconsistent, recover it from a verified backup. Current settings cannot
reconstruct the original request.

## Preserve goal review times

Back up the complete ledger before upgrading. The service stored daily
Pacific review times before database versioning began. An unstamped
server may already have saved times. If `goal_review_times` is missing,
has a damaged key or reference, or contains a value outside `00:00` through
`23:59` in 24-hour `HH:MM` format, restore a verified backup. Keep the
original for inspection. Creating an empty replacement would silently
discard daily reminders.

The migration creates the table when initializing goal storage on a new
board or a recognized pre-service seed. Upgrades and snapshot imports
preserve explicit times and paused settings. A goal without an active row
can still have a deadline review at 09:00 Pacific. Adding a daily 09:00
row would change its schedule.

## Preserve local watcher health

An upgrade keeps the latest report for each project and owner, including
stale reports and reports without a Git revision. Back up the complete
ledger before upgrading. Revision 0004 shipped both before and after
`watcher_health` appeared. Its stamp alone cannot show that a missing
table was never installed.

If validation fails, keep the original closed and inspect a disposable
copy. Verify project and principal references, the project and owner key,
the optional 40-character lowercase Git revision, the running or exited
state, both binary flags and the UTC report time. Restore a consistent
backup or request provenance review. Do not create an empty table or
change the revision stamp to bypass validation.

Snapshot import starts the destination with no watcher observations.
The first local report supplies its status. An invalid report time on
the source does not block import. Global snapshot checks, including
foreign key checks, still apply.

## Preserve watcher cue history

Back up `cue_pauses` and `stalled_cue_acknowledgments` with their tasks and
events. Keep expired pauses, exact UTC timestamps, reasons, former owners
and earlier events for the same ticket. Removing a pause may resume a cue
early. Losing an acknowledgment may repeat a notification.

Pauses first appeared during revision 0004 and acknowledgments during 0005.
Each revision also shipped without its respective table. Neither that stamp
nor the other table establishes that history never existed. The migration
installs both on fresh initialization. Existing servers need independently
older schema evidence for each absent table. Acknowledgments without pause
storage are inconsistent. Existing rollout history checks still apply.

If validation stops, keep the original closed. Compare a disposable copy
with a verified backup from the same ledger. Check the owner and task keys,
the pause kind, the timestamps and whether each event belongs to its task.
Restore the consistent ledger from backup and run the upgrade checks again
before retrying. If provenance is unclear, stop for operator review. Do not
create empty tables, change revision stamps or discard old rows to proceed.

## Preserve idle goal offers

Back up `goal_idle_offers` with the rest of the ledger. The original owner,
handoff UUID, goal and UTC timestamp identify what a runner received. Keep
rows after ownership changes. The service rejects replay by a former owner
and excludes their offers from the new owner's counts.

Idle offers shipped before schema versioning. An unversioned server with no
offer table can look identical to a board that lost its history. If the table
is missing or damaged, preserve the original and restore a verified backup.
For a board that predates offers, request a separate provenance review.
Do not create an empty replacement or change the revision stamp. Only fresh
setup and service initialization of a recognized pre-service seed can install
the table. Existing rollout storage requirements still apply.

If only `goal_idle_offers_task` is missing, run a schema upgrade to rebuild
the index on `task_id` then `owner`. Checks leave the ledger unchanged.
Snapshot import validates offers before opening PostgreSQL and builds the
index on the destination. A reversed or incompatible index needs restoration.

## Preserve goal wake receipts

Keep `goal_wake_receipts` with the ledger. These rows tell the scheduler which
goal occurrences it already tried to deliver. A fresh ledger or a recognized
pre-0005 layout gets the table and its task and occurrence index together.
A schema upgrade can add a missing index to a valid table. A snapshot import
builds the index on the destination and leaves the source unchanged.

Revision 0005 shipped both with and without receipt storage. A missing table at
that revision can also mean lost delivery history. If the provenance check
stops an upgrade or import, restore a verified backup that includes the table.
For an original pre-receipt 0005 ledger, retain the source and request a
separate provenance review. The same precaution applies to an unversioned
ledger without a recognized earlier layout. From 0006 onward the table is
required. Never create empty replacement receipts or change a revision stamp
to get past the check. Restore damaged keys, rows or index definitions from
a verified backup before retrying.

## Preserve browser push storage

Enabled initialization installs subscriptions, the recipient index and delivery
receipts together. An enabled upgrade adds missing detail consent and category
preference columns to supported older layouts. Existing enrollments and receipts
stay in place. Turning push off leaves retained storage unchanged.

Run the upgrade preflight before upgrading and the schema check afterward.
If a table, receipt key, cascade or recipient index is missing or incompatible,
restore a verified backup. Recreating empty receipts can cause duplicate alerts.

SQLite snapshot import refuses a snapshot containing either browser push table,
even when empty. That check happens before connecting to PostgreSQL. Disabling
notifications does not make device state portable. Keep the original ledger
intact and plan the transition with its operator.

## Preserve ticket attachments

The migration transaction creates both attachment tables when uploads are enabled
or a snapshot supplies the pair. New boards with uploads disabled keep neither
table. Disabling uploads preserves existing data. Validation never installs tables.

Run the schema check before upgrading. If either table is missing from a pair,
its constraints are incompatible, or a PostgreSQL attachment lacks its contents
row, stop and restore a verified backup. Creating an empty table cannot recover
file contents. A zero-byte file still has a contents row. Filesystem attachments
use a separate private directory. Restore it alongside the ledger and verify
an authorized download after startup.

## Preserve notification choices

Startup, schema checks and SQLite snapshot import validate existing notification
preferences before preparing the writer or import destination. A private
preference save for a surviving principal requires a matching row, even when the
saved choice matches the default. This also catches a missing table when a
recorded choice should still exist. Setup of older ledgers without that evidence
is unchanged.

If validation refuses the ledger, stop and preserve the source. Rehearse the
upgrade on a separate verified backup with intact principals, preferences and
audit history. Confirm the saved choices before restoring through the normal
recovery process. Do not clear history or recreate rows from defaults.

The audit event records the principal and omits the value. Without a surviving
principal or audit record the check cannot prove that a missing choice was
saved. It cannot detect a change from one valid value to the other.

## Preserve worker assignments

Fresh ledgers install `task_watches_watcher` on `task_watches (watcher, task_id)`
during migration. Before switching versions, check the active ledger and fallback.
If only the index is absent on a stamped ledger, back up the database, run the
explicit schema upgrade and repeat validation before serving traffic. Automatic
startup and validation stop on a missing index. A conflicting name or definition
also stops explicit upgrade before preparation. Inspect the owning table and
definition and escalate for a reviewed repair. Preserve watch rows and the
existing revision marker.

Fresh service databases install `worker_runs` after `tasks` and before
`peer_asks`. Both complete column orders are supported. Revision 0016
continues to own the `worker_runs_task` index.

Ordinary startup and validation require all 21 fields. For a verified
15-field table, rehearse an explicit upgrade on a disposable copy. Check
the target revision and fallback first because other migrations may run.
The portal checks the historical layout and board bindings before taking
the upgrade lock. The upgrade appends six nullable metadata fields.
Snapshot import also accepts this layout and copies the fields by name.
Compare worker IDs, task links, reports and peer review references before
and after migration. Verify the next generated ID on the copy. Restore a
verified backup for a missing table, partial metadata or damaged keys.

## Preserve ticket checklists

Fresh service databases install `task_steps` inside the migration transaction.
Startup and snapshot import reject a missing or incompatible checklist on an
initialized ledger. Restore a verified backup if the table, keys or constraints
are damaged. Never replace a missing checklist with an empty table.

For a recognized four-, eight- or nine-column checklist, rehearse an explicit
upgrade on a disposable copy before rollout. Check the release's target
revision and fallback compatibility first. An explicit upgrade may include
other pending migrations. Compare ticket IDs, positions, labels, completion
and removal flags, outcomes, actors and timestamps by column name. Older
upgrades can place `removed` before `outcome`. Confirm validation and a second
startup preserve the rows. Snapshot import accepts the same historical
layouts and copies existing values by name.

## Preserve project maintenance schedules

On a fresh ledger, the migration transaction creates `project_maintenance`
after `projects` and `recurring_definitions`. The standalone SQLite initializer
uses the same definition. Registering a project still creates its schedule.
The numbered revisions and review clocks are unchanged.

Before upgrading, check that each managed project still points to its unique
recurring definition and retains its member list. An existing ledger with a
missing or incompatible table stops before startup can recreate an empty
one. Preserve the original and restore a verified backup on a disposable
copy first. Compare schedule owners, states and next runs before resuming.
SQLite snapshot import checks the source table before opening PostgreSQL.

## Preserve recurring review retirement history

The migration transaction installs `recurring_review_retirements` and its
`(task_id, event_id DESC)` index after the parent tables exist. Existing
history stays in place. The offline initializer uses the same definitions.
The numbered revisions and Goal storage selection are unchanged.

Some ledgers at revision 0005 predate retirement tracking. Through 0005,
an upgrade may create the missing table when there is no evidence of a
disabled recurrence. A disable event without its table requires backup
recovery. From 0006 onward, startup and upgrade expect both objects and
verify the keys, including the occurrence reference and index order.
If validation fails, preserve the original ledger and check a verified
backup before restoring. SQLite snapshot import also stops before opening
the destination if expected retirement history is missing its source table.

## Check the merge queue before startup

Fresh server setup installs the queue after the ticket and event tables in
the migration transaction. The offline initializer uses the same definitions.
The original SQLite layout with only settings, pre-priority tickets and events
without context can also initialize the queue. Once events can record merge
activity, a missing queue requires backup recovery. Extra unique indexes that
could block subsequent submissions stop the upgrade.

### Recover missing source errors

On revisions `0019_attention_wait_links` and `0020_release_watches`, startup,
validation and SQLite snapshot import require the `intake_errors` table.
An empty table is valid. A missing table leaves the latest source failures
unknown. Stop the rollout or import and preserve the affected database.
Do not create an empty replacement or change the revision stamp.

Check the backup's board identity, revision, capture time and integrity on
an isolated copy. Verify the source links and the expected error rows by
source ID, stage, message and timestamp. Check for writes since the backup
before choosing a recovery point. Rehearse startup and validation on the
copy. For an import, retry with a closed verified snapshot and a disposable
empty destination. Compare the resulting rows before approving recovery.

Existing legacy adoption rules still apply. A partial restore can look
identical to a supported pre-priority ledger with only settings, tickets
and events. Verify its origin against independent backup records before
adoption. If the records are inconclusive, stop for operator review.

### Preserve removed ticket links

On `0019_attention_wait_links` and `0020_release_watches`, automatic startup,
validation, explicit upgrade and SQLite snapshot import stop if either
`task_link_exclusions` or `task_references` is missing. Import stops before
preparing PostgreSQL. Check both tables read-only in the affected ledger
or snapshot. If both are missing, the error names exclusions first.
An empty table can be valid. These checks cannot detect prior row loss
or a table disappearing while the service is running.

Stop the rollout or import and coordinate a pause with all writers.
Preserve the damaged ledger, its write-ahead log and recovery records,
and all subsequent writes. Earlier builds may recreate an empty table,
exposing removed links or losing saved labels and icons. Never use rollback
or upgrade to repair this loss, create an empty replacement, change the
revision stamp, or infer records from URLs or Activity.

Restore the backup to a separate disposable database. Verify its board
and server identity, capture cutoff, schema revision and integrity against
independent records. Compare references by ticket and URL, including
labels and icons, and exclusions by ticket, kind and target. Check ticket
and Knowledge views as a public reader, a member and a nonmember.
Confirm that unrelated links remain visible within scope, removed links
stay hidden and detached watches remain absent.

Account for every write since the cutoff. Never overwrite newer work.
If the backup is missing, stale or unverifiable, or later writes cannot
be reconciled, stop and escalate to the database operator. On the verified
copy, rehearse validation, any supported upgrade and startup. Repeat
validation and the data and visibility checks. For import, retry only from
a verified closed snapshot into a confirmed empty disposable destination.
Repeat the same checks there before approving recovery.

### Sender audit history

Validation retains 0019, 0020 and 0021. Fresh ledgers
include both indexes. For existing ledgers, rehearse each step separately
on a closed copy with a verified backup.

1. An explicit upgrade from 0019 or 0020 stops at `0021_reference_lookup`.
   Verify the reference lookup and check that the serving and fallback builds
   can open the ledger. Stop here until the next upgrade is approved.
2. Before advancing from 0021, verify both builds can read `0022_wake_audit`.
   Measure index build time and disk use on the copy. An explicit upgrade
   from 0021 creates `audit_events_wake` on `audit_events` in the same
   transaction as the revision change. Verify the nonunique index covers
   `operation`, `actor`, `id`, `record_type` in that order.
3. Reopen the copy with both builds. Check wake acceptance, signed recovery
   and subsequent writes across fallback. Keep the upgraded ledger during
   fallback. A reader that predates 0022 support cannot open it. If either
   index fails validation, stop and preserve the ledger for recovery.

### Move worker state to shared storage

Fresh ledgers use `0030_legacy_create_receipts`. Check that every reader understands
0030 before starting any writer. Automatic startup applies the pending chain.
For explicit upgrades, advance from 0028 once and verify the recorded revision.
Revision 0029 creates worker tables without reading local worker files.

Keep the old and new workers stopped during import. Select each private source
explicitly and retain the original. The offline Python entry point is
`taskboard_server.worker_import.import_worker(db, path, kind, **binding)`.
Use an idle connection to the upgraded board and an absolute path owned by the
operator. A successful repeat returns zero. A conflicting source stops the import.

| Kind | Binding | Verify before starting workers |
| --- | --- | --- |
| `scans` | None | Latest minute for every server |
| `budget` | None | Both lanes, all original timestamps and the rolling allowance |
| `goal` | `board_url`, `actor`, `project` | Handoff episode, last drain and cue outcomes |
| `ready` | Original `ledger_path`, `board_url`, `owner` | Cursor, pending events and acknowledgments |
| `merge` | Original `ledger_path`, `board_url` | Merge identities and receipts |
| `sender` | Target `SenderScope` as `scope`, original `ledger_path` when moving hosts | Recipient, pilot pin, attempts, pending documents, backlog and accepted history |

After moving an already upgraded board snapshot to PostgreSQL, call
`taskboard_server.worker_import.rebind_sender(db, scope, original_ledger=...)`
for each sender while all writers are stopped. Use the original ledger path
and the target runtime's scope. Check that each sender opens with its original
recipient, board, project, owner and application before allowing delivery.

Import retiring sender projects before the board-wide handover. Resolve pending
deliveries on their original scopes first. Use `--shared-outbox` for both Ready
and merge commands after import. Set the same budget policy and connection
provider for the deployment and Events readers before either makes a request.

### Switch login sessions to a separate database

Leave the private database settings unset to keep current file sessions.
Stop every login service before switching. Keep the original provider settings
and session directories. Configure exactly one target in the offline environment,
outside board exports and backups, using the same engine as the board.

* For SQLite, set `TASKS_PRIVATE_SESSION_DB` to an absolute path to a new
  empty file owned by the service user with mode 0600 in a 0700 directory.
* For PostgreSQL, supply `TASKS_PRIVATE_SESSION_DSN` for a dedicated private
  database through the service secret manager. Use it across login replicas.

From the checkout with the server dependencies installed, prepare the target.
Repeat the second command for each existing provider file. Choose `raft`,
`human` (long-lived Raft sessions), `marketplace` or `oidc` and its source directory.

```sh
PYTHONPATH=packages/server/src .venv/bin/python -m taskboard_server.private_runtime
PYTHONPATH=packages/server/src .venv/bin/python -m taskboard_server.private_runtime \
  --import-provider raft --directory "$TASKS_RAFT_SESSION_DIR"
```

Compare the imported counts with unexpired source rows. A repeat import of
the same file returns zero and preserves revocations. Only then set the same
private target on the serving processes. Startup checks the private schema
and import records for configured files. It never imports sessions. Check
login and logout across readers before restoring traffic. Keep the old files
offline after cutover because they no longer receive revocations. Never put
session values in reports or the board.

### Preserve ticket creation receipts

Use the application upgrade path. From 0027 the operator upgrade goes
directly to 0030 in one transaction. It validates and stages existing
receipts before the historical 0028 drop and restores them before commit.
An interruption rolls back the entire step. SQLite snapshot imports also
copy existing receipts to PostgreSQL. Compare receipt counts and verify a
known keyed replay after restart.

Boards already at 0028 or 0029 start with an empty receipt table on 0030.
Previously deleted receipts cannot be recovered by the upgrade. Reconcile
unconfirmed requests against the tickets and Activity before retrying.

### Requester review deadlines

Revision `0027_requester_reviews` adds requester deadlines. Validation alone retains 0026. Stop writers and confirm both
serving and fallback readers support 0027. Run the operator upgrade once
from 0026, then verify the recorded revision with the schema check.

The migration assigns open Questions and current Decisions without a
requester deadline the same UTC instant one hour after migration time.
It preserves existing requester deadlines, including team reminders.
Recipient deferrals remain independent. Importing an older snapshot into
a fresh PostgreSQL ledger applies the same rule at import time.

Compare pending request IDs and deadlines before and after the upgrade.
At the deadline, verify that each pending request appears once in its
sender’s signed Inbox. The ticket and any approval requirement remain
unchanged. Restarting or rerunning the upgrade must keep the deadlines.
A failed step from 0026 rolls back to 0026. After commit, use a compatible
fallback reader or follow the coordinated restore procedure.

### Summary owner lookup

Revision `0026_summary_owner` adds a Summary lookup. Validation alone retains 0025. An explicit upgrade from 0025 adds one SQLite partial
index on task IDs for occurrence and completion logs. PostgreSQL advances
the receipt without adding an index.

Before upgrading, verify both readers and the fallback selector support
0026. Rehearse on a restored copy and compare Summary results, writer lock
time and commit latency at the expected log volume. Check for malformed
JSON in log contexts if index creation fails. A failed transaction leaves
0025 in place. After a successful upgrade, use a compatible fallback reader.
Returning to an older schema requires a coordinated restore with writes
stopped and any intervening work reconciled.

Compare write p50 and p95 with the pre-upgrade baseline at matching batch
sizes and completion rates. Track busy errors and WAL checkpoints alongside
Summary timing. Pause further rollout if tails stay elevated or errors rise.
Check the receipt and index definition before resuming.

### Ticket creation receipts

Revision `0025_ticket_creates` created a receipt table retained through 0027.
Current servers reject creation keys even at these intermediate revisions.
Use [local CLI action IDs](../INTERFACE-PARITY.md#retry-ordinary-ticket-creation)
for new actions. Resolve outstanding attempts before switching clients.

### Request tags

Revision `0024_request_tags` adds request tags. Existing 0022 and 0023 boards
retain their revision during validation. They continue
to accept untagged requests and reject explicit tag writes. An explicit
upgrade from 0022 stops at 0023. Check that result before planning the
separate upgrade from 0023 to 0024.

Before adopting 0024, verify that both the serving release and its fallback
recognize 0024 and that the installed fallback selector supports it. A
reader that only supports 0023 cannot reopen the new stamp. Rehearse on a
restored copy of a verified backup. Run the explicit upgrade, repeat the
check with both readers and verify that an existing request and its FYI
history still have their original text. Their new `tags` fields default
to empty JSON arrays. Confirm that an untagged write, a tagged request
and a tag-only FYI edit survive reopening with the other reader.

If the upgrade fails, verify transaction rollback before resuming service.
For an incompatible reader restore the pre-upgrade backup following the
recovery procedure. Do not change the revision marker by hand.

### Release history lookup

Fresh ledgers include `0023_release_lookup`. Validation alone retains `0022_wake_audit`. An explicit upgrade from 0022 adopts the existing
nonunique `release_tasks_by_task` index on `release_tasks (task_id, batch_id)`
or creates it if absent. A conflicting definition stops the upgrade.
A ledger already at 0023 must have the exact index.

Before advancing, verify the installed fallback selector and two distinct
checked releases that support 0023. Confirm that the fallback is the recorded
predecessor of the serving release. Rehearse on a closed copy of a verified
backup. Run each release’s own check against the same upgraded copy. Verify
release history, public reads within scope and signed writes across fallback.
A fresh import alone cannot establish that both releases can reopen the ledger.

If the upgrade fails, preserve the ledger and verify the revision, index
and release rows before retrying. If selection stops partway through,
reconcile the serving and fallback pins with the actual route and managed
services first. For recovery, restore a verified backup separately and
account for all later writes. Never rewrite the revision stamp.

### Release watches

Revision `0020_release_watches` follows `0019_attention_wait_links`. It adds
`github_release_watches` with a cascading reference to the ticket and source.
Keep the operator switch off. Rehearse on a closed copy, check the previous
Goal work rows and confirm that deleting a source removes its watches. Verify
a matching PostgreSQL import before switching stores.

An unpatched 0019 server cannot reopen 0020. Install the bridge first. Its
startup and upgrade keep an existing 0019 ledger on 0019. The current
build preserves 0019 during validation only. The original
0020 upgrade added release watches. Current upgrades follow the steps above. Fresh databases still
use the migration head. Verify the serving bridge and 0019 stamp before
approving the upgrade. Keep the upgrade out of ordinary rotation.
Run the rollback check from stock to bridge and from bridge to the proposed
upgrade. Repeat it whenever either build changes.

Keep reporting off. During fallback suspend release waits and source edits,
including removal of linked sources, which cascades to watch rows. Reopen
the upgraded ledger with the bridge and preserve later writes. Check the
watch rows again when returning to the upgraded build. Never restamp the
ledger or replace it with a stale backup.

For an earlier ledger, check the queue before upgrading. A missing table,
incompatible columns or constraints, or a conflicting index stops the upgrade.
If the table is intact and only the index is missing, automatic startup stops.
Run an explicit upgrade on a disposable copy first. The upgrade creates the
index and verifies it in the same transaction as the revision change.
A dry run leaves the older revision and the missing index untouched.
SQLite snapshot import requires the source queue and exact index before it
opens the destination. Repair the source copy first if either is missing.

On a ledger stamped `0019_attention_wait_links`, `0020_release_watches` or `0020_goal_relationships`,
startup and migration checks require `merge_candidates` and its nonunique
`merge_candidates_latest` index on `(task_id, submission_event_id DESC)`.
The check runs before startup prepares tables. It does not advance the revision.

If the table is missing, stop writes and recover from a verified backup.
Creating an empty table loses the queue history. If only the index is
missing or has a different definition, preserve the rows and verify an
index repair on a disposable copy before applying the approved repair.
Recheck the schema and confirm that the most recent submission for each
ticket still determines the queue entry.

## When the managed Pi release migrates

Install migration-aware operator tooling before the first upgrade. The
normal self-update runs after health checks, too late for this step.
Managed releases with a pending revision stop until the host supplies
verified writer exclusion. Blocking incoming requests alone still permits
direct database writes.

The operator must rehearse a compatible recovery build, journal intent,
drain slots, queued and direct writers and scheduled work, suppress restarts,
and verify the backup before running the staged upgrade once. Managed
workers validate the current head at startup and on replacement. Reconcile
the selector, release pins, scheduled work and signed checks before reopening.

After interruption, recover the original journal. Check ledger identity and
committed revision even if the old port is selected. At target, recover
forward without replay. A failed manifest check leaves recovery pending.
Keep writers stopped if the state is ambiguous. Never restart an incompatible
base or treat a selected port as proof of rollback.

## Goal work compatibility

Revision `0020_release_watches` retains `goal_outcome_work`. There is no Goal storage
upgrade in this release. The fallback also recognizes an already prepared
`0020_goal_relationships` fixture with independent manual and contribution
indexes and no `goal_outcome_work` table. Both startup modes check the schema.
Snapshot import requires matching contribution stores.

Before any future switch, test every writer and fallback against both layouts
on isolated copies. Include scheduled jobs and operator commands. Check an
unlink of the last ticket, a new link and an unrelated manual link on the same
pair after restarting the fallback. Keep the compatible binary on the current
ledger if service rolls back. Restoring an earlier snapshot would lose later
writes. A live switch requires separate release review and operator rehearsal.

## Check a SQLite portal reader without server TOML

For a slot running with `--portal-reader --websocket-revisions` and no
`TASKS_SERVER_CONFIG`, use the target release root, the slot's Python
interpreter with its WebSocket extra and the same serving environment.
Confirm the absolute SQLite path against the slot command. A restored copy
can have identical board bindings, so verify the file separately. Without
Raft client credentials the portal skips the Raft server ID comparison
even if the environment specifies a server ID. Rehearse
on a disposable copy first. Keep the portal settings private.

```sh
"$py" -B tools/migrate_database.py --db "$db" --portal-reader check
```

This read-only check opens no listener. It validates the existing schema,
board bindings and serving dependencies. Check the returned
`recorded_revision`. An existing 0019 ledger can pass while still on 0019.
A bare `--db` check skips service validation. If the service uses TOML,
pass the actual file with `--config` as described below.

Only after separate upgrade approval and verification of the fallback
pair, use the same release and environment for the explicit operation.
The command performs a read-only preflight before opening the writer.
An ordinary check requires the full checklist layout. When the only
issue is a recognized four-, eight- or nine-column checklist, the explicit
upgrade can extend it after verifying the historical layout, rows and
board bindings. Damaged or missing checklists still stop the operation.

```sh
"$py" -B tools/migrate_database.py --db "$db" --portal-reader upgrade
"$py" -B tools/migrate_database.py --db "$db" --portal-reader check
```

For the release-watch upgrade, require `applied_revision` and the final
`recorded_revision` to equal `0020_release_watches`. Stop on an error
or mismatch and verify the ledger before any further action. Keep
reporting off and retain all writes.

## Validate the schema at startup

Automatic startup remains the default. For a single shared board, set the
following in its existing server TOML to move schema preparation into a
separate operator step.

```toml
[schema]
startup = "validate-only"
```

Use the target release and the same server TOML, database and feature settings
as the serving process. Run the configured upgrade first, then verify readiness.

```sh
taskboard-migrate --db /path/to/ledger.sqlite3 --config /path/to/server.toml upgrade
taskboard-migrate --db /path/to/ledger.sqlite3 --config /path/to/server.toml check
```

For PostgreSQL, set `TASKS_POSTGRES_DSN` in the intended server environment and
replace `--db /path/to/ledger.sqlite3` with `--postgres`. If the server uses
`--portal-reader`, pass that option to the configured migration command too.
The configured upgrade
prepares the base tables and enabled features and verifies them before
committing. Configured `check` and validate-only serving open the ledger for
read-only inspection. They require the current Alembic revision, the expected
board bindings, and the base tables and columns used by the configured service.
Rerun `check` whenever the database or enabled features change.

To restore automatic preparation on the next startup, set `startup = "auto"`
or remove the setting. Keep the existing backup and predecessor checks for
both startup modes.

## Verify project creation grants

Before automatic startup, a writable upgrade or a snapshot import, inspect the
existing ledger or source snapshot read-only. If `project_admin_grants` is
unexpectedly missing or expected grants are absent, stop and preserve the
source. Have the operator compare the principals and grants with a known-good
backup or an authoritative grant record before proceeding. A successful
startup or import can leave an empty table and cannot recover lost grants.

Fresh installations and documented legacy ledgers that never stored grants
can start with an empty table. For a populated ledger, verify the same
principals retain their project creation grants after the upgrade or import.

## Verify older Goal Reviews

Before automatic startup, a writable upgrade or a snapshot import, check the
ledger or source snapshot read-only. If `board_settings` contains
`goal_review_receipt_upgrade_v1` but `goal_review_receipts` is missing, stop
and ask the operator to verify the ledger against a known-good backup.
The saved event cutoff causes the upgrade to skip earlier events even if
it creates an empty table. A successful startup cannot confirm that those
links were recovered. Preserve the source and the marker. Do not clear or
rewind the marker to force a rescan.

Automatic startup and the configured upgrade attach each unambiguous legacy
Review to its original Activity event and Goal ticket. Where the ticket already
has a native Goal, the link also records that Goal ID. An older Goal without a
native row keeps its ticket identity. The upgrade preserves the original
Activity, including the signed actor, assessment, timestamp and links.

On a restored copy, run the configured upgrade twice. The
`goal_review_receipt_upgrade_v1` entry in `board_settings` records the highest
event ID inspected and cumulative counts by outcome. Compare
`link_existing_run` and `link_legacy_receipt` with the new rows in
`goal_review_receipts`. `already_linked` counts Reviews already linked when the
upgrade encountered them. Inspect the other outcome counts before retiring
legacy reads. They distinguish missing or mismatched Goal bindings, invalid
or duplicate receipts, unmatched authors, and conflicting runs. The legacy
reads continue to serve older evidence while those counts are checked.

## Rehearse on a restored backup

Restore a verified backup to a separate database. Use the installed server
version and point the command at the restored copy:

```sh
taskboard-migrate --db /path/to/rehearsal.sqlite3 check
taskboard-migrate --db /path/to/rehearsal.sqlite3 upgrade
```

For PostgreSQL, install the server's PostgreSQL extra and set
`TASKS_POSTGRES_DSN` to the restored database in the operator environment.
Run `taskboard-migrate --postgres check` and
`taskboard-migrate --postgres upgrade`.

From a source checkout, run the same commands as
`uv run --frozen python tools/migrate_database.py --db /path/to/ledger.sqlite3 check`
or `uv run --frozen --extra postgres python tools/migrate_database.py --postgres check`.
Replace `check` with `upgrade` to apply the revision.

`check` reports the recognized layout, the recorded revision if present, and
the target. The command validates the tables, writable profile column
definitions, and identity constraints before it records a baseline. The
upgrade applies any pending revision in one transaction. Rerunning it leaves
the schema and records unchanged.
An unsupported layout or a revision mismatch requires operator inspection.
Startup also prepares the existing base tables and applies versioned changes
under the same database lock. If startup fails during a migration, its schema
and revision changes roll back together.
Use `--config` as described above to include the full serving schema when
rehearsing a validate-only deployment.

Start the target release on the upgraded copy. Sign in and open an existing
ticket. Compare its title and owner and read the original profile.

Revision `0004_agent_api_usage` creates the daily aggregate table.
Collection stays off until an operator explicitly enables it in the serving
environment. Rehearse the upgrade on a restored copy. Verify the existing
ticket and profile still open, then make an attributed request with fictional
data on the copy. A rollback to a build that only recognizes the earlier
schema uses the pre-upgrade backup.

The rollout of `0005_watched_fyi` is staged. The compatibility release
normally starts at `0004_agent_api_usage`. If it boots as a rollback target
on a ledger already at `0005_watched_fyi`, it serves the existing records
and preserves both acknowledgment tables and the schema revision. Before
enabling the release that writes revision 0005, verify that the mounted
rollback target is compatible and that it can read a signed candidate write
on the same ledger. Other older builds require the pre-upgrade backup.

Revision `0006_events_task_current` installs the partial index used to read
current ticket state. The upgrade preserves an existing index with the exact
definition and stops if the same name has a different definition. On
validate-only installations, apply the configured upgrade before startup.
Before enabling the release that records `0006`, verify that the
configured rollback target can reopen an upgraded rehearsal ledger in both
automatic and validate-only modes. On that rollback target, `check` should
report `0005_watched_fyi` as its target and `0006_events_task_current` as both
the recorded and recognized revision. Open the same signed ticket after each
restart. The rollback target verifies the existing partial index and preserves
the `0006` receipt. Older builds that reject the receipt require the pre-upgrade
backup.

Revision `0007_tasks_dri` installs the index used to find tickets by owner.
It creates a missing index, adopts the exact index installed by earlier
releases, and stops if a different definition already uses that name. A
validate-only installation applies the configured upgrade before startup.

Before applying the writer release to a live ledger, verify the checked
rollback release can reopen the same upgraded rehearsal ledger in both
automatic and validate-only modes. Its `check` should report `0006` as the
target and `0007` as the recorded and recognized revision. The rollback
release verifies both the `events_task_current` and `tasks_dri` indexes and
preserves the `0007` receipt. Open the same signed ticket after each restart.
Older builds that reject `0007` require the pre-upgrade backup.

Before enabling revision `0008_relationship_kinds`, verify the rollback build
on a disposable upgraded ledger. The compatible build still targets `0007`.
It must recognize and preserve `0008` through automatic and validate-only
startup, read the new relationship kinds and reject a receipt on the old
two-kind schema. It can only create the original two kinds. Preserve the
pre-upgrade backup for builds that reject the new revision.

Revision `0019_attention_wait_links` installs or adopts the wait-link table,
adds a missing nullable `started_event_id` and creates the full, non-unique
`attention_wait_event` index on `attention_wait_links (event_id)`.
The upgrade verifies the request primary key, all four references and
the exact index before recording the revision. New waits omit
`ready_event_id`, so a default could silently resolve a new wait.
A conflicting definition stops the upgrade. Rehearse any correction
on a disposable copy and rerun the schema check.

Before rollout, reopen a disposable upgraded ledger with the compatible
0018 build. Verify that validate-only and automatic startup preserve the
0019 receipt, existing request and event IDs, and unresolved waits. Both
builds reject damaged wait links on a stamped 0019 ledger. Keep the
pre-upgrade backup for older builds that cannot read this revision.

Revision `0018_attention_indexes` installs or adopts `attention_requests`
on SQLite and PostgreSQL. It adds missing legacy columns without filling
null request keys. The recipient index covers `(recipient, id)`. The unique
request index covers `(task_id, sender, request_key)`. Multiple null keys
for the same sender and task remain valid. A conflicting index definition
aborts the upgrade. Correct the conflict on a disposable copy before retrying.

Before deploying 0018, rehearse automatic startup, validate-only startup
and explicit upgrade on a disposable copy with the rollback build from
[#1261](https://github.com/skyzh/taskboard/pull/1261). Its target remains
`0017_tasknote_snapshots`. Confirm it recognizes and preserves the 0018
receipt, both indexes, nullable text request keys and existing requests.
Retain the pre-upgrade backup for older builds.

Revision `0017_tasknote_snapshots` installs the ticket note snapshot table
on SQLite and PostgreSQL. It adopts an existing table without rewriting
digests. The table requires a primary key on `task_id` referencing the
ledger’s `tasks(id)` and a non-null text `digest`. If the definition differs,
the upgrade stops. If a ledger already stamped 0017 loses the table,
startup stops to avoid replacing the saved digests with an empty table.
Validate-only installations must run the configured upgrade before startup.

Before deploying 0017, verify that the rollback build targeting 0016
preserves the 0017 receipt and saved digests on a disposable upgraded
copy through automatic startup, validate-only startup and explicit
upgrade. Older builds that reject the receipt require the pre-upgrade backup.

Revision `0016_core_indexes` installs or adopts three ordinary indexes on
SQLite and PostgreSQL, replacing their startup creation. It requires
`task_tags_by_tag (tag, task_id)`, `worker_runs_task (task_id, id)` and
`peer_asks_source (source_task_id, task_id)` on their respective tables.
An existing partial, unique or reordered definition stops the upgrade.
Validate-only installations must run the configured upgrade first.

Before deploying 0016, verify that the rollback build targeting 0015
preserves the 0016 receipt and data on a disposable upgraded copy under
automatic startup, validate-only startup and explicit upgrade. Earlier
builds without that compatibility check cannot reopen this receipt.

Revision `0015_goal_evidence` installs both Goal evidence indexes on
shared ledgers. It adopts matching indexes, creates missing ones and
stops on conflicting definitions. Validate-only installations must run
the configured upgrade first. No Review data or schedules are rewritten.

Before deploying `0015_goal_evidence`, test the rollback build on a
disposable upgraded ledger. It targets `0014_worker_start` and must preserve
the 0015 receipt during automatic startup, validate-only startup and explicit
upgrade. Confirm that a saved Goal Review still shows its original assessment.
Both databases require the occurrence key expression in `events_goal_occurrence`
and the descending normalized time and ID in `events_goal_assessment`, including
their exact log filters. A missing or changed index must stop startup before
bootstrap can recreate it.

Revision `0014_worker_start` installs the partial worker start index on
shared ledgers and adopts an existing matching definition. A conflicting
definition stops the upgrade. Validate-only installations must run the
configured upgrade first. Unversioned local ledgers still install the
index during bootstrap.

Before deploying `0014_worker_start`, test the rollback build against a
disposable upgraded ledger. It targets `0013_backfill_key` and must preserve
the 0014 receipt during automatic startup, validate-only startup and explicit
upgrade. Both databases require the existing partial worker-start index on
`events (task_id, id)` with the exact log and audit-action filter. A missing
or incompatible index must stop startup before bootstrap can recreate it.

Revision `0013_backfill_key` installs the historical Activity index on
shared ledgers or adopts its existing exact definition. Conflicting indexes
or duplicate historical keys stop the upgrade. Check the existing records
before retrying. Validate-only installations must run the configured upgrade
first. Unversioned local ledgers continue to install the index at bootstrap.

Before deploying `0013_backfill_key`, verify the rollback build on a
disposable upgraded ledger. It targets `0012_report_indexes` and must retain
the 0013 receipt during automatic startup, validate-only startup and explicit
upgrade. Retry an identical historical Activity request with its original key
and verify that it returns the same receipt. Both databases require a unique
index on `events (task_id, actor, backfill_key) WHERE backfill`. A missing or
incompatible index stops startup on an upgraded ledger.

Revision `0012_report_indexes` moves the existing Reports indexes from
startup into the migration transaction. It adopts matching definitions
and creates missing indexes. An incompatible definition stops the upgrade.
For validate-only installations, run the configured upgrade first.

Before deploying `0012_report_indexes`, rehearse rollback on a disposable
upgraded ledger. The compatible build targets `0011_events_task` and preserves
0012 under automatic startup, validate-only startup and explicit upgrade.
Check the same signed ticket in both modes. The rollback build requires
`events_presence_time` on `events (at)` on both databases. SQLite also requires
`events_task_report_outcome` on `events (task_id, id)` restricted to actions
`done` and `decide`. Restore a backup if the indexes do not match.

Revision `0011_events_task` installs the ticket history index on
`events (task_id, id)` or adopts its exact existing definition. A conflicting
definition stops the upgrade. SQLite links legacy Goal review receipts after
the index is available, in the same transaction. An interruption rolls back
both the migration and the new links. For validate-only startup, run the
configured upgrade first.

Before deploying `0011_events_task`, use a disposable upgraded ledger
to check the rollback build. It still targets `0010_review_recipient`.
Verify that both automatic and validate-only startup preserve the 0011
receipt and read the same signed ticket. The rollback build requires the
preceding schema and the exact nonunique `events_task` index on
`events (task_id, id)`. It rejects a missing index before startup can
recreate it. Keep the pre-upgrade backup for older builds.

Revision `0010_review_recipient` creates a partial index for finding
human review requests by recipient. The queue still checks the current
event and project permissions, so reassigned and resolved requests do
not reappear. The upgrade rejects conflicting definitions and leaves the
previous receipt in place.

Before deploying `0010_review_recipient`, verify that the rollback build
targets `0009_events_action` and can read a signed ticket on a disposable
upgraded ledger. Automatic and validate-only startup must preserve the
0010 receipt. The rollback build requires the preceding schema and the
nonunique `events_review_recipient` index on `events (waiting_on, task_id)`
with predicate `state = 'human_review'`. It does not install the index.
If the check fails, use the pre-upgrade backup with the earlier build.

Revision `0009_events_action` moves creation of `events_action` from service
startup to the migration. It adopts the existing nonunique index on
`events (action, id)` or creates it if absent. A conflicting definition
stops the upgrade. A missing index on a ledger already stamped 0009 also
fails validation.

Before deploying `0009_events_action`, rehearse rollback on a disposable
copy with the compatible build targeting `0008_relationship_kinds`. Check
that both automatic and validate-only startup preserve the recorded
`0009_events_action` revision and can read the same signed ticket. The
rollback build requires the existing nonunique `events_action` index on
`events (action, id)` and the preceding schema. If either is missing or
incompatible, restore the pre-upgrade backup before using an older build.

Migration checks the project and DRI key in `dri_postboards` together with
the composite foreign key and revision history in `dri_postboard_revisions`.
Fresh boards install both in one transaction. An upgrade can install a missing
pair on a verified pre-0005 layout. Revision 0005 spans the introduction of
postboards, so a missing pair there or later requires investigation. Stop if
either table alone is missing or the definitions differ. Verify the original
settings and revision history before proceeding. Creating empty replacements
can hide lost data.

The tables preserve the project opt-in and revision history during database
backup and SQLite-to-PostgreSQL snapshot import. The postboard tables do not
advance the core schema revision, so the previous release can still serve its
existing tickets from the same ledger. Use the current importer for a snapshot
that contains postboards.

Ticket-first recurrence uses the tables installed by
`0003_recurring_review_tickets`. A schema upgrade creates those tables if
needed. Adopting a specific schedule is a separate owner action. Existing
attached ticket IDs, schedule IDs, and run records carry forward.

1. On the restored copy, inventory active, paused and canceled ordinary
   schedules, including unbound schedules and schedules in other projects.
   Read `tasks recurring-show R-1` for each owner. The `adoption`
   preview gives the effective project, saved next UTC slot, last recorded
   slot, and open issued tickets visible to the owner. Review those values
   before choosing the next run. Adoption binds an unbound schedule to
   its effective project at the time you adopt it. Leave canceled schedules terminal and handle
   project-managed maintenance through its existing manager controls.
2. Settle issued tickets, pause the chosen ordinary schedule, then run
   `tasks recurring-adopt R-1`. Verify the receipt names one parked
   ticket and a repeated adopt returns the same attachment. Compare the
   original R link and earlier occurrences before resuming.
3. Resume at an explicit UTC slot after the last recorded slot. Check that
   the ticket is parked before the due time, returns to Ready once at the
   due time, and retains its identity and earlier links. Start it, complete
   the review, and verify **Last reviewed** and Activity. Replay the same
   tick and restart before the following slot to verify stable run history.
4. In the rehearsal, stop the scheduler and restore the pre-adoption backup
   to another disposable destination. Verify the prior release against
   that restore. Keep the post-adoption ledger if useful for reconciling
   activity after the backup. Bring the live mapping and next slot to the
   operator for review before converting any live schedule.

## Import completed recurring Reviews into an existing Goal

After the checked server initializes the ledger, run the operator command
on a restored copy with one explicit recurring definition and Goal from
the same project. Use the original `R-ID` and the exact existing Goal ID
from the signed Goal detail.

~~~sh
tasks --db /path/to/rehearsal.sqlite3 migrate-goals \
  --project T --recurring-review R-1 --goal G-1
~~~

For PostgreSQL, use `tasks --postgres migrate-goals` with the same flags
and a rehearsal database selected by `TASKS_POSTGRES_DSN`.

Review the dry run's source ticket, due slot, original issuance and
completion events, actor, result, and evidence. Reviews with missing or
ambiguous receipts appear in `exceptions`. Only the exact receipts in
`items` can be imported. Keep the digest with the reviewed dry run. To
apply it, repeat the same command with `--apply "$reviewed_digest"`.
Review a fresh dry run if the ledger changed. A conflicting saved mapping
or Goal run requires investigation before applying. Repeating a successful
apply returns `changed: false`.

Open the Goal's Review history while signed in. Compare the Goal ID and
the Goal ticket views using
`GET /api/v1/goals/<goal-id>/reviews` and
`GET /api/v1/tasks/<ticket>/goal/reviews` on the same board. Check that
the original event, actor, due time, completion time, and evidence appear
once among existing native Reviews. Compare the active schedules and ticket
Activity with the pre-import readback. Apply to the live ledger after a
successful rehearsal and the operator's reviewed approval.

## Apply the checked upgrade

1. Stop Taskboard and any background writers using that ledger. Keep the prior
   application build and a fresh verified backup for recovery.
2. Confirm the target release command points to the same database and schema
   as the service. Run `check`, then `upgrade`. Run `check` again and confirm
   the recorded and target revisions match.
3. Start the target release using the normal service command. Sign in and open
   an existing ticket to confirm the profile and saved data are available.

If a migration fails, inspect the reported error before starting the target
release. If the service fails after a successful migration, restore the backup
to a separate database, verify the prior release against that copy, then switch
the service to the verified restore.

After enabling reusable recurring work, stop the recurring scheduler before
rolling back. Restore and verify the pre-upgrade database with the old build
before restarting its scheduler.

A SQLite backup restored as SQLite keeps its recorded revision. A SQLite
snapshot import prepares the destination's PostgreSQL schema and copies records
in the same transaction. The original snapshot stays read-only and the
destination gets its own revision record. Run `taskboard-migrate --postgres check`
against the destination and confirm the recorded and target revisions match.

## Migrate a schema extension

Run the core upgrade first. Install the extension's trusted Alembic
directory, with one head and its own `env.py` and `versions/`. The environment
uses the Taskboard Alembic pattern. Read the supplied connection and
`version_table` from `context.config.attributes` and set
`transactional_ddl=True`. Keep the extension's table names distinct from
core and other extensions. Use a stable lowercase extension name of up to
32 letters, digits and underscores, starting with a letter.

Within a revision, construct `MigrationAdapter(op.get_bind())` from
`taskboard_server.migration_adapter`. Use `execute` for SQL with named
parameters and read rows from the SQLAlchemy result. Call `catalog()` for
schema inspection after a change. For a single SQLAlchemy `Insert`, use
`insert_id` with the generated ID column. Alembic and the migration runner
continue to manage the connection, transaction, lock and revision record.

```sh
taskboard-migrate --db /path/to/rehearsal.sqlite3 \
  --extension example --extension-scripts /path/to/example/migrations check
taskboard-migrate --db /path/to/rehearsal.sqlite3 \
  --extension example --extension-scripts /path/to/example/migrations upgrade
```

For PostgreSQL use `--postgres` and the restored copy's `TASKS_POSTGRES_DSN`.
The report shows the recorded and target extension revisions. Upgrade uses
the normal ledger lock and applies all missing revisions in one transaction.
It uses `taskboard_ext_example_rev` for the extension revision. A failed upgrade
rolls back extension data, schema and version together. Rerunning a completed
upgrade leaves the recorded revision and tables as they were.

On the rehearsal copy, restart the older core reader and check an existing
ticket. An additive extension can leave core readers compatible when the core
revision is unchanged. If an older extension reader cannot use the new
extension schema, restore the pre-upgrade backup to a separate ledger and
verify it before switching readers. A backup of the full ledger captures
extension tables and their revision records.

## Retire ticket-conditioned Park reminders (T-5560)

Normal writable service preparation on SQLite and PostgreSQL converts active
completion Parks in the existing transaction. No schema revision is needed.
Read-only checks and validate-only startup do not perform the conversion.
For validate-only installations, plan a separately approved writable preparation
before serving. Check the target revision before any explicit upgrade, which
may also install unrelated schema changes.

Before starting the standby, count current work tickets in Parked state with
a readiness source, excluding archived projects and events suppressed by
project restoration. Count independent timers and dates separately. The
standby can commit to a shared ledger before traffic switches.

After preparation, match each eligible event ID to exactly one Taskboard
Park with `replaced_readiness_event` in its context. Check that the new events
have no readiness registration and share one UTC timestamp. Each completion-only
reminder should be due 60 seconds later. A separately saved timer or date
keeps its original value. Verify unchanged owners, links, prior events,
dependencies and recurring schedules. Check the conversion events even if
the ordinary scheduler has since released a ticket to Ready. Conversion
itself never starts work. A second preparation should add zero conversions.

An aborted transaction leaves the original reminders in place. After commit,
routing back to the previous release keeps the readable timed Parks. Preserve
later writes. Recount any new completion Parks written by older versions
before returning to the new release. Do not restore a stale ledger over them.

### Global reporting lines

This data conversion is separate from schema preparation. Use the reviewed
server package. Before rollout, run
`python -m taskboard_server.reporting check --db LEDGER` on a disposable
copy. For PostgreSQL replace `--db LEDGER` with `--postgres` using the
configured TASKS_POSTGRES_DSN. The check reads every legacy setting,
including archived and restricted projects. Resolve conflicting nonempty
managers, missing principals or invalid kinds before proceeding.

For the “Reports to” rollout, first serve the compatible release and
verify its actual serving revision before merging a distinct compatible
successor. While project maps exist, the compatible version reads them
together, rejects conflicting assignments, and pauses only manager edits.
The old fallback still uses the project maps. A rollback at this point
requires no data change. Keep the board and delivery running.

After both releases have served, verify the active and recorded fallback
versions support both formats and that old reporting writers have drained.
Check the current assignments again. With operator approval and a verified
backup, run the same command with `apply`. The board writer transaction
reads and validates all maps again, stores the originals for rollback,
combines matching assignments, skips nulls and replaces the project maps
with one global map. This enables edits. A conflict aborts the transaction.
Run `check` again and verify assignments, scoped reads, administrator edit
access and normal delivery. Keep both releases compatible.

To roll back between compatible releases, leave the data in place.
Before reverting to a project-only release, run `rollback` and verify
the restored settings on the compatible release first. The transaction
refuses mixed versions and changes to the global assignments. Reconcile
any changes with the owner. Never restore the whole ledger over other work.
