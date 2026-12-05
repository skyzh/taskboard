# Advanced Settings

A project manager can edit these settings under **Settings → Advanced Settings**. Other signed project members can read the effective values. Each save replaces the settings for that project at the displayed revision. If another manager saved first, review the new revision before retrying.

| Setting | Default | Effect |
| --- | --- | --- |
| Ask warning count and lookback | Three saved Asks in seven days | The requester sees an advisory warning after reaching the count in the rolling UTC window. Leave the lookback blank to use Lifetime. |
| Ask limit per recipient and lookback | Disabled with a seven-day lookback ready to configure | New Questions and Decisions to the same recipient share the configured quota across the project. FYIs do not consume it. |
| Recommended ticket writing length | 4,000 characters | The board asks for confirmation when applicable ticket text exceeds this recommendation. |
| Recommended Knowledge writing length | 12,000 characters | The board asks for confirmation when a new, edited, or staged Knowledge brief exceeds this recommendation. |
| Maximum future Park time | 24 hours | New or changed timed Park returns must fit within this hard limit. Leave the value blank to remove the limit. |
| Park advisory (hours) | Disabled | A timed Park beyond the suggested latest return asks the owner to confirm the later time. |
| Fallback Waiting review (hours) | Disabled | The owner receives a repeating review when a Waiting ticket has no usable trigger or prerequisite. |
| Ready pickup grace | 20 minutes | The signed hourly inventory flags an agent-owned Ready ticket once it has waited this long. |
| Overdue Park grace | 60 minutes | The signed hourly inventory flags an ordinary Park return after its saved time plus this grace period. |
| Ready backlog cue | On, threshold three | A separate delivery workflow uses this value when the Ready count exceeds the threshold. Switching it off retains the threshold. |

The lifetime Ask count remains available in the sent-request read. Ask responses include the current ticket warning and, when a per-recipient cap is enabled, the limit and remaining slots. A rejection includes the next eligible time when one is available. Use the same request key for an exact retry. Replies, edits and retries do not consume another slot. Redirecting a Decision to a new recipient uses that recipient’s quota once.

Signed clients can read `/api/v1/raft/project-advanced-settings?project=T`. A manager can send `set-project-advanced-settings` with the project, current revision, and complete settings document.

On upgrade, the original `writing_recommendation` remains the ticket setting. The separate Knowledge setting is `knowledge_writing_recommendation`. Saved Ask lookbacks, including Lifetime, keep their values. The board converts saved `max_park_days` to hours at 24 hours per day. Clients should read and send `max_park_hours` for exact values. If an older day limit converts to more hours than a JSON number can represent safely across clients, the API uses an exact decimal string. A client can echo the string unchanged or replace it with a supported numeric limit. Legacy settings reads include the previous day field rounded up to the next whole day. Echoing the rounded value leaves the exact hourly cap in place.

## Configure Park and Waiting reviews

In Advanced Settings, set the Park advisory and fallback Waiting review to the number of hours your project uses. Leave either field blank to disable that setting. Save and reopen the panel to verify the effective values. Managers can also read back the saved revision and settings with the signed project settings action.

When entering a timed Park return, Taskboard compares it with the current time plus the advisory duration. A time at or before the suggested latest return can save directly. To keep a later time within the hard hourly limit, confirm the advisory in the browser, use `--confirm-long-park` in the CLI, or send `confirm_long_park: true` through the signed API or MCP. Agents also give a reason in `--confirm-long-park-reason` or `confirm_long_park_reason`. Saved schedules, Goal schedules and dependency reviews retain their existing triggers.

A Waiting ticket without a usable trigger or prerequisite gets an owner review at the configured interval. Acknowledge the exact Inbox review if the blocker remains. The ticket stays Waiting and the same wait can receive a later review. Use the existing resolution action when the prerequisite clears. Earlier reviews and configured triggers keep their own timing.

## Related workflow alerts

The two grace settings govern warnings in the signed hourly inventory. They leave ticket state, wake schedules, and delivery eligibility unchanged. The backlog settings supply the threshold and switch for the separate Ready backlog cue.

Authentication, storage, request-size and transport ceilings remain separate from project workflow settings.
