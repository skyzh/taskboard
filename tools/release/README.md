# Continuous checks and release queue

## Development server recovery

Only on the development server, set `slots.development_fix_forward` to JSON
`true` in the private two-slot operator configuration. Before enabling any
timer, verify that both the installed operator and the checked update contain
this policy. Keep the timer stopped during installation and reconciliation.
Other environments retain their existing recovery procedure. The rollback
and explicit fallback procedures below do not apply to this server.

Keep the checks, backups, ledger compatibility and admission controls.
Reject a failed candidate before changing the port selector. Once selected,
keep that slot serving. A `fix_forward` receipt identifies the selected
digest and a failed check, without declaring success. Inspect the failed
check, selector, release pin, process, current link and mounted health.
Isolate unsafe writes at the affected writer while keeping reads available.
Preserve committed data, backup, worker state, journals and any consumed
one-use grant. Never rearm a grant or restore the previous application.

For an interruption, recover the original job with the same settings.
Reconcile a partial operator or unit installation under the release lock
before the next update. Keep unverified installation journals for inspection.
Use a new checked main revision based on the selected release for the fix.
Verify its manifest, both pointers, mounted health, writes and worker status
before reporting recovery. A failed check alone grants no rollout authority.

## Local checks

The local CI runner checks immutable Git revisions. It archives tracked source to a scratch directory, installs the checkout's locked web dependencies from cache, and runs the Python and Node checks. The Python suite starts after the web build because some service tests mount the built app. The artifact includes tracked source and freshly built assets. The runner saves receipts and logs outside Git.

The archived `web/package.json` pins pnpm and `web/pnpm-lock.yaml` locks the dependency tree. The runner executes that exact pnpm package with the npm bundled with Node, and installs with `--frozen-lockfile`. For an archived npm release, the runner uses its `web/package-lock.json` with `npm ci`. The candidate and predecessor select their tools independently.

Before the first offline pnpm build, warm the exact launcher package in the bundled npm cache and the application dependencies in the pnpm store. From the reviewed source, use the same Node runtime and build user as the offline runner.

```sh
python3 -B tools/release/web_dependencies.py web install
python3 -B tools/release/web_dependencies.py "$clean_checkout/web" install --offline
```

Use a separate clean copy of the same revision for `clean_checkout`. The second command verifies both caches. Offline builds fail when either cache is missing an input. Keep the npm dependency cache available for rebuilding predecessors that use it.

Use the Python environment already installed for Taskboard. From the repository, set an absolute private state directory and run:

```sh
python -B tools/release/ci_watch.py --repo . --state "$ci_state" --interval 15
```

For a one-shot check, omit `--interval` and pass `--ref` with the exact reviewed commit or local branch. Use one state directory for a continuous runner and its admitted jobs. If a previous passing commit is an ancestor and only web files changed, CI rebuilds and tests the web app and records the backend check it inherited. A failed result stays attached to the commit. Use a fresh state directory to repeat the same check after an environment failure.

To preview compatible changes together, add `--sibling <ref>` for each independently reviewed change. CI reports conflicts from a scratch Git checkout. The owner records and independently reviews the final integrated commit before submitting it as a release.

## Summarize slow requests

From the repository, pass private app logs on standard input and select a UTC window by completion time. The start is inclusive and the end is exclusive.

```sh
python3 -B tools/summarize_slow_requests.py \
  --from 2026-11-29T00:00:00Z --to 2026-11-30T00:00:00Z < "$private_app_log"
```

The JSON groups valid slow records by route, method, status class, and serving commit when recorded. Each group gives its count and maximum app-processing time in milliseconds. The summary counts malformed markers across the supplied input, including records without a valid UTC completion timestamp. `no_coverage` means no valid recorder records matched the selection. Omit both bounds to summarize all valid records on standard input.

The private recorder keeps the fixed Flask template. Only allowlisted templates appear as names in the summary. Other route labels appear as `route-sha256:<hex>`. To correlate an ID, take the exact decoded `route` string from a candidate record in the authorized source and compute its SHA-256 without a trailing newline, using `printf '%s' "$route_template" | sha256sum` on Linux.

## Admit a reviewed build

The release queue uses canonical Taskboard Activity events. The source ticket owner logs a submission in the configured queue ticket, which defaults to T-78. The independent reviewer logs the matching verdict on the source ticket. Keep short human-readable Activity text and put the JSON in the details.

| Event | Required details |
| --- | --- |
| Submission | `schema: taskboard-release/v1`, `ticket`, full Git `commit`, app manifest `candidate`, active manifest `base` |
| Review | `schema: taskboard-review/v1`, `outcome: pass`, and the same `commit`, `candidate` and `base` |

Both events can pin an exact `portal` manifest for the coordinated app and portal lane. The submission can mark an approved urgent build with `urgent: true`. The operator supplies the independent reviewer allowlist and the two event IDs returned by Taskboard. Admission checks the authenticated owners and events, passing CI receipt, artifact and current base. It writes one private queue entry.

For each new release, the owner adds a `changelog` to the submission, and the reviewer records the same object in their independent approval. Choose the full Git range from the currently deployed commit to the submitted commit. Write a short, single-line summary for each change, with its Taskboard ticket, full merged commit and exact Activity ID from the typed `taskboard-merge/v1` `merged` receipt on that ticket. This is a fictional entry for release 2.

```json
{
  "base_commit": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "head_commit": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "entries": [{
    "ticket": "T-169",
    "summary": "Keep your place when filters change.",
    "merge_commit": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    "merge_receipt_id": 102
  }]
}
```

Pass `--repo` for changelog admission so Git can confirm each merged commit belongs to the selected range. The passing CI receipt `<state>/commits/<base_commit>.json` must name the active manifest digest. If CI ran elsewhere, transfer that exact trusted receipt through the existing CI handoff. Admission verifies each Activity event against the ticket's recorded merge and compares the notes with the independent review. List each merged commit once per ticket. Older submissions and receipts can omit the object. Releases from before typed merge receipts display their recorded number and tickets.

```sh
python -B tools/release/admit_review.py --state "$ci_state" --queue "$release_queue" \
  --active-manifest "$current/SHA256SUMS" --commit "$checked_commit" \
  --submission-event "$submission_event" --review-event "$review_event" \
  --reviewer "$approved_reviewer" --repo . --ref "$checked_commit" \
  --compatibility-policy "$compatibility_policy"
```

With `--repo` the adapter runs missing checks for the exact selected local ref before admission. The operator can also receive the approved CI artifact and matching private receipt through the existing handoff, then omit `--repo`.

## Check release compatibility

Use the [release compatibility policy](../../docs/taskboard/RELEASE-COMPATIBILITY.md) with the admission command. The gate verifies the exact supported clients against the candidate server, the candidate against the active predecessor, and the predecessor's browser build against the candidate server. The compatibility-enabled launcher checks the matrix before creating the queue entry and stores its receipt with the private entry.

The policy provides `legacy_client` and `first_real_client`, each with an absolute `artifact` path and `manifest` SHA-256. Set `before_first_real` to true during preparation before that release has a designated client. Supply a local `playwright_module` path for predecessors with browser assets. The check uses Python with the test dependencies, OpenSSL, Node, and the installed Playwright Chromium runtime. When the predecessor has no packaged browser, record the approved `browser_omission_reason`. If a new CLI command should fail on the predecessor, set `unavailable_action` with an `action` name and a `command` argument array.

Run the same gate for a manual release and save its output in the private release evidence directory.

```sh
python -B tools/release/release_compatibility.py --artifact "$release_dir" \
  --candidate "$release_sha" --predecessor "$current" --base "$active_sha" \
  --policy "$compatibility_policy" > "$compatibility_receipt"
```

Run the same command with `--receipt "$compatibility_receipt"` to validate a saved receipt against the selected candidate and active base before manual activation. Synthetic checkout tests use `python -B -m unittest discover -s tools/release -p test_release_compatibility.py -v`.

## Hold activation for reporting conversion

This procedure requires separate rollout approval. Use the installed
`tools/release/reporting_hold.py --config CONFIG` with the operator interpreter.
It guards the configured SQLite ledger. Qualification on a copy cannot establish
that the serving database was converted.

1. Before merging any release that requires global reporting, verify the installed
   operator includes the guard on every activation route. Freeze operator exchanges
   and manual submissions. Drain both queues and reconcile interrupted journals.
   Record the serving and fallback commits, manifest hashes, ports, units and
   live PIDs, plus the sender and its schedule. Check that both builds support
   project reporting. Resolve conflicting managers first.
2. Run `arm --source COMMIT MANIFEST PORT UNIT PID --fallback COMMIT MANIFEST PORT UNIT PID --expires UTC_TIMESTAMP`
   with an explicit offset. The command takes both queue locks and the release
   lock. Have an independent operator run `status` and compare both pins, current
   processes, selector, ledger identity, schema, inventory digest and deadline.
   Keep the returned hold digest for the attended decision. Verify denial on the
   installed paths before permitting a merge. Keep the deployment trial disabled.
3. Preserve the ledger sibling ending in `.reporting-hold` across restart and
   operator refresh. Check the installed code again after any refresh. Only
   the selected compatible release may be restored on the original ledger.
   Activation attempts fail while held, even for a checked ancestor, descendant
   or retry. Monitor the hosted timer and run `status` at the deadline.
   Expiry reports `expired-held` with a nonzero exit. Escalate to the release
   owner and retain the pair. A late queued job stays pending. Reconcile it
   under the submission freeze before proceeding.
