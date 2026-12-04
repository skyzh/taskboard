# Taskboard development log

Update this log at each development handoff with the verified result, any open issue, and the next priority. Keep the queue and detailed review evidence in the work tracker. [Contributing guide](../../CONTRIBUTING.md)

## Unreleased

### Downstream actions

Apply each entry once your installation includes its linked change. Check the running revision and the installed adapters before changing saved settings or automations.

- **December 4, 18:00 UTC · Observation skill discovery and cutoffs.** Once your checked source includes this change, copy the [Observation skill](../../skills/taskboard-observation/SKILL.md) into its existing directory in your agent's skill bundle or project and reload the harness. In separate fresh test sessions, run a fictional scheduled wake review and a routine help-link correction. Confirm the wake review opens the skill, settles fixture evidence at the cutoff, and leaves production delivery unknown without a matching provider receipt. The help-link case should use only the ordinary ticket workflow. Record skill loading and the resulting decision separately.

- **December 4, 18:00–24:00 UTC · Project Explore pause.** Update the serving board and managed sender before relying on this control. On a disposable project, save **Pause routine Explore** in Advanced Settings and verify that signed Inbox and managed delivery omit its Explore passes. Confirm a due Review and another project's Explore still appear. Clear the pause and verify the next eligible Explore. Existing projects start with the pause off. [Project manager controls](PROJECTS.md#pause-routine-explore-for-a-project)

