---
name: taskboard-upgrade
description: Plan, rehearse, verify, or recover an upgrade of an existing Taskboard installation using SQLite or PostgreSQL. Use for release changes and upgrade failures.
---

# Taskboard Upgrade

Use the existing installation and its authorized operator. Start with the
recovery steps if an attempted upgrade has already failed. For a first
installation, follow the [installation guide](../../docs/taskboard/SETUP.md).
Use the [ticket workflow](../taskboard/references/ticket-workflow.md) to link the request, record an operator or human dependency, and close the upgrade after verified readback.

Match the work to the requested stage. For planning only, return the release
pair, checks, cutover and recovery plan. For a rehearsal, verify on a restored
copy. For an authorized upgrade, follow the operator handoff through live
readback and record the result. Keep independent compatibility checks on
separate disposable copies.

## Identify the release pair and installation

- Record the running source build and approved target as full commits or
  artifact digests. A checkout's HEAD identifies its files. Use the running
  service, launcher, or mounted release receipt to verify which build serves
  the board. When available, read `GET <mount>/api/v1/release`. If it lacks
  metadata, use the operator's installation record or build manifest.
- Identify whether you are upgrading a [shared server](../../docs/taskboard/SHARED-BOARD.md) through its ordinary service management or the
  [managed Pi release path](../../tools/release/README.md#run-protected-github-main-deployments-on-pi).
  Record the SQLite ledger path or PostgreSQL database and schema, service
  owner, gateway mount, and identity and session configuration. Keep secrets
  in the existing private runtime configuration.
- Read the [development log](../../docs/taskboard/DEVELOPMENT_LOG.md) and
  operator instructions for the exact release pair. When the target ships
  `taskboard-migrate`, use its [database upgrade procedure](../../docs/taskboard/operators/DATABASE-MIGRATIONS.md)
  before starting the target on an existing shared ledger. Rehearse with the
  target release's tool against the restored copy. Keep a database-engine move
  separate from an in-place upgrade.
  Use the [explicit SQLite-to-PostgreSQL import](../../docs/taskboard/SHARED-BOARD.md#use-a-postgresql-ledger)
  only when that move is the task.

## Back up and rehearse

- Agree on a cutover window and how to account for writes between the
  backup and cutover. Take a recoverable backup of the right ledger and keep
  the prior code, deployment configuration, and any external session or asset
  data needed for recovery. Preserve the backup independently of the target.
- Follow the backend's [backup and rehearsal steps](references/database-rehearsal.md).
  Restore to a disposable destination and compare known project, ticket,
  association and Activity records with the source. Match the production
  database type, relevant features, and release pair during rehearsal. Keep
  the copied service isolated from production identities and wake or sync jobs.
- If the release changes scheduling, record an existing schedule ID, cadence,
  next due time, and recent run outcomes and ticket links. Record which process
  issues recurring work and whether Ready delivery is enabled. Include an active
  goal with a saved review time or date-only deadline when the release changes
  goals. Use these records to compare the restored copy before and after upgrade.
- Start the target on the restored copy using the installation's real startup
  path. Run the checks below using fictional data and a synthetic signed
  session where the installation supports sign-in. For an isolated shared
  server, use a fixture identity provider and the actual client where possible.
  [Release compatibility fixtures](../../docs/taskboard/RELEASE-COMPATIBILITY.md)
  show this pattern. Rehearse re-opening the restored source with the previous
  release. If rollback would retain the upgraded ledger, verify
  previous-release reads on a separate upgraded copy too. Require a verified
  recovery path before changing the live board.

## Upgrade and read back

- Recheck the running build and backup after writes are quiesced or the agreed
  final restore point is taken. Capture a timestamped baseline on the existing
  board. Use the signed session to record a known actor, project, ticket and its owner,
  current step, and Activity.
  Let the authorized operator apply the target through the rehearsed path.
  Keep ordinary writes paused or covered by the agreed cutover plan through
  verification.
- Check `GET <mount>/healthz` and the release identity. On a Raft-connected
  board, run `./tasks context` and `./tasks show "$taskboard_ticket"`
  with the verified session for that board. For OpenID Connect, sign in to
  the mounted board with a known member and open the same ticket and its
  Activity. Compare the board, actor and project, the ticket's owner and current
  step, and its linked Activity or decision with the pre-cutover live baseline.
  Exercise the changed feature on a disposable ticket in the rehearsal. [Taskboard CLI](../../docs/taskboard/SHARED-BOARD.md#use-the-shared-cli)
- For a recurring-work change, compare the schedule and run history with the
  baseline. In rehearsal, exercise a due run, retry, and restart. Verify the
  resulting ticket, Ready event, and run outcome. On the live board, check the
  first naturally due run and its Ready event. When Ready delivery is enabled,
  verify the received cue separately. [Recurring work](../../docs/taskboard/SHARED-BOARD.md#recurring-work)
- For ticket-first recurrence, preview each candidate with
  `tasks recurring-show R-1` using its actual R-number. On the
  restored copy, settle open issued tickets, pause and adopt. Verify the
  receipt names one parked ticket and retrying preserves its ID. Resume at
  the intended UTC slot. Verify one Ready event, the completed outcome,
  **Last reviewed**, and old run links in Activity. For rollback after
  adoption, stop the scheduler and verify the prior build against the
  pre-adoption restore. [Operator procedure](../../docs/taskboard/operators/DATABASE-MIGRATIONS.md)
- For a goal-review change, compare the saved Pacific review time and date-only
  deadline with the baseline. Existing review times use the same ledger row,
  so they carry forward on startup. Check the next slot across a Pacific clock
  change, and verify that a completed review on the current Pacific date
  suppresses that day's slot. If an older date reminder and a daily time
  coexist, only the daily reminder should enter Inbox. Confirm that pause or
  cancel keeps the legacy date in Activity without restoring it to Inbox.
  Rehearse pause, resume, and cancel on an owned sample goal. Check the due cue, a missing wake receipt, signed Inbox catch-up,
  Start, and one recorded outcome on the existing goal ticket. After restart,
  verify the same slot is issued once.
  [Goal wakes](../../docs/taskboard/READY-CHECKPOINT.md#goal-wakes)
- For Keep exploring, verify that an existing standing goal retains one pass
  and its review time after upgrade. On the restored copy, opt in on a
  fictional goal, record two distinct passes, then park after a criterion
  is met. Restart and verify the same goal stays parked until its next daily
  review. Read the mode and criterion back from the owner's signed session.
  [Setting and examples](../../docs/taskboard/AGENT-STARTUP.md#keep-exploring-a-standing-goal)
- When the target adds Goal health, prompt your agents to attach **On track**
  or **At risk** with a reason and next action to each Goal Review. Check any
  project Review prompt overrides. Verify a saved assessment, its Review link
  in Reports, and the **Overdue** display for an open goal past its deadline.
  Preserve existing schedules and Review history.
  [Goal Review instructions](../../docs/taskboard/AGENT-STARTUP.md#record-explore-and-scheduled-review)
- When the target adds the Knowledge browser, sign in and open an existing
  Knowledge bookmark. Check that its entry still opens, then expand the
  entry’s area and a nested directory. Verify an available index, an unfiled
  entry, and denial of a restricted entry with an identity outside its project.
- For the unified human Inbox, sign in and open Inbox or a saved Notifications
  or Needs me link. Check the same project and exact request. Verify Questions,
  direct FYIs, and followed ticket updates in the new filters. Existing read
  receipts, answer history, and dates carry forward. Answer an older request
  without choices in writing. Update senders to provide explicit choices for
  new Questions. Taskboard adds Other. Verify Mark read and Defer on a followed
  update. Check the browser notification settings if you want alerts for
  followed tickets. Existing Question and FYI alert defaults carry forward.
- For a Local DRI project-access change, confirm the existing identity,
  creator and default project after upgrade. With that same signed identity,
  read one existing ticket in the default project and one in an explicitly
  selected accessible project. Rehearse a write in both projects and verify
  that an inaccessible project stays denied. The existing local handoff
  watcher keeps its project and requester binding. [Local DRI access](../../docs/taskboard/LOCAL-DRI.md#work-in-the-registered-project)
- Record the observed release pair, backup and restore receipt, signed read
  results, and any remaining verification on the upgrade ticket. Hand the
  operator the status and next action if the upgrade is blocked.

## Recover after the first failure

- Treat a failed signed read as a failed upgrade even when health passes.
  Record the first failing stage and timestamp, the redacted status or error,
  and the actual active build. Capture the relevant service journal or
  activation receipt before another attempt can change it. Use the baseline
  and logs to distinguish a session, permission or routing problem from an
  application or ledger error. Ask the operator to stop retries and hold or
  re-establish write quiescence. Preserve the failed ledger separately from
  the pre-upgrade backup.
- Reproduce the failure and proposed recovery on a copy. Roll back code only
  when the prior build is verified against the resulting ledger. If recovery
  needs a restored ledger, restore the verified backup to a separate
  destination. Reconcile and verify writes made after the backup before
  switching. If writes cannot be recovered, keep the switch pending for an
  explicit operator decision. For managed Pi releases, reconcile the result and
  activation journal using the [release runbook](../../tools/release/README.md#run-protected-github-main-deployments-on-pi).
- Confirm recovered service and data with the affected operator. Repeat the
  signed or local checks before reopening writes, and link the evidence before
  closing the incident.
