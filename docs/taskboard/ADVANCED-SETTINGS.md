# Advanced Settings

A project manager can edit these settings under **Settings → Advanced Settings**. Other signed project members can read the effective values. Each save replaces the settings for that project at the displayed revision. If another manager saved first, review the new revision before retrying.

| Setting | Default | Effect |
| --- | --- | --- |
| Ask warning count and lookback | Three saved Asks over the ticket’s lifetime | The requester sees an advisory warning after reaching the count. A number of days selects a rolling UTC window. |
| Ask limit per recipient and lookback | Disabled with a seven-day lookback ready to configure | New Questions and Decisions to the same recipient share the configured quota across the project. FYIs do not consume it. |
| Recommended writing length | 4,000 characters | Taskboard shows the configured recommendation and allows the writer to keep the full text. |
| Maximum future Park time | Unlimited | New or changed timed Park returns must fit within the configured number of days. Existing schedules, goal schedules and dependency reviews keep their current behavior. |
| Ready pickup grace | 20 minutes | The signed hourly inventory flags an agent-owned Ready ticket once it has waited this long. |
| Overdue Park grace | 60 minutes | The signed hourly inventory flags an ordinary Park return after its saved time plus this grace period. |
| Ready backlog cue | On, threshold three | A separate delivery workflow uses this value when the Ready count exceeds the threshold. Switching it off retains the threshold. |

The lifetime Ask count remains available in the sent-request read. Ask responses include the current ticket warning and, when a per-recipient cap is enabled, the limit and remaining slots. A rejection includes the next eligible time when one is available. Use the same request key for an exact retry. Replies, edits and retries do not consume another slot. Redirecting a Decision to a new recipient uses that recipient’s quota once.

Signed clients can read `/api/v1/raft/project-advanced-settings?project=T`. A manager can send `set-project-advanced-settings` with the project, current revision, and complete settings document.

## Related workflow alerts

The two grace settings govern warnings in the signed hourly inventory. They leave ticket state, wake schedules, and delivery eligibility unchanged. The backlog settings supply the threshold and switch for the separate Ready backlog cue.

Authentication, storage, request-size and transport ceilings remain separate from project workflow settings.
