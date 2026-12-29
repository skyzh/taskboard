# Taskboard ledger portability

Keep SQLite for local boards and PostgreSQL for shared installations. A feature
should ask for the same operation on either ledger. Use common SQL first. Put
driver calls, dialect SQL and measured query plan choices in tasks_storage.py.
Keep trigger definitions in taskboard_server/storage_schema.py. Permissions,
visibility, policy and the decision to commit stay with the caller.

## Ready operators

Existing `--db` enrollments use the resolved SQLite path as before. For a new
standalone PostgreSQL enrollment use `--postgres-plan` with an operator-owned
private file containing only `{"ledger":"postgres","server":"<Raft server UUID>"}`.
Supply the connection through `TASKS_POSTGRES_DSN`. The operator checks the
fixed server and binds the local journal to the resolved plan path, cluster
identifier, database OID and board_settings table OID. It stops if it cannot
read `pg_control_system()` or the binding changes. Logical restores can change
OIDs and require fresh enrollment. Physical copies can preserve these identifiers.
Keep the original journal and its lock private. Never repoint a running sender.
For shared service, Stats and scheduler setup see [Job placement](JOB-PLACEMENT.md).

## Inventory of differences

| Area | What differs and where |
| --- | --- |
| Connections and writes | tasks_storage adapts placeholders, rows, identities, transactions, writer serialization, row locks, writer deadlines, constraint diagnostics and column probes. postgres_runtime manages pooled leases and reconnection. tasks_service maps connection failures and uncertain write outcomes to the existing API errors. Never replay an uncertain write as a known failure. |
| Goals and delivery | Cadence and review receipts share the ownership lookup. SQLite uses the events_task index for these two inventories. Other ownership reads retain the generic source. Storage supplies binary ordering for outcomes and checks foreign keys for the delivery upgrade. |
| Search and Reports | tasks_queries asks storage for JSON membership, day boundaries, acknowledgment matching, text operators and prepared reads. Streaming and scalar callbacks use different plans. Storage selects batching for activity and combined outcomes and the narrow rollup plan. Preserve the same filtering, paging and visibility for every plan. |
| Projects and resources | Shared code requests invariant triggers. SQLite uses trigger bodies and PostgreSQL uses trigger functions. Storage supplies row locking and constraint identity. Project membership and resource ownership rules stay in the features. |
| Personal instructions | The caller authorizes the owner and holds the writer lock. Storage upserts locally and uses COPY on PostgreSQL to keep instruction text out of logged parameters. Empty instructions remove the row. |
| Startup and existing ledgers | tasks_core, tasks_service and taskboard_server entry points select configuration and initialize connections. migrate and startup_schema handle revisions and verification. Keep the existing receipt upgrade order for each engine. tasks_storage_import is the offline importer. Coordinate startup DDL changes with T-4823. |
| Operators and workers | reporting and demo_review open the configured ledger through storage. runtime_directory uses the local path when available and bounds writer waits. extension_tick and ready_wake_operator select the configured connection at startup. summary_sql, runtime_stage_sample and report tracing are engine-specific instrumentation. |
| Deployment capabilities | Local preview uses a private SQLite copy or an exported PostgreSQL snapshot. Marketplace uses tenant files or isolated schemas. Both support the same revision and GitHub reader options on fixed boards. tasks_attachments has a separately configured PostgreSQL byte store and filesystem storage. These are installation choices, outside the shared ticket workflow. |
| Private state | Login sessions stay outside the board. Operators can retain private files or import them into a dedicated private database. Credentials, provider settings, scan assignments and local CLI create actions remain private. |
| CLI and client | Owner binding, assignee import and source events use shared transactions. A signed Ready host uses the board Goal wake store. Legacy watcher files require explicit offline import. Remote actions use the same API on both engines. |
| Scheduled work | SQLite hosts lock beside the ledger. PostgreSQL locks belong to dedicated sessions keyed by board table and job, independent of the plan path. A lost session requires a fresh election. The job host checks the board binding and application revision before work. |
| Remaining operator dependencies | Revision 0029 stores scan claims, GitHub request budgets, Ready and merge outboxes, Goal wake state and sender journals on the board. Stop old workers and [import existing state](operators/DATABASE-MIGRATIONS.md#move-worker-state-to-shared-storage) before switching. Keep legacy files offline after cutover. |
| Tools and tests | Release, demo and import tools provision a specific environment or check compatibility. The backend matrix selects fixtures. SQLite trace, file, lock and upgrade probes and PostgreSQL pool, restart and import tests exercise engine-specific mechanisms. Run shared behavior tests on both. |

Applied migrations retain their original dialect and introspection checks.
These include 0008, 0012, 0014, 0015, 0017–0019 and 0022 and the modules for
ask rechecks, checklist, decision reminders, merge queue, milestones,
notification preferences, project maintenance, rollout storage, settings,
task tags and worker runs. Do not edit history to remove a dialect mention.

Comments about join order, parameter budgets or older ledgers in delivery
latency, knowledge relationships, maintenance reports, recurring tasks,
wake subscriptions and watches do not dispatch by engine. The same applies
to planning notes in runtime observations and workflow settings.

## Verification

Run the storage boundary test with the portable Python suite. It scans the
server, CLI and client for concrete driver checks and selected dialect SQL
outside storage and migration code. It also limits direct SQLite opens and
file-only CLI flags in release tools. This check cannot prove equivalent behavior.

Release checks use the owning runtime or an offline board under exclusion.
SQLite uses file identity and a process lock. PostgreSQL uses cluster, database
and board identifiers. File-pinned retained startup and legacy SQLite restore
checks still require their original files. Verify supervision, private state
and backup coverage separately before enabling a new deployment.

An equal test inventory counts test IDs, not database operations. Inspect
the SQLite-open list in the PostgreSQL job summary. For example,
`test_priority_reads_legacy_db_and_keeps_ready_age_and_state` builds an old
SQLite file to check compatibility. Count it as a SQLite upgrade fixture
even when the PostgreSQL runner invokes it. A case may also use both engines.
Confirm the actual ledger in signed workflows and restart tests. Measure
loaded p99 separately from functional CI.

Use the signed workflow, upgrade, PostgreSQL backend and mounted restart CI
jobs to check fresh and populated ledgers, allowed and denied writes, resource
contention, interrupted upgrades, retry and public read behavior. Compare the
same filters, ordering and persisted values. Keep local plan checks separate.