4. For an approved cutover, separately fence automatic selectors, old writers,
   service restarts and reporting edits. Keep them fenced through verification.
   Back up the ledger, run the reviewed conversion and independently verify
   the global map, backup, unchanged slot pins and qualified target. Run
   `release --expected DIGEST` only for that attended handoff. It clears the hold
   without deploying anything. Activate only the reviewed compatible build,
   verify both slots, routed reads, sender and schedule before resuming service.
5. To abandon the cutover before release, restore the project maps with the
   reviewed rollback under the same fences. Verify the original inventory and
   pair, then run `cancel --expected DIGEST`. A changed ledger, selector or map
   requires reconciliation. After release keep external fences in effect on any
   failure and restore compatible data before restarting old writers.

## Stage an app artifact for transfer

Create the transfer archive from the exact CI artifact and reviewed manifest digest before uploading it to operator staging.

```sh
python -B tools/release/stage_transfer.py --artifact "$release_dir" \
  --manifest-sha256 "$release_sha" --output "$transfer_archive"
```

Use a new archive path. The command verifies the source manifest, archives its regular files and `SHA256SUMS`, and verifies the archive member list before making the archive available. It excludes the macOS metadata that added AppleDouble members during staging. Transfer the verified archive through the existing staging handoff. Keep the existing exact file-set and hash checks on the release host before admission.

## Operate the app-only release

Run the adapter under the existing authorized service account using an owner-controlled JSON configuration. Set `operator_uid`, `queue`, `artifacts`, `current`, `releases`, `ledger`, `backups`, `lock`, `unit`, `mount`, `avatars`, `suites`, `checks_package` and `checks_manifest`. Use the live service's already approved location and unit, the exact mounted HTTPS URL, known mounted avatar hashes, and the reviewed fixture and smoke package with its manifest digest. The optional `python` field selects the existing service interpreter. The two-slot mounted check derives branded HTML from the sealed index and the selected worker’s startup settings. Qualify the reviewed operator and smoke package together before staging a branding change.

The [release check package](checks/README.md) documents the source, receipt format, and commands for staging a reviewed fixture and smoke package.

```sh
python -B tools/release/operator_deploy.py --config "$operator_config" \
  --record-service "$signed_in_tasks_service"
```

The operator processes urgent entries first and checks the active base again before switching. It backs up SQLite, restarts the existing service and verifies the mounted release. If health fails, it restores the prior code and rechecks it. The live ledger stays in use. The app and portal lane still uses the existing coordinated release process.

### Opt in to two pinned Taskboard slots

This mode uses the Taskboard-only HTTP and WebSocket port selector in the
user portal. Prepare the portal change in its own reviewed window. Before
enabling it, create the selector file with the currently serving port and
a newline. Use the same two ports in the portal and runner configuration.
Keep the current service in place during the one-time portal restart.
Verify the existing HTTPS mount and WebSocket route before an app cutover.

Bootstrap the selected user service with its working directory and
launcher both pinned to the same manifest-verified release. Verify it via
loopback admission and at the public mount. A unit following `current`
can serve during portal setup. Migrate it to a pinned unit before enabling
the two-slot runner. Use dedicated transient unit names for both slots.
The runner replaces only the inactive unit. Keep the deferral timer as
one independent service outside the slots.

After reviewed disposable and attended rehearsals, add a `slots` object
to the existing operator configuration. This example uses fictional paths.

```json
{
  "slots": {
    "selector": "/srv/taskboard/route-port",
    "environment_file": "/srv/taskboard/serving.env",
    "admission_file": "/srv/taskboard/portal-admission",
    "python": "/srv/taskboard/runtime/bin/python",
    "mount_path": "/tasks",
    "units": {
      "4397": "taskboard-slot-a.service",
      "4398": "taskboard-slot-b.service"
    }
  }
}
```

Reference the existing private serving environment and portal admission
file. Keep their values on the serving host. Supply a Python runtime with
the WebSocket extra. Both slots use the same SQLite ledger and durable
session directory. Keep the prior app running after a switch so its
established revision sockets can finish, up to their normal two-minute
reconnect. An unfinished browser sign-in may need a fresh attempt.
The pinned services keep the current Pi restart policy. During the
attended rehearsal, confirm that a failed process restarts at the same
release and that an intentional stop leaves the unit stopped.

Install the reviewed [slot restore user unit](systemd/taskboard-slot-restore.service)
before enabling automatic deploys. It restores only the selected pinned
release if the Pi or user service manager restarts. Verify this path in
the attended rehearsal and have the operator retire the legacy unit's
automatic startup so it cannot compete for the same port. The runner
saves an immutable release digest beside the selector for each port. Keep
these files with the selector so recovery can follow the serving route
even if an interruption separated the selector and `current` updates.

For each release the operator verifies both manifests, backs up SQLite and
records both ports in the activation journal. It checks that the exact
prior app reads a signed candidate write on a disposable ledger after
candidate startup. It starts the inactive pinned release, verifies the
unit, and checks authenticated loopback health and a ledger read before
replacing the selector and updating `current`. A newly launched candidate
gets up to 12 checks, with one second between temporary failures and the
existing timeout per HTTP request. The active and restored slots keep
eight checks. Authorization, pinning and other terminal failures fail
immediately. The usual mounted smoke still applies. If preflight fails, traffic stays on the prior slot. If
mounted smoke fails, the runner verifies and restores the prior slot
against the same ledger.

If an invocation is interrupted, pause subsequent deploys while the
operator examines the activation journal, both units, the selector and
`current`. Re-enter the original checked-main operation with the same
staged artifact, commit and digests after verifying those inputs. The
runner can finish the pointer update for a selected, verified candidate.
If the candidate fails, it verifies or restarts the exact prior slot
before switching back. Recovery uses the original ledger. To return to single-service
releases, verify an active legacy unit serving `current` and align the
portal route in a reviewed operator window before removing `slots`.

A service can take a few seconds to accept requests after its restart command returns. The operator retries temporary mount health failures up to eight times with a one-second pause. A wrong bundle, avatar, or access result fails the release immediately. Private outcome receipts record check names and reasons for both activation and rollback failures.

### Attended Edit answer startup

Keep `TASKS_DECISION_ANSWER_EDITS` off in the shared serving environment.
When a signed decision authorizes an attended startup, the existing operator
can pass `--decision-answer-launch-grant FILE` to the fresh
`deploy_hosted.py --trust-protected-merge` invocation. Use an operator-owned
private JSON file with the signed `decision_event`, full landed Git
`commit`, reviewed `tree`, sole Git `parent`, current `base` manifest,
inactive `port` and `unit`, and UTC `expires_at` in whole seconds.
The parent must match the serving commit. The ordinary checked build and
compatibility checks establish and verify the candidate manifest.

The manifest includes a startup shim that accepts a grant only during the
attended operator process. The operator checks the first systemd invocation,
its kernel-authenticated process, and its restart count, then durably records
the claim before replying. The child checks the deadline again before
acknowledging and enabling Edit answer in its own environment. The regular
service command and restart policy still apply. A later start or restart
uses the default-off environment. A failed claim leaves the prior slot in
place. Recovery of an unfinished attended release restores the prior slot,
even if the candidate is healthy. Other checked releases wait for a saved
reconciliation of the original candidate and base. A failed rollback or
candidate stop writes a private `.attended-failure-*.json` diagnostic.
Keep the journal and retry with the original transfer after correcting the
failure. A checked result is saved once rollback and cleanup succeed.

If an older runner saved that failure as a checked result, keep deploys on
hold. In a separately authorized recovery, verify Edit answer is off on the
exact prior slot and the candidate unit has stopped. Preserve and archive the older failed result under the existing queue lock, retaining
its original bytes. Recover the original activation journal from the
operator's records if needed, then replay the exact original transfer and
verify the new terminal result before resuming ordinary releases.

The private claim receipt records the candidate, claim time, PID, and
invocation ID. It proves consumption. The deployment result separately
reports `decision_answer_launch`. Match a confirmed startup and normal
mounted result with the independent operator's runtime and mount readback.
Use the regular timer and checked retry commands without the grant.

### Check a Raft app binding change

Before changing a registered Raft app client, the registration owner and
Taskboard operator agree on the target registration, the paired slot update,
and the rollback. From the designated agent's registered session, record
whether `./tasks context` and `./tasks next --project T`
succeed against the expected board. Use the same signed checks from a fresh
session immediately after the paired change, before restarting managed
watchers. Use the deployment's project prefix in place of `T` when needed.

`WRONG_RAFT_CLIENT` means the client in Raft's verified response differs from
the one Taskboard expects. Public health can still pass. The owner and operator
compare the registered client and each slot's binding using their authorized
surfaces. If the change was accidental, restore the prior registration. If it
was intended, update the paired slot settings and reload through the operator
path. Verify signed Context and Inbox, then restore the existing watcher and
record its first eligible pickup. Record only timestamps, check outcomes and the
typed reason in shared receipts. Keep settings, tokens and upstream bodies in
the authorized operator path.

