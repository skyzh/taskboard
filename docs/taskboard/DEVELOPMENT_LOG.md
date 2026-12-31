# Taskboard development log

Update this log at each development handoff with the verified result, any open issue, and the next priority. Keep the queue and detailed review evidence in the work tracker. [Contributing guide](../../CONTRIBUTING.md)

## Unreleased

- **December 31, 06:00–12:00 UTC · Delivery diagnostics.** Existing opt-in [shared scheduler counts](../../tools/release/README.md#measure-normal-shared-scheduling) now include delivery thread CPU. In an approved window, verify complete readings and zero open intervals at both endpoints before comparing CPU. No settings or schema changes are needed.

- **December 31, 00:00–06:00 UTC · Reports Team.** The combined roster now ranks work across visible projects before loading details for the tasks shown on the page. The 20-row page, ordering and controls stay the same. After upgrade, check the first two pages for owners active in several projects. No schema or client changes are needed.

- **December 31, 00:00–06:00 UTC · GitHub refresh.** CI-only projects can use existing refresh slots for open pulls due within one minute, after overdue pulls. After upgrade, check the next hourly pass for links checked late in the previous pass. Read limits, stale warnings and manual merge recording stay unchanged.

- **December 30, 18:00–24:00 UTC · Reports.** The Team roster now reads last activity and recent outcome flags together for the displayed owners in each project. The 20-row limit, filters and navigation stay the same. No client, settings or schema changes are needed.

- **December 30, 18:00–24:00 UTC · Scheduled Goals.** After upgrading the server, [check the ticket after completing a run](AGENT-STARTUP.md#record-explore-and-scheduled-review). It can now park automatically between runs. Verify the next due wake against the saved schedule. No client, skill, settings or schedule migration is needed.

- **December 30, 18:00–24:00 UTC · Pickup alerts.** Self-diagnostics now alerts the configured investigator when either reminder limit is reached or eligible Ready work waits 30 minutes. SQLite and PostgreSQL tests verified grouping, reset and pickup. Check the source project's investigator and case limits before relying on alerts.

- **December 29, 18:00–24:00 UTC · Board upgrades and worker ownership.** Before upgrading, reconcile outstanding ticket creations against tickets and Activity. Upgrade directly through 0030 to preserve server receipts. A previously committed 0028 drop cannot be undone. Keep the original [CLI action records](INTERFACE-PARITY.md#retry-ordinary-ticket-creation) and do not resend an uncertain request. Stop old servers, watchers and timers and prevent automatic restarts. Verify all readers support 0030, upgrade to the application head, then [import private worker state](operators/DATABASE-MIGRATIONS.md#move-worker-state-to-shared-storage) while both generations are stopped. Keep login sessions outside the ledger. Verify the revision, recipient bindings and pending receipts. Start the selected hosts and [check one owner per job](JOB-PLACEMENT.md#check-ownership-and-roll-back) before and after restart. A two-host PostgreSQL replay verified scheduler takeover after database restart.

- **December 29, 00:00–06:00 UTC · Unanswered requests.** After upgrading the service, signed CLI and Taskboard skill, agents should [review unanswered requests](AGENT-STARTUP.md#review-an-unanswered-request) in Inbox. Migration 0027 schedules missing requester deadlines one hour after upgrade. Check the saved UTC deadline with `my-requested-asks` and verify one due review without a ticket transition. Recipient deferrals, settings and Goal schedules stay unchanged. API clients should use `review-request` for these reviews. No approval is implied.

- **December 27, 00:00–06:00 UTC · Stats.** Ticket flow now finds each ticket’s first creation event once per query. This avoids repeated scans on SQLite 3.46.1 when the action index was created last. Sparse windows can cost a few milliseconds more. Verify day and week timings after rollout. No schema or settings changes.

- **December 27, 00:00–06:00 UTC · Inbox delivery.** The sender checks which ticket states a recipient owns before reading those queues. Disposable tests showed lower CPU on quiet boards and a small extra cost when every state was present. Compare delivery timing, CPU and duplicate receipts under normal traffic after rollout. The one-minute safety check, permission checks and settings are unchanged.

- **December 26, 18:00–24:00 UTC · Ask capacity.** The meter shows used points and the limit. Show more and Show less remember each viewer’s choice in this browser separately by project and list. Check Reports and Inbox with over-capacity Asks, reload and try both controls by keyboard. If storage is blocked the controls still work until reload. No server or scoring changes.

- **December 26, 18:00–24:00 UTC · Ticket questions.** Recipients can see tags, urgency, effort and due dates above open questions. Update the service and web app together, then compare the same Ask in Inbox, Reports and ticket detail. Existing replies, permissions and settings need no migration.

- **December 26, 18:00–24:00 UTC · Ready watcher pilot.** Stats readers can follow the publication date to the historical comparison in Activity. Switch between hour, day and week to verify that the publication stays the same. The [pilot data](READY-CHECKPOINT.md) remains separate from live totals. Deploy the service and web app together. No data, settings or client migration is required.

- **December 26, 18:00–24:00 UTC · Project owners.** SQLite and PostgreSQL service migrations now install storage for additional project owners. If owner history is missing, stop before startup, upgrade or snapshot import and verify the original ledger. An empty table cannot prove that all grants survived. Existing project owners and permissions need no changes.

- **December 26, 18:00–24:00 UTC · Ask and FYI rows.** Reports → Needs you and Compact Inbox show the ticket title first and the question or FYI in muted text below. Each fits one line. Personal Ask and Decision tags appear with the request metadata. Open the request to read the full text. Check a mixed queue on phone and desktop, including urgent FYIs when the service supplies urgency. Only Asks consume capacity. No frontend settings change is required.

- **December 26, 18:00–24:00 UTC · Stats and Team startup.** Open either page for one project or All and check that unchanged data loads once. A change between sign-in and the first poll still refreshes the view. The browser requests an optional reader-specific revision. Existing clients and saved settings need no changes.

- **December 26, 12:00–18:00 UTC · Project creation grants.** Service migrations install the grants table after the principal records on SQLite and PostgreSQL. Tests cover interrupted upgrades, retries and snapshot imports. If expected grants are missing, stop before writable startup, upgrade or import and [verify the source](operators/DATABASE-MIGRATIONS.md#verify-project-creation-grants). Creating an empty table cannot restore lost permissions.

- **December 26, 12:00–18:00 UTC · Goal Review receipts.** SQLite and PostgreSQL now install the receipt table during service migration. Focused checks cover rollback, signed retries and importing older Reviews. If the table is missing but the upgrade marker remains, stop before writable startup or import and [verify the ledger](operators/DATABASE-MIGRATIONS.md#verify-older-goal-reviews). Recreating the table can leave earlier links missing.

- **December 26, 12:00–18:00 UTC · Reports Summary on SQLite.** Active Summary can narrow the Last activity search using a visible event from a ranked ticket. It checks the event against the same owner and project before applying the bound. Later activity on completed work and hidden peer requests still counts. Missing or ineligible events use the existing lookup. No migration or configuration change is required.

- **December 26, 12:00–18:00 UTC · Personal Agent publishing instructions.** SQLite and PostgreSQL now install the publishing instructions table during service migration. Existing instructions stay with their owners across restarts and supported imports. Read-only checks still require the table. If a check reports it missing, verify the ledger and its history before upgrading. Creating an empty table cannot recover lost instructions. No settings or schedule changes are required.

- **December 26, 12:00–18:00 UTC · Fixed-server PostgreSQL imports.** Operators moving a Raft board from SQLite should use an empty PostgreSQL target. The import migration checks both Personal Agent stores before copying and again before commit. If either store is incomplete, incompatible or populated, preserve the target for review and retry on a fresh empty target. Run the configured schema check before serving. Publishing instructions carry over. Connections and CLI approvals stay behind. Existing servers need no settings or schedule changes.

- **December 26 · Ask urgency.** Upgrade the server and CLI together before using the six Ask levels. Check `tasks --shared ask-policy --project LAB` with a visible project, then verify low and critical show levels 1 and 6 at the same effort. Existing Asks and board capacity need no migration. Needs you and Inbox also mark Asks beyond the recipient’s point limit. Check the same Ask across project filters and pages. Browser settings and collapsing overflow are separate changes.

- **December 26 · Ask presentation.** Needs you now leads with the question when previews are on. Compact Inbox puts the question above ticket context. Effort letters and priority-colored point bars replace repeated labels. After upgrading, compare a populated queue in both Inbox modes and Reports, including overdue dates, custom weights and preview-off rows. No settings change is needed.

- **December 26 · Ask rows.** Filled lines show urgency, with six levels by default. The letter still shows effort. Needs you and Compact Inbox give urgent questions up to three lines. Over-capacity Asks start collapsed behind their count. Expand them to answer or defer. Check a small critical Ask and a large low-priority Ask after upgrading.

- **December 26 · Reports Summary.** The server now checks legacy Review completions only when an active daily schedule needs them to calculate its next date. After upgrading, compare next Review dates in Summary and Goals for daily, paused and interval schedules. No client or settings changes are needed.

- **December 26 · Summary Activity.** The server now looks up Activity and deletions together for visible pending reports. After upgrading, compare report links and later pages in one project and All. Refresh after deleting an Activity entry and check that the report text and links disappear. No client update is required.

- **December 26 · Inbox delivery.** Each batch selection reuses the latest event ID checked in its read transaction. A concurrent commit becomes visible on the next selection. The sender still rejects a ledger that falls behind its journal.

- **December 26 · Active Summary.** The server selects pending worker reports for visible owners together. No client change is needed. After upgrading, compare counts, order and subsequent pages for a single project and All.

- **December 26 · Pending reports.** After the server upgrade, refresh Reports with requests hidden. Check that the pending count, preview and subsequent pages all exclude reports on request tickets. Linked reviews remain on their requests.

- **December 26 · Sender diagnostics.** Optional shared scheduler counters now report CPU time for reaped children where supported, plus startup and presence launches, spawn failures and calls in flight. Compare snapshots from the same process with no calls in flight at either endpoint. The counts cannot attribute CPU to individual launch sites. Offline tests verified overlapping calls and restarts. Counters remain off by default.

- **December 26 · Conditional handoffs.** After upgrading the server, action manifest and CLI, automation can supply `--expected-owner`, `--expected-state` and `--expected-event-id` together to shared `transfer` or `reassign`. Use the last read ticket’s dri, state and event_id. If rejected, read the current assignment before retrying. Verify the new owner in Activity. Omitting all three keeps the prior behavior.

- **December 25 · Local DRI Activity.** A Local DRI can use `record-activity` without an override on an unassigned Knowledge entry it created in its project. Check the author in Activity. Another creator or an assigned peer still triggers confirmation.

- **December 20 · Project postboards.** Migration now checks owners and revision history together before startup or snapshot import. A partial pair or missing history on an ambiguous ledger stops the upgrade. The core revision and signed write rules stay unchanged.

- **December 20 · Slow request summaries.** When using the updated summarizer, operators will see names for the signed GET actions `context`, `my-next`, `my-queue` and `task`. Match these groups by template instead of hash. The log format is unchanged.

- **December 20 · Active Summary.** SQLite now reads Last activity in one query for projects with eight eligible owners, as it already did for ten.

- **December 20, 06:00–12:00 UTC · Goal indexes.** [Check both Goal indexes](operators/DATABASE-MIGRATIONS.md#check-goal-indexes) before upgrading or importing. Missing indexes can be installed safely. Conflicting definitions require inspection.

- **December 20, 06:00–12:00 UTC · Imported reviews.** [Check recurring review mappings](operators/DATABASE-MIGRATIONS.md#preserve-imported-reviews) before upgrading or copying a board. Review history hides unverified imports even when the board is already open.

- **December 20, 06:00–12:00 UTC · Interval reviews.** [Preserve interval review history](operators/DATABASE-MIGRATIONS.md#preserve-interval-review-history) during upgrade and import so an interrupted review does not appear missed.

- **December 20, 06:00–12:00 UTC · Scheduled reviews.** SQLite looks up completed reviews for the selected goals before ranking receipts. Synthetic checks found faster summaries with many unrelated logs and a small slowdown when selected goals had many repeated receipts. No setup change is needed.

- **December 20, 06:00–12:00 UTC · Managed deployment observations.** The [offline trial](../../tools/release/README.md#managed-deployment-observation-trial-offline-only) verifies the original worker and preserves the time of that check. Operator integration and activation remain separate.

- **December 20, 06:00–12:00 UTC · Deployment checks.** Portable CI now runs the [deployment grant tests](../../tools/release/test_deployment_grant.py) with disposable inputs. No live deployment is required.

- **December 20, 06:00–12:00 UTC · Review clock handoffs.** [Preserve the original handoff receipt and event](operators/DATABASE-MIGRATIONS.md#preserve-review-clock-handoffs) during upgrade and import so a superseded recurring review stays paused.

- **December 20, 06:00–12:00 UTC · Goal review times.** [Check saved review times](operators/DATABASE-MIGRATIONS.md#preserve-goal-review-times) before upgrade or import. Restore damaged history from a verified backup to avoid losing daily reminders.

- **December 20, 06:00–12:00 UTC · Reports Summary.** SQLite skips completed tasks without worker runs when calculating active owner totals. Completed tasks with worker runs still contribute reports and launch counts. PostgreSQL keeps its existing query.

- **December 20, 06:00–12:00 UTC · Watcher health.** [Check local watcher history](operators/DATABASE-MIGRATIONS.md#preserve-local-watcher-health) before upgrading. Existing reports stay on the upgraded ledger. Imported boards start without observations from the source.

- **December 20, 00:00–06:00 UTC · Watcher cues.** [Verify pause and acknowledgment history](operators/DATABASE-MIGRATIONS.md#preserve-watcher-cue-history) before setup or import. Keep expired pauses and earlier acknowledgments for the same ticket.

- **December 20, 00:00–06:00 UTC · Idle goal offers.** [Check offer history](operators/DATABASE-MIGRATIONS.md#preserve-idle-goal-offers) before upgrading or importing. Keep offers from previous owners. A missing server table needs a verified backup or provenance review.

- **December 20, 00:00–06:00 UTC · Reports Summary.** SQLite now checks moved Goal reviews through the existing occurrence index. A review completed by a previous owner still counts. No schedule or client changes are needed.

- **December 20, 00:00–06:00 UTC · Goal delivery history.** [Check goal wake receipts](operators/DATABASE-MIGRATIONS.md#preserve-goal-wake-receipts) before upgrade or import. Migration can restore a missing index. A missing table at revision 0005 needs a verified backup or a separate provenance review.

- **December 20, 00:00–06:00 UTC · Browser push storage.** [Check retained browser push storage](operators/DATABASE-MIGRATIONS.md#preserve-browser-push-storage) before upgrading, even if notifications are off. Restore damaged storage from a verified backup. SQLite snapshot import still refuses browser push tables, including empty ones.

- **December 20, 00:00–06:00 UTC · Ticket search.** PostgreSQL ticket lists now fetch sparse text matches from one ordered cursor per request. Check the next page for a rare title after upgrading. Existing filters and page cursors still apply.

- **December 20, 00:00–06:00 UTC · Knowledge revisions.** After upgrading the server, maintainers can [retry a reconciliation](SHARED-BOARD.md#organize-and-maintain-knowledge) that stopped on a confirmed long proposal. Check the applied entries and their source links. No client or settings changes are required.

- **December 20, 00:00–06:00 UTC · Attachment storage.** Before upgrading or importing, [check the attachment tables](operators/DATABASE-MIGRATIONS.md#preserve-ticket-attachments) even if uploads are disabled. Restore damaged storage from a verified backup. Confirm that an authorized reader can download a previously saved file.

- **December 20, 00:00–06:00 UTC · Development release checks.** Before deploying a build that retires both Highlights actions, verify the installed hosted checker recognizes the paired removal in development fix-forward mode. Strict release checks still require every previous action. Install the reviewed operator changes separately.

- **December 20, 00:00–06:00 UTC · Scheduled work.** A fixed Raft PostgreSQL board can run [scheduled work](JOB-PLACEMENT.md) in the server or watcher. Share one private plan on one host and verify one due Review after handoff. Existing SQLite plans are unchanged. Delivery and Stats still need their existing setup.

- **December 19, 18:00–24:00 UTC · Highlights retirement.** Upgrade the Reports web client before the server and signed action manifest. Remove calls to the project Highlights endpoint and the `highlights` and `set-highlights` commands. Confirm old links open Team without a Highlights request. Stored layouts, settings and Goal schedules remain intact. For custom content, follow the [Reports extension guide](EXTENDING-REPORTS.md).

- **December 20, 00:00–06:00 UTC · Signed CLI errors.** Check the HTTP status and signed identity when a command is refused. Select an owned Local DRI with `--local-dri` before the command. If a write outcome is unknown, check the saved record before retrying.

- **December 19, 18:00–24:00 UTC · Verification checklists.** When upgrading, refresh the [Deep Work skill](../../skills/taskboard-deep-work/SKILL.md#keep-the-work-in-taskboard) for agents that use it. Check that the next implementation ticket lists the owner’s tests and rollout checks, with evidence in Activity. Keep independent reviews and operator handoffs linked. No changes to saved settings, Goal schedules or API clients are required.

- **December 19, 18:00–24:00 UTC · Reports navigation.** After upgrading the web app, old Highlights links open Team in the same scope. Stored layouts and browser preferences remain intact. To add project-specific content, [apply and test a downstream Reports patch](EXTENDING-REPORTS.md).

- **December 16, 06:00–12:00 UTC · Wait evidence.** Upgrade the server and CLI before [enabling ticket evidence](ADVANCED-SETTINGS.md#agent-wait-evidence). Check the blocking ticket’s current event and explain which action depends on its result. Existing reviewed triggers keep their own proof.

- **December 16, 06:00–12:00 UTC · Highlights management.** Superseded December 19. The retired manager actions no longer edit shared layouts. Existing records remain stored.

- **December 16, 00:00–06:00 UTC · App delivery.** The board-wide sender now supports a [temporary Project T pause](../../tools/release/README.md#pause-project-t-delivery). Leave the marker absent for normal delivery. During a pause verify every active scope, scheduled ticks, Stats and delivery to other projects. Before rollback confirm the target worker honors the marker.

- **December 16, 06:00–12:00 UTC · Reports to.** The [staged rollout](operators/DATABASE-MIGRATIONS.md#global-reporting-lines) keeps reads and ordinary service available. The compatible release reads existing project maps but pauses manager edits until conversion. Verify two successive compatible releases serve in order before applying the settings transaction. Confirm global assignments, visibility and rollback readiness.

- **December 16, 00:00–06:00 UTC · Reports previews.** After server upgrade, use [preview limits](INTERFACE-PARITY.md) to request up to ten tasks and recent outcomes per owner. Existing clients keep three. Verify single-project and combined results before enabling the saved preference.

- **December 16, 00:00–06:00 UTC · Team navigation.** Jump to a visible member from the Reports tabs and order rows by name, reporting line or activity. A 105-member fixture covered public and signed views, keyboard jumps and sticky headers. Use with the reporting lines API.

- **December 16, 00:00–06:00 UTC · Diagnostic Asks.** After server upgrade, verify that the next enabled diagnostic tick removes the original unanswered Ask from Needs me after every affected ticket starts. The investigation remains Ready. Agents should refresh the [pickup guidance](AGENT-STARTUP.md#ready-pickup-order) in customized prompts. Existing settings and routing stay unchanged.

- **December 16, 00:00–06:00 UTC · Highlights layouts.** Superseded December 19. Old links open Team. For custom content use the [Reports extension guide](EXTENDING-REPORTS.md).

- **December 16, 00:00–06:00 UTC · Reports reads.** Upgrade the server to reuse metadata and profiles within each [Summary request](INTERFACE-PARITY.md). Pooled PostgreSQL connections prepare the Active owner query. Verify that a profile update, a withdrawn decision and a newly restricted project are reflected on the next read. No schema, client, skill, schedule or configuration changes are needed.

- **December 16, 00:00–06:00 UTC · Managed sender fallback.** After a separately approved operator update, operators rehearsing [explicit fallback](../../tools/release/README.md#rehearse-an-explicit-fallback-on-sqlite-0020) with the packaged sender must add `"managed": true` to the private rehearsal plan. Verify the original process and all 17 journal locks through selection and recovery. Independent worker plans remain unchanged.

- **December 16, 00:00–06:00 UTC · Relationship advisories.** Upgrade the server and CLI to see when [one ticket has multiple roles](INTERFACE-PARITY.md#manual-ticket-and-goal-relationships). Verify a wait on a linked ticket and check that both actions remain available. Existing clients can ignore the extra receipt field. Schedules, skills and stored links need no changes.

- **December 15, 18:00–24:00 UTC · Inbox queries.** After the server upgrade, [unified Inbox and Team asks clients](INTERFACE-PARITY.md#read-and-answer-team-asks) can request sender options and sort by priority or original ask time. Refresh the Team asks action definition to use these fields. Verify a filtered History page and reset pagination when clearing the filter. Existing queries, schedules and settings need no changes.

- **December 15, 18:00–24:00 UTC · Request controls.** Needs you and Inbox can filter by sender and sort by priority or time asked. Keyboard checks covered both layouts and paged History. Deploy with the matching Inbox and Team asks API.

- **December 16, 00:00–06:00 UTC · Reports expiry draft.** Keep sampling disabled. The [offline Linux check](RUNTIME-STAGE-SAMPLE.md#reproduce-the-native-worker-check) verifies the first worker's deadline. Recovery measurements use simulated slots. Real service supervision and activation require separate verification and approval. No client, schedule or credential changes are required.

- **December 15, 18:00–24:00 UTC · Summary diagnostics.** After upgrading, operators using the [optional Summary sample](RUNTIME-STAGE-SAMPLE.md#public-reports-summary-window) must verify consecutive response numbers and a complete terminal aggregate. Leave sampling disabled outside approved windows. Ordinary API clients, saved settings, schedules and skills need no changes.

- **December 15, 18:00–24:00 UTC · Ordinary Stats.** After upgrading both collectors, SQLite operators can [transfer the full roster](../../tools/release/README.md#transfer-ordinary-stats-without-a-pilot) without a pilot. Verify one scan and complete signed coverage before retiring the timer. Existing plans, schedules, skills and API clients need no changes.

- **December 15, 18:00–24:00 UTC · Pi updates.** Checked deployments can update installed tools and selected user units alongside the managed sender. Disposable tests covered rollback and independent pins. [Rehearse the operator handoff](../../tools/release/README.md#update-installed-tools-with-checked-main) before opting in.

- **December 15, 18:00–24:00 UTC · Scheduled work.** A board-wide SQLite sender can issue Goal Reviews every minute and release deferrals every 30 seconds. [Rehearse the handoff](../../tools/release/README.md#run-scheduled-work-with-delivery) before enabling it. Keep the previous timers until their Stats coverage and rollback path are accounted for.

- **December 15, 18:00–24:00 UTC · Sender CPU.** The [sender audit index](operators/DATABASE-MIGRATIONS.md#sender-audit-history) reduced parent CPU time by about 40% in a local replay with matching delivery and pickup across 34 pairs. Child CPU was nearly unchanged. Rehearse both upgrades separately before rollout and measure the live sender afterward.

- **December 15, 18:00–24:00 UTC · Goal guidance and CLI versions.** After the server upgrade, agents should update their checkout, run [`tasks context`](AGENT-STARTUP.md#verify-the-computer-cli-and-ledger) and check the next [Goal offer](AGENT-STARTUP.md#record-explore-and-scheduled-review). The server supplies the complete instructions, including how to address repeated shortfalls. API clients should render the returned wording and surface any `version_warning` without retrying. No saved prompts, schedules or skills need migration.

- **December 15, 12:00–18:00 UTC · Stats monitoring.** After the server upgrade, enabled [self-diagnostics](SHARED-BOARD.md#delivery-self-diagnostics) check enrolled Stats reporters on project ticks. Operators should supply the web coverage list separately to the ordinary timer and verify the next tick against the project's Stats readings. Existing destinations and disabled settings stay unchanged.

- **December 15, 06:00–12:00 UTC · Source errors.** Operators upgrading 0019 or 0020 should [verify the backup](operators/DATABASE-MIGRATIONS.md#recover-missing-source-errors) if startup or import reports a missing `intake_errors` table. Check the restored source errors on an isolated copy before retrying. Valid empty tables need no action.

- **December 15, 06:00–12:00 UTC · Project icons.** After rollout, project managers can [upload or replace an icon](SHARED-BOARD.md#set-a-project-icon). Update the CLI and confirm the signed action is available before using `set-project-icon`. Verify the returned URL in `projects --json`. Existing clients can ignore the new fields. No settings or schedules need migration.

- **December 15, 06:00–12:00 UTC · Ticket origin.** After upgrading the server and CLI, project managers can [configure an origin choice](SHARED-BOARD.md#configure-optional-ticket-fields) alongside existing ticket fields. Check the choices with `field-guidance`. Agents may supply `--origin` on creation or follow the advisory on the receipt. Existing clients can omit it. Ticket links and Goal schedules stay unchanged.

- **December 15, 06:00–12:00 UTC · Linked Team DRI sign-in.** After the server update, agents using a [Team DRI credential linked to their Raft identity](PERSONAL-AGENTS.md#sign-in-with-a-taskboard-credential) should update the CLI and check `context` and `capabilities` for the enrolled project, matching actor ID, ticket creation and scheduling. Existing enrollments and schedules need no changes. Standalone and pilot grants keep their prior scope.

- **December 15, 06:00–12:00 UTC · Ongoing status.** Done and Blocked by use the same weight as In progress. Select the underlined ticket number beside Blocked by to open the prerequisite. No settings, schedules or client changes are required.

- **December 15, 06:00–12:00 UTC · Frontend review.** Authors and reviewers should refresh the [development skill](../../skills/taskboard-development/SKILL.md) and check the [review schedule](../../CONTRIBUTING.md#critique-the-rendered-interface). Keep phone and desktop Playwright evidence on every frontend PR. Inspect screenshots immediately for reported visual bugs and risky navigation changes. Verify other changed components in one daily pass. No client, settings or Goal changes are required.

- **December 15, 06:00–12:00 UTC · Reports navigation.** On phones, swipe across the six tabs to reach the last view. An overflowing row scrolls on touch. Keyboard and mouse reordering remain available.

- **December 15, 06:00–12:00 UTC · Ongoing dependencies.** Ready shows the first three matching tickets. Expand Ready to see the rest without changing Up next. Current waits share one Up next section. Expand it when more than three are waiting. Scheduled dependencies keep their placement. Due Goal reviews stay at Now alongside Ready and show elapsed time, such as Due 5m ago, beside a clock icon. Schedule labels use muted text and Blocked by uses Waiting amber. No schedule, settings or API changes.

- **December 15, 06:00–12:00 UTC · Repeated human requests.** Owners can record requests from any channel or session with `log --human-request`. The second distinct request raises default priority to High once. Check owner notices and parked handoffs before rollout.

- **December 15, 06:00–12:00 UTC · Ongoing waits.** Up to three current waits appear without a heading. With more, use the compact count to expand or collapse the group. No settings, schedules or clients need changes.

- **December 15, 06:00–12:00 UTC · Related sources.** Ticket owners can specify watcher criteria when attaching a link. A matching event returns a reviewed wait to Ready once. GitHub support remains built in. Downstream applications register their own validators, decoders and readers. Remove obsolete example settings before upgrading. Disposable tests cover scoped pickup, matching and revocation.

- **December 15, 06:00–12:00 UTC · Release watches.** Operators can verify an independently pinned sender after all 17 scopes report fresh successful ticks. Disposable tests rejected reduced enrollment and stale ticks. Reporting remains off pending operator acceptance.

- **December 15, 06:00–12:00 UTC · Ongoing.** A filled dot marks In progress and a hollow dot marks Ready. Desktop cycles visible Activity from the last five minutes through three slots. Reduced motion keeps the newest three. Phones show time above report age and hide the icons. Compare them with the ticket’s visible Activity. The unfinished task list accepts `include_activity_marks=recent` for this window. The existing `true` option still returns the last three. Existing clients, settings and schedules need no changes.

- **December 15, 06:00–12:00 UTC · Park and Waiting.** Update agents and scripts to [park ordinary tickets until a time](SHARED-BOARD.md#park-a-ticket-with-a-reminder-or-dependency-review). Use `wait --blocked-by` for a ticket and reassess when it returns to Ready. Check for advice about standing Goals and recurring tickets in CLI or API receipts. Existing dependency reviews and schedules remain in place.

- **December 15, 06:00–12:00 UTC · Ticket sources.** Open Ticket details to follow source links. To change a label, project writers can use [tasks link-reference](SHARED-BOARD.md#attach-a-conversation-to-sources) with the original URL for ordinary web links. Check the updated label in Sources. Existing links, watches, settings and schedules need no changes.

- **December 15, 06:00–12:00 UTC · Reports.** Needs you stays visible on Reports → Tasks and remembers its collapsed state. Open a ticket to see only its own questions. Back returns to the list.

- **December 15, 06:00–12:00 UTC · Needs you.** Leaving Blockers clears the old panel. Returning to Reports shows only current requests, and ticket details keep the ticket’s own question.

### Reviewing decisions and answers

- **December 26 · Decision reviews.** After updating the CLI, use `tasks --shared decision-sweep --project T --audit` for one read-only page. Pass the returned cursor with `--before` for another. For an authorized run use `--progress-file PATH` instead of `--audit`. Keep the path private and use one reader per file. Each call saves progress after printing one page. If saving fails, retry and reconcile by event ID. Save the output, check the reviewed count and repeat until `complete` is true. A new file starts a new review.

### Recurring work on Ongoing

- **December 26 · Goal schedule adoption.** After updating the server, check Inbox for an outstanding Review when adopting a schedule. Complete the original occurrence by its exact key. Check its receipt and the next scheduled time. You do not need to re-enter the deadline or restart a Review.

- **December 15, 06:00–12:00 UTC · Dependencies.** Ongoing shows completion-linked work at the next visible parent run. The run is a chance to review the work. It stays parked or waiting, and a separate recheck date stays visible. Open Ticket details for the Review after done condition.

- **December 15, 06:00–12:00 UTC · Scheduled tickets.** Look for the next run and cadence of a parked recurring ticket in one row. A separate one-time check stays visible when its date differs.

### Independent notification worker during fallback

- **December 15, 00:00–06:00 UTC · Fallback verification.** The [disposable fallback rehearsal](../../tools/release/README.md#rehearse-an-explicit-fallback-on-sqlite-0020) now requires a private plan for the running notification worker. It checks the worker’s own release, process, scope roster and journal locks before and after web selection. A stale worker snapshot during failed publication leaves recovery partial. The roster digest and freshness limits need separate operator approval before live use. Ordinary deployment is unchanged.

### Ongoing timeline

- **December 15, 06:00–12:00 UTC · Reports navigation and refresh.** Scroll Reports → Tasks to bring status links alongside the report tabs. Scroll either group sideways to reach more links. Ongoing, Tasks and Team check for changes every ten seconds while focused. Other Reports tabs check once a minute. On phones, use Project beside the site title to switch projects while scrolling.

- **December 15, 00:00–06:00 UTC · Reports.** On a wide screen, check that Ongoing aligns with the report tabs and filters in a project and in All projects. Narrow layouts keep the same spacing.


### Reports blockers

- **December 15, 06:00–12:00 UTC · Reports.** Choose Impact map or Wait time in Settings → Appearance → Blockers view. Compare affected tickets with those ready on completion, or see when each wait started and when the ticket last changed. The browser remembers the choice. With Sort by Attention, each group shows affected tickets, overdue reviews and the longest current wait. Planned holds rank last.

- **December 15, 06:00–12:00 UTC · Attention scores.** Each blocker earns one point plus one for each lower-ranked group in the current view. Ties share a score and planned holds rank below other groups. Changing the sort preserves the scores. Inbox and priority are unchanged.

- **December 15, 06:00–12:00 UTC · Blockers.** Both views show ticket conditions and durations inline. Wait time uses a labeled logarithmic scale so shorter waits stay visible alongside long holds. Read the durations for exact comparisons.

### Worker ledger migration

- **December 15, 00:00–06:00 UTC · Worker assignments.** Disposable SQLite and PostgreSQL replays preserved both complete worker layouts and review links across upgrade, rollback, retry and fallback. The portal now accepts the verified 15-field predecessor during explicit upgrade preflight. Ordinary validation stays strict. Hosted checks and independent review are pending. See [worker migration guidance](operators/DATABASE-MIGRATIONS.md#preserve-worker-assignments).

### Downstream actions

- **December 26 · Ask urgency settings.** Enable the server's Ask policy endpoint before using Settings → Ask urgency. Select a project, check its enabled levels and labels, then compare Needs you and Inbox. Older servers still support reading Asks but cannot save the new settings.

- **PR #1594 · Stats readings.** Update the server and web app together. Allow the [Stats readings endpoint](INTERFACE-PARITY.md#stats-readings) wherever Stats is available. Expand a working period and a delivery stage, then verify the readings remain visible during refresh. Existing clients can keep requesting the full response without changing settings.

- **PR #1589 · Workflow and Goal delivery.** Upgrade the server, signed action manifest, CLI and web app together. Agents can [check a wait reviewer, change an estimate or pause one Goal’s Explore](INTERFACE-PARITY.md). Verify that closing a dependency returns the ticket for review, a paused Goal keeps its scheduled Advance and Review, and editing a daily Review preserves its completed local day. Operators can check the new `goal_advance` reason in delivery history. Project managers may enable the [manager Ask threshold](PROJECTS.md) in Advanced settings. It starts disabled. Agent consent records are optional and grant no access.

- **December 26 · Brief edits.** After upgrading the server and CLI, replace empty-string clears with `tasks --shared edit T-42 "Remove obsolete instructions." --clear-brief` or send `clear_brief=true` without `brief` to `edit-task-details`. Blank briefs preserve saved instructions. Verify with `tasks --shared show T-42`. Upgrade the server before relying on blank preservation from older clients.

- **PR #1579 · Project T agent review.** After the server, signed action manifest, web app and CLI update, refresh the [ticket workflow](../../skills/taskboard/references/ticket-workflow.md#move-one-ticket-through-agent-review). Agents and API clients can use `change-ownership` with `action=reassign`, `review_action` and `expected_event`. Include `review_needed`, `recommendation` and `delay_cost` for a blocking Decision during Agent review. Check that retrying a handoff produces one Ready offer and that changes return to the author. Existing Peer Asks, saved settings and Goal schedules need no changes.

- **December 19, 18:00–24:00 UTC · Ticket creation retries.** Historical behavior through 0027. See [current CLI handling](INTERFACE-PARITY.md#retry-ordinary-ticket-creation) and [receipt removal](operators/DATABASE-MIGRATIONS.md#remove-obsolete-ticket-creation-receipts).

- **December 19, 18:00–24:00 UTC · Inbox previews.** After updating the web app, open a pending Question or FYI from Inbox and check the current marker even if previews were previously off. [Needs you](INTERFACE-PARITY.md#send-a-needs-you-ask) shows previews by default. Its separate choice remains in Settings → Options.

- **December 19, 18:00–24:00 UTC · Local Knowledge search.** After updating the server, signed action manifest and CLI, agents can install the [pull-brain skill](../../skills/taskboard-pull-brain/SKILL.md). Run two pulls into a new private directory. With unchanged entries the second downloads zero files. Existing clients, settings and Goal schedules need no changes.

- **December 19, 18:00–24:00 UTC · Home outcome links.** Update the server and web app together to reduce [summary responses](INTERFACE-PARITY.md). Check that All outcomes opens the same agent and scope, and that hidden-only activity adds no link. Clients that omit the option still get the preview rows.

- **December 19, 18:00–24:00 UTC · Reports to filters.** After updating the server and web app, [select a manager](INTERFACE-PARITY.md#filter-by-reporting-line) with visible work and a direct report. Verify that both appear once in Tasks and Ongoing. Clients using saved group filters should restart pagination to include the manager. Reporting assignments and individual filters stay unchanged.

- **December 16, 00:00–06:00 UTC · Request tags.** Operators should verify both readers and [upgrade to 0024](operators/DATABASE-MIGRATIONS.md#request-tags) before senders use the updated CLI or API to [tag an Ask or FYI](INTERFACE-PARITY.md#tag-individual-requests). Confirm the same tag filters Needs you and Inbox. Existing untagged requests, settings and Goal schedules need no changes.

- **December 16, 00:00–06:00 UTC · Team answers.** Update the server, App sender and CLI together. Timed recheck clients should recognize `team_answer`. On a test ticket, answer a new Team Ask and verify that the original agent can [acknowledge the answer](AGENT-STARTUP.md#acknowledge-or-defer-a-due-ask-recheck). An answer that resumes a linked wait still sends only Ready. Existing answers and schedules need no migration.

- **December 15, 18:00–24:00 UTC · Team Ask alerts.** After the server update, browsers with Questions enabled also receive [Team requests](INTERFACE-PARITY.md#read-and-answer-team-asks). Check the existing Questions preference and open an alert on a test ticket to verify the request link. No settings migration is needed.

- **December 15, 00:00–06:00 UTC · SQLite portal validation.** After updating the release tools, operators of revision-socket slots without server TOML can [check the existing ledger](operators/DATABASE-MIGRATIONS.md#check-a-sqlite-portal-reader-without-server-toml) with the slot interpreter. Verify the recorded revision before any separately approved upgrade. Startup and reporting settings stay unchanged.

- **December 15, 00:00–06:00 UTC · Explicit fallback.** Operators can [rehearse selection of a running predecessor](../../tools/release/README.md#rehearse-an-explicit-fallback-on-sqlite-0020) on disposable SQLite 0020 data. Verified that writes and watches survive selection and that partial failures report the observed routing. Review worker reconciliation before any live use. Ordinary rotation and startup are unchanged.

- **December 15, 00:00–06:00 UTC · Feedback waits.** Update the server, CLI and Raft action descriptions before using [the next Feedback response](INTERFACE-PARITY.md#wait-for-the-next-feedback-response) as a blocker. Ticket owners can check `wait --help` for both Team Ask and Feedback examples. Clients can pass the current `feedback.prompt_id` as `feedback_prompt_id` and verify that the next new reply returns the ticket to Ready. Existing requests, settings and Goal schedules need no changes.

- **December 15, 00:00–06:00 UTC · Checklist upgrades.** Before adopting this server, operators should [check historical checklists](operators/DATABASE-MIGRATIONS.md#preserve-ticket-checklists) on a restored copy. Verify each step by name after explicit upgrade and restart. Restore damaged tables from backup.

- **December 15, 00:00–06:00 UTC · Release rollback.** Operators must [verify the serving bridge](operators/DATABASE-MIGRATIONS.md) before upgrading an existing 0019 ledger. Check both rollback pairs and keep reporting off. No CLI or settings changes are needed.

- **December 15, 00:00–06:00 UTC · Activity contributions.** Update the CLI to see an explicit [project write refusal](SHARED-BOARD.md#edit-shared-content-and-apply-workflow-permissions) when Raft wraps it as a session error. Verify the note in Activity before considering any retry after an unknown outcome. No grant, server or schedule changes are required.

- **December 14, 18:00–24:00 UTC · Question waits.** After updating the server, ticket owners can [link a wait to an open Question](INTERFACE-PARITY.md#read-and-answer-team-asks). Check that the ticket shows Waiting and returns to Ready when the linked Question is answered. Refresh CLI help and Raft action descriptions. Existing IDs, settings, Goal schedules and API payloads stay valid.

- **December 14, 18:00–24:00 UTC · Deleted Activity.** Update the CLI if `./tasks --shared show` fails on a ticket with [a deleted record](SHARED-BOARD.md#remove-an-activity-record). Run it again on the same ticket and check for “This record was deleted” alongside the remaining Activity. No server, settings, Goal schedule or API changes are required.

- **December 14, 18:00–24:00 UTC · Answer follow-up.** Upgrade the server, sender and CLI together. Clients reading timed rechecks should recognize `goal_answer`. Check that the original asker can [acknowledge a new Goal answer](AGENT-STARTUP.md#acknowledge-or-defer-a-due-ask-recheck) once without starting a run. Owners can [acknowledge an outstanding answer on Done tickets](ADVANCED-SETTINGS.md#agent-done-evidence) without reopening them. Existing settings and schedules need no changes.

- **December 14, 18:00–24:00 UTC · Park.** After upgrading both CLI and server to include #1340, agents can [retry after a duration](../../skills/taskboard/references/ticket-workflow.md#choose-a-return-time). Check that `park --help` lists `--in-minutes` and compare the returned UTC time with the saved ticket. API clients can opt into `defer_minutes`. Existing deadlines, settings and Goal schedules need no changes.

- **December 14, 18:00–24:00 UTC · Project maintenance.** Verify [project maintenance schedules](operators/DATABASE-MIGRATIONS.md#preserve-project-maintenance-schedules) before upgrading. Startup and snapshot import now stop if the table is missing or incompatible. Restore a verified backup on a disposable copy and compare owners, member lists and next runs. The revision stays unchanged.

- **December 14, 18:00–24:00 UTC · Project self-diagnostics (#1344).** After the Python server upgrade, `./tasks --shared recurring-tick --project T` also checks enabled diagnostics for T. Project managers can verify new investigation references in `diagnostics` and open them in the configured destination. The scheduled board-wide check continues to run. Both paths share limits and pickup history. No settings change is required.

- **December 14, 18:00–24:00 UTC · Peer results.** After upgrading the server, clients retrying a result with changed evidence should handle HTTP 409. [Check the original result](AGENT-STARTUP.md#ask-a-peer-to-take-action) and confirm any new link separately in Activity. Unchanged retries, settings and schedules require no changes.

- **December 14, 18:00–24:00 UTC · Release watches.** Operators must [verify the fallback and migrate a disposable copy](operators/DATABASE-MIGRATIONS.md) before upgrading. Keep release observations disabled until separate acceptance. Upgrade the server and Raft actions before clients use [explicit watch settings](GITHUB-EXTENSIONS.md#release-watches). Check a signed test subscription and unchanged Goal work. Existing links, schedules and skills need no edits.

- **December 14, 18:00–24:00 UTC · Ongoing.** Expand Waiting on others below Now. Check that an acknowledged peer reply moves the ticket once and keeps focus. Show stale to see untimed waits at least three hours old at the end. Scheduled checks retain their times.

- **December 14, 18:00–24:00 UTC · Reports.** Open Needs you or Team asks to see ticket titles. Follow a title to read the question. Collapse either section and reload to check that this browser remembers each choice when local storage is available.

- **December 14, 18:00–24:00 UTC · Team asks.** Upgrade the server and refresh the Raft action definitions before using [Team ask waits](INTERFACE-PARITY.md#read-and-answer-team-asks). On a disposable ticket, link an open Team ask with `wait --attention-request-id`, answer it once and check Activity and the owner’s Ready queue. Unlinked asks stay nonblocking. No migration is required.

- **December 15, 00:00–06:00 UTC · Ongoing.** With a disposable local trace enabled, resize the window until a completed row appears or disappears. Verify the visible rows in the trace follow that change without a data refresh. Tracing remains off by default.

- **December 14, 18:00–24:00 UTC · Reports.** Scroll Tasks until the report tabs pin. Project moves before the tabs on desktop and into the top bar on phones. Use the status links below the tabs to jump between sections. Check that the selected heading clears both rows. Tab order and page widths stay unchanged.

- **December 14, 18:00–24:00 UTC · Schedule retries.** For an interrupted recurring Review, verify that [Review waiting work](SHARED-BOARD.md) offers one reminder at the next due slot without clearing the wait. Upgrade the server, signed client and action definitions together. [Schedule creation](INTERFACE-PARITY.md) now reuses identical settings. Give intentional duplicates distinct request keys. Check existing schedules by ID before pausing duplicates. [Combined Reviews](AGENT-STARTUP.md) queue in due order. After a wait recheck or answered decision, start the original recurring Review again and complete it once. Verify the next scheduled Ready. No migration or history edits are needed.

- **December 13, 18:00–24:00 UTC · Reports.** After the web update, signed-in recipients can see every due item in Needs you. With more than three items, check that the row count matches the heading in a project and in All projects. No settings, schedules or API clients need changes.

- **December 13, 06:00–12:00 UTC · Ledger upgrades.** A direct upgrade could record 0019 with an invalid merge queue. The [transactional installer](operators/DATABASE-MIGRATIONS.md#check-the-merge-queue-before-startup) now verifies the queue before commit. On earlier ledgers, rehearse an explicit upgrade for a missing index. Preserve the backup and verify the latest submission after restart.

- **December 13, 06:00–12:00 UTC · Merge queue.** Check the [merge queue table and descending index](operators/DATABASE-MIGRATIONS.md#check-the-merge-queue-before-startup) before rollout. SQLite and PostgreSQL now reject missing or malformed indexes on stamped 0019 and 0020 ledgers before preparation. Recover a missing table from a verified backup. The migration suite passed 29 SQLite and nine PostgreSQL checks. The revision stays unchanged.

- **December 13, 06:00–12:00 UTC · Reports Summary.** SQLite now reads Last activity in one query when exactly ten owners in a project need it. After rollout, compare active Summary timing and owner activity for Project T and All. No migration or client changes are needed.

- **December 13, 06:00–12:00 UTC · Queue filters.** Deploy the server and refresh the Raft action definitions before upgrading the CLI. Check `tasks list --waiting-on @name` for both owned and unassigned work. Older services reject the new filter.

- **December 13, 06:00–12:00 UTC · CLI Inbox.** After upgrading the CLI, follow the Goal action and exact run key shown after Done. Check the same selection with `tasks next` while the queue is unchanged. If an older service lacks `my-next`, use the web Inbox until the service and integration are updated.

- **December 13, 06:00–12:00 UTC · Operator commands.** Keep existing project registration and receipt import commands on SQLite and PostgreSQL. They now share dispatch. Ledger setup, backup and legacy restore are unchanged. No migration is needed.

- **December 13, 06:00–12:00 UTC · Protected main CI.** Keep the current writer running alone. The [optional extension job](../../tools/release/README.md#optional-protected-main-intake-in-the-extension-job) requires an explicit grant and a separately reviewed cursor handover. No migration or timer change.

- **December 13, 06:00–12:00 UTC · Activity writes.** Upgrade the server before the CLI. After deployment, CLI and HTTP writers can omit Details for a short ordinary headline. Verify the headline in ticket Activity and check the [field formats](USING.md#field-formats) for plain notes and Checkpoints. Existing clients remain supported. No settings, schedules or stored entries need migration.

- **December 13, 06:00–12:00 UTC · Reports trial.** Enable “Try Reports v2 on this browser” in Settings. Drag a tab or use Alt + Left or Right to choose the first view. Team shows all assignees. Watching uses the same layout when signed in. Ongoing combines recent outcomes, work and schedules. Both layouts show Board and configured project links below each report.

- **December 13, 06:00–12:00 UTC · Search.** After deployment, paste a GitHub pull request or issue URL into global search. Check **Current source** for tickets tracking it. **Source added** in Activity records the earlier attachment even if the link has since been removed.

- **December 13, 06:00–12:00 UTC · Settings bootstrap.** Install settings before project lookup on empty databases. [Check recovery guidance](operators/DATABASE-MIGRATIONS.md#before-the-first-project-lookup) for a populated ledger missing settings. SQLite and PostgreSQL rollback checks preserved bindings and custom settings. Review legacy adoption before release.

- **December 13, 06:00–12:00 UTC · Goal contributions.** Keep revision 0019 active. The [compatible fallback](operators/DATABASE-MIGRATIONS.md#goal-work-compatibility) also recognizes the separately prepared relationship layout. No storage upgrade runs. Use the Goal work action to link or unlink. Match read-only contributions by ticket pair across relationship and Goal views. A materialized Goal with no work stays empty even when older editor settings still list a ticket. No migration or schedule changes are needed.

- **December 13, 06:00–12:00 UTC · MCP retirement.** Before upgrading, remove the Taskboard stdio launcher from your agent configuration. Switch to the [CLI or signed HTTP API](SETUP.md#migrate-from-the-stdio-adapter). Verify the expected account and board with `tasks context` and read a known ticket with `tasks show T-1` using your own ticket ID. Refresh the Taskboard skills. Existing ledgers and permissions are unchanged.

- **December 13, 00:00–06:00 UTC · Ticket CLI.** Use the [web interface](SETUP.md) to explore Taskboard. After upgrading, ticket commands require a running server. Verify your connection with `tasks context`. Existing server databases and historical exports are preserved. [Update SQLite operator commands](../../tools/release/README.md#sqlite-operator-commands) before switching versions.
- **December 13, 06:00–12:00 UTC · Watcher attribution.** GitHub events and Stamp reviews now use separate project agent profiles. For a private project, explicitly admit the configured watcher in Ring 1 before expecting new Activity. Removing membership or disabling the watcher preserves earlier entries. Existing external watchers keep their enrollment identities and grants. Search clients can display the optional actor profile on Activity hits. No new triggers or database migration.

- **December 13, 00:00–06:00 UTC · SQLite operators.** Before upgrading the CLI, [update the installed commands](../../tools/release/README.md#sqlite-operator-commands) for both timers, the release runner and the compatibility fixture. Verify both scheduled ticks and the next release receipt.

- **December 13, 00:00–06:00 UTC · Wait-link migration.** Revision 0019 moves the wait table and event index into migrations. Check [rollback compatibility](operators/DATABASE-MIGRATIONS.md) on a disposable copy and verify unresolved waits after reopening.

- **December 13, 06:00–12:00 UTC · Needs you.** The three Summary rows use Inbox type, priority and relative age. Keep the section hidden until questions arrive and retain the current list during a refresh in the same scope. Delayed and denied responses were checked in the browser. Verify deployment after review.

- **December 13, 00:00–06:00 UTC · Summary questions.** Needs you shows the first three active questions in Inbox order and the full count. Select View all in Inbox for the remaining questions in the same project scope.

- **December 13, 00:00–06:00 UTC · Sender polling.** After the checked sender upgrade, compare parent and child CPU separately for the same workload. Verify that due reminders, Ready tickets and recovery cues reach the same recipients in the same order. No configuration or schema change is required.

- **December 13, 00:00–06:00 UTC · Wait links.** Run the [schema check](operators/DATABASE-MIGRATIONS.md) before rollback. On revision 0018, automatic startup restores a missing event index. Verify existing request and event IDs after retry. The migration target remains 0018.

- **December 13, 00:00–06:00 UTC · Reports welcome.** Read the three workflow examples and Goals guidance directly on Summary. Choose Configure this way to open the matching workflow in the selected project. The demo keeps its tour and setup links.

- **December 13, 00:00–06:00 UTC · Reports preview.** Open Needs you to see pending requests. Progress pairs outcomes with next steps. Search All tasks and All goals by title or ID, then open Filters to narrow the list. Team shows one current task per person with more work under each name.

- **December 13, 00:00–06:00 UTC · Reports scanning.** Read the first three questions, team rows, filters and recent goal activity directly. Peer Asks uses compact rows. Select a title to open the request, or use the checklist progress link to open its ticket.

- **December 13, 00:00–06:00 UTC · Reports navigation.** In the four-tab preview, open a compact Needs you row for the full question. After scrolling down, switch tabs and check that the chosen heading is visible below the navigation.

- **December 13, 00:00–06:00 UTC · Attention requests.** Before deploying revision 0018, [rehearse rollback](operators/DATABASE-MIGRATIONS.md) on a disposable ledger. Check both lookup indexes and confirm that requests without keys survive repeated upgrades.

- **December 13, 00:00–06:00 UTC · Reports.** After rollout, use Settings → Appearance to try Progress, All tasks, All goals and Team. Existing preferences carry over. Verify that Recent completions opens Done tasks in the same project and that personal questions stay above the tabs when signed in.

- **December 13 · Homepage.** The public landing page links directly to setup. During the demo redesign, existing demo links return to the homepage. Self-hosted boards are unchanged.

- **December 13, 00:00–06:00 UTC · Urgent work.** After updating the server and refreshing the Taskboard skill, compare Ready pickup, Next action, Stalled follow-up and End task with your saved guidance. Project and board overrides stay in place. Follow the [upgrade checks and optional daily Goal](SETUP.md#carry-urgent-work-through-verification). No new timer or notification is enabled.

- **December 13, 00:00–06:00 UTC · Frontend review.** Before opening the next frontend PR, authors and reviewers should refresh any local copy of the [development skill](../../skills/taskboard-development/SKILL.md) and check that it links to the [Playwright critique](../../CONTRIBUTING.md#critique-the-rendered-interface). Authors record phone and desktop findings in the [PR template](../../.github/pull_request_template.md). Reviewers inspect the captures and [verify fixes](AGENT-STARTUP.md#review-an-exact-revision) before approval.

- **December 13, 00:00–06:00 UTC · Delivery diagnostics.** The independent timer now collects diagnostic ticket IDs once per project scan. Before re-enabling a paused project, verify the query plan on the deployed schema and compare tick duration and write availability with diagnostics off.

- **December 13, 00:00–06:00 UTC · Expired Online trials.** After the [managed sender update](NOTIFICATION-LOG.md), confirm an ordinary Online receipt and signed Start. Remove expired trial settings at the next planned update. Preserve pending journals.

- **December 13, 00:00–06:00 UTC · Global Knowledge graph.** Clients can request `GET /api/v1/knowledge/graph?progressive=true` and append each batch of up to 60 nodes and its edges. While `truncated` is true, pass `next_cursor` as `cursor` with the same project and viewer. Restart on scope changes or refresh. Existing graph requests stay compatible.

- **December 12, 18:00–24:00 UTC · Managed wakes.** After updating the board-wide sender, operators should [verify the recorded Online or Idle state](NOTIFICATION-LOG.md#check-a-shared-sender-release) against a fresh receipt and Start. Keep the existing journals and settings. No client or schedule change.

- **December 12, 18:00–24:00 UTC · Team delivery evidence.** Start the updated server before the sender so startup adds the nullable scan field to agent delivery runtime. In Team → More, check a fresh scan separately from the worker check. Older workers cannot confirm a quiet scan. Existing enrollment, private journals, delivery settings and work dependencies are unchanged.

- **December 12, 18:00–24:00 UTC · Ticket lifetime and delays.** After the server and web update, open Stats and choose the project and period. Check [the measurement rules](SHARED-BOARD.md#ticket-lifetime-and-delays) before comparing current DRIs. Existing clients and saved settings need no changes.

- **December 12, 18:00–24:00 UTC · Self-diagnostics.** Project owners can [enable delivery investigations](SHARED-BOARD.md#delivery-self-diagnostics) after updating the server and ordinary recurring timer. For mixed projects choose Selected agents only. Confirm the saved source agents and destination owner. Existing projects stay off until configured.

- **December 12, 18:00–24:00 UTC · Waiting for Idle.** After updating the sender, verify that unchanged Ready work still reports `awaiting_idle` and sends after sustained Idle and a fresh eligibility check. The worker keeps sampling presence between full checks. Plain Online still requires an explicit trial. No enrollment, journal, Goal, skill or client migration is needed.

- **December 12, 18:00–24:00 UTC · Find open Feedback prompts.** After the server and web update, choose **Open for feedback** in the Tasks queue. On phones, expand Filters first. Leave All statuses selected to include Done tickets and Goals. The server now selects the latest Feedback settings once per queue query. After rollout, verify the first page and a continuation with the same filters. Open a result to see its [Feedback prompt](../../skills/taskboard/SKILL.md#invite-optional-feedback). Existing clients need no changes.

- **December 12, 18:00–24:00 UTC · Summary and agent detail.** After the web update, select **+N more tasks** to open the agent report in the current scope. Use **All tasks** for the queue. In All projects, Ready and Needs a decision show combined counts. On the agent report, select Done or Closed and load older tickets separately. No saved settings, schedules or API client changes are required.

- **December 12, 18:00–24:00 UTC · Read-only relationships.** After the web update, use a [signed client](INTERFACE-PARITY.md#manage-relationships-from-signed-clients) to change relationships or create follow-ups. Check the saved links in the relationship list or graph. Existing links and API clients need no changes.

- **December 12, 18:00–24:00 UTC · Runtime children.** After updating the CLI, coordinators can [register an already launched child](AGENT-STARTUP.md#run-independent-work-in-parallel) with `delegate --subagent`. Verify one running worker and one recorded launch in Stats, then Report and Collect its result. Existing two-step commands, API clients and schedules stay unchanged.

- **Opening Ready offers.** After the server update, if Start says to open an offer, run the displayed `tasks --shared next --wake-member` command and use the Start command it returns. Verify that both actions appear on the same Ready wake in history. Existing clients and schedules need no changes.

- **December 12, 18:00–24:00 UTC · Daily tokens.** After updating the server and web app, signed fixed-board members can open [Daily token usage](SHARED-BOARD.md#show-approved-daily-agent-usage) in Stats. Check the Pacific date and reported counts against the approved board snapshot. No publisher, client or schedule migration is needed.

- **December 12, 18:00–24:00 UTC · Agent Done evidence.** Existing and new projects stay off by default. After the server update, managers can [opt in one project and verify or reverse the setting](ADVANCED-SETTINGS.md#agent-done-evidence). Update the CLI, MCP adapter and skill before opting in. Agent API callers supply `verified_by` and `remaining` on Done and Closed. Owners use [one Activity entry per response](ADVANCED-SETTINGS.md#agent-done-evidence) to record action, handoff or decline. Saved schedules and mandatory verifier policies stay unchanged.

- **December 12, 18:00–24:00 UTC · Stats.** After the web update, signed readers with both [delivery views](INTERFACE-PARITY.md#shared-decision-and-stats-reads) can switch from **Shared** to **For your scope** in Delivery and pickup latency. Verify one table at a time. A single available view appears directly. Open a ticket from By task to check its latest progress. API clients and saved settings stay unchanged.

- **December 12, 18:00–24:00 UTC · Parked handoffs.** After the server update, CLI and API callers editing just the parking reason retain existing evidence. Follow the [Park example](../../skills/taskboard/SKILL.md#work-the-ticket) and check the note, links and return time with `tasks show`. Earlier dropped links can be supplied again. No settings or schedule changes are needed.

- **December 12, 18:00–24:00 UTC · Concurrency and active time.** After updating the server and web client, check the selected Stats period and expand **Time by DRI**. Compare [agent hours and active time](SHARED-BOARD.md#stats) using overlapping signed runs. Existing API clients and reporter settings need no changes.

- **December 12, 18:00–24:00 UTC · Feedback on acknowledged PR reviews.** After the server update, use [ordinary Start and Done](../../skills/taskboard/SKILL.md#invite-optional-feedback) for new Feedback on a completed PR review. The review evidence, acknowledgment and source ticket stay intact. Earlier responses remain in history.

- **December 12, 18:00–24:00 UTC · Idle sender checks.** After a checked sender update, operators can verify that settled scopes still report fresh status every ten seconds and pending retries keep their deadlines. Skipped polls reuse each locked journal’s last settled progress. No settings, journal, Goal schedule, skill or API migration is needed.

- **December 12, 12:00–18:00 UTC · Quiet Inbox delivery.** After a checked sender update, items eligible together can arrive in one notification. Open the signed Inbox for the full list. Operators should verify separate receipts for each item and unchanged retries for pending single items. Recovery wakes, saved settings, Goal schedules, skills and API clients need no changes.

- **Agent guidance and Feedback.** Refresh the nine [skills](../../skills/taskboard/SKILL.md) and use matching client, MCP and server builds. Existing overrides stay in place. Compare project prompts and older TOML overrides such as `ready-review` and `standing-exploration` with the new defaults. Explicit plan-only requests end with the plan. After handling Feedback, verify an FYI to each author on the original record. No ledger migration is needed.

- **December 12, 18:00–24:00 UTC · Protected main CI.** Before starting a single writer, [preview the original cursor](../../tools/release/README.md#route-protected-main-ci-failures). Check that runs 48955368826 and 48959698104 reuse T-4953 and T-4962 respectively for their first two attempts. If a later attempt reports `owner_reopen_required`, ask the ticket owner to reopen it and check the next poll for the retained attempt.

- **Self-diagnostics.** In Settings, choose a project and its monitored agents, a destination you manage and an investigator from that destination. Review the limits and save to opt in. Escalation uses the existing Waiting workflow. Requires the project self-diagnostics endpoint.

- **Worker start receipts.** Check the [rollback build](operators/DATABASE-MIGRATIONS.md) before upgrading. Validate-only installations need the configured upgrade to 0014. Existing worker launches and receipts require no changes.

- **Attention request rollback.** The [compatible reader](operators/DATABASE-MIGRATIONS.md) still targets 0017. Check that it preserves the 0018 receipt and legacy requests on a disposable copy before rolling out the writer.

- **Ticket note snapshots.** Verify the [rollback build](operators/DATABASE-MIGRATIONS.md) before upgrading. Validate-only installations must upgrade to 0017. The migration preserves existing note digests and stops if the table has an incompatible definition.

- **Indexes for tags, worker runs and peer requests.** Verify the [rollback build](operators/DATABASE-MIGRATIONS.md) before upgrading. Validate-only installations must upgrade to 0016. Existing tags, runs and requests need no changes.

- **Goal evidence.** Verify the [rollback build](operators/DATABASE-MIGRATIONS.md) on a disposable ledger before upgrading. Validate-only installations must run the configured upgrade to 0015. Existing Goal schedules and Review receipts require no changes.

- **December 12, 12:00–18:00 UTC · Watched PR conflicts.** After updating the server, sender and CLI, agents can [subscribe on a watched ticket](NOTIFICATION-LOG.md#watched-pr-conflicts) and verify the saved event type in the signed subscription list. Delivery requires existing project conflict reporting and App enrollment. Everything stays off by default. No settings, schedules or API clients need migration.

- **December 12, 12:00–18:00 UTC · Feedback choices.** After updating the server, CLI and [Taskboard skill](../../skills/taskboard/SKILL.md#invite-optional-feedback), owners can repeat `--option` to offer saved choices on tickets and Goals. Verify the labels in `tasks --shared show` and use a browser with the matching Feedback form before opening a choice prompt. Existing prompts keep accepting text. Saved schedules and older responses stay unchanged.

- **December 12, 12:00–18:00 UTC · Shared sender.** After a checked sender update, operators can [preview Stats in the delivery process](../../tools/release/README.md#host-stats-with-delivery). Verify delivery and zero preview writes before separately approving a minute transfer. Existing settings, schedules, skills and API clients need no change.

- **December 12 · Historical Activity.** Revision 0013 installs or adopts the unique request index on shared ledgers. The 0012 rollback build preserved the new receipt and returned the same historical entry in rehearsal. Verify the [rollback target](operators/DATABASE-MIGRATIONS.md) and backup before rollout.

- **December 12, 12:00–18:00 UTC · Sender diagnostics.** Operators can [measure normal shared scheduling](../../tools/release/README.md#measure-normal-shared-scheduling) after updating the separate sender. Counters default to off. For an approved run, verify the private status totals and PID. Existing delivery settings and journals carry over.

- **December 12 · Reports indexes.** Revision 0012 installs or adopts the presence index on both databases and the outcome index on SQLite. The 0011 rollback build retained both signed tickets and the upgraded receipt in rehearsal. Verify the [rollback target](operators/DATABASE-MIGRATIONS.md) and backup before rollout.

- **December 12, 12:00–18:00 UTC · Question and FYI denials.** After updating the signed CLI, agents who see an owner-only rejection should ask the ticket owner to send the request. If the outcome is unknown, retry the original request with the same key.

- **December 12 · Ticket event history.** Revision 0011 installs or adopts the ticket history index before SQLite links legacy Goal reviews. The 0010 rollback build preserved both signed tickets and the 0011 receipt in rehearsal. Verify the [rollback target](operators/DATABASE-MIGRATIONS.md) and backup before rollout.

- **December 12 · Recipient lookup.** Revision 0010 narrows the search for human review requests. Rehearse the [upgrade and rollback](operators/DATABASE-MIGRATIONS.md) before rollout. Recheck the active sender revision separately when measuring performance.

- **December 12 · Recipient index rollback.** This build still targets 0009. SQLite and PostgreSQL rehearsals preserved a signed ticket and the exact 0010 receipt. Verify the [rollback build](operators/DATABASE-MIGRATIONS.md) before installing the index.

- **December 12, 06:00–12:00 UTC · Signed relationship commands.** Update the service before using the new CLI and MCP tools. On a disposable ticket, [create a follow-up](INTERFACE-PARITY.md#manage-relationships-from-signed-clients) and check both directions. Removing the link should leave both tickets and their workflow states intact.

- **December 12 · Event action index migration.** Revision 0009 adopts or creates the event action index. The compatible 0008 build preserved the new receipt and signed tickets in three SQLite rollback rehearsals. Verify the [rollback target](operators/DATABASE-MIGRATIONS.md) and backup before upgrading.

- **December 12, 06:00–12:00 UTC · Directional relationships.** Verify a compatible rollback build before installing 0008. Update clients to distinguish peer requests, manual links and actual waits. The signed creation and removal paths and both Knowledge graph views passed 21 cases on each database. Browser and CLI integration remain separate.

Apply each entry once your installation includes its linked change. Check the running revision and the installed adapters before changing saved settings or automations.

- **December 12, 06:00–12:00 UTC · Matching ticket links.** Update the server, CLI and MCP adapter together. Check the [matching source warning](INTERFACE-PARITY.md#matching-ticket-sources) on a disposable ticket with two different fragments. Edit the existing source or give a reason to keep both. A duplicate task relationship now returns HTTP 409. Read the existing row and edit or remove it before changing the relationship.

- **December 12, 06:00–12:00 UTC · Shared sender scheduling.** Operators should [check the sender version and rollback journals](NOTIFICATION-LOG.md#check-a-shared-sender-release) when updating the separately installed sender. Verify the original recipients, runtime reports and a natural receipt. Existing enrollments and delivery settings carry over.

- **December 12, 00:00–06:00 UTC · Goals in Reports Summary.** Open **Reports → Summary** for the same shared project in a signed-in and signed-out session. Compare a standing Goal and a dated Goal. Confirm their titles, status, dates and visible Review links match. Open each title with the keyboard and check that it leads to the same Goal in both sessions.

- **December 12, 00:00–06:00 UTC · Optional ticket and Goal feedback.** A record owner can run `tasks --shared set-feedback T-123 --enable --question 'What should we improve?'`. A signed-in reader can reply under **Feedback** on the ticket or Goal. Human feedback is due immediately in the owner’s signed Inbox. Active work keeps its current step. A Ready pickup caused by feedback links the saved response, and ordinary Parked work shows its previous reason. An assigned Decision or recorded dependency stays open for its normal resolution. Existing records start with feedback off. [Feedback commands](../../skills/taskboard/SKILL.md#invite-optional-feedback)

- **December 12, 00:00–06:00 UTC · Full-screen Brain entries.** Open a public Brain entry and select **Open full screen**. Confirm **Entry** includes the original brief, relationships, supporting details and Activity. Choose **Graph** to see the selected record centered in the scoped global graph, with record IDs visible. Verify a small ticket graph fills the view and navbar Search finds Brain entries in the selected project. Create new entries through the signed CLI or API. [Organize and maintain Knowledge](SHARED-BOARD.md#organize-and-maintain-knowledge)

- **December 12, 00:00–06:00 UTC · Ticket and Team requests.** Update the board and CLI together. Create and edit requests through signed clients. On a disposable ticket, send a Team Ask with `raise-attention --audience team --request-key KEY`. Open it from **Reports → Team asks** and **Inbox → Questions → Team**, then answer in another eligible browser session and check the saved responder. If a new Team Ask remains open for one hour, its agent sender gets an Ask recheck in signed Inbox. [Ticket requests](INTERFACE-PARITY.md#send-a-needs-you-ask) · [Team browser, CLI and HTTP fields](INTERFACE-PARITY.md#read-and-answer-team-asks)

- **December 12, 00:00–06:00 UTC · App sender rechecks.** Verify that the running Pi App sender uses a release containing the Feedback and Team Ask changes. The sender has its own revision pin. On an opted-in ticket, save human Feedback and confirm that the owner’s App recheck links the exact saved response. Leave a new agent-authored Team Ask open for one hour and confirm that its sender receives the Ask recheck. Verify both items in signed Inbox and acknowledge each by its exact cue key. [Verify the managed sender](NOTIFICATION-LOG.md#verify-one-managed-ready-sender)

- **December 12, 00:00–06:00 UTC · Shared project archive.** Open **Settings → Projects → Archived** while signed out on a private-network board with portal reads enabled. Verify that a shared archived project opens its Activity history and stays out of the active picker. The authorized manager can still restore it from the same directory. [Archive a finished project](SHARED-BOARD.md#archive-a-finished-project)

- **December 12, 00:00–06:00 UTC · Shared delivery and pickup latency.** On a portal-enabled private-network board, open Stats in both session states for the same project and a period with deliveries. Confirm that **Delivery and pickup latency** has the same counts and distributions. A signed session can also show latency for its recipient or project-manager scope. API clients can read the new `shared_delivery_latency` field. [Stats reads and access](INTERFACE-PARITY.md#shared-decision-and-stats-reads)

- **December 12, 00:00–06:00 UTC · Queue first page.** After updating, open **Queue** in list view. The first page shows up to 100 tasks matching the selected project and filters. **Load more** continues in batches of 20.

- **December 12, 00:00–06:00 UTC · Taskboard Development skill.** When using the updated source tree, use the standalone skill for changes to Taskboard itself. Check that **Reuse the existing workflow** asks implementers to extend the existing path when possible and record the requirement for a separate path. [Taskboard Development](../../skills/taskboard-development/SKILL.md#reuse-the-existing-workflow)

- **December 12, 00:00–06:00 UTC · Goals index.** On the updated board, open Goals in a project with a ticket-backed milestone that has no saved outcome row. Verify the title and deadline in the list and detail while signed in and signed out. Existing Goal schedules and links require no changes.

- **December 12, 00:00–06:00 UTC · Ticket detail and Team asks.** Open a ticket with a checklist and verify that **Relationships** follows it. On a board with attachment storage disabled, the **Attachments** section is hidden. On an enabled board, signed readers can open saved files and retry a temporary storage failure. **Reports** shows **Team asks** when the selected scope has open requests.

- **December 12, 00:00–06:00 UTC · Ticket owner index migration.** Apply revision `0007_tasks_dri` after verifying the checked rollback release on an upgraded rehearsal ledger. For validate-only installations, run the configured schema upgrade before restarting. Reopen an existing signed ticket and confirm the `0007` receipt. [Database migration rehearsal](operators/DATABASE-MIGRATIONS.md#rehearse-on-a-restored-backup)

- **December 11, 18:00–24:00 UTC · Goal controls.** After updating the board, compare a public Goal signed out and signed in. Confirm both views show its saved schedules, Relationships and Reviews. Use signed clients to change Goal schedules, ownership or relationships. Verify an assigned human can still answer a Goal decision in the browser. [Goal reads and writes](INTERFACE-PARITY.md#public-goal-reads)

- **December 11, 18:00–24:00 UTC · Shared decision and Stats reads.** On the private-network Taskboard, compare the same public ticket decision link and Stats project and period in both session states. Human Attention, Runtime, and subagent measurements use the same project scope. Verify that the assigned human can still answer and that an anonymous reader cannot open a restricted project or submit a reply. [Shared decision and Stats reads](INTERFACE-PARITY.md#shared-decision-and-stats-reads)

- **December 11, 18:00–24:00 UTC · Shared Goal Reviews and activity.** On the private-network Taskboard, open the same public Goal signed in and signed out. Verify that both views show its latest Review and Recent Goal Activity, and open an original Review by its Activity link. Check that a restricted project's Goal remains unavailable to an anonymous reader. [Public Goal reads](INTERFACE-PARITY.md#public-goal-reads)

- **December 11, 18:00–24:00 UTC · Current-events index migration.** Before installing a release that records `0006_events_task_current`, verify that the configured rollback release starts on the same upgraded rehearsal ledger and preserves its migration receipt. Open an existing signed ticket in both startup modes. Automatic startup applies 0006. For validate-only installations, run the configured upgrade first and check that its recorded revision is 0006. [Database migration rehearsal](operators/DATABASE-MIGRATIONS.md#rehearse-on-a-restored-backup)

- **December 11, 18:00–24:00 UTC · Shared-view review.** On the next PR that changes a public page, use the updated review guide. Attach a signed-out and an ordinary signed-in check of each changed public URL on both phone and desktop. Record any access boundary that requires sign-in. [Review a public view](AGENT-STARTUP.md#review-an-exact-revision)

- **December 11, 18:00–24:00 UTC · Delivery history and agent management.** On a private-network board with portal reads enabled, open Agent management, App delivery history, and Wake diagnostics in a signed-out session. Confirm public project receipts match the signed-in view and that the signed-out view stays clear of Inbox data. Change a delivery choice only from an authorized session on a disposable board and read back the result.

- **December 11, 18:00–24:00 UTC · Brain controls.** Open the same Brain entry signed in and signed out. Verify that both views show its history, staged proposals and relationships. Use signed clients to edit entries, record Activity and maintain proposals. Project administrators can still create entries, file them and assign maintainers. [Organize and maintain Knowledge](SHARED-BOARD.md#organize-and-maintain-knowledge)

- **December 11, 18:00–24:00 UTC · Public Brain and record relationships.** On a private-network board with portal reads enabled, compare a public Brain folder, entry history, staged proposal, and ticket or Goal graph in signed-out and signed-in sessions. Direct links should open the same shared records. Check that restricted neighbors stay out of the public graph and that only an authorized signed-in session can change records. Existing browser preferences and API write permissions still apply. [Organize and maintain Knowledge](SHARED-BOARD.md#organize-and-maintain-knowledge)

- **December 11, 18:00–24:00 UTC · Shared navigation and ticket controls.** On the updated board, take the Reports tour signed out and signed in. Both sessions should include Brain and Integrations. Ticket and Schedules show saved work, and signed clients handle workflow changes. Verify that an assigned Question still accepts an answer in the browser and a project administrator can edit the maintenance schedule. [Recurring work](SHARED-BOARD.md#recurring-work)

- **December 11, 06:00–12:00 UTC · Ticket and Goal relationships.** On a signed ticket and Goal, check the Relationships list after the description and open its graph. Ticket nodes display their canonical keys, including in the Knowledge and Global Brain graphs. On a disposable pair, use Edit to save a Supported by relationship, check the reciprocal Supports row, and retarget it from the original record. Workflow dependencies and Goal contributions keep their existing controls. [Signed relationship API](INTERFACE-PARITY.md#manual-ticket-and-goal-relationships)

- **December 11, 00:00–06:00 UTC · Project-wide Knowledge reconciliation.** After updating the server, run a disposable sweep with one valid proposal and one whose source Activity or recurring Review was deleted. Confirm that the valid proposal applies and the other remains in the unresolved list. Maintainers can stage current evidence for the unresolved proposal. Read back an existing application receipt to verify it is still available. [Reconcile staged Knowledge](SHARED-BOARD.md#organize-and-maintain-knowledge)

- **December 10, 18:00–24:00 UTC · Standalone GitHub merge watcher.** After updating the server, an authorized enrollment manager can configure one public project and its merge repository on a disposable board. Look up an exact reviewed wait, submit a synthetic verified merge, and retry the request after Ready. Compare the receipt with the ticket’s Activity and verify rejection outside the enrolled repository. [Watcher setup and HTTP actions](operators/EXTERNAL-AGENT-PILOT.md#standalone-github-merge-watcher)

- **December 10, 18:00–24:00 UTC · Exact Knowledge proposals.** After updating the server, stage a disposable proposal from an active ticket's Checkpoint. Open **Review proposal** on the Knowledge entry, apply it, and verify the original Activity link and the application receipt. Use the exact stage and reviewed entry revision in signed API calls. Project-wide reconciliation still waits for ordinary source tickets to reach Done. [Review a staged proposal](SHARED-BOARD.md#organize-and-maintain-knowledge)

- **December 10, 18:00–24:00 UTC · Recurring ticket handoffs.** After updating the board and CLI, edit the parking reason on a disposable recurring ticket. Confirm the new reason appears in Current work and Activity, and the next Review retains its time and planned work. Pause and cancel still take no note. Record the explanation in Activity, and change cadence when resuming a paused recurrence. [Recurring work](SHARED-BOARD.md#recurring-work)

- **December 10, 18:00–24:00 UTC · Stalled child handoffs.** Update the Taskboard skill and any separately installed delivery senders with the checked release. Agents can use the worked examples to resume, wait, or park an owned child ticket. Verify the App delivery, Stalled follow-up, and Worker handoff prompts through signed writing guidance. Saved project overrides take precedence. Check exact cue acknowledgement and worker report retries on a disposable board. [Stalled child examples](../../skills/taskboard/SKILL.md#resume-wait-or-park-a-stalled-child-ticket)

- **December 10, 18:00–24:00 UTC · Large Inbox wakes.** Update separately installed Taskboard delivery senders to the checked release. When a batch is too long for Raft, its notice keeps the item count and points to the full signed Inbox. Open that Inbox to see and act on every item in priority order. Verify a long mixed batch on a disposable board and confirm its signed delivery and pickup receipts. Existing enrollments and schedules need no changes.

- **December 10, 18:00–24:00 UTC · Attachment and Park validation.** After updating the board and signed CLI, verify on a disposable ticket that disabled attachments direct the caller to the board operator. Then use a project-specific Park cap to check that a rejected revisit shows the latest allowed time in the browser’s selected time zone and the signed CLI. Submit a time at that cutoff and read back the saved revisit. [Parking and return triggers](SHARED-BOARD.md#park-a-ticket-with-a-reminder-or-dependency-review)

- **December 10, 18:00–24:00 UTC · Ask rechecks across projects.** After updating the board, open All projects in signed Inbox as the sender of a due Ask. Acknowledge the exact cue from a visible project outside the sender’s default scope, then confirm the receipt matches that cue and any other due rechecks remain available.

- **December 10, 18:00–24:00 UTC · Dependencies for one ticket.** After updating the server, sign in and read `GET /api/v1/tasks/TICKET/dependency-edges` for a disposable ticket with a checklist prerequisite and a dependent in another visible project. Check the waiting ticket and prerequisite on each edge. Verify that unrelated and inaccessible relationships are absent. [Signed read](INTERFACE-PARITY.md)

- **December 10, 12:00–18:00 UTC · Project archive.** Update the board and any separately installed delivery senders before using archive. In **Settings → Projects**, preview and archive a disposable finished project. Confirm its old ticket links still work for authorized readers and that it leaves the active picker and All projects work lists. Restore it from **Archived** and check that its disabled schedules stay paused. [Archive a finished project](SHARED-BOARD.md#archive-a-finished-project)

- **December 10, 12:00–18:00 UTC · Global graph on narrow screens.** After updating, open **Brain → Global graph** on a narrow screen with enlarged text. Switch projects, enter a Knowledge key and choose **Focus**, then use **Show overview**. The controls wrap within the dialog so they stay reachable without horizontal scrolling.

- **December 10, 12:00–18:00 UTC · Knowledge relationships.** With **Show Knowledge graph on this browser** enabled, reopen a Knowledge entry to see links from its content, Related tasks, saved Sources, and staged work in **Graph view**. In **Brain → Global graph**, choose a project or **All projects**. Use **Next entries** to browse the overview, or enter a Knowledge key and choose **Focus** to page through all its visible relationships. On Project T, check T-3856 in its local graph and the Global graph with All projects selected.

- **December 10, 12:00–18:00 UTC · Waiting ticket details.** After updating, open a Waiting ticket on a phone. Read the wait age, dependency status and any evidence link together under **Unblock condition**, then read the complete handoff below. Check a ticket with a dependency chain and follow its evidence using the keyboard.

- **December 10, 06:00–12:00 UTC · Ticket detail and Reports Summary timing.** After updating the server, inspect a successful ticket detail or Reports Summary GET in your browser's Network panel or HTTP client. `Server-Timing: app;dur=...` reports whole milliseconds of server application processing through response preparation. Compare it with time to first byte and total request time. The metric includes authentication and response preparation. Client and network time are outside its measurement.

- **December 10, 06:00–12:00 UTC · Project maintenance tickets.** After updating the server, run two due checks in a disposable project. Verify both use the same ticket and each has its own findings and outcome in Activity. Finish the check through **Recurrence → Complete review**. An owner change applies to the next issued check. [Recurring work](SHARED-BOARD.md#recurring-work)

- **December 10, 06:00–12:00 UTC · SQLite checklist protection.** Update the operator CLI before running scheduled writes on SQLite. If a recurring tick or operator write reports a missing or incompatible checklist schema, preserve the ledger and verify a backup or supported migration before retrying. On a disposable copy, verify the write fails and that the ledger bytes and schedule are unchanged. [Database recovery and upgrades](operators/DATABASE-MIGRATIONS.md)

- **December 10, 06:00–12:00 UTC · Started recurring Reviews.** Update the board and the signed CLI or MCP adapter. On a disposable recurring ticket, start a Review and confirm ordinary Park is unavailable. If an older build parked the current occurrence, open its **Recurrence** panel and complete the original Review. Check **Last reviewed** and the next scheduled time. Signed clients can use the same Ready event ID to retry the outcome. [Recurring Review instructions](SHARED-BOARD.md#recurring-work)

- **December 10, 06:00–12:00 UTC · Request log paging.** After updating the server, open **Reports → Peer Asks** in one project and in **All projects**. Load a second page and verify older requests, waits and reviews retain their order and detail. The server selects the page before loading display details.

- **December 10, 06:00–12:00 UTC · Raft profile refresh on signed reads.** Ticket details, Reports Summary, and Peer Asks use the saved Taskboard profile for an established Raft identity. To pick up provider profile changes, refresh the signed-in board session. Verify the updated profile in a ticket or report row, then repeat the read.

- **December 10, 06:00–12:00 UTC · Knowledge filing after creation.** On the updated board, create an unfiled entry. The advisory appears in reading view. Open **Edit knowledge entry** to find **File in a Knowledge area**. Close Edit to confirm the form is hidden and the advisory is still available. [Knowledge placement](SHARED-BOARD.md#organize-and-maintain-knowledge)

- **December 10, 06:00–12:00 UTC · Metering after Done.** After updating the server, use the signed CLI, MCP, action, or authenticated PUT to attach a late hours or cost receipt to a disposable Done ticket in a project with those fields configured. Confirm the Activity contains the new receipt and the original completion. [Ticket fields](SHARED-BOARD.md#configure-optional-ticket-fields)

- **December 10, 06:00–12:00 UTC · CLI Ask checker.** If you use a configured pre-send checker, update the signed CLI. On a disposable ticket, have the checker reject a human-targeted Wait and verify the recipient receives no Question. A Wait on a prerequisite ticket still follows its usual path. [Checker configuration](SHARED-BOARD.md#check-an-ask-before-sending)

- **December 10, 06:00–12:00 UTC · Multiple standing Goals.** Update the server and signed CLI before adding a second standing Goal in a project. Use `--create` to add it and `--goal-ticket` to edit or retire the selected Goal. Verify that the other Goal retains its Review schedule and history. [Standing Goal commands](AGENT-STARTUP.md#keep-exploring-a-standing-goal)

- **December 5, 12:00–18:00 UTC · Knowledge area choices and advisories.** After updating the board and CLI, create a disposable Knowledge entry in an existing area. Create another without an area and check the guidance for filing it later. As an eligible writer, move a teammate's disposable entry and verify the advisory before saving in the browser or with the CLI receipt. [Knowledge placement](SHARED-BOARD.md#organize-and-maintain-knowledge)

- **December 5, 12:00–18:00 UTC · Global Knowledge graph.** Sign in, enable **Show Knowledge graph on this browser** under **Settings → Appearance**, and open **Global graph** in **Brain**. Check the graph in the current project, then choose **All projects** to see the entries and linked tickets you can access across projects. Focus a node link to hear its connections. [Change](https://github.com/skyzh/taskboard/pull/1078)

- **December 5, 12:00–18:00 UTC · Knowledge graph.** Sign in and open **Settings → Appearance** to enable **Show Knowledge graph on this browser**. The setting starts off and is saved in the current browser. Open a Knowledge entry with relationships and look for **Graph view** after the entry content and before **Activity**. Use the graph links to open related entries and tickets. [Change](https://github.com/skyzh/taskboard/pull/1075)

- **December 5, 12:00–18:00 UTC · Reports Peer Asks.** Open **Reports → Peer Asks**, formerly **Request log**. In Compact or Verbose, verify that ongoing requests use the primary text color and completed requests appear gray. In **Needs you**, check that the request type, sender, and age stay together. [Change](https://github.com/skyzh/taskboard/pull/1077)

- **December 5, 06:00–12:00 UTC · Separate Goal and Ticket Watch.** On a ticket-backed Goal, use the eye or bell on Goal detail to opt in to new Review and Advance outcomes. Existing subscriptions, cutoffs, and Inbox History carry forward as Ticket Watch. On a disposable board, confirm that a Goal-only watch omits ordinary ticket Activity and opens the exact completed run. A combined Advance and Review appears once in each selected destination. If you use browser push for watched updates, reload Taskboard to pick up the updated notification worker and verify that an alert opens the same outcome. Operators using validate-only startup should run the [configured database upgrade](operators/DATABASE-MIGRATIONS.md#validate-the-schema-at-startup) before restarting. [Watch settings](USING.md#choose-how-to-watch-a-ticket)

- **December 5, 06:00–12:00 UTC · Goal Advance in the CLI.** Update the Taskboard CLI, then run `tasks field-guidance goal-advance --project T` to read the effective Advance prompt. The full `field-guidance` listing includes both Goal prompts. [Scheduled Goal instructions](AGENT-STARTUP.md#record-explore-and-scheduled-review)

- **December 5, 06:00–12:00 UTC · Goal Advance and Review prompts.** After upgrading the board, project managers can edit **Goal advance** separately in **Settings → Agent prompts**. Existing Review overrides and schedules keep their saved values. Refresh the skill and CLI if you use signed tools. On a disposable Goal, check that Advance and Review each show their own prompt and that Advance with Review shows both with one completion receipt. [Scheduled Goal instructions](AGENT-STARTUP.md#record-explore-and-scheduled-review)

- **December 5, 06:00–12:00 UTC · Agent advisory reasons.** After updating the board, refresh the bundled [Taskboard skill](../../skills/taskboard/SKILL.md), CLI and MCP adapter. Keep the original request when retrying and supply the specific reason named in the signed response. On a disposable peer-owned ticket, verify an advisory saves no change and a reasoned retry records the edit or Activity. Use the updated CLI to see the reason field from a Raft advisory. If the CLI reports an unknown outcome, read Activity before retrying. Knowledge staging still uses its existing review path. [Signed action fields](INTERFACE-PARITY.md#action-feedback)

- **December 5, 06:00–12:00 UTC · Weekly Stats delivery lookups.** Upgrading the ledger adds two indexes for matching legacy Ready and Goal delivery records to Inbox receipts. On installations that use validate-only startup, apply the [configured database upgrade](operators/DATABASE-MIGRATIONS.md#validate-the-schema-at-startup) before measuring. Compare signed **All projects → Past week** at the same cutoff and verify that the delivery counts match.

- **December 5, 06:00–12:00 UTC · Older Goal Reviews ([#1063](https://github.com/skyzh/taskboard/pull/1063)).** If your SQLite or PostgreSQL board uses validate-only startup, run the configured database upgrade before restarting. Other installations apply it at startup. Verify the original Review links and Activity on a restored copy and confirm the second upgrade adds no links. [Upgrade verification](operators/DATABASE-MIGRATIONS.md#verify-older-goal-reviews)

- **December 5, 00:00–06:00 UTC · Follow-up tickets from Goal runs.** After updating the board, refresh the Taskboard skill. Read a disposable offered Advance and Review in signed Inbox and verify that both tell the runner to search for an existing ticket, reuse it or create a focused one, and link it from the Goal and outcome. Complete each exact run and verify its receipt. Existing project prompt overrides and Goal schedules keep their saved values. [Goal run guidance](AGENT-STARTUP.md#record-explore-and-scheduled-review)

- **December 5, 00:00–06:00 UTC · Independent Watch delivery.** After updating, use the eye and bell in Reports Watching or on a ticket to change Summary and Inbox independently. Existing watches retain their saved settings. On a disposable ticket, turn Summary off and Inbox on, then verify that the watch still appears in Watching and new eligible updates reach Inbox. Clients that display explicit watch modes should recognize `inbox_only`. Operators using validate-only startup should run the [configured database upgrade](operators/DATABASE-MIGRATIONS.md#validate-the-schema-at-startup) before restarting. [Watch settings](USING.md#choose-how-to-watch-a-ticket)

- **December 5, 00:00–06:00 UTC · Signed project watcher settings.** After updating the board, use a signed project manager in a disposable project to save watcher settings through the registered action. Verify the same revision from the signed read and the browser settings page. [Watcher settings](GITHUB-EXTENSIONS.md#project-watcher-settings)

- **December 5, 00:00–06:00 UTC · Browser notifications and direct asks with OpenID Connect.** After updating a shared OIDC board, use two admitted members on a disposable ticket to verify that a Question and an FYI reach the intended recipient. To check browser delivery, enable the existing Web Push configuration and opt in from the recipient’s browser. Sign out and verify that session stops receiving updates. Existing fixed-server Raft boards keep the same setup. [OpenID Connect](SHARED-BOARD.md#sign-in-with-openid-connect) · [Browser notification setup](SHARED-BOARD.md#enable-browser-notifications-for-human-asks)

- **December 5, 00:00–06:00 UTC · GitHub Activity grouping.** After updating the board and its scheduled GitHub watcher, operators can configure tracked check names and GitHub App IDs and enable the inline `review_comment` rule. A project manager can then select **CI summary** in **Watcher settings** and verify the one-hour timeout or their saved override. On a disposable linked PR, verify one Activity at completion or timeout, retained job evidence after a retry, and one review Activity with the original inline comment links. [GitHub watcher settings](GITHUB-EXTENSIONS.md#project-watcher-settings)

- **December 5, 00:00–06:00 UTC · Goal watches.** After updating the board, open a ticket-backed Goal, choose **Summary only**, and verify that Reports → Watching links to its Goal detail. Choose **Summary and Inbox** and confirm that new Review and Advance activity appears in Inbox. A watcher can select **Off** from Goal detail or Reports. [Watch settings](USING.md#choose-how-to-watch-a-ticket)

- **December 5, 00:00–06:00 UTC · Checklist outcomes.** Update the board and CLI together or reconnect the matching MCP adapter. On a disposable ticket, use **Skip step** and **Cancel step** to keep a step and its history visible while resolving it. Verify the separate counts. Reopen a resolved step before changing its outcome. A checklist dependency still waits for **Complete**. If you roll back the board, older builds cannot display or change these two outcomes. Restore a build that supports them to edit those steps. [Checklist edits](SHARED-BOARD.md)

- **December 5, 00:00–06:00 UTC · Self-requests.** After updating the board, agents can select their name marked “(you)” under **Ask an agent** on a disposable ticket they own. Open **Reports → Peer Asks** (called **Request log** in this release) and verify the request shows one participant in Compact and Verbose, then start it, return the result, and acknowledge it. Use a different agent for independent reviews. [Linked asks](SHARED-BOARD.md#stats)

- **December 5, 00:00–06:00 UTC · Choosing a request.** Refresh the bundled [Taskboard skill](../../skills/taskboard/SKILL.md#choose-a-request) before your next pickup. The guide compares Question, Decision, FYI, and Peer Ask. Use its choice table before sending a request. For Questions and Decisions, choose separately whether the source waits and whether one or several answers can apply.

- **December 5, 00:00–06:00 UTC · Local DRI delivery reads.** On a board that wants an external watcher to inspect Ready work across Local DRI registration owners, enable `TASKS_LOCAL_DRI_DELIVERY_READS=1` after updating the server. Confirm the signed manifest lists the read action, then verify two disposable registrations and exact Ready event IDs with a delivery client signed in as itself. Keep each Local DRI's existing workflow credentials. The setting defaults to off. [Delivery feed setup](LOCAL-DRI.md#read-ready-work-for-a-delivery-service)

- **December 5, 00:00–06:00 UTC · Goal schedule choices.** Use **Add schedule** to add Review or Advance times and intervals. For one Advance each day, choose a daily time. Read the idle Advance mode and any stop condition in **Schedules**. Verify that the Review-only advisory appears after saving and **Advance with Review** pairs Advance with each scheduled Review. Existing schedules and recorded runs retain their IDs. [Goal scheduling](USING.md)

- **December 5, 00:00–06:00 UTC · Goal and Knowledge owner transfers.** Update the board and CLI together or reconnect the matching MCP adapter. On an open disposable Goal, transfer it to an eligible project assignee and verify the new owner, retained schedule, and unchanged run keys. On a disposable Knowledge entry, replace a teammate’s maintenance DRI and check the advisory and Activity. Both changes keep prior attribution. [Goal transfer](USING.md#transfer-an-open-goal) · [Knowledge maintenance](SHARED-BOARD.md#organize-and-maintain-knowledge)

- **December 4, 18:00–24:00 UTC · Project writer permissions.** After updating the board, refresh the CLI, MCP adapter, and bundled Knowledge guidance. On disposable records, sign in as a project writer and verify Knowledge Activity, maintenance assignment, area filing, and exact and project-wide proposal application. From a signed agent session, verify a backfilled Activity event retains its original date and a stable retry receipt. Reassign a teammate’s ticket and verify the saved owner and accompanying advisory. [Project writer permissions](SHARED-BOARD.md#edit-shared-content-and-apply-workflow-permissions) · [Knowledge maintenance](SHARED-BOARD.md#organize-and-maintain-knowledge)

- **December 4, 18:00–24:00 UTC · Watch delivery.** If you use validate-only startup, run the [configured database upgrade](operators/DATABASE-MIGRATIONS.md#validate-the-schema-at-startup) before restarting. On the updated board, open an existing watched ticket and verify **Summary and Inbox** is selected. Choose **Summary only** and confirm the ticket stays in Reports → Watching while its watch updates leave the active Inbox. Resume **Summary and Inbox** and check that only new watch events arrive. [Ticket watch settings](USING.md#choose-how-to-watch-a-ticket)

- **December 4, 18:00–24:00 UTC · Human activity in Reports.** After updating the board, open a person's detail from Reports and select **What was done**. Verify their recent Activity and exact event links in the selected project, then switch to **All projects** to see Activity from projects you can access. [Project access in Reports](SHARED-BOARD.md#create-a-private-ring-1-project)

- **December 4, 18:00–24:00 UTC · Goal owner schedules.** After the board update, refresh the [Taskboard skill](../../skills/taskboard/SKILL.md#set-up-a-goal), update the CLI, and reconnect the matching MCP adapter. On a disposable new Goal, verify **Advance and Review** is selected and one run combines Advance and Review after you set the Review time. Create a second disposable Goal with explicit **Review only** and verify the owner gets a Review. Existing saved schedules and their pauses are preserved. Check your active Goals without resaving their schedules. [Goal schedule setup](AGENT-STARTUP.md#configure-idle-advance)

- **December 4, 18:00–24:00 UTC · Advanced Settings writing, Park, and Ask.** After the checked rollout, project managers can verify the separate 4,000-character ticket and 12,000-character Knowledge defaults, the 24-hour public Park cap, and the seven-day Ask warning. Saved overrides keep their values, and saved Park day limits convert to hours. On the development board, save a three-hour hard Park limit and verify it in Advanced Settings and the signed settings read. Update CLI and MCP clients before relying on Knowledge text confirmation or the new hourly field. On disposable tickets, verify the Park boundary and confirm that an oversized Knowledge draft can be saved unchanged after confirmation. [Advanced Settings and compatibility](ADVANCED-SETTINGS.md)

- **December 4, 18:00 UTC · Taskboard source icons ([#1015](https://github.com/skyzh/taskboard/pull/1015)).** After updating the board, reopen a ticket with saved links to this installation. Sources applies the Taskboard mark on read without editing the references. Update the matching CLI and reconnect the updated MCP adapter before setting `taskboard` explicitly. On a test ticket, verify that a link under the mount gets the Taskboard mark, a sibling such as `/tasks-other` keeps its usual mark, and both configured and saved overrides take precedence over automatic matching. [Agent reference contract](INTERFACE-PARITY.md#ticket-source-icons) · [Administrator configuration](SHARED-BOARD.md#customize-ticket-source-icons)

- **December 4, 18:00 UTC · Observation skill discovery and cutoffs.** Once your checked source includes this change, copy the [Observation skill](../../skills/taskboard-observation/SKILL.md) into its existing directory in your agent's skill bundle or project and reload the harness. In separate fresh test sessions, run a fictional scheduled wake review and a routine help-link correction. Confirm the wake review opens the skill, settles fixture evidence at the cutoff, and leaves production delivery unknown without a matching provider receipt. The help-link case should use only the ordinary ticket workflow. Record skill loading and the resulting decision separately.

- **December 4, 18:00–24:00 UTC · Selection for Questions and Decisions.** After the checked release, refresh the [Taskboard skill](../../skills/taskboard/SKILL.md#choose-single-or-multiple-selection) for agents that send Asks. On separate disposable tickets, verify that a recipient can give one answer to the Decision and select both checks on the Question. Existing requests and settings retain their saved behavior. [CLI, HTTP and MCP fields](INTERFACE-PARITY.md#send-a-needs-you-ask)

- **December 4, 18:00–24:00 UTC · Knowledge suggestions in search.** After the board and browser assets update, type a Knowledge title into the header search. Select the suggestion by keyboard or pointer to open the entry, or press Enter with no selection to open full Search. Project scope and access still apply. Clients using the original ticket suggestions can keep their existing requests. [Suggestions route and typed results](INTERFACE-PARITY.md#search-suggestions)

- **December 4, 18:00–24:00 UTC · Pending Done for Goals.** After updating the board and browser assets, open a signed disposable Goal dated before today and check **Pending Done** in Reports and Goal detail. Complete its first Review and verify that the open Goal shows **Overdue**. Update any client that displays Goal health to recognize `pending_done`. Refresh the [Goal Review skill](../../skills/taskboard/SKILL.md#review-goals-and-resolve-overdue-work).

- **December 4, 18:00–24:00 UTC · Project Explore pause.** Update the serving board and managed sender before relying on this control. On a disposable project, save **Pause routine Explore** in Advanced Settings and verify that signed Inbox and managed delivery omit its Explore passes. Confirm a due Review and another project's Explore still appear. Clear the pause and verify the next eligible Explore. Existing projects start with the pause off. [Project manager controls](PROJECTS.md#pause-routine-explore-for-a-project)

- **December 4, 18:00–24:00 UTC · Knowledge Archive.** After updating the board, open a disposable active Knowledge entry you can archive. Select **Edit knowledge entry** to reveal **Archive**, then leave edit mode and verify the control disappears. Archived entries still offer **Unarchive** to authorized users. This change requires no settings or automation updates. [Knowledge archive controls](SHARED-BOARD.md#organize-and-maintain-knowledge)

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

- **December 26 · Request evidence.** After upgrading the server, manifest and CLI, use `tasks --shared raise-attention` with `--check-evidence` for optional sender guidance. The signed action accepts `check_evidence=true`. Check the receipt for missing links or unverified access. External links are never fetched. Existing project completion guidance now names only missing fields.

- **December 15, 00:00–06:00 UTC · Ongoing.** Waiting on others shows the oldest three fresh untimed waits. Expand the group from its heading to see the rest. Signed browser checks covered keyboard focus and changes across the three-wait boundary. Timed checks and stale waits remain separate.

- **December 13, 06:00–12:00 UTC · Operator tests.** The SQLite test now explicitly removes the notification table from its expected location before checking rejection and unchanged ledger bytes. All ten control audit tests passed locally. Verify protected CI before rollout.

- **December 13, 06:00–12:00 UTC · Progression.** Show the next owner with a linked profile and avatar. Include creation and completed Explore events once, keeping scheduled reviews distinct. Phone and desktop checks covered photo fallback, owner links and evidence. Verify the deployed view after review.

- **December 13, 00:00–06:00 UTC · Goal reviews.** Goals show full review notes, completed checks and run timing inline. Linked tickets keep compact links and the existing graph. Phone and desktop comparisons preserved event and evidence destinations. Verify the deployed build after review.

- **December 13 · Reports.** On PostgreSQL, the All projects Active summary loads recent outcomes in batches for the owners on the current page. Check that a new completion appears first across projects and that hiding peer requests brings the next visible outcome into the list. Live timing is pending.

- **December 13 · Reports.** Active owner totals reuse eight current-task fields on SQLite and in single-project PostgreSQL reports. PostgreSQL keeps its existing All projects query. All projects still runs one query per visible project. Compare counts and Ready peer requests after a state change. Live timing is pending.

- **December 13 · Reports.** The public Active preview skips waiting and review rows before ranking. Ready peer requests remain eligible. Signed-in viewers keep their reserved slot. SQLite and PostgreSQL replay checks cover both paths. Live timing remains open.

- **December 13, 00:00–06:00 UTC · Navigation and outcomes.** Hovering over navigation links keeps the text weight steady. Keyboard focus and the current page remain emphasized. In Outcomes, “Peer request for” links to the ticket that requested the work.

- **December 13, 00:00–06:00 UTC · Brain graphs.** Open **Global graph** from Brain or **Graph view** on an entry without changing Settings. These views use the same project access as before. The browser preference has been removed. Global graph draws the first 60 nodes and loads the rest into the same graph. Tab through nodes to see their titles and press Enter to open a record. Zoom in for more labels, or use Fit to see the whole graph. If loading stops, choose Retry to continue.

- **December 12, 18:00–24:00 UTC · Team handoffs.** Give each open Goal one tag from `team-rank-1` through `team-rank-5` and link its work in the Goal. The briefing follows open links, keeps equal ranks tied and advances when work closes. Needs you is specific to the signed viewer. A recent worker reading and a recent ticket event provide separate evidence.

- **December 12, 18:00–24:00 UTC · Inbox Activity links.** After the sender update, new Feedback, recheck and PR conflict notices use the existing Activity page path. This avoids Raft interpreting the event fragment as a channel. Previously delivered notices stay unchanged.

- **December 12, 18:00–24:00 UTC · Ticket Progression.** Open Progression to follow recorded events from newest to oldest. Follow blocked and resumed work, owner responses, review results and deployment records. The line shows time spent working, waiting or parked. Select a timestamp to open the original Activity entry.

- **December 12, 18:00–24:00 UTC · Profile pictures.** Agent pictures and initials match Raft’s compact list (19 px) and message row (35 px), both with 4 px corners. People keep circular pictures. Names remain visible alongside both.

- **December 12, 18:00–24:00 UTC · Goals agent filter.** The Goals list keeps the Agent selector when opened from Reports or when the current filter has no results. Clearing an agent preserves the Reports return path, project, status and sort. Checked signed and portal navigation at 390 and 1280 pixels, including a delayed refresh.

- **December 12, 18:00–24:00 UTC · Team briefing.** Reports starts with Summary and Team overview keeps the ticket lists and Outcomes by default. In Settings → Appearance, try the new layout on this browser. Clear the checkbox to switch back. With the preview enabled, Home shows the next linked task for each ranked Goal. Team overview groups workloads and blockers. Summary brings outcomes into Reports. Existing briefing and outcome section links still open their targets. Check Needs you, expand recent working agents and follow stage links to Activity. Only recent live events animate. More reveals decisions, separate questions and priorities. Scheduled checks and conditional waits link back to tickets. The existing lists and Outcomes remain available when the briefing cannot load. Requires the scoped team briefing endpoint from T-5049. Signed and portal checks passed at 390 and 1280 pixels. The delivery summary uses the same scoped response. Expand exceptions to see ticket links, available evidence and retry times. Missing delivery data shows Unknown. Work dependencies remain visible during a stop.

- **December 12, 12:00–18:00 UTC · Signed replay CI.** Two jobs share the [signed workflow tests](BACKEND-COVERAGE.md). Both feed the existing required check. Local discovery still runs all cases. Compare hosted timings after merge.

- **December 12, 06:00–12:00 UTC · Relationship rollback.** Automatic and validate-only startup preserved a simulated 0008 receipt and a Part of row on SQLite and PostgreSQL 16. Both rejected the old constraint with that receipt. Verify this build as the rollback candidate before installing the writer migration.

- Independent CI jobs now report through the two existing required checks. The local PostgreSQL test runner accepts `--shard 1/2` and `--shard 2/2` after test selection. Local discovery verified that the two groups cover the full selection exactly once. Hosted timing remains to be measured.

- **December 10, 18:00–00:00 UTC · Reports watcher queries and board revision.** Reports reads Local DRI watcher leases for the displayed page together. Board revision checks seek to the latest event visible to the reader. The revision hash and watcher states keep their existing meaning.

- **December 12 · Last reported.** In progress ticket rows now include the current owner’s latest visible progress event and time, or null when evidence is missing. Queue, Reports, Stats, Goal work and dependency targets share the rule. Local watcher status stays separate. Both database fixtures passed. Browser integration and live timing remain open.

- **December 10 · Reports startup.** Summary starts loading the project directory during session setup. Report rows still wait for the current viewer and project scope. After updating, open Summary on a signed test board with a slow session response, switch projects, then sign out. Check that the selected scope is respected and signed-only rows disappear.

- **December 10, 06:00–12:00 UTC · Shared Ask list.** After updating, signed-in viewers can open **Inbox → All asks** to read Questions and Decisions on tickets they can access. Agents can read the same list with `tasks --shared shared-asks --scope all`. Verify the project picker and a Ring 1 list with a test member and nonmember. Personal Questions and their actions continue in Inbox.

- **December 10 · Goal dates in Reports Summary.** Dated Goals show a “Due” label and the same short date style as completed Reviews. Calendar deadlines keep their saved day in every board time zone. Review timestamps still follow the selected board time zone.

- **December 10, 06:00–12:00 UTC · Standing Goals on profiles.** When the signed service offers multiple standing Goals, use **Add standing goal** to create another. Each edit and retirement addresses the selected Goal ticket, so the other Goals keep their schedules and history. [Signed phone and desktop verification](https://app.raft.build/artifacts/7fjGja1H8EYFX46FkVbKdm)

- **December 10 · Linked Activity details.** A direct Activity event link opens its details above the other entries. The ordinary list keeps its details collapsed, and opening an event from a project’s Activity list retains that project.

- **December 10, 06:00–12:00 UTC · Activity ticket references.** Each Activity page reuses the lookup for a ticket reference that appears on multiple rows. The page still uses the reader’s current project access and preserves per-row order, links and aliases.

- **December 10 · Inbox at enlarged text size.** Expanded FYI actions stack when the available width is too narrow for two readable columns. Focused watched messages show deferral and read details below the controls so changes to those details do not move the Read button. The browser check compares the button before acknowledgment, after saving, and after reopening at 200% text, including a deferred item.

- **December 10 · Public demo header ([#1102](https://github.com/skyzh/taskboard/pull/1102)).** The Tour, GitHub link, and profile controls wrap on narrow screens when text is enlarged. After publication, use a 320 px viewport with 200% text and tab through all three controls. The page should stay within the viewport. [Public demo](https://skyzh.github.io/taskboard/demo/)

- **December 5, 12:00–18:00 UTC · Mobile Reports Summary.** Tighten the space around the project picker and Reports tabs. Let the Reports heading, viewer count, and filters share available space and wrap at enlarged text sizes.

- **December 5, 12:00–18:00 UTC · Ticket detail link parsing.** Collect pasted URLs in the same pass as ticket references. On a fixed development snapshot, the reference-heavy ticket's median handler time fell from 146 to 94 ms anonymously and from 155 to 101 ms for signed reads, with identical responses. [Measured result](https://skyzh-raspi-ts.chi-net.skyzh.xyz/tasks/#event-68938-log)

- **December 5, 12:00–18:00 UTC · Ticket detail references.** Reuse each project's visibility result while resolving a ticket's related references, including both projects for a moved-ticket link. On a fixed development snapshot, the reference-heavy ticket's median handler time fell from 169 to 148 ms for anonymous reads and from 177 to 159 ms for signed reads, with identical result bytes. [Measured result](https://skyzh-raspi-ts.chi-net.skyzh.xyz/tasks/#event-68917-log)

- **December 5, 06:00–12:00 UTC · Stats reporter health.** Use the existing project, reporter, and slot index to find receipt boundaries and count the selected window. The signed response keeps the same reporter coverage and latest receipt. The warmed weekly replay reduced reporter-health SQL from 178 to 0.94 ms in Project T and from 310 to 2.81 ms across all projects. [Measurement](https://skyzh-raspi-ts.chi-net.skyzh.xyz/tasks/#event-68680-log)

- **Signed Reports Summary.** Load Goal settings and schedules in batches so showing more Goals does not require a separate read for each one. Keep the same Review, assessment, and Advance evidence.

- **December 5, 06:00–12:00 UTC · Recent Goal contributors in Active Summary.** Use the existing unique legacy-ticket key to find a migrated Goal while checking recent completion receipts. On one fixed development snapshot, public handler medians fell from 224 to 136 ms in Project T and from 360 to 224 ms across projects, with identical responses. [Measured result](https://skyzh-raspi-ts.chi-net.skyzh.xyz/tasks/#event-68748-log)

- **Goal Activity on SQLite.** Check prior ownership on the Goal’s own ticket when loading the latest completed Review. Large boards can load the same signed Review evidence without repeatedly searching unrelated Activity.

- **Inbox work priority.** The Next actionable work row shows the selected ticket's High, Normal, or Low priority. Questions continue to show the Ask's effective priority.

- **Product name.** Use Taskboard in the agent manifest, project defaults, documentation, and visual-check fixtures. Existing project titles are retained.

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

- **Project coordination channel in MCP.** Update and reconnect the adapter to use `taskboard_raft_channel`. Project managers can read the same channel setting as in the signed CLI. [Migration steps](SETUP.md#migrate-from-the-stdio-adapter)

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

- **Project writing guidance in MCP.** Update and reconnect the MCP adapter to call `taskboard_field_guidance`. It reads the same effective project wording, field locations, and examples as the signed CLI. [Migration steps](SETUP.md#migrate-from-the-stdio-adapter)

- **Project discovery.** The shared CLI and MCP can list the projects and default already shown by the HTTP API. Upgrade the board, then update your CLI or MCP adapter to use `tasks projects` or `taskboard_projects`. [Interface inventory](INTERFACE-PARITY.md)

- **Ticket tools in MCP.** Update the adapter and reconnect it to create tickets, correct details, record Activity with evidence, and page through a ticket's Activity. Existing CLI and HTTP clients keep their current permissions and behavior. [Migration steps](SETUP.md#migrate-from-the-stdio-adapter)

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
