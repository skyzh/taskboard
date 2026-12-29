# Taskboard backend coverage

The portable job runs the SQLite integration suite and browser component tests. The required storage job runs the [signed storage replay](../../tools/ci/test_notification_preferences.py) and [deployment-mode replay](../../tools/ci/postgres_deployment.py) on disposable PostgreSQL 16 schemas. Browser API assertions exercise signed server endpoints. The mounted browser replays also use real Chromium and a fixture identity provider. Operator rollout and live account acceptance have their own evidence.

The two signed replay jobs alternate cases in unittest discovery order. Both must pass. Local discovery without `TASKBOARD_SIGNED_SHARD` runs the full suite.

The backend matrix collects the same test IDs for each engine. Separate the
[SQLite compatibility fixtures](STORAGE-BOUNDARY.md#verification) from
PostgreSQL workflow coverage when reading the job summary. Neither test
counts nor the two-host restart check measure loaded page p99 or establish
delivery of an external message after a connection loss.

| Workflow | SQLite coverage | PostgreSQL coverage and limits |
| --- | --- | --- |
| Signed work | CLI start, linked wait, resume and Done with browser API readback. Project access, move and aliases, and exact checklist transitions. | Same signed CLI lifecycle and browser API readback. Storage replays project moves, alias import and exact checklist waits. |
| Inbox and dependencies | Signed mixed Inbox, deferral, exact lookups and watched acknowledgments. Same-session Ring 1 revocation, original-recipient Decision receipts, wait-cycle rejection and project-owner escalation. | Replays the same signed Inbox, revocation and exact Decision receipt fixtures, plus preferences, watch upgrades and retry receipts. Required wait-cycle and Done verifier replays are tracked on [T-2526](https://skyzh-raspi-ts.chi-net.skyzh.xyz/tasks/#task-2526). |
| Schedules and coordination | Project recurring work, exact deferrals, reusable reviews, goals, rollout checks and resource claims. | Signed project ticks, ticket recurrence, reusable review upgrades, role visibility and resource claims. The operator tick releases an exact deferral and issues recurring Ready through its configured connection. The one-shot carrier replay verifies acceptance, retry and a separate signed Start. |
| Stats and agent activity | Signed runtime observation writes and project/All projects reads. Tests cover duplicate observations, visibility, upgrades, disabled enrollment and seven-day expiry. | Same signed runtime contract on fixed-server Raft boards, including schema upgrades and expiry after enrollment is removed. Snapshot import keeps collected runtime evidence on the source and resumes prospectively on PostgreSQL. The storage job also replays recent agent activity, presence, and signed request usage. |
| Knowledge, access and project settings | Signed Knowledge, Ring 1, project grants, postboards and configuration readback. | Storage replays Knowledge sweeps, Ring 1, grant and configuration migrations, postboards and retained ticket fields. |
| Authentication and browser | Signed Raft action and browser API fixtures. OpenID Connect tests with explicit membership. SQLite release fixture runs retained browser assets. | Required OIDC replay covers explicit verified-subject membership, stable identity, revocation, restart, expiry, logout and return to a named project in a mounted Chromium session. The PostgreSQL Raft replay uses a separate fixed-server fixture. |
| Agent clients and upgrades | Signed Raft CLI workflows. The SQLite release fixture verifies retained client pairings and its rollback path. | The candidate server reopens the event revision’s first-parent PostgreSQL schema. It preserves the principal, ticket and Activity, and the signed first-parent browser loads its own asset bytes against it. The signed first-parent CLI checks project and queue scope plus start, wait, resume and Done. |
| Database interruption | SQLite service readiness and mounted rollback use local ledger fixtures. | The documented Waitress command starts with a populated PostgreSQL service unavailable and stays live through another full database restart. The required job checks structured signed 503s, retained ticket and Activity, and one signed write after recovery in the same process. Two scheduler hosts also exercise loss of ownership during the outage, committed ticks from one owner after restart and takeover after that owner stops. A second restart transfers scheduling from the direct service to a planned host and checks that only the new owner commits. This case stubs external delivery. |
| Attachments | Signed upload, retry, download, delete and private-access recheck using filesystem storage. | Required replay covers PostgreSQL `bytea` upload, exact bytes and deletion. The SQLite snapshot import case keeps filesystem backing, attachment IDs, signed download and public Knowledge links. Converting the files to `bytea` is a separate operation. |
| Versioned storage and rollback | Fresh initialization, additive upgrades, historical data and the retained release check. | Fresh initialization, version-one reopen, additive profile rollback, and SQLite snapshot import. Operators run [the database upgrade procedure](operators/DATABASE-MIGRATIONS.md) before a live upgrade. |
| Optional operators and delivery | The Pi launcher, local-file watcher, Marketplace ledgers and SQLite backup/rollback use SQLite. Signed project work and sender fixtures test cue selection and acceptance. | Shared serving supports polling, revision sockets, GitHub reads and timing samples. Tests also cover read-only snapshots and Marketplace schema isolation. The Pi launcher, local-file watcher and SQLite backup scripts remain specific to SQLite. The one-shot Ready operator and the signed HTTP runtime reporter support PostgreSQL. Managed sender tests cover enrollment, restart, opt-out and refusing a changed board. Jobs use the same scheduler and directory snapshot logic. Cross-machine recovery of pending receipts still needs an integrated replay. |

Use the [shared board configuration](SHARED-BOARD.md#use-a-postgresql-ledger) to select the engine and [runtime enrollment](READY-CHECKPOINT.md#runtime-timeline-enrollment) to enable the reporter. The storage job keeps its existing required check name so protected release policies continue to recognize it.

OpenID Connect signs in humans through the browser. The PostgreSQL operator CLI can admit and revoke OIDC members. The mounted OIDC test verifies that the Raft action and personal-agent endpoints are unavailable in this mode. The signed Raft CLI uses the fixed-server Raft fixture. The PostgreSQL upgrade replay uses the event revision’s first parent as the retained client and server, with the candidate’s locked Python environment. Live operator acceptance and the SQLite-specific Pi rollback procedure have separate checks.


## Reading the upgrade and ownership checks

The [signed PostgreSQL suite](../../tools/ci/test_notification_preferences.py)
runs separately from the backend counts. It checks populated upgrades,
preservation of checklist state and worker review links after an interrupted
upgrade, rejection of missing history, and watch index repair. It also closes
each job lock session in turn with a working pool and checks that the group
refuses a new lease. A separate check verifies rollback, deadline reset and
drain on the same PostgreSQL connection.

[Job host tests](../../packages/server/tests/test_job_host.py) use the selected
ledger for placement, board binding, startup and takeover. The checkout race
uses a simulated loss. The [restart job](../../tools/ci/postgres_server_restart.py)
observes committed scheduler work across real database interruptions.

SQLite file identity, journal mode, legacy file adoption, retained portal
policy and refusal of damaged import sources are local checks. In particular,
an import that correctly stops before opening PostgreSQL provides no evidence
of a destination write. The optional [offline dump fixture](../../tools/release/offline_dump_fixture.py)
uses a private Unix socket and PostgreSQL client tools. It checks empty schema
refusal, file permissions, overwrite refusal and ticket data extracted from
the archive. It does not perform a full restore.
