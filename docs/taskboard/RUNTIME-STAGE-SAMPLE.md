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