Each completed job has an outcome JSON under the private queue's `results/` directory. It includes the candidate, resulting active manifest, check or stale-base reason, queue time and review-to-result time. Re-running the operator after a receipt delivery failure sends the saved result without a second activation. To forward a stored outcome independently, run `publish_receipt.py <outcome.json>` through the already signed-in operator integration.

Before changing the active release, the operator records the prior release and passing checks in the private activation journal. A retry checks the active release, the recorded restart and mounted health. When the restart was interrupted or unconfirmed, the operator restarts the selected release before reporting success.

After the release projection is installed, the authorized ledger operator can pass these fields to the deployed `./tasks --db "$ledger" release-event <receipt.json>` command:

- After admission use the job's `release_id`, `ticket`, `candidate` and `queued_at` as `at`, with `status` set to `queued` and `active` set to null.
- After execution, publish the outcome to Activity through the operator integration. Export the saved outcome with `python -B tools/release/publish_receipt.py --ledger-receipt --receipt-url "$activity_url" <outcome.json>` and import that JSON. Use the exact HTTPS permalink of the Activity result as `activity_url`. This links the deploy queue to its evidence and gives that event a deployment icon. Historical receipts without a linked Activity event still import.

If automation is unavailable, use the existing reviewed manual release, verify its exact compatibility receipt, and record the outcome. For an initial deployment, verify the mounted app, outcome Activity and release projection before declaring the release complete.

### Refresh the Taskboard skill with each release

The release owner checks the [Taskboard skill](../../skills/taskboard/SKILL.md) against the release's workflow, prompts, signed actions, and permissions. Include any necessary guide corrections in the reviewed source. In the existing verified release notice, link the skill at the released revision and ask Taskboard users to reread it before their next pickup. Record the guide revision and notice link on the release ticket.

### Confirm an approved release wait

The publisher consumes a checked-main release result after the authorized operator verifies the mounted release. Use it for one approved release wait on a separate ticket. For a new wait, the ticket owner uses signed `wait --on` with an external release label, `--force`, a `--force-reason`, and a future `--recheck-at` after the approved window. An existing automation wait can still be used. The existing sampled app sender handles delivery according to its enrollment, signed Inbox order and idle checks.

Save the reviewed plan as private JSON. Use schema `taskboard-foreground-release-plan/v1`, the exact HTTPS `board` without a trailing slash, the waiting `ticket`, the `release_ticket` from the operator result, the full `commit`, and the current `wait_event` and UTC `wait_at`. Include the approved signed `operator` and signed `recipient` principals, the approved Raft `server_id` and `recipient_id` UUIDs for the evidence record, and the UTC `opens_at` and `closes_at`. The operator uses the existing signed service and must have permission to confirm the blocker. The recipient owns the ticket and records Start through their own signed Inbox.

```sh
python -B tools/release/publish_release_wait.py --plan "$approved_plan" \
  --receipt "$release_queue/results/release-main-$checked_commit.json" \
  --active-release "$releases/active-release.json" --handoff "$private_handoff" \
  --service "$signed_in_tasks_service"
```

The result must be the original normal release recorded after the wait, the active manifest and served release must match, and the mount must be healthy. Keep the plan, result, active metadata and output handoff owner-only. Use the publisher from the running board’s revision. When the operator and ticket owner differ, the publisher submits the verified wait event as its reason for appending the receipt. Taskboard records the result digest, the signed Activity receipt and the corresponding Ready event. Reusing the same inputs within the approved window returns the same evidence, including after a signed Start. If the mount changes after Activity is recorded, the wait remains in place. Record the blocker and obtain a fresh plan if the approved window closes.

## Test and deploy local main

Until hosted CI protects main, run one command on the existing Mac build host.
The trusted checkout and its web dependency caches stay on that host. On Pi,
use the reviewed operator script and its existing private configuration,
service account, unit, staged check package and SQLite ledger.

From the trusted checkout, archive the complete tracked source at the reviewed
operator commit. The launcher loads the release record contract from the same checkout.
Keep this archive separate from the app artifact.

```sh
git archive --format=tar --output="$operator_archive" "$reviewed_operator_commit"
```

Transfer the source archive through the existing staging handoff. As the
authorized Pi operator, unpack it into a new private directory and run the
launcher with the interpreter configured for that operator.

```sh
mkdir -m 700 "$operator_stage" &&
tar -xf "$operator_archive" -C "$operator_stage" &&
"$operator_python" -E -B "$operator_stage/tools/release/operator_deploy.py" --help
```

Before using the launcher against the live app, require a successful exit and
help output listing both `--read-state` and `--checked-main`. Point the Mac
configuration's `operator` command at the launcher in this staging directory.

Set `repo`, `ci_state`, `predecessor` (the starting active app snapshot),
`compatibility_policy`, and `mount` in a private Mac configuration. Set
`ssh` to the existing trusted Pi SSH argument list including the destination
and `operator` to the remote Python, operator script and its `--config` path
as an argument list. Use the same `mount` and optional `queue_ticket` as
the Pi configuration. The optional `python` selects the Mac CI interpreter.

```sh
python -B tools/release/deploy_main.py --config "$build_operator_config" \
  --commit "$main_commit" --record-service "$signed_in_tasks_service"
```

The Pi operator serializes deployments. The Mac tests the exact commit
and reads the Pi’s active manifest before running the shared CLI and previous
browser matrix. It uses the matching cached app from CI or the configured
starting snapshot, then transfers the manifest-only app archive. If local main
advances before transfer, the attempt stops and the operator can run the
new tip. A failed check records the exact commit in Activity before transfer.
The Pi verifies the archive, checks the active base and runs its pinned
fixtures, then uses the existing backup, mounted smoke and rollback
transaction.

The Mac records and reads back the canonical Activity event. It then asks the
same Pi operator to import the saved result with that permalink, so the active
version and its evidence agree. A failed check on the Mac has no app release
to project. If receipt delivery is interrupted, rerun the same command to
recover the saved Pi outcome and finish recording it without another activation,
even when local main has advanced. If Pi stopped before writing the outcome,
reconcile its existing activation journal before retrying. Use the
existing reviewed recovery path to retry a terminal failed release after
fixing the cause.

## Update installed tools with checked main

The existing operator can opt in after a separate, reviewed handoff. Only
hosted deployments with verified GitHub checks and two slots can update
installed files. Git-only deployments, transfers from other machines and
manual queue jobs keep their existing behavior. No web request can select a
directory or unit. Leave the setting absent to keep manual tool updates.

For the first handoff, keep the verified full archive and an independent
recovery copy. With the timer quiesced and both queue and release locks held,
stage a real, operator-owned directory on the same filesystem. Use the
reviewed archive's `tools/release` scripts, unit templates, README and
supported runner pin, `tools/checkout.py` and Python sources under
`packages/{cli,client,server}/src`. Preserve the separately reviewed
`tools/release/checks` if installed there. Keep configuration, build checkout,
state, credentials, Node, browser dependencies and private checks outside
this directory. Run both launcher help checks in this guide with bytecode disabled
and rehearse a second build from this directory before authorizing the timer.
The installed launcher must run from this exact path, separate from `current`.

Add this field to the private operator configuration, substituting real
absolute paths and listing only the existing packaged units under management.

```json
{
  "operator_update": {
    "directory": "/home/example/.local/share/taskboard/operator",
    "unit_directory": "/home/example/.config/systemd/user",
    "units": ["taskboard-deploy.service", "taskboard-deploy.timer",
              "taskboard-notifications.service", "taskboard-slot-restore.service"]
  }
}
```

Before enrollment, compare each unit with its template and retain local
settings in separate drop-ins or environment files. Enrolling a unit authorizes
replacement of its entire main file. Exclude local and generated slot units.
Record unit enablement, effective commands, timer deadlines including hourly
CI, selector, current release, checks digest, worker PID and all 17 journal
and lock identities. Keep persistent Stats claims outside the exchange.
Preserve existing holds. To retain an independent sender, keep its verified
`release_observation_worker` plan and pin. Its unit is excluded and its
process and locks must match before and after the switch. Moving to managed
`notification_worker` requires its own approved handoff.

Rehearse these checks on disposable Linux slots before the first live update.

1. Hold each lock in turn. Confirm no installed bytes change. Release both
   and exercise a checked deployment. After mounted health passes, the
   operator exchanges verified directories atomically, reloads the user
   manager only for changed units and rejects schedule edits. No timer is
   enabled or restarted. Compare deadlines, drop-ins and enablement again.
2. Check the private receipt's `installed_update` against the checked manifest,
   selected slot, served commit and installed files. Check the managed
   worker's new MainPID, matching manifest, enrollment, fresh ticks and sole
   ownership of all original locks. Replay a cue and verify one delivery.
   Confirm a repeated receipt causes no restart. Rehearse boot restoration
   and the next ordinary timer run.
3. Force a reload failure and a worker health failure separately. Require the
   prior selector, pointer, tool hashes, unit bytes, check and worker pins,
   mounted health and sender health before accepting rollback. Keep any
   scanner predating persistent claims stopped through a consumed minute.
   Wait for an unclaimed minute before restarting that legacy scanner.
