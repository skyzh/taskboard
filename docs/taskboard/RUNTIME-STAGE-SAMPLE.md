# Bounded runtime-report timing sample

The probe measures the existing signed runtime report at the Flask application boundary. Its terminal record contains aggregate counts for one exact serving release and slot. Use it to narrow a diagnosis based on new traffic. The historical whole-request timing cannot recover those stage durations.

## Approved preparation and later activation

T-3563 authorizes disposable preparation. A live sample needs a new signed activation decision after ordinary artifact review and after the existing attended Pi work settles. The operator proposal should pin the reviewed commit and manifest digest, the selected slot and its actual port and unit, the unchanged standby, the exclusive time window, and the stock recovery action. Mount the reviewed artifact with the probe disabled and verify the serving and standby pins before proposing activation.

The probe is disabled when the serving environment omits `TASKS_RUNTIME_STAGE_SAMPLE`. For an approved sample, Lens can supply the following JSON through a unit-local serving override. The fields show a fictional selection and window.

```json
{
  "release": "0123456789012345678901234567890123456789",
  "slot": "A",
  "port": 4397,
  "expires_at": "2030-01-01T12:15:00Z",
  "claim_directory": "/run/user/1000/taskboard-runtime-stage-unique-sample"
}
```

Use the approved unit’s observed slot and port. Create the new empty directory with mode `0700` owned by that unit’s serving user. Keep it on a private path shared across process restarts and outside any service-private temporary tree. Apply the override only to the selected unit, using the operator’s approved reload procedure. Start the existing single-worker, threaded revision-socket server on its pinned release during the approved window. The worker can arm only when the pinned commit matches its verified manifest metadata, the listening port matches, and the expiry falls within the next 15 minutes. The worker claims the directory once using `runtime-stage-sample.claim`. Preserve that file until the sampled worker has stopped and the override has been removed.

Check the normal authenticated readiness and ledger probes, current selector, both release pins, and the one-use claim. Let the normal enrolled reporters supply traffic. The probe includes accepted 200 responses to the fixed POST. A successful idempotent retry uses one place in the budget. Reporters retain their ordinary result and timing contract. No enrollment or selector change is needed to collect the sample.

## Stop, read back, and restore

The worker stops collecting when 120 successful reports have completed or when either its UTC expiry or its elapsed deadline passes. Responses that finish across the cutoff are excluded. The timer emits one aggregate on a quiet window. A gracefully interrupted worker emits an incomplete aggregate. If the worker dies before emitting, record missing evidence and leave the one-use claim in place. A replacement worker cannot resume the collection.

Read only the fixed `TASKBOARD_RUNTIME_STAGE_SAMPLE` aggregate from the selected unit. Verify its release, slot, termination reason, total, and bucket sums. A result needs at least 30 accepted observations and one whole-app duration of at least 500 ms before it can support an attribution review. A short, quiet, interrupted, duplicate, or missing terminal result is inconclusive. Also compare how many slow cases share a stage and how much remains unattributed before drawing a conclusion.

Remove the unit-local override, restore the same slot to stock mode, and verify readiness, the service’s effective configuration, both release pins, the selected port, and the original sender health. Once the sampled process is gone and the override is absent, remove its private claim directory. Retain the aggregate and the signed operator readback under the existing retention scope.

## Aggregate fields

The record contains exclusive application and stage buckets with upper bounds 500, 1,000, 2,000 and 5,000 milliseconds, followed by an open-ended bucket. Every stage has one bucket count per accepted observation. `usage_measured` counts observations that reached eligible response accounting. For skipped accounting, the usage duration is zero.

The request timing covers Raft identity and profile handling, SQLite writer acquisition, the transaction body, commit, and the response usage transaction where eligible. Unattributed time includes the remaining in-app work, such as routing, validation and response construction. The largest measured component is counted for each slow observation, including unattributed time. The existing slow-request marker remains compatible. The aggregate includes no payload, actor, enrollment, run, request, or ticket identifiers.

## Public Reports Summary window

