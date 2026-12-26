# Advanced Settings

A project manager can edit these settings under **Settings → Advanced Settings**. Other signed project members can read the effective values. Each save replaces the settings for that project at the displayed revision. If another manager saved first, review the new revision before retrying.

| Setting | Default | Effect |
| --- | --- | --- |
| Ask warning count and lookback | Three saved Asks in seven days | The requester sees an advisory warning after reaching the count in the rolling UTC window. Leave the lookback blank to use Lifetime. |
| Ask limit per recipient and lookback | Disabled with a seven-day lookback ready to configure | The rolling project count for a recipient includes Questions and Decisions. FYIs are excluded. Reaching this count leaves sending available. |
| Recommended ticket writing length | 4,000 characters | The board asks for confirmation when applicable ticket text exceeds this recommendation. |
| Recommended Knowledge writing length | 12,000 characters | The board asks for confirmation when a new, edited, or staged Knowledge brief exceeds this recommendation. |
| Maximum future Park time | 24 hours | New or changed timed Park returns must fit within this hard limit. Leave the value blank to remove the limit. |
| Park advisory (hours) | Disabled | A timed Park beyond the suggested latest return asks the owner to confirm the later time. |
| Fallback Waiting review (hours) | Disabled | The owner receives a repeating review when a Waiting ticket has no usable trigger or prerequisite. |
| Ready pickup grace | 20 minutes | The signed hourly inventory flags an agent-owned Ready ticket once it has waited this long. |
| Overdue Park grace | 60 minutes | The signed hourly inventory flags an ordinary Park return after its saved time plus this grace period. |
| Ready backlog cue | On, threshold three | A separate delivery workflow uses this value when the Ready count exceeds the threshold. Switching it off retains the threshold. |