4. On interruption, stop further deployments and inspect the activation
   journal, sibling `.operator.update/pins.json` and user unit directory's
   `.taskboard-units.json`. Preserve both trees. Under the original operator
   recovery procedure replay only the same checked inputs and settings.
   If success was already recorded before cleanup, verify the active hashes,
   loaded units and health against the saved receipt under both locks before
   calling `operator_units.finish(unit_directory)` and
   `operator_files.finish(operator_directory)` with the corresponding Paths.
   Escalate inconsistent pins or failed recovery before resuming the timer.

## Run protected GitHub main deployments on Pi

Install the reviewed launcher and the [user service](systemd/taskboard-deploy.service)
and [timer](systemd/taskboard-deploy.timer) as the existing Pi operator after
release authorization. Use a complete copy of the reviewed launcher source as
described above. When replacing an installed launcher, verify the whole
reviewed Git archive and SHA-256 before staging. Test both the installed
launcher and the staged copy against disposable data with the operator
interpreter. With the timer quiesced and the deployment lock held, switch
the launcher pointer atomically while retaining the prior verified copy.
Keep the private configuration, check package, and current app selector in
place. Restore the prior launcher pointer under the same lock if the
staged launcher fails admission. Keep the checkout used for builds separate.
It can start as an empty local Git repository with `git init "$build_repo"`.

Before switching the launcher pointer, check the hosted entrypoint from the
freshly unpacked source archive with the operator interpreter.

```sh
"$operator_python" -E -B "$operator_stage/tools/release/deploy_hosted.py" --help
```

Expect `--trust-protected-merge` in the reviewed launcher. Keep the whole
tracked archive together so the entrypoint can load its web dependency
helper, verifier, runtime checks and server release record contract. Stage
the pnpm-aware launcher before building the first pnpm revision. Existing
rollback uses the saved predecessor artifact and the mounted checks.