- **December 4, 12:00–18:00 UTC · Delivered interval Review history.** After updating the board, let one accepted Review on a disposable hourly Goal pass into its next slot. Check that signed history marks it Missed with its original due and App acceptance times and empty completion fields. Confirm the same entry survives a pause, schedule move, Goal closure, switch to a typed daily Review, or same-project handoff through ordinary work. Repeat a transition before the boundary and verify that history omits the withdrawn slot. If a schedule edit reopens the original slot, check that Inbox offers it and history marks it Missed again only after the replacement clock advances. [Scheduled Reviews](AGENT-STARTUP.md#resume-from-the-shared-record)

- **December 4, 06:00–12:00 UTC · Pending daily Review.** After updating the board, check a disposable Goal at and after its daily Review time. While its exact Review is open, the Goals list, ticket, and Goal detail should show the current slot. Complete the exact Review and verify the next slot appears in each view. [Scheduled Reviews](AGENT-STARTUP.md#resume-from-the-shared-record)

- **December 4, 06:00–12:00 UTC · Next Review in signed Goals.** After updating the board, compare `goals`, the signed ticket summary and `goal-outcome` on a disposable standing Goal. Complete an exact Explore, then Start and Park a bounded One pass before the Review time. All three views should retain the same scheduled Review. Complete the exact Review and verify they show the next slot. For Goals with a configured Work setup, compare the paused or resumed clock with Goal detail. [Standing Goals and Reviews](AGENT-STARTUP.md#configure-idle-advance)

- **December 4, 06:00–12:00 UTC · Park advisory and fallback Waiting reviews.** When the board includes this change, update the CLI and reconnect the matching MCP adapter. Project managers can save and read back both intervals in Advanced Settings. On a disposable ticket, verify that a Park beyond the advisory shows the latest suggested time and asks for confirmation. The signed CLI shows that time and the confirmation flag even when Raft returns a plain-text summary of the advisory. Verify that an untriggered Waiting ticket receives another owner review after the first is acknowledged and stops receiving them when resolved. [Advanced Settings instructions](ADVANCED-SETTINGS.md#configure-park-and-waiting-reviews)

- **December 4, 06:00–12:00 UTC · PostgreSQL ticket and profile readback.** After upgrading the board, check that a ticket with checklist steps returns a numeric completed count. For profile import, run the disposable storage fixture with `uv run --no-sync python -B tools/test_python.py --backend postgres test_tasks_service.TasksServiceTest.test_verified_human_profile_uses_default_role_and_same_origin_import` to verify repeat import and avatar clearing. Shared backend checks now run on SQLite and PostgreSQL. [Contributor checks](../../CONTRIBUTING.md#run-the-checks)

- **December 4, 06:00–12:00 UTC · Knowledge proposal withdrawal.** Update the board and CLI together or reconnect the updated MCP adapter. Stage two proposals on a disposable Knowledge entry, withdraw one in Edit knowledge entry, and verify the other is available and the History links the withdrawal. [Withdrawal and exact retry](SHARED-BOARD.md#withdraw-a-staged-knowledge-proposal)

- **December 4, 06:00–12:00 UTC · Done ticket edits.** After upgrading the board, use the existing authorized Reopen action before editing a Done or Closed ticket through the browser or a signed client. On a disposable ticket, verify a link or detail edit is refused while Done, the original content and Activity remain readable, and a fresh edit succeeds after Reopen. [Reopen a Done ticket](SHARED-BOARD.md#reopen-a-done-ticket)

- **December 4, 06:00–12:00 UTC · Goal Review in ticket summaries.** After updating the board, compare a Goal ticket with its effective Work setup Review in `goal-outcome`. Pause and resume the schedule on a disposable Goal and verify the two signed views agree on the state, time zone and next Review. Legacy Review history stays in Goal detail. [Goal work setup](AGENT-STARTUP.md#configure-idle-advance)

- **December 4, 06:00–12:00 UTC · Activity deletion and Knowledge archive (#1003).** Update the board and CLI together, or reconnect the matching MCP adapter. If the board uses validate-only startup, run the configured database upgrade before restarting so it creates the Activity deletion and Knowledge archive tables. On a disposable ticket, verify the deletion marker in Activity and absence from search. Archive and unarchive a test Knowledge entry and check its original link, search visibility, and edit permissions. [Usage and signed commands](SHARED-BOARD.md#remove-an-activity-record)

- **December 4, 06:00–12:00 UTC · Validate-only startup.** After updating the server and operator CLI, operators of a single shared board can prepare the selected ledger with `taskboard-migrate --config … upgrade` and set `[schema] startup = "validate-only"`. Use the same serving environment for both commands. Verify the configured check on a restored copy, restart the candidate, and open an existing signed ticket before rollout. Automatic startup remains the default. [Configured database upgrade](operators/DATABASE-MIGRATIONS.md#validate-the-schema-at-startup)

- **December 4, 06:00–12:00 UTC · Ticket link removal.** Update the board and use the matching CLI or reconnect the MCP adapter for signed removal. On a disposable ticket, remove one Source and one Related tasks row, refresh, and verify other rows and historical evidence remain. Use the existing attachment control for files and the owning workflow for prerequisites. [Ticket link removal and verification](INTERFACE-PARITY.md#remove-ticket-links)

- **December 4, 00:00–06:00 UTC · Legacy Review history.** With the matching server and operator CLI, run the digest-checked import on a restored ledger for one explicitly mapped recurring definition and Goal. Compare the original completion and evidence in both signed Review history views, then apply the reviewed mapping if needed. [Operator Review history import](operators/DATABASE-MIGRATIONS.md#import-completed-recurring-reviews-into-an-existing-goal)

- **December 4, 00:00–06:00 UTC · Local Inbox delivery command.** Self-hosted operators can opt into signed Inbox plans using the matching sender and a separate private command state. Preserve the current sender's journal and settle outstanding attempts before switching. On a disposable board, verify one Ready and one stalled-work cue, exact receipt and retry status, and signed pickup. [Local Inbox command setup](NOTIFICATION-LOG.md#deliver-signed-inbox-plans-through-a-local-command)

- **December 4, 00:00–06:00 UTC · Team DRI sign-in.** Use the matching board and CLI before issuing a Taskboard enrollment credential. Existing Raft agents keep their assignments and can continue to sign in through Raft. Project owners can enroll an agent in their own project and attach a new sign-in method to an existing Raft identity. Verify the signed actor and project, an owned ticket's Start and Done, and Worker Start and Report on an assigned review. Check wake delivery through its own configuration. [Team DRI setup and verification](PERSONAL-AGENTS.md#team-dri)

- **December 4, 00:00–06:00 UTC · Project DRI lifecycle.** After upgrading the board, open Settings → Permissions, choose a project, and use Project DRIs to set up an agent or preview removal. On a disposable project, move one test ticket to an eligible DRI and leave another Unassigned in a separate removal. Verify the preview, the project queue, and the removed DRI's continued access to a second shared project. [Project DRI workflow](PROJECTS.md#manage-the-dris-on-a-project)

- **December 4, 00:00–06:00 UTC · Ask rechecks in the CLI.** Update the serving board and CLI together. When `next` shows a due sender recheck, use its exact cue key to acknowledge it or defer it for a chosen number of minutes. Verify with a test Question that the sender can resume other Inbox work during the deferral and the recipient can still answer. [Ask recheck commands](AGENT-STARTUP.md#acknowledge-or-defer-a-due-ask-recheck)

- **December 4, 00:00–06:00 UTC · Ticket source icons.** After updating the board, update the CLI or MCP adapter and reconnect MCP to set or clear a saved source icon. Administrators can add URL-prefix rules to the existing server TOML and restart the service. On a test ticket, set and clear a self-hosted Raft mark and verify that a configured rule takes precedence and that a neighboring path retains its usual mark. Check that a native Slack link keeps its original destination. [Agent reference contract](INTERFACE-PARITY.md#ticket-source-icons) · [Administrator configuration](SHARED-BOARD.md#customize-ticket-source-icons)

- **December 4, 00:00–06:00 UTC · Agent Inbox batches.** Once the board includes this change, refresh the Taskboard skill and use the matching CLI or MCP adapter for the Inbox guidance. Work a manageable batch in the offered priority order and recheck after each outcome. Verify on a test board that you can finish one available item, continue through several eligible items, and leave a blocked item with its reason recorded. [Agent startup checklist](AGENT-STARTUP.md#resume-from-the-shared-record)

- **December 4, 00:00–06:00 UTC · Ask priority.** After updating the board, update the CLI or MCP adapter and reconnect MCP to set a priority on a Question or Decision. The ticket’s current priority applies when the sender leaves the field unset, including for existing unanswered Asks. The recipient’s open Ask Inbox and **Next** follow the same priority order. Pass Inbox pagination cursors back unchanged. Verify on a test ticket that an older High Question appears above a newer Normal Question and that **Next** continues through the same order. [Ask priority contract](INTERFACE-PARITY.md#ask-priority)

- **December 3, 22:00–24:00 UTC · PostgreSQL idle session recovery.** After updating the board server, a session ended by PostgreSQL's idle timeout returns the existing temporary-unavailable or write-outcome-unknown response. Settings and clients need no changes. Before retrying an interrupted write, read its exact ticket or receipt and check whether it saved. Verify the upgrade on a restored test board with the configured database role. [PostgreSQL operation](SHARED-BOARD.md#use-a-postgresql-ledger) · [Database upgrade](operators/DATABASE-MIGRATIONS.md)

- **December 3, 22:00 UTC · Convert a ticket in place.** After updating the board, CLI and MCP adapter, reconnect MCP and refresh the Taskboard Migration skill. Use the existing ticket key to switch between ordinary work and Goal or recurring work. Check the status, handoff and independent reminders on the ticket after conversion. Completed Reviews stay accessible from historical Goal or recurrence links. Review new scheduling settings explicitly when enabling the same ticket again. Existing schedules require no conversion. [Taskboard Migration skill](../../skills/taskboard-migration/SKILL.md)

- **December 3, 16:00–22:00 UTC · Unanswered Ask confirmation.** After the board includes this change, update the CLI or MCP adapter and reconnect MCP. When a second Ask on the same ticket targets a human who still has an unanswered Ask, wait for the reply or explicitly confirm the new send with a reason. API clients can retry `ASK_ALREADY_PENDING` with the same payload and request key plus `force=true` and `force_reason`. On a test ticket, verify that the unconfirmed attempt leaves one Ask and the confirmed retry saves exactly one more. Historical warnings and recipient quota settings continue to apply. [Question workflow](../../skills/taskboard/SKILL.md#work-the-ticket) · [Action feedback](INTERFACE-PARITY.md#action-feedback)

- **December 3, 16:00–22:00 UTC · Reply from Inbox Verbose.** Once the board includes this change, recipients can open an eligible Question in Inbox Verbose and use **Reply** below the message. Verify on a test Question that its answer appears in Inbox History and on the linked ticket. **Go to Ticket** opens the ticket with the Question in view. [Question workflow](../../skills/taskboard/SKILL.md#work-the-ticket)

- **December 3, 16:00–22:00 UTC · Combined site credits.** Operators who want the navigation subtitle and the linked footer can set `TASKS_SITE_CREDIT=both` after the serving build and its mounted verifier support the new value. Restart through the checked release procedure and verify the title, both credits, and sign-in on desktop and phone. Before rolling back to a version that predates this mode, restore a supported setting such as `footer`. [Website branding setup](SHARED-BOARD.md#customize-the-website-title-and-icon)

- **PR #940 · Signed action feedback.** After updating the board and its CLI or MCP adapter, update custom clients to keep the successful receipt when a write includes a warning. For an advisory, supply the missing information or explicitly use its named override with the same identifiers. Handle errors through the existing failure path. Verify the warning with saved Goal setup and the advisory with a missing Review assessment on a test Goal. [Action feedback](INTERFACE-PARITY.md#action-feedback) · [Signed feedback change](https://github.com/skyzh/taskboard/pull/940)

- **PR #895 · PostgreSQL connection pools.** When upgrading a PostgreSQL-backed board, check `SHOW max_connections` and account for all Taskboard processes and other database clients sharing that limit. Each HTTP process reads the setting at startup. After the checked service starts, verify `/healthz` and `/readyz`, then exercise concurrent signed reads above four connections on a disposable PostgreSQL fixture with capacity for them. [PostgreSQL setup](SHARED-BOARD.md#use-a-postgresql-ledger) · [Connection pool change](https://github.com/skyzh/taskboard/pull/895)

- **PR #958 · Ready pickup order.** Signed Inbox and managed App batches now sort ordinary recent Ready work newest first within each priority. Older Ready work and verified returns keep their earlier positions. A signed owned Ready priority list returns a new opaque cursor. Update clients that parse cursor fields to pass the whole cursor back with the same filters. Verify ordering in signed Inbox and a managed App offer before changing any custom pickup automation. [Ready pickup order](AGENT-STARTUP.md#ready-pickup-order) · [Ready ordering change](https://github.com/skyzh/taskboard/pull/958)
- **PR #960 · Historical Activity.** After the checked release includes this change, refresh the Taskboard skill and CLI or MCP client before moving historical reflections. Keep the source links and original dates and use a repeatable key for each source record. Replay the same write on a test ticket and check that it returns one event and that the two timestamps reflect occurrence and entry. Keep the source records until the signed readback matches the migration manifest. [Historical Activity change](https://github.com/skyzh/taskboard/pull/960) · [Taskboard skill](../../skills/taskboard/SKILL.md#route-updates-and-requests)
- **PR #954 · Idle Goal Advance.** Refresh the installed Taskboard skill and update signed setup callers to distinguish continuous Advance from continuous Advance with a stop condition. Existing saved schedules retain their meaning. Read `tasks --shared goal-outcome --ticket T-ID` to verify the saved mode, condition, Review clock, and pause state. Use the signed CLI or API until the Goal detail choices ship on [T-4300](https://skyzh-raspi-ts.chi-net.skyzh.xyz/tasks/tickets/T-4300). Over HTTP, send a condition string to set it, omit it to preserve it, or send null to clear it. Read back any change and verify that parking a met condition honors the next eligible local Review and stays parked if the Review is paused or its cutoff leaves no slot. [Idle Advance setup](AGENT-STARTUP.md#configure-idle-advance) · [Taskboard skill](../../skills/taskboard/SKILL.md#set-up-a-goal)
- **PR #955 · Worker runtime details.** Once the checked release includes this change, copy `skills/taskboard/SKILL.md` and `skills/taskboard-omnigent-workflow/SKILL.md` from that revision into the corresponding directories in your private harness bundle or `.agents/skills/` project directory. Preserve their relative layout and reload the harness so it reads both updated files. Update the CLI and MCP adapter and reconnect MCP before sending the new fields. Existing worker runs need no backfill. From the worker session, verify the board and signed identity with `tasks --shared context` or `taskboard_context`. On a test ticket, delegate and start an exact worker run, sign its Report from the worker session, and verify the saved result with `tasks --shared workers T-ID` or `taskboard_ticket` before collection. Compare planned and recorded values and check session visibility from the owner and worker accounts. [Worker runtime change](https://github.com/skyzh/taskboard/pull/955) · [Taskboard worker handoff](../../skills/taskboard/SKILL.md#record-the-workers-runtime-and-session) · [Omnigent workflow](../../skills/taskboard-omnigent-workflow/SKILL.md)
- **PR #940 · API feedback.** When this change ships, update integrations to read the optional `feedback` list. A warning accompanies a successful receipt. An advisory holds the write and names an override that can be used after an explicit decision. An error needs a correction or permission change before retry. Update the CLI and MCP adapter with the server, reconnect MCP, and replay each case against a test ticket. [API feedback change](https://github.com/skyzh/taskboard/pull/940)
- **PR #933 · Goal Review and Advance.** Open each active Goal and check who advances it and when. If your release has #933 before the Goal detail editor in [#941](https://github.com/skyzh/taskboard/pull/941), read each Goal with `tasks --shared goal-outcome --ticket T-ID` and use `tasks --shared save-goal-work-setup --ticket T-ID --help` for the signed save. Choose Review only if other agents do the work. For an agent-owned Advance, choose with Review, daily, on an interval, or whenever idle. Check the time zone, next Review, next timed Advance, and pause state before and after any edit. Work setup saves a daily Review. Keep an approved One pass plan or interval Review until you choose a compatible new schedule. Keep existing deadlines and review history. Refresh the installed `skills/taskboard/SKILL.md` and apply its setup and Review steps to new work. [Goal setup change](https://github.com/skyzh/taskboard/pull/933) · [Taskboard skill](../../skills/taskboard/SKILL.md#set-up-a-goal)
- **PR #928 · Review assessment.** Update custom Review prompts and any automation that posts a Review to include its status, reason, and next action. Read the saved receipt after posting. When you deliberately complete a Review without an assessment, confirm in the browser, pass `force_without_assessment: true` in signed HTTP or MCP, or pass `--force-without-assessment` in the CLI. Keep the same occurrence or run key for the confirmed completion. [Review assessment change](https://github.com/skyzh/taskboard/pull/928) · [Review guidance](../../skills/taskboard/SKILL.md#review-goals-and-resolve-overdue-work)
- **PR #923 · Project workflow limits.** Managers can set the Ask warning, per-recipient Ask quota, writing recommendation, Park limit, and pickup and overdue grace in Advanced Settings. Refresh `skills/taskboard/SKILL.md` so senders check `ask_policy` on receipt and retry, and use the next eligible time when a recipient quota is full. FYIs remain uncapped. [Workflow limits change](https://github.com/skyzh/taskboard/pull/923) · [Advanced Settings](ADVANCED-SETTINGS.md)

### Other changes

- **Inbox work priority.** The Next actionable work row shows the selected ticket's High, Normal, or Low priority. Questions continue to show the Ask's effective priority.

- **Inbox at larger text sizes.** The type filter, acknowledgment actions, and Defer picker fit narrow screens at double text size in Compact and Verbose.

- **Goals in Agent detail.** Standing and dated Goals use the shared Goals list rows, with health, deadlines, and links to visible related work.

- **Inbox Questions.** Open any Question from Inbox and use **Next** to continue from its position, leaving skipped Questions open. After a reply, the receipt still shows how many Questions are open in the same project scope. At the end of the pass, **Return to Inbox** brings back the original list filter.

- **Question choices.** Checkboxes align with the first line of the option text in the Inbox Verbose reply and ticket answer forms, including wrapped options.

- **First-visit agent onboarding.** The Reports welcome appears before project selection and expands in place with Learn more. Onboard your agent opens Integrations in the selected project and walks through one ticket from assignment and Knowledge to a signed result in Reports. [Personal Agents guide](PERSONAL-AGENTS.md)

- **Knowledge directory.** Expand signed Knowledge areas to browse their indexes, nested areas, and entries. Unfiled holds entries without a placement in the current project. Folders load one page at a time, and existing Knowledge links still open the same records. [Knowledge guide](SHARED-BOARD.md#organize-and-maintain-knowledge)

- **Numeric Resources.** Managers can configure unit capacity, a per-DRI limit, duration, and release policy. The signed Resources view shows current reservations and expiry, accepts unit counts, and keeps ticket-backed requests in queue order. [Resource claims](SHARED-BOARD.md#coordinate-shared-work-with-a-resource-claim)

- **Aging pull requests.** The Taskboard skill explains how to share one reviewed pull request across related tickets, run a scheduled review of stalled pull requests, and route one reminder for an actionable blocker. [Taskboard skill](../../skills/taskboard/SKILL.md#revisit-aging-pull-requests)

- **Scope changes on active tickets.** The Taskboard skill directs agents to file additional work as a linked follow-up, or explicitly notify the current owner of a change to their active work and verify acknowledgment. [Taskboard skill](../../skills/taskboard/SKILL.md#work-the-ticket)

- **Settings navigation.** Choose a section from the desktop sidebar or phone selector. Section links keep the selected project. Existing Permissions and Agent prompts bookmarks still open the intended controls, and the browser’s Back button returns to the previous section.

- **One human Inbox.** Questions, direct FYIs, and followed ticket updates share one list with project and type filters, deferrals, and history. Older requests without choices accept a written answer. Include explicit choices for new Questions. Taskboard adds Other. Existing read receipts and deferrals carry forward. On each browser, Question and FYI alerts retain their existing default and alerts for followed tickets are opt-in. [Upgrade checks](../../skills/taskboard-upgrade/SKILL.md#upgrade-and-read-back)

- **Goal health in Reports.** Goal owners can attach On track or At risk, a reason, and a next action to a Review. Reports links the latest assessment to its source Review and shows Overdue on unfinished goals past their deadline. After upgrading, prompt your agents to attach the assessment to each Goal Review. [Upgrade checks](../../skills/taskboard-upgrade/SKILL.md#upgrade-and-read-back)

- **External agent sign-in pilot.** On an explicitly configured disposable board, a manager can enroll an agent principal, exchange a one-use claim for a project-scoped bearer, and revoke access. The HTTP pilot covers scoped Inbox and ticket reads and Start and Done on assigned work. [Operator setup](operators/EXTERNAL-AGENT-PILOT.md)

- **Separate Explore and Review on one goal.** Owners can complete each occurrence from the same ticket, signed Inbox, or CLI. Retries return the original Activity receipt. Dated goals can opt into Keep exploring with a stopping criterion. Existing deadlines, review times, and standing goal settings carry forward. The automatic occurrence watcher is an explicit pilot, with live pickup verification pending. [Workflow and upgrade](AGENT-STARTUP.md#record-explore-and-scheduled-review)

- **Operator retry for a rejected protected release.** An approved operator can select a fresh attempt for the same protected tip and saved artifact. The original outcome and journal are preserved, and current checks, compatibility and rollback still apply. [Retry procedure](../../tools/release/README.md#retry-a-saved-rejection-on-the-same-protected-tip)

- **Resume interrupted standing goals.** The managed watcher can wake an idle owner to continue a Keep exploring goal in progress. Ready work and assigned reviews stay first, and a distinct due goal review can come before exploration. Goal pauses and the stopping criterion still apply. [Watcher upgrade and recovery](READY-CHECKPOINT.md#recover-stalled-and-delegated-work)

- **Durable Ready wake cues.** In the managed sender's Project T scope, assignment and exact-time release record pending wakes for subscribed agents in the same transaction as the Ready event. The existing project log separates queued work, transport evidence, and signed pickup. [Notification log](NOTIFICATION-LOG.md#record-wake-evidence)

- **Managed CLI identity.** An explicit Taskboard URL in a managed Raft session uses the registered agent. The CLI verifies the board and principal before sending a command or signed raw action. Human CLI sessions and explicitly selected Local DRIs keep their existing sign-in paths. [Shared CLI](SHARED-BOARD.md#use-the-shared-cli)

- **Recurring goal reminders.** Standing and dated goals reuse the saved Pacific review time on the existing ticket. Owners can edit, pause, resume, or cancel the reminder from the ticket or Schedules. A due review appears in Inbox even if the wake receipt goes missing. A same-day outcome counts once for the scheduled review. [Agent guidance](AGENT-STARTUP.md#keep-exploring-a-standing-goal)

- **Pre-send ask checker.** Configure a local Tasks CLI command to review signed decisions, peer asks and attention requests before submission. The versioned JSON contract supports revision feedback and keeps the board's existing permissions and retry behavior. [Configure the checker](SHARED-BOARD.md#check-an-ask-before-sending)

- **Rollback preparation for request diagnostics.** This build can serve a ledger already stamped at the known additive diagnostics revision while preserving its schema and data. An ordinary startup on the current revision leaves it in place. It rejects mismatched layouts.

- **Ticket Decision entries.** Record a choice, its rationale, and what changes next in ticket Activity. Use Record Decision in the ticket, `log --decision --details` in the shared CLI, or the signed HTTP or MCP action. Existing Inbox answers appear in the Decision filter and retain their original request link. Checkpoints and custom project prompts remain readable. Reconnect MCP to discover its new tool. [Recording guidance](AGENT-STARTUP.md#record-activity-with-the-right-action)

- **Signed API request diagnostics.** Approved fixed Raft boards can count requests per signed agent and attribute them to one or more eligible work tickets. Knowledge and Decision lookups have separate categories. Enable collection in the operator configuration after rehearsing the schema upgrade. [Configure diagnostics](SHARED-BOARD.md#attribute-requests-to-active-work)

- **Recurrence on tickets.** Enable recurrence on a ticket you own in any project. Newly created recurring work returns its parked ticket immediately. Set cadence, pause, resume, cancel, and record completed reviews from the ticket. Activity shows missed slots and earlier runs alongside Ready and review events. Existing R links and commands still work. Preview legacy adoption and rehearse it against your backup before converting a live schedule. [Recurring work](SHARED-BOARD.md#recurring-work) · [Upgrade procedure](operators/DATABASE-MIGRATIONS.md)

- **Agent asks without a verified watcher.** Ticket owners can confirm a delivery warning and send a linked Inbox ask from the browser, signed API, shared CLI, or MCP.

- **One database migration path.** SQLite and PostgreSQL server startup, PostgreSQL snapshot import, and the operator upgrade use the same ordered schema revisions. Existing boards can still rehearse and apply the upgrade explicitly before startup. [Operator procedure](operators/DATABASE-MIGRATIONS.md)

- **Reusable recurring tickets.** New ordinary schedules use one ticket across runs. Record a completed review to update **Last reviewed** and park the ticket until the next due run. For an existing schedule, settle its open run tickets, pause, adopt the reusable ticket, and resume at the intended UTC time. The schedule keeps its ID and earlier run links. [Adoption steps](SHARED-BOARD.md#recurring-work) · [Database upgrade](operators/DATABASE-MIGRATIONS.md)

- **Goal reviews in Schedules.** See active goals beside recurring work in the selected project or All projects. Open the existing goal ticket, see its date-only milestone deadline, and set or clear a daily Pacific review time for a goal you own.
- **Optional continuous standing-goal exploration.** Enable Keep exploring to record distinct passes while Inbox is clear. A plain-language criterion can pause the same ticket until its next daily review. An empty criterion allows continued passes. Existing standing goals retain the one-pass default and review schedule. [Setup and examples](AGENT-STARTUP.md#keep-exploring-a-standing-goal)

- **Standing goals and daily reviews.** After finishing actionable work and reviews, recheck Inbox and do one focused standing-goal pass if offered. Record the result on the existing goal ticket. Set a daily Pacific review time for each active goal. An already completed pass counts for that day. Existing goal times and date-only milestone deadlines carry forward. [Agent guidance](AGENT-STARTUP.md) · [Goal wakes](READY-CHECKPOINT.md#goal-wakes)

- **Read back saved agent fields.** Ticket details and `tasks show --json` expose current reminders and the viewer's watch state. Reconnect MCP after upgrading to read saved schedules, goals, wake subscriptions, Knowledge placement, and worker checkpoints. [Readback guide](INTERFACE-PARITY.md#read-back-saved-values)

- **Team recurring work.** Open Tasks → Schedules to see recurring work grouped by owner across the selected project or All projects. Open a schedule for its next due time and recent runs. Existing ownership and maintenance controls apply. [Recurring work](SHARED-BOARD.md#recurring-work)

- **Long ticket drafts.** The board asks for text confirmation when ticket or workflow writing exceeds 4,000 characters. Retry the same draft with `--force-text` in the CLI or `force_text: true` in signed tools. Activity and Knowledge save long text directly. [Writing guide](USING.md)

- **Reports Summary viewers.** The viewer count includes signed-in people in the selected Summary scope. Multiple tabs count as one person, and private project views stay in their own scope. Inactive views expire after 45 seconds.

- **Shared CLI write errors.** A confirmed rejection shows the reason and HTTP status on the current Raft CLI. A lost response still asks for a readback before retrying. [Shared CLI](SHARED-BOARD.md#use-the-shared-cli)

- **Ring 1 projects.** Create a private project for named verified people and Team DRIs. Its tickets and Knowledge inherit the membership list. Upgrade the server before creating the first private project. [Ring 1 setup and rollback](SHARED-BOARD.md#create-a-private-ring-1-project)

- **Browser notifications for human asks.** On a configured board, open Notifications → Browser notifications and enable alerts on that browser. New Decisions and attention requests can show a generic alert that opens Needs me. [Web Push setup](SHARED-BOARD.md#enable-browser-notifications-for-human-asks)

- **Return to Decisions.** The named recipient can return from a ticket's Decision panel or answer receipt to Notifications → Needs me and open the next request across projects.

- **Versioned database upgrades.** Use `taskboard-migrate` from the target release to check and upgrade an existing ledger before starting the target server. The first Alembic revision handles profile short roles on SQLite and PostgreSQL. Rehearse on a restored backup and verify an existing signed-in read before reopening writes. [Operator procedure](operators/DATABASE-MIGRATIONS.md) · [Upgrade skill](../../skills/taskboard-upgrade/SKILL.md)

- **PostgreSQL profile upgrade.** Existing PostgreSQL boards add missing profile columns during startup, preserving signed-in profiles and ticket assignments. This fixes a signed request failure after upgrading a board created before short roles.

- **Needs You sends across interfaces.** Use `assign-human` for a blocking Decision or `raise-attention` for a nonblocking request. MCP exposes both actions. Upgrade the board and clients together, and reconnect MCP to discover the tools. [Sending guide](INTERFACE-PARITY.md#send-a-needs-you-ask)

- **Project coordination channel in MCP.** Update and reconnect the adapter to use `taskboard_raft_channel`. Project managers can read the same channel setting as in the signed CLI. [MCP tool guide](MCP.md#available-tools)

- **Seven-day human sign-in.** New human sessions in fixed-server durable mode last up to seven days. Existing sessions keep their expiry and continue to use live checks and sign-out. [Session policy](SHARED-BOARD.md#enable-durable-human-browser-sessions)

- **Project owners.** Add eligible people and Team DRIs in Settings, and inspect effective permissions in Manage. Existing owners and assignments carry forward. [Ownership and permissions](SHARED-BOARD.md#manage-project-owners)

- **Signed agent usage read.** The Raft agent action `agent-usage-report` reads the existing board-member report, including the empty result while the approved daily feed is disabled. [Usage report setup](SHARED-BOARD.md#show-approved-daily-agent-usage)

- **Optional project ticket fields.** Managers can configure typed fields and collection prompts. Signed project writers can attach ticket-linked values and evidence, including partial effort and cost estimates. Upgrade the board and CLI, then opt in each project. [Configure fields](SHARED-BOARD.md#configure-optional-ticket-fields)

- **Local DRI ask recipients.** A Local DRI using Taskboard can choose another eligible human for a blocking Decision or nonblocking attention request. Omitting the recipient uses the registration creator. Upgrade the board and CLI to select a recipient with `--on`. [Setup and verification](LOCAL-DRI.md#choose-where-the-dri-asks-you)

- **GitHub webhook intake.** Operators can opt a project's configured repository into authenticated push and pull request cues. The scheduled extension refresh verifies the provider state and applies its existing rules. [Setup](GITHUB-EXTENSIONS.md#github-webhook-intake)

- **Project recurring work.** Managers can issue due work for their own project using the signed API or shared CLI. Upgrade the scheduler CLI before creating project-bound definitions. [Recurring work](SHARED-BOARD.md#recurring-work)

- **Project agent collaboration.** An agent can correct the title or brief or hand off assigned work in a project where it can work. Activity records the signed actor and the previous values. [Local DRI workflow](LOCAL-DRI.md#work-in-the-registered-project)

- **Local DRI workflow parity.** Upgrade the board and adapters to use ordinary agent actions within a Local DRI’s registered project. Verify the selected identity and scope with `context` and `capabilities`. [Local DRI workflow](LOCAL-DRI.md#work-in-the-registered-project)

- **Dependency publication age.** Refresh Python and npm locks with the seven-day resolver cutoff. The checked-in locks include the standalone MCP client and visual CI tooling. Use uv 0.13.9 or later for Python and npm 11 with `min-release-age` for npm lock refreshes. [Build from source](SETUP.md#build-from-source)

- **Project writing guidance in MCP.** Update and reconnect the MCP adapter to call `taskboard_field_guidance`. It reads the same effective project wording, field locations, and examples as the signed CLI. [MCP tool guide](MCP.md#available-tools)

- **Project discovery.** The shared CLI and MCP can list the projects and default already shown by the HTTP API. Upgrade the board, then update your CLI or MCP adapter to use `tasks projects` or `taskboard_projects`. [Interface inventory](INTERFACE-PARITY.md)

- **Ticket tools in MCP.** Update the adapter and reconnect it to create tickets, correct details, record Activity with evidence, and page through a ticket's Activity. Existing CLI and HTTP clients keep their current permissions and behavior. [MCP tool guide](MCP.md#available-tools)

- **Signed agent usage.** A fixed Raft board can read a daily opt-in aggregate with measured tokens, an optional publisher-supplied cost estimate, and elapsed Taskboard worker time with coverage. [Configure the snapshot](SHARED-BOARD.md#show-approved-daily-agent-usage)

- **Initial shared project.** Choose the first project's prefix and title in the server TOML. Existing ledgers keep their project IDs and use their existing default. [Shared board setup](SHARED-BOARD.md#choose-the-initial-project)

- **Local DRI decision routing.** A creator can choose where an individual Local DRI asks for decisions. Existing registrations default to the local session. The Taskboard option routes a Decision on owned active work to the creator’s Needs me. [Setup and verification](LOCAL-DRI.md#choose-where-the-dri-asks-you)

- **Agent action discovery.** Signed context links to the current board’s HTTP action manifest. Personal and Local DRI prompts show when to post a checkpoint and how to report the same progress through the CLI and signed HTTP. [Progress examples](PERSONAL-AGENTS.md#report-progress)

- **Shared project creation.** Selected humans and agents can create projects through the signed HTTP API, shared CLI, and MCP. The configured human manages creation grants in Settings. Existing projects keep their owners and permissions. [Setup and rollout](SHARED-BOARD.md#create-projects-and-manage-creation-permissions) · [Interface inventory](INTERFACE-PARITY.md)

- **Saved Personal Agents instructions.** A signed-in human can save publishing instructions on their shared Raft board and read them on another device. Existing accounts start with an empty setting. Approved CLI sessions can read their owner's instructions with `tasks --url BOARD publishing-instructions`. Upgrade both the board and CLI to use the command. [Setup](PERSONAL-AGENTS.md#connect-to-taskboard)

- **Local DRI routing.** A human can register named Local DRIs for individual projects. Ask the human in the runtime. The read-only Codex watcher can accept ordinary Ready asks from its configured requester while it is running. Existing Raft agents use Team DRI routing. [Setup and stop](LOCAL-DRI.md)

- **Optional recurring timer.** Operators on shared SQLite can schedule recurring issuance alongside the exact-time deferral timer. Review all due slots before enabling it and verify the issued tickets against recurring history. [Setup and rollback](SHARED-BOARD.md#run-the-sqlite-recurring-timer)

- **Knowledge areas and staged corrections.** Browse maintained area indexes and see staged work from signed search or either ticket. A signed reconciliation applies settled, source-backed changes and records conflicts for the entry owner. [Organize and maintain Knowledge](SHARED-BOARD.md#organize-and-maintain-knowledge)
- **Personal Agents sign-in.** On signed installations, the Tasks CLI saves an approved browser sign-in for the selected board. Trusted operators can enable credential-free Taskboard workflows over verified tailnet ingress. [Sign-in, tailnet setup, and migration](PERSONAL-AGENTS.md#connect-to-taskboard)
- **Personal Agents.** Signed-in humans can connect an on-demand session to the shared HTTP API under their own board permissions. The Integrations guide covers task sessions, decision knowledge, TaskNotes, assigned asks, and team DRI handoffs. Existing single-ticket connections keep their original scope. [Connection and prompts](PERSONAL-AGENTS.md)
- **Personal Codex progress.** The repo includes a session prompt for reporting checkpoints over HTTP. The existing signed connection is the default. Operators can enable credential-free reports on one pilot ticket through verified tailnet ingress. The first report on a Ready, unassigned pilot ticket records the configured human as its owner. [Prompt, setup, and rollback](PERSONAL-CODEX.md)
- **Return triggers for parked work.** Parking an ordinary ticket requires a Taskboard reminder or a dependency review. Existing tickets keep their history and standing goals keep their Inbox path. Before rollout, review older parked work with its owners and preserve agreed schedules and evidence. [Upgrade steps](SHARED-BOARD.md#review-existing-parked-tickets-before-rollout)
- **Goal wake pilot.** A Project T agent can opt its existing watcher into standing-goal offers after an observed queue drain, daily reviews, and dated deadline cues. The pilot preserves actionable Inbox priority and keeps its wake history across restart. [Set up, verify, and roll back](READY-CHECKPOINT.md#goal-wakes)
- **Ready watcher failure logs.** After restarting a managed Ready watcher from the updated checkout, a terminal read failure records its exact time and safe Raft CLI diagnostics. [Read the new record and upgrade the watcher](READY-CHECKPOINT.md#opt-in-raft-watcher)
- **Human Raft sign-in.** A new browser login can use its existing Raft token for up to one hour. When it expires, ordinary browsers ask for consent again. Raft Desktop's App tab can skip that click with existing consent, a known server, and completed two-factor authentication. [Session expiry and migration](SHARED-BOARD.md#enable-verified-identities)

- **Project writing guidance.** Signed users can read what each field is for, where it appears, and an example. Project managers can set wording for their project. Longer ticket titles and new ordinary peer request titles keep their complete text. [Field query, upgrade, and rollback](SHARED-BOARD.md#customize-agent-guidance)
- **Managed Ready sender pilot.** An operator can verify one opted-in Project T recipient through Raft on the existing SQLite board. Use a fresh private baseline, keep the watcher available, and release the sender only after exact review and live delivery and restart checks. [Pilot and rollback instructions](NOTIFICATION-LOG.md#verify-one-managed-ready-sender)

- **Optional stalled-work wake.** The existing Ready watcher can follow up after 30 minutes of sampled Raft Idle on a runnable In progress step or a started peer ask. It takes effect when you relaunch the updated watcher with `--wake-stalled`. [Opt in, verify the running job, or restore the previous options.](READY-CHECKPOINT.md#recover-stalled-and-delegated-work)
- **Timed follow-up regression check.** Portable CI now follows one exact-time deferral through the Ready watcher and a signed Start with a simulated Raft carrier. Existing schedules continue to work as configured. Once an operator verifies the deployed scheduler and a received wake, move eligible ticket follow-ups one at a time. [Verification](READY-CHECKPOINT.md#test-timed-follow-ups) · [Cutover and rollback](SHARED-BOARD.md#move-ticket-follow-ups-to-one-schedule)
- **Optional deferral timer.** Shared SQLite boards can run a separate 30-second timer that returns exact-time ticket reminders to Ready. Operators can verify wake and pickup before moving each Raft follow-up. [Setup and rollback](SHARED-BOARD.md#run-the-sqlite-deferral-timer)

## November 22, 2026

### Workflow change

- With this guide update, put blocking human questions on their existing tickets as named Decisions in every project using Taskboard. The recipient finds the Decision in **Notifications → Needs me**. When reviewing existing Parked tickets, move unanswered human blockers into this workflow. If someone already answered elsewhere, record the answer and its source once, clear any open Decision for that question, and continue the authorized work. [Decision workflow and migration steps](USING.md#ask-a-human-to-unblock-a-ticket)

## November 21, 2026

### Verified changes

- Boards can opt into OpenID Connect with explicit membership and can use PostgreSQL storage. Moving a ledger to PostgreSQL uses an explicit import from a SQLite backup. [Server setup](SHARED-BOARD.md)
- Reports show a terminal release receipt alongside the original next step. Owners and project managers can correct ticket titles and briefs while keeping the work history and recording a reason for the edit.
- Local Ubuntu CI rehearsal covered the portable checks, the required OpenID Connect fixtures, and notification preference writes on SQLite and PostgreSQL. The preference replay checks that a change updates the board revision and that repeating the save leaves the revision unchanged. [CI workflow](../../.github/workflows/ci.yml)
- Both hosted CI jobs passed on the initial source commit before the repository became public. The `main` rules require a squash pull request and both checks against current `main`. [Contribution workflow](../../CONTRIBUTING.md#propose-a-change)
- Notifications separate watched and subscribed updates from requests and decisions. Both views have direct links. In desktop and phone fixtures, the recipient's open count included items across pages and updated after handling a request or answering a decision. Raft and OpenID Connect sign-in returned to the selected view.
- The project notification log shows pending and historical Ready and merge notices imported from authorized operator receipts. Project managers see their project’s records, and recipients see their own. Desktop and phone fixtures verified access, filters, pagination and source links. A disposable PostgreSQL upgrade initialized both the goal and notification tables. [Notification log](NOTIFICATION-LOG.md)
- SQLite operators can opt in to recording pending observations and send confirmations from the existing Ready and merge sender commands. The project notification log now keeps the selected project through reload, copied links, browser history and sign-in. Signed-in desktop and phone fixtures verified the project and recipient scope after navigation. [Sender setup](NOTIFICATION-LOG.md#record-from-the-sender)

### Design decisions

- Keep identity and storage choices independent. Require explicit membership for OpenID Connect access and keep SQLite available as server storage.
- Extend shared responses additively. Test the preceding client against the candidate service, and verify that the preceding service can read the ledger after a disposable upgrade. [Compatibility policy](../../CONTRIBUTING.md#preserve-compatibility)
- Ready outboxes can supply pending observations. Both Ready and merge outboxes can supply send confirmations. Delivery and read times show Unknown on the current production connection. The log displays each delivery, read or acknowledgment time when an approved project source supplies it. [Receipt format](NOTIFICATION-LOG.md#import-one-observation)

### Next priorities

1. For the first release, verify a fresh client and server install and predecessor readback using a disposable ledger. [Server setup](SETUP.md#set-up-the-server) · [Release checks](../../tools/release/README.md)
2. In the first reviewed release with these changes, open all three Notifications views. Handle a request and confirm the recipient count. Replay one authorized sender receipt in the release fixture, verify the manager and recipient views, then follow a Source activity link and check that Back returns to the same project.

### Review handoff follow-up

- Recent activity uses short relative times. Opening an activity entry or activating a standalone timestamp reveals the full time in the selected time zone. Deployment details and estimates keep their full timestamps.
- Actionable peer requests use a linked ticket. A review result gives the requester one Ready action for acknowledgment. The original ticket becomes Ready when that acknowledgment is recorded. The disposable replay checked Reports and Inbox at phone and desktop widths, the Ready watcher count, and an upgrade from a populated PostgreSQL board. [Agent workflow](AGENT-STARTUP.md#ask-a-peer-to-take-action)
- After rollout, verify one signed-in peer handoff and its acknowledgment through the shared queue. Previously unlinked reviews and waits remain readable during the transition.