Leave `TASKS_REPORT_STAGE_SAMPLE` unset by default. This change does not authorize activation. After separate approval, the operator can use the JSON shape above with a fresh private directory (mode 0700, serving user), the exact reviewed release, and a UTC expiry within 15 minutes of worker startup. Verify the artifact digest, match the slot label to the unit and listening port, and confirm a healthy unarmed fallback. Use one fixed-server SQLite revision-socket worker during an ordinary rotation. Never combine with the runtime sample or installer witness. Do not restart a serving worker just to sample or generate traffic.

Only anonymous public GETs to `/api/v1/reports` returning 200 with `summary=true`, `view=active` and exactly one of `project=T` or `scope=all` count. Omit `limit` or use exactly `limit=10`. Other parameters, duplicates, and requests with an already open database are excluded. The cap is 30 per scope (T and All). A full scope stops recording while the other fills. Expect one `TASKBOARD_REPORT_STAGE_SAMPLE` line at both caps, expiry, invalid timing or worker exit. Verify release, slot and stop reason. Treat missing, duplicate, interrupted or invalid results as inconclusive. Check each scope's completeness separately. A full scope with no requests over 100 ms cannot attribute the slow tail.

For a separately authorized diagnostic comparison, use one direct, uncached connection to the pinned worker. Alternate T and All for 30 pairs. Require both checks below before interpreting stage timings.

- Each admitted response carries one `Taskboard-Sample-Ordinal` header with the next decimal number from 1 through 60 and `Cache-Control: no-store`. Reject missing, duplicate or out-of-order numbers. Another reader can consume a position even if the worker finishes with exactly 60 attempts. Keep only the next expected number.
- Require a single matching terminal with `observation_limit` and complete SQL coverage in both scopes. The worker counts qualifying starts before the scope cap, saturating at 61. This includes failed and unfinished requests. At both caps, any extra attempt produces `extra_attempts`, marks both scopes incomplete and suppresses both percentiles. A clean client sequence alone cannot detect these attempts.

Signed, noncanonical and unarmed responses receive no sample header. The checks cover only the armed worker from qualification through terminal. They do not establish an external cutoff or replace a separate client latency acceptance run. Retain only aggregates.

The request clock starts before authentication. The SQLite clock attaches before the first compatible answer read and spans all render attempts. Check that both `count` and `sql_count` equal 30 in each scope. Only a terminal `observation_limit` with all four counts at 30 includes `p95_ns`. Each value is the 29th smallest of 30 per-request totals for that metric. Different metrics can select different requests.

- `open` measures SQLite connection creation. `execute` includes the first step and connection setup SQL. `fetch` includes row conversion and iteration. These wall times can include waits.
- `cursor` sums execute and fetch per request. `database` adds open. These clocks overlap the render stages and exclude implicit transaction exit and connection close.
- `app` ends in the response hook before transmission. Measure first byte and complete response separately at the client.

Each histogram uses inclusive upper bounds in milliseconds and a final overflow bucket. Its counts and the leader counts should each total the scope count. Compare the leaders over 100 ms with the whole-app overflow above that boundary. Calls and nanosecond sums include repeated renders and every project in a GET. Owner totals include the embedded cutoff. Activity adds last activity and recent outcomes once, including their batch paths. Residual is app duration less owner, ranking and activity on each request. It includes authorization, setup, hydration, merging and serialization through the response hook. It excludes network time. Never subtract percentiles or infer a cause from residual alone.

On health or tick failure, release drift or timing errors, abort and restore the healthy unarmed slot. Remove the override at the end of the window, preserve the spent claim across restarts and verify public and slot health, the next ordinary tick and no further collection. Share only aggregate evidence.

### Review before an incoming worker starts

These options are for an attended operation with separate approval. Leave both off in scheduled deployments. Use the reviewed release tooling and a candidate containing the Reports launcher and worker pin check. Keep the ordinary timer and shared environment unchanged. Skip the sample if another rotation wins, either unit has a conflicting witness, or the approved window cannot accommodate the checks.