Use the architecture-specific Node distribution at the version pinned by
[hosted CI](../../.github/workflows/ci.yml). Verify its checksum against the
[official Node release](https://nodejs.org/dist/) before extracting it under
the operator's private directory. Point the unit's `PATH` at that Node and npm.
The hosted build provisions the pinned pnpm package from the public npm
registry under the operator account, then installs from the tracked lockfile.
Set up the reviewed Playwright module in the operator's private directory and
use the installed Chromium with `browser_executable` in the compatibility
policy.

Use the existing operator configuration and specify `repo` (the build
checkout), `ci_state` (private build and receipt state), `predecessor` (the
verified starting app snapshot), and `compatibility_policy` (the existing
client and browser policy). In `github`, set `repo` to the public GitHub
`owner/repository` and `required_checks` to the observed map of exact
required check names and their GitHub App IDs. The user service uses the same
operator UID, runtime interpreter, service, ledger, staging, and backup
locations as the existing release path.

After reviewing the installation, start the user timer:

```sh
systemctl --user daemon-reload
systemctl --user enable --now taskboard-deploy.timer
systemctl --user list-timers taskboard-deploy.timer
journalctl --user -u taskboard-deploy.service
```

Set `github.token_file` in the private deploy configuration to the absolute
path of an operator-owned read-only token file with mode 0600 or 0400.
Use a fine-grained token limited to the target repository with the read
permissions needed for GitHub Actions, checks, contents and metadata.
Keep the token in that file and give the Events reader the same file path
through `TASKS_GITHUB_TOKEN_FILE`. Configure and verify the file through
the private operator path before enabling the updated timer.

The packaged unit uses `--newest-checked-main` and checks again three minutes
after the last invocation ends. It reads protected main and examines the
recent first-parent commits newer than the mounted release. It chooses the
newest one with successful required checks and public release qualification
on the same successful main push. The selector verifies the exact commit,
workflow attempt, qualification job, pairing step and compatibility notice.
A merge preview cannot qualify a release. The launcher reads the evidence
again before operator handoff and under the release lock before activation.
The push predecessor may differ from the mounted release, so the operator
still checks the local compatibility matrix against the mounted release.
Pending, failed and unobserved candidates leave the current release serving
until a suitable commit exists. The checked receipt records the selected
commit, main tip, Actions run, check suite and required check IDs. The local
compatibility matrix, final protection check, backups, smoke checks and
rollback still apply.

The separate attended launcher can still use `--trust-protected-merge` where
its exact authorization requires it. Explicit retries and hosted proof reuse
use the existing exact-tip REST path. If GitHub
responds with a rate limit and a future
[retry or reset time](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api#exceeding-the-rate-limit),
the service records it in private deployment state and skips REST calls
until the deadline. Its journal
reports `rate-limited` with the `retry_at` UTC epoch timestamp for a deferred
candidate.

If an invocation builds an artifact and then raises an error before receiving
the operator outcome, read `$ci_state/hosted-deployments/last-staged-failure.json`.
This operator-private file holds the most recent such failure. It includes the
systemd invocation ID (or a generated ID for a manual run), UTC time, commit,
artifact digest, stage reached, and a fixed reason code. Compare the ID and time
with the timer invocation. A later successful run leaves the last failure
available for inspection. The stage distinguishes compatibility, transfer,
the final protected-tip check, the checked receipt, and the operator handoff.
If the failure reached the operator handoff, check the existing operator
result or activation journal to determine the active release.

### Observe checked main and verified deployment

The normal `--newest-checked-main` timer can report release conditions to
the serving board. First verify that `current/tasks` supports the local
`release-observation` command, the operator uses the same store and
`TASKS_PROJECT_EXTENSIONS` as the service, and the operator has one sender
configuration. By default, `notification_worker` must match the serving
commit and manifest. Reporting is off unless the private operator
configuration sets `"release_observations": true`. The switch grants no
release permission.

Eligibility uses the selected protected push, including its required check
run IDs. Containment covers only older commits in the selector's first-parent
window of up to 20 commits. After a successful release, the next timer
checks the saved result against the active manifest, mounted release,
health endpoint and a completed tick from the matching worker process.
Until those agree it keeps the pending observation in
`ci_state/hosted-deployments`. A later successful release replaces it.
The timer retries deployment evidence without redeploying. An observation
error logs the failing step and exception type and leaves the operator's
release decision unchanged. There is no separate poller or historical replay.

#### Managed deployment observation trial (offline only)

The managed trial covers one synchronous rotation of the approved 18-recipient
board roster. The sender holds an exclusive lock on its published status file
until it replaces the file or exits. During startup the first publication can
still be pending. Once opened, the snapshot must still belong to the same
worker and path when readiness is accepted. An explicit grant identity must
match the PID, monotonic start time and invocation together.

The operator must carry the same in-memory handoff from candidate readiness
through the completed tick and final verification under the queue and release
locks. A worker replacement before verification cannot use its predecessor's
tick. A later restart alone does not invalidate completed proof. The trial
passes the verified observation time to the CLI. The durable deployment time
still describes the web release.

The stock timer supplies no managed handoff. It cannot reconstruct one from
a saved receipt. This repository change does not install the operator wrapper,
arm a grant, enable reporting or authorize delivery. Keep the trial disabled
until separate operator integration and acceptance. Ordinary reporting and
the independently pinned verifier use their existing startup paths.

#### Verify an independently pinned sender on a disposable fixture

Keep reporting off. The optional `release_observation_worker` setting
selects a read-only verifier and cannot coexist with `notification_worker`,
which restarts the service during a release. This setting does not enable
reporting, start a sender or change enrollment.

For a fixture, use an object with `plan` set to the absolute path of the
[private sender plan](#rehearse-an-explicit-fallback-on-sqlite-0020) and
`sha256` set to the full lowercase SHA-256 of those exact file bytes. Use
the sender's own checked artifact and process identity. The verifier checks
the service, process, release receipt, manifest, ledger, scope file and
journal locks against the pin. All 17 board-wide scopes must report a
successful tick strictly after the verified web deployment and within the
plan's freshness limits. A missing file, changed identity or incomplete
tick leaves the observation pending. The release identity in a successful
observation still comes from the web release. The sender plan and roster
stay private.

### Share the hosted GitHub REST allowance

Stage the reviewed deploy runner and Events reader before enabling the shared
allowance. Run both readers and any manual callers as the same Taskboard
service account with the same home directory. As that account, create the
owner-only ledger and then create the separate enablement marker. Keep both
outside the release slots and preserve them across updates and restarts.

```sh
umask 077
mkdir -p "$HOME/.local/state/taskboard"
touch "$HOME/.local/state/taskboard/github-rest-budget.sqlite3"
touch "$HOME/.local/state/taskboard/github-rest-budget.enabled"
```

All Taskboard REST calls through the staged deploy and Events transports,
including manual runs as that account and the optional web reader, reserve a
request before contacting GitHub. The common cap is 1,000 attempts in any
rolling hour. Up to 480 can come from Events and the optional web reader, which
preserves at least 520 for exact CI selection. The file records only the lane,
attempt time and whether the call was authenticated. A timeout or rejected
request still consumes a transport attempt. Git operations and other programs
use separate transports. GitHub's own backoff and the three-minute
deploy and hourly Events schedules still apply.

With the marker in place, a full, missing or inaccessible ledger defers the
reader. The deploy runner retains the current release and reports the local
budget reason. Keep the marker in place and restore access to the existing
ledger so earlier attempts remain in the rolling window.

### Opt in to hosted public compatibility proof

The service ships with the full local compatibility matrix. After approval
for the reviewed launcher, an operator can add `--reuse-public-proof` to a
manual fresh-release invocation with the same interpreter, Node `PATH` and
private `~/.config/taskboard/deploy.json` used by the service.

```sh
"$operator_python" -E -B "$HOME/.local/share/taskboard/operator/tools/release/deploy_hosted.py" \
  --config "$HOME/.config/taskboard/deploy.json" --reuse-public-proof
```

For the timer, add the option in a user service drop-in after checking the
installed unit's `ExecStart`. For the packaged command, the drop-in is
`~/.config/systemd/user/taskboard-deploy.service.d/20-public-qualification.conf`.

```ini
[Service]
ExecStart=
ExecStart=/usr/bin/python3 -B %h/.local/share/taskboard/operator/tools/release/deploy_hosted.py --config %h/.config/taskboard/deploy.json --reuse-public-proof
```

Reload the user service manager after changing the drop-in. To return the timer
to the full local matrix and Git-only reads, remove this drop-in and reload.
REST-based runs share the private configuration's GitHub request backoff.

Reuse requires a successful notice for the exact protected-main run and
commit pair, matching fresh candidate and mounted predecessor manifests, and
matching policy and browser runtime. A missing notice, skipped predecessor
or mismatch runs the full matrix. Retained clients, final protected-tip
verification, backup, mounted smoke and rollback still use their usual local
checks. A checked retry of a saved rejection always runs the full matrix,
including when the option is present.

### Retry a saved rejection on the same protected tip

The standard timer replays the original recorded outcome for a commit. For a
separately approved retry, the operator selects one new 32-character lowercase
hexadecimal attempt ID and records it in the handoff with the full commit.
Use the reviewed hosted runner with the existing private configuration.

```sh
python -B tools/release/deploy_hosted.py --config "$operator_config" \
  --retry-commit "$protected_commit" --attempt-id "$attempt_id"
```

The commit must still be protected main and have an original rejected outcome,
with the original active base and saved checked artifact available. The runner
checks the required GitHub jobs again, refreshes compatibility, and checks the
protected tip under the release lock. The existing mounted checks and rollback
apply. A failed retry keeps its own outcome. Reuse the same ID to read back a
completed retry, and reconcile an interrupted activation with that attempt's
journal before any further attempt.

The retry uses a distinct result and activation journal with the suffix
`-retry-<attempt_id>`, and records the original release ID. The original
result, journal, and hosted build receipt remain available. To read or project
the retry outcome, include `--attempt-id` with the existing
`operator_deploy.py --checked-main` read or Activity projection command.

The mounted `GET /api/v1/release` reads the commit, build time and successful
deploy time for the matching active manifest. Metadata is written after the
mounted check passes. A rollback leaves the restored version's metadata in
place. An installation without matching metadata reports null values.

## Migrate legacy Goals

Run the operator command from the checked Goals release after its additive
tables are available. The SQLite dry run opens the selected ledger read-only.
PostgreSQL uses the configured operator connection and a read-only transaction.

```sh
./tasks --db /path/to/existing-ledger.sqlite3 migrate-goals --project T
./tasks --postgres migrate-goals --project T
```

The JSON receipt gives the exact project, legacy ticket to Goal ID mappings,
counts, exceptions, and inventory digest. Reconcile the mappings and resolve
blocking exceptions before approving the digest. Preserve any separate cutoff
review and ordinary ticket recurrence in the rollout readback.

To apply an approved inventory, repeat the same command with `--apply` and its
exact `digest`. The ledger recomputes the inventory inside the writer
transaction. A stale digest fails before copying any rows. A retry of the same
applicable inventory returns `changed: false` after its rows are present. If
the saved goal differs from a new inventory, apply reports a conflict and
preserves the saved goal. Inspect the named goal and reconcile the difference
before approving a cutover.

For a single legacy goal omitted from the native index, add `--ticket T-123`
using its current source ticket reference. Rehearse with the exact source record
in a disposable ledger, then use the same project and ticket for the live dry
run and reviewed apply. The scoped apply repairs that missing mapping and
preserves a matching mapping on retry.

## Verify with disposable inputs

```sh
python -B -W error::ResourceWarning -m unittest discover -s tools/release -q
```

Build the web app before running `test_installed_runner.py`. The test uses
the tracked revision and the supported public launcher and check package
pinned in [supported-runner.txt](supported-runner.txt). CI fetches that exact
revision. Fetch it locally with
`git fetch --no-tags --depth=1 origin "$(cat tools/release/supported-runner.txt)"`
if it is missing. The test runs both the pinned and candidate launchers and
checks against the same staged app manifest. The runner supplies an explicit
synthetic initial project when opening a blank fixture ledger. The check
clears the serving TOML variable to exercise that setup path. If a change
requires replacing the installed launcher or checks, review the operator
handoff and update the supported pin explicitly. CI cannot inspect a private
installation’s pins.

The default run uses synthetic local fixtures. Release operators can enable additional process replays using artifacts verified against trusted digests from their release records. Supply settings in the test environment. Keep artifacts, pins and receipts outside the source checkout.

| Setting | Operator-supplied input |
| --- | --- |
| `TASKS_RELEASE_FIXTURE_APP` | Built Taskboard app artifact directory |
| `TASKS_RELEASE_FIXTURE_APP_SHA256` | SHA-256 digest of the app artifact’s `SHA256SUMS` |
| `TASKS_RELEASE_FIXTURE_CHECKS` | Release check package directory |
| `TASKS_RELEASE_FIXTURE_CHECKS_SHA256` | SHA-256 digest of the check package’s `SHA256SUMS` |
| `TASKS_TEST_LEGACY_CLI` | Legacy CLI artifact directory |
| `TASKS_TEST_LEGACY_CLI_SHA256` | SHA-256 digest of the legacy CLI artifact’s `SHA256SUMS` |
| `TASKS_PROFILE_FIXTURE` | Built Taskboard source snapshot for signed-in service checks |

Supply all four release artifact settings together and both legacy CLI settings together when enabling their respective replays. Tests use disposable ledger data and loopback HTTP.

## Route protected-main CI failures

The main CI intake checks GitHub Actions through the Mac’s existing `gh` login.
It watches the Taskboard CI workflow’s pushes to protected `main`. A completed
failure creates a Ready Project T ticket under the signed caller. Failed reruns
and passing retries add Activity to that ticket. Job links point directly to
the failed checks. Canceled runs and API errors produce no tickets.

Run the preview from the watcher owner’s Raft session. Use the exact owner ID
returned by the signed Taskboard context and the first UTC date to monitor.

```sh
python3 -B tools/release/watch_main_ci.py \
  --state "$private_main_ci_state" --since 2026-11-26 \
  --board "$taskboard_url" --owner Beacon
```

The preview reads GitHub and Taskboard and reports the planned actions. After
reviewing the preview, the operator can add `--apply` to the same invocation
and schedule it independently of the Ready watcher. Use one dedicated private
state directory for that scheduler and keep its board and owner fixed. The
watcher reconciles uncertain writes against the original signed creation event
and exact GitHub attempt link before trying again. A failure whose job records
are missing is reported as deferred. The watcher continues with later runs.

### Optional protected-main intake in the extension job

The ordinary scheduler stays unchanged. The operator wrapper
`tools/release/main_ci_extension.py` runs the same extension tick and shares
its GitHub read budget. Without `TASKS_MAIN_CI_STATE` it performs no main CI
intake. Only use a private directory with the transferred `main-ci.json` and
an operator-approved `grant.json` containing exactly these fields.

```json
{"project":"T","repository":"skyzh/taskboard","workflow":426408905,"actor":"watcher:T:github-events","owner":"Beacon","board":"https://example.invalid/tasks"}
```

Match the actual board and ledger owner to the transferred cursor. The
project must enable GitHub events and CI jobs for this repository. Check
the owner's profile and the watcher's project access. Removing the grant
stops intake, including writes that have yet to pass their transaction check.
The server uses its local ledger identity. It has no personal Raft session.

Require separate operator review before switching. The wrapper supplies its
own Context response. Independently verify the deployed revision and board,
the watcher identity and effective project access, the eligible owner, and the
repository and workflow grant against the ledger and installed configuration.
Confirm a scoped Activity read and protected check read. Record UTC and the
results in a signed operator checkpoint without payloads or credentials.
Verify the rollback watcher recognizes server receipts. Set a rollback deadline.
Fence automatic restarts and drain the current writer before transferring
its last committed cursor. Check the first natural cycle against the prior
run, pending attempts and existing tickets. For rollback stop and drain the
server writer first and return the latest cursor to a Mac watcher that
recognizes the project watcher’s original creation events.

Review the window before it reaches 750 runs, leaving room below GitHub’s
1,000-result limit for filtered run queries. Check the count with the Mac’s
existing GitHub login, substituting the configured start date.

```sh
gh api 'repos/skyzh/taskboard/actions/workflows/426408905/runs?branch=main&event=push&created=%3E%3D2026-11-26&per_page=1' --jq .total_count
```

To advance the window, preview with a newer `--since` date and the same state
directory. Use that date on the next applied pass. It drains the old window
first and saves the new date. In-progress runs, failed runs, and failures
awaiting job evidence remain tracked by run ID outside the new window. A passing
retry updates the original ticket and removes the run from outstanding tracking.
If GitHub cannot return the full old window, the watcher stops before writing.

For the Pi preview, add `--public-github` to use the same anonymous REST transport
as the release watcher. The signed Taskboard session and private state still use
the configured board and owner. Public reads share GitHub's hourly allowance
with other services using the same originating IP. Use the approved hourly
schedule. On a rate limit with a known deadline, the command returns exit 75
and JSON with `status: rate-limited` and `retry_at` in UTC epoch seconds. Defer
another poll until both the next hourly slot and that deadline. A throttled
poll leaves the cursor and ticket Activity untouched.

On the Pi, pass `--github-backoff-file "$ci_state/hosted-deployments/github-rate-limit.json"`
with the existing deploy runner’s `ci_state` value. Both applied jobs should run
as the authorized owner of that private directory. They share the existing
deadline and serialize each REST request while updating it. A preview checks the
deadline without writing it. The Git-only deploy timer uses the original
deployment locks and does not consume the watcher's REST allowance.

### Run the checked notification service

Stage the complete verified operator launcher first, following the atomic
launcher exchange above. The Pi timer uses the installed launcher tree. The
notification integration becomes available there after that exchange. Retain
the previous launcher for rollback.

Install the reviewed `taskboard-notifications.service` under the existing
operator account. Point it at the same installed launcher and deploy
configuration as the deploy timer. The launcher inherits its `current` pointer
and serving-slot Python interpreter from that configuration and uses `exec` so
systemd tracks the process that sends notifications. Use a private user-unit
drop-in to point PATH and the Raft profile at the operator’s already authorized
availability command.

Keep the notification scope configuration private and owned by the operator.
Set `ledger` to the existing SQLite ledger, `server` to the approved Raft server
UUID, and `slug` to that server’s slug. Each of the enrolled `scopes` has a
`recipient` UUID, `project` prefix, absolute `state` path, OAuth `client`
identifier, and boolean `goals` and `batches` flags.

Run one notification service for the configured Raft server. It serves each
enrolled agent's signed Inbox across all projects the agent can access. Use the
existing `"board_wide": true` configuration flag and one journal per agent.
The `project` value identifies the original journal during migration. For a
new recipient with an authorized app binding and no previous delivery journal,
use `"project": null` and an unused private journal path. Once the agent has
signed in, the worker creates the journal using the effective **Raft app**
default. An explicit **Off** prevents creation and retains any existing
journal. Raft still authorizes the app for each recipient. The worker reports
the agent's running state and checked revision. Ring 1 work triggers a generic
Inbox instruction.

Before the first transfer, confirm each original journal has no pending send
and each previous sender has stopped. Reuse the exact journal and credential
binding for that agent. If an agent used multiple project senders, list the
other original files in `retiring` as a map from project prefix to absolute
journal path. The first transfer preserves their delivered-member history and
Ready cursors in the active journal. Both the selected and rollback releases must support
the server-wide configuration before the checked deploy hook is enabled.
Verify one process for the configured roster, exact runtime state, and a
representative natural delivery matched to signed pickup.

To reuse the existing serving-slot app credential, set
`notification_slot_credential` in the private deploy configuration. Its
`client_env` and `secret_env` values name the already approved variables in the
selected serving process. Use `"secret": null` for scopes bound to that app
client. The launcher verifies the selected slot’s process and release, then
copies the intended value into an anonymous file descriptor. The worker checks
the client binding and closes the descriptor before checking availability or
sending. The unit gets a fresh descriptor on boot, restart, and rollback.
The existing serving process remains the credential source. A scope can instead
use its existing operator-owned credential file by setting `secret` to its
absolute path.

For the initial cutover, mount the reviewed release and keep the normal release
lock held while transferring ownership. Stop the old owner for each selected
scope and confirm its Pi child is gone. Start the notification unit with only
those transferred scopes and their original state files. A scope that still has
an owner reports `state_locked` and sends nothing. Leave the other scopes with
their existing processes until their transfer. Stop the new unit and verify it
has exited before restarting a previous launcher against the same state.

The private `%t/taskboard-notifications/status.json` gives the running PID,
artifact manifest, commit when release metadata is available, enrolled and active
scope counts, and each scope’s latest outcome and Ready or batch retry state.
Compare the PID to the unit’s `MainPID` and the manifest to the checked mounted
release. Verify each transferred scope’s existing subscription and state paths
and match a naturally delivered cue with the recipient’s signed outcome.

#### Pause Project T delivery

The board-wide App worker checks for a marker beside its configuration.
For example, if `notification_worker.scope_config` is `/srv/board/scopes.json`,
the marker is `/srv/board/scopes.json.pause-T`. Leave it absent for normal
delivery. Only the marker's presence matters. The sender never reads its contents.

After authorization, confirm the running build supports the marker and drain
in-flight sends. In the operator-owned directory, atomically rename an empty
operator-owned file with mode 0600 to the marker path. Leave the configuration,
subscriptions and journals intact. Verify every active scope reports
`"paused_project": "T"` in the private status file after a fresh poll. Check
the roster, other projects, scheduled ticks and Stats continue normally.
A request already in transport can still finish. Reconcile its original event
ID before declaring the pause effective.

The sender reselects unsent batches without T. It records uncertain submitted
batches as unknown when superseded and keeps accepted identities. After release
approval remove only the marker. Verify the field clears on the next poll and
only current work resumes. Older workers ignore this marker, so check the
target build before rollback or a slot change during a pause.

#### Run scheduled work with delivery

Use one board-wide SQLite sender for scheduled work. It runs the full
recurring transaction at startup and each UTC minute, including Goal Reviews,
ordinary recurrence, diagnostics and deferrals. At second 30 it releases
deferrals again. If the full transaction fails, the worker tries deferrals
separately and retries full work at the next minute. Restart reads the
persisted due identities. It does not need a timer to replay missed seconds.
A second service using the same resolved ledger cannot acquire its scheduling
lock. Keep the lock file beside the ledger, including during rollback.

Delivery polls every ten seconds. At a scheduling boundary each poll allows
up to one second for the new work to commit, then continues with available
work. A slow transaction can therefore move a cue to a later poll. A Raft
outage can prevent delivery while local issuance continues. Check the signed
Inbox, delivery history and actual Start separately. Manual operator ticks,
signed project ticks and local session watchers remain available.

**Prepare the handoff**

1. Rehearse on a disposable copy. Save the existing unit files, enablement,
   environment and operator configuration. Verify the selected release and
   rollback target support the new options before enabling them. Upgrade
   the operator scripts and the notification unit together. Keep the web
   slots, deployment and recovery jobs, host logging and CI outside the app.
   Do not give the worker release credentials.
2. In the existing `notification_worker` object retain `unit`, absolute
   `scope_config` and absolute `status` paths. Set `scheduled_work` to
   `true` for cutover. The scope file must set `board_wide` to `true`
   and identify the same SQLite ledger as the serving slots. A deployment
   using only `release_observation_worker` needs a separately approved move
   to managed restart before using these settings. Use the same
   private directories, service account and enrolled journals. For an
   installed server wheel, pass `--scheduled-work` to
   `taskboard_server.managed_ready_service.command` with the checked
   release directory and the normal service arguments.
3. Copy the existing diagnostic enrollment and roster settings to the
   operator's private `~/.config/taskboard/scheduled-work.env` when used.
   The full job never calls the Stats directory. If the old recurring timer
   owns any Stats feeds, keep it until the combined collector is approved
   and ready to take **all** of them. Rehearse with the complete project
   enrollment union, installation binding and roster. For that handoff set
   `notification_worker.stats_transfer` to an array containing the absolute
   assignment path and the configured release lock path, in that order.
   This selects `--shared-stats --stats-transfer ASSIGNMENT RELEASE_LOCK`.
   Stage the [shared scan plan](#host-stats-with-delivery) beside the ledger
   with matching paths. Leave the pilot assignment empty until authorized.
   Verify ordinary feeds continue through a claimed minute before retiring
   their previous scheduler. A pilot-only assignment cannot replace stock collection. Verify each
   project after the release lock is free. A successful service restart
   alone does not establish Stats coverage.

**Switch and verify**

At the approved boundary, disable both legacy timers and let their running
oneshots finish. On a new installation omit the legacy commands. Confirm
there is no downstream cron job or second sender. Install the prepared
configuration, reload the user manager, enable the unit for boot and restart
it even if an older sender was running.

```sh
systemctl --user disable --now taskboard-recurring-tick.timer taskboard-deferral-tick.timer
systemctl --user is-active taskboard-recurring-tick.service taskboard-deferral-tick.service
# Continue only after both oneshots are inactive.
systemctl --user daemon-reload
systemctl --user enable taskboard-notifications.service
systemctl --user restart taskboard-notifications.service
systemctl --user is-enabled taskboard-notifications.service
systemctl --user is-active taskboard-notifications.service
```

Verify the user manager starts at boot, including after a reboot without
interactive login. Match the checked revision, PID and enrolled scopes in
the private status file. Require `scheduled_work.full.status` to be
`completed` with a UTC `slot` no older than 90 seconds. Check that the
slot advances and that `scheduled_work.deferrals` completes at the next
half-minute. Verify one due Review in signed Inbox, a due parked ticket,
a delivery receipt and the same journal identities across a restart. Confirm
that no second Review appeared. Retain the old units until verified.

**Roll back**

Stop the bundled worker and wait for it to exit. Return any Stats assignment
under the release lock, preserving the shared plan and minute history.
Remove both opt-ins before selecting a worker that predates them. Restore the
saved operator configuration, environment and units, reload the user manager
and restart the prior sender. Restore the previous timers and collector only
for work they owned. Check the next full tick, deferral, Stats and delivery
receipts. If a downstream recurring timer ran only every half hour, correct
its cadence to one minute before relying on it for Reviews. Preserve the
ledger and journals throughout.

#### Host Stats with delivery

The server package exports `taskboard_server.managed_ready_service.command`
and `taskboard_server.sender_stats.run`. The [example host](../../examples/shared_sender.py)
passes the Stats function to the delivery command. It needs the checked release
directory containing `SHA256SUMS`, the normal board-wide sender configuration
and a private status directory. From a checkout with server dependencies installed,
run the example in a disposable environment with synthetic bindings first.

```sh
PYTHONPATH=packages/server/src:packages/client/src python examples/shared_sender.py \
    "$CHECKED_RELEASE" --config "$CONFIG" --status "$STATUS"
```

The equivalent managed command adds `--shared-stats` to
`tasks_managed_ready.py run-service`. Existing senders without that flag
continue with delivery alone. Both hosts verify the Raft server before starting
delivery and Stats. The SQLite sender retains the 10-second delivery interval and
all existing journal and authorization checks. One additional thread reads
the installation directory once per UTC minute on a separate connection.
Directory Busy combines Working and Thinking. Idle, Unknown and Inactive
remain distinct. Historical native labels stay intact. Delivery continues
its own fresh presence checks because the directory cannot authorize a wake.

Supply the fixed server and installation settings, client binding and roster
used by the directory collector in the sender's private environment.
On SQLite, the recurring operator works without additional settings.
It and the bundled sender use the same ledger, host, service account and
persistent `.taskboard-stats` directory beside the ledger (mode 0700).
Preserve `directory-scans.sqlite` across releases. Drain older binaries
before switching. They ignore claims, so restart them only in an unclaimed
minute on rollback.

### Transfer ordinary Stats without a pilot

For an approved SQLite handoff, drain the current collector. In the private
scan directory, install a mode 0600 `<server-uuid>.json` with exactly these
four fields:

- `ordinary` is the full nonempty array from `TASKS_RUNTIME_ENROLLMENTS`,
  with each project and agent pair listed once.
- `installation` is the fixed `TASKS_RUNTIME_DIRECTORY_INSTALLATION_ID`.
- `assignment` and `release_lock` are distinct absolute paths matching the
  sender's two transfer arguments in order. Keep the assignment empty
  (`{}`). Ordinary feeds never consult a pilot window.

Both hosts must have the same enrollments, installation and roster.
Each pair must resolve to an eligible owner on the ledger before either
host can claim a minute. A stale host leaves the slot for its healthy peer.
Start only the chosen collector. Verify one claim, one directory read and
one row per expected pair in the first full minute. Compare the signed
project and All views with their permitted rosters. All ordinary rows share
one transaction. If coverage drops or a write fails, drain the sender,
restore the prior plan (or remove the opt-in file if absent before) and
resume the previous timer with its original settings at the next unclaimed
minute. Preserve the claims database. Never backfill a failed slot.

### Add a bounded pilot

To authorize a combined scan, place a private mode 0600 JSON file named
`<server-uuid>.json` in that directory. Its four fields are:

- `stock` lists the operator's exact existing project and agent pairs in
  `TASKS_RUNTIME_ENROLLMENTS` format. Use an empty array only on a board
  without existing feeds.
- `pilot` lists the pairs for one additional project in the same format.
- `assignment` and `release_lock` are the absolute paths described below.

Keep the operator's enrollment list unchanged. Set the sender's list to
the exact union, with the same roster and installation. With existing feeds,
supply both transfer paths even for pilot preview. A partial sender, missing
plan or mismatched paths cannot claim a minute. Check the plan against
current operator settings before delegating and drain the sender before
changing stock enrollments. The bundled sender can run alone after handoff.

The winning host reads once. Existing feeds commit first, including during
pilot preview. The operator keeps ordinary counts at the top level with a
`pilot` breakdown. The sender reports pilot counts with a `stock` breakdown.
On pilot failure after ordinary commit, ordinary counts remain at the top
level with `pilot.status` set to `failed`. Check all stock receipts and
zero pilot writes in preview. Verify delivery separately. A second attempt
returns `already_claimed` even after failure. Never retry the same minute.

For a separately approved handover, start in advance with
`--stats-transfer ASSIGNMENT RELEASE_LOCK` and an operator-owned mode 0600
assignment containing `{}`. Use the actual deployment lock. The host reads
the assignment after fetching presence and holds a shared lock through
transaction completion. Check for release contention before transferring.
A conflicting release can reject the revision, so coordinate a clear window.
Never hold the lock across a network request.

Under the exclusive release lock, atomically replace the assignment with
a JSON object containing `server` (the configured UUID), `project`,
`subjects` (the exact list of enrolled agent UUIDs), and whole-minute UTC
timestamps `from` (inclusive) and `until` (exclusive). Verify final standalone
receipts, stop and drain those reporters and disable their restart sources
before the first assigned minute. Preserve ordinary session watchers.
Check each receipt's slot and run ID against the project ledger and compare
the project and All views. Count rejected standalone attempts separately
from shared `already_sampled` conflicts. Verify journal identities, delivery
latency and continued single ownership after restart.

To reverse, replace the assignment with `{}` under the same exclusive lock,
verify shared writes have drained and restore the saved standalone jobs for
the next unowned minute. Arrange the same handback or an approved extension
before expiry. Record any missed minutes without backfilling. Leave stock
collection and the web service running throughout.

#### Measure normal shared scheduling

For an approved diagnostic window on a multi-scope board-wide sender, set
`TASKBOARD_SENDER_COUNTS=1` on the worker at startup. Leave
`TASKBOARD_SENDER_TIMING_RECIPIENT` unset. Timing uses the legacy poll path
and disables these counters. No board setting or enrollment changes are needed.
Remove the opt-in at the next authorized restart to stop collecting counts.

Read only `scheduler_counts` from the private status file for analysis. Verify
the same PID, release and service group at both endpoints. Subtract cumulative
`events` values, treating absent keys as zero. Each iteration can skip, find
delivery disabled or run a tick. Errors can interrupt these steps. A tick can
call the Inbox selector multiple times, including preflight. Compare
`selector_calls`, `selector_returns` and `members` separately. Members count
repeated results, including retries. Use receipts to measure accepted delivery.
A poll records the first applicable reason (missing snapshot, initial or reset,
shared change, owner change, deadline). Reset counts distinguish enrollment,
retry, other non-idle results, pending work, backlog and transient errors.

Divide the change in `parent_cpu_ns` by the change in `monotonic_ns` for parent
cores. Compare with whole-service CPU only over matching monotonic endpoints.
If endpoints or group membership differ, leave the child share unknown.
When supported, `children_cpu_ns` reports cumulative CPU for all children
reaped by this process. Missing or null means unavailable. Take one delta per
process across snapshots from the same invocation. Discard resets, gaps and
windows with nonzero `events.launches_in_flight` at either edge on older
builds. The API sender starts no Raft child. Its optional counters record
`context_reads`, `presence_reads` and `presence_failures`. Keep the private
status file local because its scope rows identify recipients.

The same opt-in totals measure overlap for ordinary board-wide wake delivery.
Quiet Inbox, recovery and Online trials are excluded. Read `wake_trackers`
as an absolute total after startup. It counts distinct enrolled subjects
registered for ordinary wake measurement in this process, even before a fetch.
Re-registration and gate resets do not increase it. Zero means no registered
population. With a positive total, a zero change in `presence_reads` means
the board was never fetched during the interval.

For the same interval, add the changes in `wake_observations` and
`wake_unusable` to count scope observations. Each tracked scope contributes
once per fetch, including fresh checks, unless a reset invalidated the
in-flight fetch. Cache hits and profile fallbacks add no observations.
`wake_id_matches` counts explicit matches regardless of activity.
`wake_id_missing` counts unique rows with an absent or null ID, including
busy recipients. Subtract both from total scope observations for other
unusable identity evidence such as mismatches, ambiguous or absent rows
and failed reads. A zero denominator leaves identity coverage unknown.

`wake_observations` counts matching Idle rows
with an explicit enrolled ID. `wake_unusable` counts other rows or unavailable
snapshots. `wake_invalidations` counts discarded runs of observations, including
empty scans, pause changes, gate resets and gaps of at least 20 seconds.

`wake_cold` counts new work entering an unsampled gate once per episode.
The first final presence check contributes to `wake_veto` if denied or
`wake_eligible` if allowed with continuous evidence. `wake_unknown` covers
missing or interrupted evidence and resets before the check. Unresolved
episodes can cross reporting windows. Only eligible episodes contribute to
`wake_potential_seconds`, the span of observed Idle at first demand rounded
down to whole ten-second polls and capped at 30 seconds per episode. Zero
includes boards with no prior observations. This estimate cannot establish
that earlier authorization would have passed or that a delivery occurred.

#### Raft presence binding

Set `TASKBOARD_RAFT_AGENT_CREDENTIAL_FILE` to the absolute path of the
existing operator-owned private Raft profile credential.json (CLI 1.25.19,
schema 1). Keep the separate delivery app grant unchanged. The sender checks
the fixed https://api.raft.build origin, server ID, slug and agent ID at
startup using GET /internal/agent-api/context. Missing or mismatched identity
blocks startup. There is no CLI fallback.

The shared scheduler reads one board snapshot filtered to configured agents.
Changed work and deadlines trigger selection. Unchanged scopes stagger
their 60-second safety checks across ten-second polls. Each recipient keeps
a separate journal and a fresh eligibility check before dispatch.

A pending board poll reads GET /internal/agent-api/server once for concurrent
observers and selects only the enrolled handles. Every credited sample must match the
enrolled subject. When an eligible row lacks an ID, the sender verifies the
handle through GET /internal/agent-api/profile for that sample and counts
it in `profile_reads`. Failed or ambiguous observations clear eligibility. The final authorization always reads again.
An empty board no longer builds Idle credit. With a ten-second poll a new
ordinary wake needs 30 seconds of observed eligibility after detection,
typically 30–40 seconds from arrival plus read and scheduling time. Quiet
Inbox delivery and paced recovery retain their separate rules.

#### Restore the checked worker

For an approved worker-only restore, stage a manifest-verified copy of the
checked retained artifact in a private recovery directory. Place its original
release metadata as `active-release.json` alongside the artifact directory.
Use `--notification-worker-pin <absolute release directory> <manifest SHA-256>
<Git commit>` on the existing notification unit’s operator command for the
recovery window. The launcher verifies the pinned files and metadata, then
reads the app binding from the selected serving process. Use the existing scope
configuration and journal paths. Stop the current worker and verify that it has
exited before starting the retained one. Compare the unit PID, manifest,
enrolled scopes and signed running revision to the checked recovery plan.
Remove the recovery argument before re-enabling automatic worker refresh.

After the initial checked handover passes, add `notification_worker` to the
existing deploy configuration with `unit` set to the notification unit name and
`status` set to its absolute private status-file path. Set `scope_config` to the
same absolute scope configuration path used by the service unit. The checked
release waits for the candidate web mount before restarting the notification
unit. It verifies the worker PID, manifest, and exact configured scope set.
A configured scope with a stopped subscription or grant remains in the report
as inactive. If the
worker check fails, the slot transaction restores the previous web release and
verifies that its worker is running. Normal upgrades reuse existing sender state
throughout. A deliberately stopped scope remains stopped. Keep the rollout
setting off during the first migration until the prior and next release can both
start the unit.

## Signed delivery latency

Use a signed Taskboard session for a known recipient or project manager. Verify the expected receipt and timestamps independently. Use a UTC range that contains them, with the same project scope in both commands. In this example, a Ready source has a recorded eligibility timestamp, an App acceptance, and a linked signed Start.

```sh
set -o pipefail
tasks --shared --url "$mount_url" api \
  "/api/v1/raft/stats-delivery-latency?project=T&from=$window_start&to=$window_end" |
  python -B tools/release/check_delivery_latency.py \
    --project T --from "$window_start" --to "$window_end" --carrier raft_app --kind ready \
    --expect eligible_to_acceptance --expect acceptance_to_pickup > delivery-latency.json
```

For All projects, send `scope=all` to the API and `--all` to the check. Add `--expect acceptance_to_delivery` when the verified receipt also has an observed delivery timestamp. An `unexpected_zero_delivery_latency` receipt is an incident cue for the verified scope and time range. Link the opaque control reference and mounted revision in the Stats incident.

## SQLite operator commands

Use `tasks --db PATH` for SQLite administration. Remove the redundant `--offline` argument from installed commands before switching to a CLI that omits it. The shorter invocation works on the previous release too. Keep the package manager’s offline build flags.

Update the installed recurring and deferral service units and reload the service manager. Keep the same database, user, environment and schedules. Check the effective commands and successful exits on both ordinary timers. Update the release runner and compatibility fixture together. Verify project registration on a disposable fixture and check that the next ordinary deployment records its release event once.

## Rehearse an explicit fallback on SQLite 0020

Use `tools/release/select_fallback.py` separately from startup and rotation.
The disposable rehearsal needs a private operator config, two running slots,
normal checked-main receipts for both builds, and a 0020 copy that both builds
can read. Retry receipts are outside this procedure. Keep release reporting
off and suspend release waits and source edits for the fallback window.
The action does not enforce those user-workflow pauses.

Record each slot's full commit, manifest SHA-256, port, unit and current PID
from the approved pair. The source must be selected and the fallback must be
its recorded predecessor. Run once with the operator interpreter on the fixture.

```sh
"$operator_python" -E -B tools/release/select_fallback.py --config "$fixture_config" \
  --worker-plan "$private_fixture_plan" \
  --source "$source_commit" "$source_manifest" "$source_port" "$source_unit" "$source_pid" \
  --fallback "$prior_commit" "$prior_manifest" "$prior_port" "$prior_unit" "$prior_pid"
```

For this offline prototype, supply an owner-only JSON plan independently
of the web receipts. Use the worker’s own checked release `directory`,
`manifest`, `commit`, service `unit`, `pid`, monotonic `start_us` and
`invocation_id`. Pin the absolute `scope_config` and `status` paths,
`scope_sha256` of the scope file, expected `enrolled` count and positive
integer age limits `max_status_seconds` and `max_scope_seconds`. The fixture's
age limits are test inputs only. Keep the same plan through selection.

For the packaged managed unit, add `"managed": true` to the private plan.
Use the installed selector beside `operator_deploy.py` and the same absolute
configuration path as the unit. Pin the source release's immutable directory
under `releases`, its manifest and commit, and the running sender's identity.
Use the managed `notification_worker` configuration alone. The verifier
requires a separate `approved_roster` array in the private plan for the exact
17 or 18 board recipients. Record each approved `server`, agent `recipient`,
ledger `owner` (including legacy keys), and original `journal` and `lock` as
[device major, device minor, inode] triples. Use independent enrollment
records. Never derive approval from the current scope file or the count.
A new recipient requires a separately approved plan. To restore the prior
roster, retain the original plan, journals and pending receipts.

Before and after selection the verifier checks the ledger identity, sender
journal binding and original files for every recipient, plus the live
exclusive locks including the ledger schedule lock when enabled.
The process command retains the `current` path while the serving pointer
moves. The sender must keep its original process identity and report its
original build. If it restarts, stop and reconcile the replacement separately.
Omit `managed` for an independent worker with a literal
`--notification-worker-pin`. Missing pins never select managed mode.

The worker check compares the loaded unit command, process, original receipt,
manifest, fresh board-wide roster and each journal lock owner. It reads
lock identities without opening journal contents. A missing plan or
unverifiable worker blocks selection even when the deploy configuration
omits automatic worker refresh. This prototype covers active board-wide
scopes only. It does not change ordinary deployment or restart the sender.

Keep the JSON output private. The hosted queue and release locks cover the
checks, selector change, current symlink, publication of the predecessor's
original build and deployment times, and final readback. SQLite checks can
briefly contend with writers. The command never restores a backup, downgrades
the ledger, starts a process in either slot, restarts the notification worker
or retries selection.

Only `selected` exits zero. A configuration or lock refusal precedes selection.
A failed preflight leaves the selection alone. On `partial`, stop and reconcile
the selector, current path, metadata, both release pins and PIDs, direct and
routed health and revision, routed release identity and worker. A null check
means the observation failed. The revision hash indicates board readiness.
Use the routed release commit and timestamps for build identity. A standby
may have no public identity until its metadata is published. A worker that drifts from
its independent pin requires reconciliation even when routing succeeded.
Do not infer restoration or retry from a nonzero exit.

### Signed read while the SQLite writer gate is closed

Use `staged_read.probe` only in the private host's closed branch of
`signed_read`, after WriterFence has verified the marker and excluded writers.
Keep open-owner recovery on the running owner's normal signed path.

Run a trusted local wrapper once per attempt with
`slots.python -I -B /absolute/path/to/private_wrapper.py`. Import
`staged_read` from the reviewed operator's `tools/release` directory before
importing any board packages. Pass the verified target directory, target
binding and literal `True`, with the following keyword arguments.

- Set `candidate` from the marker's manifest digest, independently of the path.
- Read `public_url`, `portal_token`, `api_origin`, `server_id`, `client_id`
  and `client_secret` from the authorized local board configuration.
- Pin `subject` to an approved registered Raft agent and `project` to the
  intended project. Supply `issue_code` as a local callable that obtains a
  fresh one-use agent authorization code for the board app. A missing
  issuer or unapproved identity blocks this check. Never use a sender,
  browser session or portal identity as the agent.

The probe uses the staged server's in-memory Raft login with live OAuth
exchange and userinfo, then reads permissions through the mounted WSGI
application against read-only SQLite. No HTTP listener is started. Keep
credentials out of arguments, manifests, logs and responses. Discard all
child output. Return literal True only if the probe returned True and the
child exited cleanly. Fail closed on timeout, interruption or error. Retry
in a new process under renewed exclusion with a fresh code.