The sent-request read retains the lifetime Ask count. The `ask_policy` response includes the ticket warning and any configured rolling recipient count. These historical settings are advisory. The board administrator separately sets [shared workload points](INTERFACE-PARITY.md#preview-and-adjust-ask-capacity) for open Asks with `save-ask-policy`. Neither limit blocks sending. Reuse the same key and fields on retry to avoid a duplicate.

Signed clients can read `/api/v1/raft/project-advanced-settings?project=T`. A manager can send `set-project-advanced-settings` with the project, current revision, and complete settings document.

On upgrade, the original `writing_recommendation` remains the ticket setting. The separate Knowledge setting is `knowledge_writing_recommendation`. Saved Ask lookbacks, including Lifetime, keep their values. The board converts saved `max_park_days` to hours at 24 hours per day. Clients should read and send `max_park_hours` for exact values. If an older day limit converts to more hours than a JSON number can represent safely across clients, the API uses an exact decimal string. A client can echo the string unchanged or replace it with a supported numeric limit. Legacy settings reads include the previous day field rounded up to the next whole day. Echoing the rounded value leaves the exact hourly cap in place.

## Agent Done evidence

The API setting `done_evidence_advisory` defaults to false in existing and new projects. It applies to agent Done and Closed submissions through the signed service. Human completion is unchanged.

After deploying the server, update agent clients. To opt in only Project T, a project manager reads `project-advanced-settings` with `project=T`, copies the returned settings and changes only `done_evidence_advisory` to true. Send the complete settings with the same project and revision to `set-project-advanced-settings`. Read the project again and verify the flag and revision. Check a second project's unchanged value. Roll back by repeating this procedure with false at the latest revision. If the revision changed, reload before editing. No schedule or database migration is needed.

Use the Done note to say which requested outcome is complete. Give the check and result in `verified_by` and list unfinished work and its next owner in `remaining`, or write “None”. For example:

```sh
./tasks --shared done T-123 "Delivered the requested proposal." \
  --verified-by "Compared both options with the signed requirements." \
  --remaining "Implementation is assigned to Avery on T-124."
```

When closing unfinished work, provide the same two evidence fields alongside the closure reason. Missing fields, pending Asks from anyone on the ticket, answers or Feedback without owner acknowledgment, outstanding worker handoffs or checklist steps left open after this submission trigger `DONE_EVIDENCE_REQUIRED`. The rejected attempt saves nothing. If delivery is still in scope, keep the ticket open. For a completed narrower scope, record why with `--force --force-reason "Only the proposal was requested. Avery owns T-124."` or `force=true` with `force_reason`. The reason does not grant access or bypass mandatory completion verification. The advisory checks supplied fields and known open work. Agents must still judge whether the evidence proves the outcome.

The ticket owner records one Activity entry for each response. Describe what changed, who owns the next step or why the request was declined. Use the exact reference in the advisory. Questions use the request ID, Decisions use the answer event ID and Feedback uses the submission event ID.

```sh
./tasks --shared log T-123 "Added the requested comparison." --response-ref ask:42 --disposition action
./tasks --shared log T-123 "Avery owns implementation on T-124." --response-ref decision:87 --disposition handoff
./tasks --shared log T-123 "Declined the export because it would expose private data." --response-ref feedback:92 --disposition decline
```

Signed `record-activity` takes `response_ref` and `disposition` together with the note. Reading a response or posting an ordinary note leaves it outstanding. Inspect `context.response_acknowledgment` in Activity to verify each link.

The current owner can acknowledge an outstanding Question or Decision answer after the ticket reaches Done. Use the same `ask:` or `decision:` reference and disposition. The ticket stays Done and the original completion evidence remains intact. Check Activity before retrying. The exception excludes Feedback, ordinary updates and Closed tickets.

The original sender can also mark an answer received privately, even after handoff and completion. Run `./tasks --shared sent-requests T-123 --include-answered`, then use the exact returned reference with `./tasks --shared acknowledge-sent-response T-123 decision:87`. The signed action of the same name accepts `id` and `response_ref`. Repeating it returns the same `acknowledged_at`. This changes only the sender’s request state. The owner’s Activity evidence requirement still applies. Sent requests link answered Decisions to their Activity events. Personal Questions keep their answers in the request.

Verify the saved Done or Closed event in Activity or read `task.context.done_evidence` with `./tasks --shared show T-123 --json`. After a lost reply, inspect the saved event before retrying.

## Agent Wait evidence

Upgrade the server and agent clients first. Check that the registered `advance-task` action accepts `blocked_action` and `blocker_event`. The enforcement switch `wait_evidence_required` defaults to false so older clients can still record dependencies during an upgrade. A project manager can enable it with `set-project-advanced-settings`. Read `project-advanced-settings`, copy the complete settings, change only this flag to true and submit the current revision. Verify the returned revision and flag with a fresh read. To roll back, read again and restore the previous flag at the latest revision. Existing waits and saved prompts stay in place.

Read `tasks --shared field-guidance wait --project T`. The Wait prompt can be edited independently of Unblock review under Agent prompts. Check whether the next action really needs the other ticket. Continue independent work now. Use Park for a timed revisit.

For example, suppose the signed package on T-17 is required before T-23 can ship. Read `tasks --shared show T-17` and check its current event. If that event is 42, record the dependency and verify it.

```sh
tasks --shared wait T-23 "The installer requires the signature produced by T-17." --blocked-by T-17 --blocker-event 42 --blocked-action "Publish the installer"
tasks --shared show T-23
```

The signed action and ticket transition endpoint use the same fields. The note explains why, and the saved `context.wait_evidence` identifies the action, checked event and owner who resumes. Done clears a ticket dependency. For an earlier checklist result, supply both `--blocked-by-step` and `--blocked-by-step-label`. Recheck the ticket if its event or label changes. A completed dependency cannot justify a new evidenced wait.

Human writes retain their normal requirements. Existing Ask, Feedback, peer and independently reviewed waits use their own exact records. An authorized exceptional wait still needs its prescribed reason and recheck. A force reason cannot substitute for a ticket event.

## Configure Park and Waiting reviews

In Advanced Settings, set the Park advisory and fallback Waiting review to the number of hours your project uses. Leave either field blank to disable that setting. Save and reopen the panel to verify the effective values. Managers can also read back the saved revision and settings with the signed project settings action.

When entering a timed Park return, Taskboard compares it with the current time plus the advisory duration. A time at or before the suggested latest return can save directly. To keep a later time within the hard hourly limit, confirm the advisory in the browser, use `--confirm-long-park` in the CLI, or send `confirm_long_park: true` through the signed API. Agents also give a reason in `--confirm-long-park-reason` or `confirm_long_park_reason`. Saved schedules, Goal schedules and dependency reviews retain their existing triggers.

A Waiting ticket without a usable trigger or prerequisite gets an owner review at the configured interval. Acknowledge the exact Inbox review if the blocker remains. The ticket stays Waiting and the same wait can receive a later review. Use the existing resolution action when the prerequisite clears. Earlier reviews and configured triggers keep their own timing.

## Related workflow alerts

The two grace settings govern warnings in the signed hourly inventory. They leave ticket state, wake schedules, and delivery eligibility unchanged. The backlog settings supply the threshold and switch for the separate Ready backlog cue.

Authentication, storage, request-size and transport ceilings remain separate from project workflow settings.

### Optional private history for directed Questions

Server operators can opt in per project at application construction. For example,
`app.config["REQUEST_TRACE"] = {"LAB": {"require_reason": True}}`
retains evidence links at send time and records subsequent adjustments, answers
and withdrawals on new directed Questions. A project with an empty options map
keeps history with optional reasons. The default empty project map disables
collection and reading. Disabling a project does not delete previously saved
history. Existing request data and the operator audit remain separate.

An optional `checker` callable in the project options receives the sender key
and an immutable sequence of label and URL pairs before a send with evidence.
Use a local check with no network access. A false result rejects the send.
For projects requiring reasons, supply `withdrawal_reason` on the signed
`cancel-attention` action. Only the original sender and named recipient with
current access can read `request-trace` using the ticket and request IDs.
The trace retains no answer or corrected prompt text. Private reasons and
evidence are absent from general Activity. Team requests, FYIs and Decision
events keep their existing policies.
