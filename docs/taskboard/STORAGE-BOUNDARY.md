# Taskboard ledger portability

Keep SQLite for local boards and PostgreSQL for shared installations. A feature
should ask for the same operation on either ledger. Use common SQL first. Put
driver calls, dialect SQL and measured query plan choices in tasks_storage.py.
Keep trigger definitions in taskboard_server/storage_schema.py. Permissions,
visibility, policy and the decision to commit stay with the caller.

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
| Deployment capabilities | Local preview copies a SQLite file. Marketplace tenant files, local read-only mode, revision sockets and GitHub reader placement retain their existing startup restrictions. tasks_attachments has a separately configured PostgreSQL byte store and filesystem storage. These are installation choices, outside the shared ticket workflow. |
| Private state | Raft auth, sessions, login, GitHub auth, notification logs, worker claims, wake and merge signals and sender journals use local files or SQLite side databases. They do not select the board ledger. |
| CLI and client | CLI arguments select installation modes. goal_wake reads private local state. The shared client handles transport errors including uncertain writes. Remote actions use the same API for both ledgers. |
| Scheduled work | The job host opens a fixed board through storage. SQLite candidates lock beside the ledger. PostgreSQL candidates share one private plan path for the lock. Both verify the checklist key and run the existing writer transaction. |
| Remaining operator dependencies | Managed Ready delivery and Stats open the SQLite board separately from their journals. Release backup, activation, reporting hold, fallback selection and deployment trials still rely on SQLite file identity or copies. The GitHub wait watcher takes an existing board connection. |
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
outside storage and migration code. It cannot prove equivalent behavior.
Use the signed workflow, upgrade, PostgreSQL backend and mounted restart CI
jobs to check fresh and populated ledgers, allowed and denied writes, resource
contention, interrupted upgrades, retry and public read behavior. Compare the
same filters, ordering and persisted values. Keep local plan checks separate.
