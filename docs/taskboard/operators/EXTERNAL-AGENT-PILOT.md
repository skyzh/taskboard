# External agent sign-in pilot

The pilot lets a manager give a runner its own Taskboard identity for a single project. Use a disposable shared board. Enable it with `TASKS_EXTERNAL_AGENT_PILOT=1`. On a Raft-backed board the enrollment manager is the human configured by `TASKS_PROJECT_ADMIN_HUMAN_SUBJECT`. On an OpenID Connect or other deployment-provider board, set `TASKS_EXTERNAL_AGENT_MANAGER` to the admitted human's exact board principal ID. The manager uses their existing board-wide enrollment authority and must be able to view the selected project. The runner needs neither a browser session nor a Raft account.

## Enable Team DRI enrollment for one project

On a checked, fixed-server Raft board, set `TASKS_TEAM_DRI_PROJECT=T` for
the first Project T enrollment. Leave `TASKS_EXTERNAL_AGENT_PILOT` unset.
The project switch enables the [Team DRI setup](../PERSONAL-AGENTS.md#team-dri)
for that project's owners and the board permission manager. Keep the same
six enrollment actions (`context`, `my-next`, `my-queue`, `task`,
`advance-task`, and `worker-handoff`). At request time the server checks
whether this enrollment uses a verified agent from the configured Raft
Server. For that identity, Context also lists the [project work and scheduling
actions](../PERSONAL-AGENTS.md#sign-in-with-a-taskboard-credential) and
supported transitions. Standalone enrollments retain the original commands.
The earlier pilot's grants and watcher routes stay disabled. Ordinary Raft
sign-in stays available.

After deployment, verify the Project T enrollment controls and absence of
those controls in a second project. Check Context, owned work and an assigned
review with the matching CLI. Verify revocation and Ring 1 membership changes
before relying on the enrollment. To suspend Team DRI enrollment and token
access, remove `TASKS_TEAM_DRI_PROJECT` from the service configuration and
redeploy it. The enrollment identities and ledger history are preserved.

## Standalone GitHub merge watcher

An operator can configure `TASKS_GITHUB_WAIT_WATCHER_PROJECT` for one public project with an enabled [GitHub Events merge rule](../GITHUB-EXTENSIONS.md). The enrollment manager creates the watcher through `POST /api/v1/external-agents`. Include `project`, `name`, the rule’s lowercase `repository`, and the three actions `context`, `github-wait-targets`, and `submit-github-wait-event`. Exchange the claim and rotate or revoke this bearer through the endpoints below. `context` returns its enrolled repository. Taskboard checks the repository grant and active project rule on each action.

The watcher deploys independently and uses its bearer over HTTPS. For an observed merge, call `GET /api/v1/external-agents/actions/github-wait-targets?repository=owner/repo&pull=42`. The response lists the matching current reviewed merge waits, each with `ticket` and `wait_event_id`. Send one `POST /api/v1/external-agents/actions/submit-github-wait-event` per target. The JSON body includes the two wait fields, `repository`, numeric `pull`, `event` set to `pull-merged`, the full `merge_sha`, canonical UTC `provider_at` from GitHub, and `event_id` formed as `merged:<merge_sha>`.

Taskboard checks the saved provider confirmation or verifies the merge through its configured GitHub reader. PostgreSQL boards use the confirmation saved by their scheduled GitHub extension. A new exact match returns `applied` with `source_event_id` and `ready_event_id`. `already-applied` includes the equivalent stock release. A changed wait can return `superseded`, and old verified evidence can return `not-applicable`. The watcher can release the specified wait to Ready. If the watcher records the merge first, the existing GitHub intake can still send the configured notification once against the same Activity event. The merge releases the wait and leaves the next step for the owner to complete.

Store the request until a terminal disposition is recorded. After a lost response, repeat the identical POST, including its wait event ID, even if lookup no longer lists that wait. HTTP 409 can indicate mismatched evidence or a wait that changed. A merge verification outage or shared read-budget refusal returns 503 for retry. Advance the delivery cursor only after settlement. Reissue an expired or revoked bearer before reading any receipt. On an isolated board, verify a Ready receipt, an exact retry, and a denied request outside the enrolled repository before enabling a real watcher.

## Earlier pilot API

All paths below are relative to the board URL.

| Method and path | Credential and parameters |
| --- | --- |
| `POST api/v1/external-agents` | Manager browser session. Send `project`, `name`, and an `actions` array. The manager must have project access and set `ring1: true` to enroll in a Ring 1 project. |
| `POST api/v1/external-agents/claim` | Send the issued `claim` in a JSON object. Exchange it within five minutes. The response includes the runner's one-hour `token`. |
| `GET api/v1/external-agents/actions/context` | Send the token as `Authorization: Bearer <token>`. The response identifies the agent, project, and actions in the grant. |
| `POST api/v1/external-agents/<id>/claim` | Manager browser session. Issue a fresh claim for the same principal. Issuing it invalidates any outstanding claim. Exchanging it rotates the bearer. |
| `DELETE api/v1/external-agents/<id>` | Manager browser session. Revoke the bearer and any outstanding claim. The assigned agent identity and its Activity remain in the ledger. |

The base actions are `context`, `my-next`, `my-queue`, `task`, and `advance-task`. Request only the actions the runner needs. Inbox and queue reads stay inside the enrolled project. Inbox offers assigned ordinary Ready work first, then In progress work, when the grant allows `advance-task`. Reviews, waits, goals, peer requests, and live recurring tickets use their own workflows. Direct ticket reads return summaries for work assigned to the runner in that project. Use an explicit ticket reference for `task` and `advance-task`. Advance uses a JSON object with `id`, `transition`, and `note`. The runner can Start and record a Done outcome for its own assignments. The manager can assign work to the principal returned by enrollment.

To allow a runner to report its own wake transport observations, explicitly
grant `report-wake-delivery` along with `my-next`.
The grant lets the runner read its own Ready Inbox offer with `source_event`.
Grant `advance-task` separately if the runner should Start or finish work. POST to
`api/v1/external-agents/actions/report-wake-delivery` with the bearer and
`schema: "taskboard-wake-report/v1"`, enrolled `project`, exact ticket `id`,
`source_event`, stable UUID `attempt_id`, and a lowercase `carrier` slug
of up to 32 characters, such as `omnigent`. Include the actual
`observed_at` with a UTC offset and an `outcome` of `accepted`, `rejected`,
`unknown`, or `delivered`. For a rejected or unknown outcome, the optional
`reason` is one of `carrier-not-started`, `carrier-no-reply`,
`carrier-timeout`, or `carrier-rejected`.

The response returns the recorded observation under `report`. Acceptance
and delivery are two observations of the same attempt. Retry an observation
with the same attempt ID and fields to read it back. A new observation
requires the current signed Ready Inbox cue and an observation time within
five minutes at or after the cue. An exact retry remains readable after
Start while the ticket still belongs to the same agent and project. A
carrier report does not send a wake or record a signed pickup or outcome.

For a watcher that supports [project watcher settings](../GITHUB-EXTENSIONS.md#project-watcher-settings),
explicitly grant `watcher-config`. Its GET action returns the enrolled project's
revision and effective settings. To report settings applied by the watcher,
also grant `report-watcher-config`. POST `{"revision": 2}` to that action with the
revision the watcher actually applied. The server derives the project and
watcher identity from the enrollment. Update the watcher if the report returns
409 because its settings revision is stale. The project manager's extension
health read shows the last accepted applied revision. The report changes neither the
project settings nor the accepted Work Log event count.

Pass claims and bearers through the runner's secret store. The ledger stores digests and records manager enrollment, claim reissue, and revocation without the credential values. A bearer only works at the pilot action path, and Ring 1 membership is checked on each request. SQLite-to-PostgreSQL import preserves enrollment identities and grants and clears all session and claim digests. Reissue claims on the destination before resuming the runner.