1. With the existing private operator configuration, use `deploy_hosted.py --newest-checked-main --stage-report`. Only a `staged` result supplies a review candidate. It builds the checked protected tip and returns the build commit, candidate SHA-256 and active base digest without transferring or launching the artifact. Review the saved build under `hosted-deployments/reports-<commit>.json` and independently verify `artifacts/<candidate>/SHA256SUMS` and the files it names. Staging holds no reservation.
2. Obtain a separate signed decision for the exact commit, tree, sole parent, both manifest digests, current healthy unarmed fallback, inactive unit and port, and UTC deadline. The operator transcribes that decision into a private, operator-owned JSON file. The file references the decision by number. The launcher does not query the board. Use exactly `decision_event` (positive integer), `commit`, `tree`, `parent` (full Git IDs), `candidate`, `base` (full incoming and fallback SHA-256), `slot` (A or B), `unit` (taskboard-slot-a.service or taskboard-slot-b.service), `port` (configured integer) and `expires_at` (UTC YYYY-MM-DDTHH:MM:SSZ, within 15 minutes). Preparation time consumes the window.
3. Only for that approved incoming launch, use `deploy_hosted.py --newest-checked-main --report-launch-grant PATH` with the same configuration. This reuses the staged bytes, runs compatibility and fixture checks, and rechecks the protected tip, Git ancestry, manifests, slot and fallback under the release lock. The controller rechecks the pinned, healthy, unarmed fallback before granting the claim and again after incoming readiness. On `report_fallback_unavailable`, the selector stays on the original slot. Recover that slot and verify the candidate stopped before proceeding. Keep any spent claim. The initial systemd invocation must claim its private directory and the worker must arm before selection. The launcher reads the incoming pin because active metadata still describes the fallback. A restart sees a retired socket and receives no override. Preserve the spent `report-launch-<decision_event>` directory.
4. Verify the selected and fallback revisions, health and next tick. Follow the stop and rollback conditions above. Treat any interruption, changed invocation or missing terminal aggregate as inconclusive. Never retry with the same grant. Only natural traffic counts, up to 30 reads per scope or the approved deadline.

### Offline deadline draft

Keep Reports sampling disabled. This draft requires the same reviewed Reports
shim on the operator and in the staged manifest. The initial shim starts a separate
monitor before becoming the Gunicorn master. At post-worker initialization,
only Gunicorn's first worker opens a Linux process descriptor for itself.
It passes that descriptor over the inherited socket and must receive the
monitor's acknowledgment before consuming the one-use sample marker. A
replacement under the same master skips sampling even if the first worker
exited before arming. An unavailable binding leaves the
launch grant spent. A restart after the broker retires remains unarmed.

The worker reserves the last second for terminal logging. The monitor requests
termination 250 ms before the approved expiry even if readiness, logging or
recovery stalls. A worker exit retires its process descriptor. No timer applies
to a replacement. This does not bound recovery or protect against a suspended
unit, a killed monitor or a host stall. An early terminal record does not
cancel the process deadline. Operators must separately verify unarmed service,
fallback health, journal reconciliation and the next ordinary deployment.

Before considering activation, independently exercise native Linux process
descriptors and the actual service manager in an authorized disposable
environment. The portable test adapter substitutes a pipe and a signal marker
and cannot establish those properties. No unit or timer installation is part
of this draft.

#### Reproduce the native worker check

In a disposable Linux checkout with the locked websocket dependencies
(Gunicorn 26.2 and Flask-Sock), run from the repository root:

```sh
uv run --no-sync python -B tools/release/check_report_deadline.py
```

The preflight verifies the socket peer with `SO_PEERCRED`, opens a descriptor
for the current process, transfers it with `send_fds` and `recv_fds`, and
uses signal zero on the received descriptor. A failed preflight stops the run.
These APIs also select the native branches in both the launcher and broker
fixtures. The portable pipe, expiry marker and simulated peer are absent.
Only the cancellation case asks the master to terminate the stopped worker
before cleanup. Running the unittest modules directly on macOS exercises
the portable substitutes and does not qualify as a Linux check.

Read the printed milliseconds relative to expiry. In the stalled cases,
`exit` measures when the master reaped its first worker. It must be negative.
The same master starts an unarmed replacement. The `fallback`, `journal`
and `ordinary` marks use fixture slots, health probes and journal operations.
They can occur after expiry. This check cannot establish real service-manager
supervision, slot recovery time or production availability.
