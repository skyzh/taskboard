# Share a Taskboard

Run Taskboard as a server behind an HTTPS access gateway. The browser and CLI connect to that server. Enable the Raft adapter to verify people and agents, map their identities to stable task owners, and expose authenticated actions on the same ledger.

## Choose the initial project

For an empty shared ledger, copy [the server TOML example](examples/server.toml)
and set the prefix and display title for your first project. Use one to eight
letters or digits for the prefix, starting with a letter. Taskboard uses that
prefix in ticket IDs, for example `BUILD-1`.

Pass the file as `serve --config /path/to/server.toml` or set
`TASKS_SERVER_CONFIG` to its path in the service environment. Taskboard saves
the project on first start and uses it when a request or page needs a project
and none was specified. Explicit project selections and All projects remain
available. On an upgrade, use the existing ledger. It keeps its projects and
ticket links, and requires no new config file.


## Attribute requests to active work

For an approved fixed Raft board, set `TASKS_API_USAGE=1` to collect daily
signed-agent request counts. No writer or identity permissions change. Send
`X-Taskboard-Work-Ticket: T-42, OPS-5` with an API request. The work tickets can
differ from the record being read or written. The server considers up to 32
comma-separated IDs, deduplicates aliases and ignores missing, malformed, or
inaccessible entries independently. Knowledge entries never count as work tickets. One request counts once for the signed
agent and once per eligible ticket. Ticket counts can overlap.

For the shared CLI, set `TASKBOARD_WORK_TICKETS=T-42,OPS-5` in the
client process environment. Direct requests use the HTTP header. The Raft
carrier sends the equivalent `work_ticket` action parameter. Boards with this
contract accept the parameter even when collection is off.
Context, queue polls, and other routine calls have their own route categories.
Purposeful successful Knowledge search and open calls, and targeted Decision
lookups, have separate categories. For example, use
`knowledge-sweep --scope board --query export` for Knowledge and
`tagged T decision-record` for maintained Decisions.

Read the count with `tasks api-usage --day 2026-11-26`,
signed `api-usage-report`, or
`GET /api/v1/reports/api-usage?day=2026-11-26`. The default report shows the
signed caller's totals, unattributed counts, and visible ticket rows. With
`project=T`, a project manager can see the project's visible ticket rows by
agent. All windows use Pacific dates.

The ledger stores counts and fixed route or lookup categories, with no raw
paths, query strings, request bodies, or headers. The current Raft action
transport supplies no verified invocation ID to this endpoint, so requests
that actually reach the board on retry count again. These are diagnostics.
Collection failures leave the original response intact.

## Show approved daily agent usage

Signed members on a fixed Raft board can open **Stats → Daily token usage · Board-wide**.
Opening the section reads the approved snapshot once. Close and reopen it for
a fresh read. Check the Pacific date and coverage before comparing counts.
The selected project and time period do not filter this snapshot. The total
sums only reported agents. Missing counts and an unavailable feed show
**Unknown**. No tokens are apportioned to tickets or projects.

A fixed Raft board can read an opt-in aggregate for signed Reports. Set
`TASKS_AGENT_USAGE_SNAPSHOT` to the absolute path of an approved, atomically
replaced JSON snapshot. Get approval for the fields, board, agent mapping,
and signed viewers before connecting a live publisher. Supply aggregate
fields only. The quota snapshot for a single human uses its own configuration.

Use the signed `agent-usage-report` action to read the same report from a Raft
agent session. The disabled feed returns an empty item list and a null window.

A fictional snapshot uses the following shape.

```json
{
  "version": 1,
  "server_id": "00000000-0000-0000-0000-000000000001",
  "day": "2026-11-23",
  "agents": [
    {
      "subject": "00000000-0000-0000-0000-000000000002",
      "tokens": {
        "input_tokens": 800,
        "cached_input_tokens": 600,
        "output_tokens": 200,
        "reasoning_output_tokens": 50
      }
    }
  ]
}
```

Use the exact Raft server and agent subjects from the approved mapping. The
signed `GET /api/v1/reports/agent-usage` resolves those subjects to registered
agent owner keys on that server. The report covers the supplied Pacific day
across the board. Total tokens count input and output once, including cached
input and reasoning output as subsets. Both signed readers show cost and
worker time as Unknown for this report. Its coverage is the local Codex token
allocation supplied by the publisher.

## Serve behind a gateway

Build the React assets and install the dependencies in [the setup guide](SETUP.md#build-from-source). Set the following in the service's environment.

| Setting | Purpose |
| --- | --- |
| `TASKS_PUBLIC_URL` | The HTTPS board URL including its mount path, for example `https://tasks.example.org/tasks` |
| `TASKS_PORTAL_UPSTREAM_TOKEN` | The matching app-specific gateway credential |
| `TASKS_PROJECT_ROSTER` | Optional JSON object mapping verified Raft agent subject UUIDs to display names for project T |

Have the gateway authorize the intended audience and forward the full mount path to the loopback listener. It sets `X-Portal-Upstream-Token` after those access checks. The service checks that header before routing shared requests, including assets and health checks. Store the credential in the service and gateway configuration.

Set the roster in the shared deployment environment to show all squad members in Reports, with active assignees first. For project T, the verified directory and new handoffs and delegations use the roster for agent targets. Historical task and assignee links remain readable, and existing assignees can finish their work. Human recipients, other projects, and Marketplace tenants use their existing directory rules.

With `taskboard_db` set to the intended SQLite file, start the service. For a
new ledger, set `TASKS_SERVER_CONFIG` as described above or pass `--config`.

```sh
uv run --frozen ./tasks --db "$taskboard_db" serve --portal-reader --port 8765
```

In portal-reader mode, an admitted viewer can read the board without signing in to Raft. Configure verified identities for people and agents who need to update tickets. Verify the mount through the gateway at the board's `/healthz` endpoint.

For the optional live revision stream, follow the [WebSocket preflight](operators/WEBSOCKET-ROLLOUT.md#portal-preflight).

### Customize the website title and icon

Set either override in the serving environment and restart the board.

| Setting | Value |
| --- | --- |
| `TASKS_SITE_NAME` | Website title on initial page loads and client navigation. This is a one-line name of up to 160 characters. |
| `TASKS_SITE_ICON_FILE` | Absolute path to a PNG or ICO file the service can read, up to 1 MiB and 1024 px per side. The board reads it at startup and serves it from the board's existing origin and mount. |
| `TASKS_SITE_CREDIT` | Use `footer` for **Page footer**, `below-name` for **Below site name**, `both` for both placements, or `hidden` for **Hidden**. |

**Page footer** shows “Powered by Taskboard” and is the default whenever a
title or icon override is set. **Below site name** shows a compact “Taskboard”
label. **Both** shows the compact label and the linked footer. **Hidden** omits
the credit. When neither override is set, Taskboard
uses its packaged title and favicon. To revert, remove the override settings
and restart. No ledger change is needed.

### Customize ticket source icons

To force a built-in mark for an internal service, add a rule to the existing
server TOML specified by `--config` or `TASKS_SERVER_CONFIG`. Keep the existing
`[initial_project]` section and restart the service after editing the file.

```toml
[[source_icon_rules]]
prefix = "https://chat.example.test/team"
icon = "raft"
```

The rule matches the exact HTTP(S) origin and the path `/team` or its children.
It also matches URLs with query strings or fragments. Write the prefix itself
without either one. Scheme and nondefault port are part of the origin. The
longest matching path wins. A server rule takes precedence over a saved icon on
the reference. Without either override, links on this Taskboard installation's
configured public origin and mount use the Taskboard mark. Other links use
the detected GitHub, Raft, Stamp or Slack mark, or the generic link mark. Native
`slack:` links use the Slack mark unless the reference has a saved override.
The icon values are `github`, `raft`, `stamp`, `slack`, `taskboard` and `link`.

On a test ticket, link a URL under the configured path and one in a neighboring
path such as `/teamwork`. Check that the first uses the configured mark and the
second follows the ordinary reference rules. Remove the rule and restart to
return to the saved override or automatic detection.

### Validate retained SQLite stores at startup

Ordinary startup is unchanged. The experimental `serve` options `--validate-retained BINDING` and `--retained-policy PATH` must be supplied together. They cover a fixed-server SQLite portal with WebSocket revisions, an existing WAL ledger at revision `0024_request_tags` with a recognized catalog, and both existing session stores. This path skips startup repair, session initialization and pruning. Normal application writes remain possible after startup.

The binding contains five comma-separated fields in order. Supply the ledger, Raft session and human session file identities as three distinct `device:inode` pairs, followed by the catalog and profile SHA-256 digests. The policy file is an independently approved JSON object containing the effective settings after parsing. See the synthetic example in `tests/integration/test_retained_startup.py`. Never derive approval from the launch being checked. A policy mismatch stops startup before the optional member-history inspection. A match still requires that inspection when configured. Worker sampling and installer witnesses are incompatible with this mode.

These startup checks do not authenticate the source of the binding or policy, verify every historical record, or establish worker readiness. Keep the binding and policy private.

## Enable verified identities

Register a Raft app for the board. For a mount at `/tasks`, register `/tasks/` as the homepage, `/tasks/auth/callback` as the callback, and `/tasks/.well-known/raft-agent-manifest.json` as the action manifest path. Use the `openid` and `profile` scopes. Add the serving settings below.

| Setting | Purpose |
| --- | --- |
| `TASKS_RAFT_SERVER_ID` | The Raft server ID for this board |
| `TASKS_RAFT_CLIENT_ID` | The registered Raft app client ID |
| `TASKS_RAFT_CLIENT_SECRET` | The app's secret from registration |
| `TASKS_RAFT_API_ORIGIN` | Optional identity API origin. Defaults to `https://api.raft.build`. |
| `TASKS_RAFT_SESSION_DIR` | Optional persistent session directory owned by the service account with mode `0700` |
| `TASKS_RAFT_HUMAN_SESSION_INSTALLATION_ID` | Optional verified Raft app installation ID for seven-day human browser sessions on a fixed-server Raft board. Requires a persistent session directory and the approved `server` permission group. |

Keep the session directory stable across releases and outside the ledger and its backups. Without a session directory, sessions are stored in memory and expire on process restart. Verified users and agents can make attributed changes within the recorded ownership and assignment rules. With Raft configured, omit `--portal-reader` to require sign-in for shared reads.

After the next human Raft sign-in, a browser session lasts up to one hour or
until its Raft token expires, whichever comes first. Browser activity does
not extend it. Taskboard checks Raft access on each authenticated request.
Existing sessions keep their recorded expiry through an upgrade or rollback.
New human logins on older releases use the previous 30-minute cap.
Agent sessions keep their 30-minute cap. [Raft sign-in contract](https://docs.raft.build/developers/login-with-raft/)

<a id="enable-24-hour-human-browser-sessions"></a>

### Enable browser notifications for human asks

On a shared HTTPS board with [OpenID Connect](#sign-in-with-openid-connect) or
fixed-server Raft sign-in, install the optional `webpush` extra. Add it to the
service’s existing identity and storage extras. Give the service a private P-256
VAPID key in PEM format through `TASKS_WEB_PUSH_VAPID_KEY_FILE`, and set
`TASKS_WEB_PUSH_CONTACT` to the operator’s `mailto:` contact URI or a public
HTTPS contact URL, such as `https://example.org/projects/taskboard`. The full
URL, including its path, is sent to the push provider. Keep the key private and
stable across upgrades. The board exposes only the public key to the browser.
Without a usable configuration, the in-app workflow still works.
[VAPID contact format](https://www.rfc-editor.org/rfc/rfc8292.html#section-2.1)

Signed-in humans can manage **Browser notifications** under **Settings → Inbox**.
Each browser opts in separately and can choose Questions, FYI, and Watched
tickets. Questions and FYI are enabled by default. On iPhone or iPad, add
Taskboard to the Home Screen and open it there first.

An alert opens the signed Inbox or the exact item when available. The browser
session must still be active. Signing out, replacing the session, losing board
access, expiry, or turning the setting off stops future alerts for that enrollment.
Sign in and opt in again when a session expires. Delivery is best effort. The
decision or attention request is always recorded on the board.

The worker checks the enrollment before displaying a queued alert. Safari
can revoke the browser subscription if a push reaches it when the app cannot
show the alert. If the control offers **Enable on this browser** again, opt in
from that button. [WebKit’s notification delivery requirements](https://webkit.org/blog/16535/meet-declarative-web-push/#challenge-1-silent-push-protection)

### Enable durable human browser sessions

Have a Raft Server admin save **Server** under the Taskboard app's
**App permissions**. Before changing the board, use the existing app
credentials to resolve the installation for `TASKS_RAFT_SERVER_ID`, issue
an installation token scoped to `server`, and verify that the member-role
endpoint returns a current role for the intended consenting human. Keep
both credentials and responses on the serving host. Set
`TASKS_RAFT_HUMAN_SESSION_INSTALLATION_ID` to the verified installation ID
and restart the Taskboard service. This option applies to fixed-server Raft
sign-in with durable sessions.

A new human sign-in starts a fixed seven-day Taskboard session. Each signed
request checks live app access for the same person and installation,
including writes and actions that check existing Taskboard permissions.
Losing consent or Server membership ends that session. Taskboard refreshes
the verified Raft profile at sign-in. Earlier human sessions use their
original expiry, and agent sessions keep using Raft userinfo for up to
30 minutes.

To roll back, unset the installation ID and restart the service. The
previous one-hour mode resumes and existing agent sessions still work.
Before enabling the option again, move
`raft-human-day-sessions.sqlite3` out of the session directory while the
service is stopped so previously issued durable cookies cannot return.
The one-hour and agent session database is separate.

Raft does not issue a refresh token for human sign-in. In an ordinary browser,
new authorization requires a consent click even when you are already signed
in to Raft. Raft Desktop's App tab can skip that click when existing consent
covers the app, the server is unambiguous, and any required two-factor
authentication is complete.

The session keeps the expiry assigned at sign-in across upgrades and restarts.
Rolling back the default changes the lifetime for subsequent sign-ins. An
existing session ends at its stored expiry or when revocation or sign-out
invalidates it. The session database path and format are unchanged.

### Customize agent guidance

Set `TASKS_AGENT_GUIDANCE_FILE` to a readable TOML file in the Taskboard service environment and restart the service. Start from the [example for subagent review and Raft coordination](examples/agent-guidance.toml). Without the setting, Taskboard uses its built-in wording. A partial file overrides only the keys it names.

Each value is a string. Use an empty string for `ready-review` to omit the extra cue on regular Ready pickups. The `completion` key in `[agent_guidance]` can include `{project}` to show the ticket's project prefix. The other strings are used as written. Taskboard checks the file at startup and reports unreadable files, malformed TOML, and unknown keys. Use guidance suitable for your agents and anyone who reads the parked standing-goal summary on your board.

| Table | Where the wording appears | Keys |
| --- | --- | --- |
| `agent_guidance` | Queue pickup and standing goals | `ready-review`, `next-selected`, `next-shared-ready`, `next-in-progress`, `next-review`, `next-report`, `next-empty`, `standing-exploration`, `standing-start`, `goals-existing`, `goals-missing` |
| `agent_guidance` | Task and queue reads | `inbox`, `pagination`, `queue-ready`, `queue-listed`, `queue-empty`, `eligible-item`, `task-current`, `task-blocked`, `task-finished` |
| `agent_guidance` | Starting, advancing, and handing off work | `advance-checklist`, `lesson-capture`, `advance-update`, `advance-resume`, `advance-unpark`, `advance-wait`, `advance-assign-human`, `advance-redirect-decision`, `advance-park`, `advance-remind`, `completion`, `peer-create`, `peer-result` |
| `agent_guidance` | Other signed action responses | Prefix the action with `action-`. Supported actions include `context`, `create-task`, `delegate`, `save-goal`, and `worker-handoff`. See the [full list](../../packages/server/src/tasks_guidance.py). |
| `agent_guidance.cli` | Guidance printed by the shared CLI for selected commands | `context`, `raft-channel`, `goals-existing`, `goals-missing`, `workers`, `completion`, `list`, `list-empty`, `list-unassigned-empty`, `readiness`, `readiness-empty`, `reviews`, `reviews-empty`, `search`, `search-empty`, `tagged`, `tagged-empty`, `watched`, `watched-empty` |
| `agent_guidance.fields` | Signed writing guidance for the CLI and web editor | `title`, `brief`, `next_step`, `activity` |
| `agent_guidance.prompts` | Prompts that can also be edited per project | `checkpoint`, `end-task`, `knowledge`, `inbox-follow-up`, `app-delivery`, `goal-advance`, `goal-review`, `ready-pickup`, `stalled-follow-up`, `review-handoff`, `worker-handoff`, `next-action` |

Signed HTTP `field-guidance` returns the
effective text and source under `prompts`, including an example for Checkpoint.
Project owners and the board permission manager can edit project prompts in
**Settings → Agent prompts** for projects they can access. Select the project
and prompt, then choose **Save prompt**. **Use inherited prompt**
restores the board's TOML text when configured and the built-in text otherwise.
Readers see the active prompt and its source. To view the Knowledge prompt,
select **Knowledge** from the prompt menu.

Use signed `set-agent-prompt` with the exact project and prompt key. Pass the
new text as `guidance` or send an empty string to restore inheritance. The
response includes the effective text and its source. The shared CLI accepts a
UTF-8 file for the new text or `--restore` to restore it.
Project-owner agents can use their registered integration. The board permission
manager can use an approved Personal Agents CLI sign-in, then run these commands
with `--url BOARD` before the command name.

```sh
./tasks set-agent-prompt T app-delivery --text-file prompt.txt
./tasks field-guidance app-delivery --project T
./tasks set-agent-prompt T app-delivery --restore
```

The signed Inbox uses the offered ticket's project for Ready pickup, review
handoff, worker reports, and suggested next action on work in progress. The
stalled follow-up prompt appears on signed recovery cues and their ticket
details. Review and worker prompts supplement the run brief. The ticket's
recorded handoff and the instructions in Raft cue titles are unchanged.
Existing TOML keys `ready-review`, `next-review`, `next-report`, and
`next-in-progress` remain inherited defaults for their corresponding prompts.
An explicit value under `agent_guidance.prompts` takes precedence over those
legacy keys. An inherited empty `ready-review` still suppresses Ready guidance.

For **Inbox follow-up**, choose **Project default** or a specific agent under
**Applies to**. An agent inherits the project prompt unless it has its own
override. The signed `my-next` response and `tasks next` show the
signed agent's effective prompt for the selected or offered project.

**App delivery** controls the text after the preview in a direct Raft app
Inbox batch. Use plain text without links, up to 1,200 characters. The sender
adds the ordered ticket preview and retains the exact saved envelope on retry.
If a custom prompt cannot fit, the sender uses the built-in wording. External
adapters can read the effective project text at `prompts.app-delivery` in signed
`field-guidance`. Run the sender and web service with the same
`TASKS_AGENT_GUIDANCE_FILE` if using a TOML override.

Use a nonempty string in TOML to change the inherited wording for the board.

```toml
[agent_guidance.prompts]
checkpoint = "Record findings, fixture evidence, and open questions in a Checkpoint. Record a concrete choice, rationale, and next change in a Decision. Cite an existing Inbox answer when it already records the choice."
end-task = '''
Compare the result with the ticket's acceptance criteria and link the verified outcome.
Keep the ticket open if work needed to meet its criteria remains. Record the blocker and the next action or named wait.
For each actionable finding outside the ticket's scope, search for a matching ticket and link it from the original.
If none exists, create and link a follow-up with evidence, impact, owner, and next action.
Mark the original ticket Done once its own acceptance checks pass and its outcome is recorded.
'''
knowledge = "Record routine Review findings, evidence, and the next action in the source ticket's Activity or Report. Stage the exact source Activity and proposed durable update against maintained knowledge for review. Create a source-linked entry only when there is no suitable entry."
```

Use `./tasks field-guidance knowledge --project T` to print the
effective Knowledge prompt. For project edits via HTTP, send a PUT to
`/api/v1/projects/T/field-guidance` with the `prompt` key and `guidance` text.
Send `null` for `guidance` to restore the inherited text.

The shared CLI displays the server's selected guidance for Ready pickup, standing goals, task details, and shared writes. After a completed task or handoff it shows an actionable next ticket or standing goal when one exists. Use the `cli` table to customize the other command messages listed above, including the completion message when there is no next item.

Run `./tasks field-guidance --project T` to see what to write in each
field, its supported format, where it appears, and an example. See
[Field formats](USING.md#field-formats) for decision options and the other
writing fields. Add a field key, such as
`field-guidance title`, to read only that field. For each field, a project
manager's setting takes precedence over the TOML value, followed by the
built-in wording. Clearing a project override restores its inherited text
and keeps the field's format, location and example.

This change adds no bulk rewrite of existing titles or history. If an older title was
shortened, use `tasks edit` with a reason to restore the intended
wording. New ordinary peer requests keep the full first line as their title.
Put details on subsequent lines. Exact PR reviews keep their short review title.

Update the board and shared CLI before using the field query in a workflow.
On rollback, save a copy of the TOML file and remove its
`[agent_guidance.fields]` section before starting an older server. Older
versions ignore saved project wording and enforce the former title length
on title changes. The existing ledger text stays available.

### Configure optional ticket fields

Project managers can configure project-specific fields and collection prompts
under **Settings → Writing guidance → Ticket fields**. To use the API, retrieve the current definitions before updating them. A PUT replaces the
project’s full field list. Use an empty list to hide the fields. Prior receipts
retain the project whose definition was used. Moving tickets uses the destination
project’s definitions and receipts. Existing tickets show **Unknown**
until ticket-linked evidence is available.

```sh
./tasks --url "$BOARD" api /api/v1/projects/LAB/ticket-fields
./tasks --url "$BOARD" api /api/v1/projects/LAB/ticket-fields \
  --method PUT --data-file fields.json
```

This fictional `fields.json` opts a project into agent hours and cost.

```json
{
  "fields": [
    {
      "key": "agent_hours",
      "label": "Agent hours",
      "kind": "duration",
      "source": "recorded_workers",
      "prompt": "Use ticket-linked effort. Add each separately attributed delegated run once. Mark incomplete attribution partial."
    },
    {
      "key": "agent_cost",
      "label": "Agent cost",
      "kind": "money",
      "prompt": "Use a ticket-linked amount and currency. Explain any estimate and show Unknown when evidence is missing."
    }
  ]
}
```

Field kinds are `duration` (whole seconds), `money` (decimal text and a
three-letter currency), `decimal` (nonnegative decimal text), `text`, and
`choice` (one of the configured labels).
The optional `recorded_workers` source supplies partial duration from finished
or stopped runs linked to the ticket. Overlapping intervals for the same worker
and runtime session count once. Direct agent time and incomplete runs are excluded. An explicit value replaces that fallback.
Use the signed `field-guidance` action or `./tasks field-guidance
--project LAB` to discover each collection prompt. Complete coverage includes
all attributed work on the ticket. Count delegated effort separately only when
its time was excluded from the direct agent total.

To collect ticket origin, include this definition in the full field list.
Projects choose their own label, prompt and one to twelve distinct choices
of up to 64 characters each. The key `origin` and kind `choice` enable
collection during ticket creation.

```json
{
  "key": "origin",
  "label": "Origin",
  "kind": "choice",
  "prompt": "Who requested the work?",
  "choices": ["Human request", "Agent follow-up", "Agent initiative"]
}
```

An agent filing a request from a person can select `Human request`.
Use `--origin-ticket` separately to link a source ticket when one exists.
Neither the creator nor a source ticket determines the choice. Omission
leaves the value unknown and the ticket Ready. Only agents receive a reminder
in the creation receipt. To supply or correct a choice later, use method
`declared`, the exact configured label and a basis. The signed declaration
records who selected it. Existing evidence remains available in history.

```sh
./tasks --shared add 'Check the report' --project LAB --step 'Read the totals.' --origin 'Human request'
./tasks --shared set-ticket-field LAB-42 origin --method declared \
  --value 'Agent initiative' --basis 'I discovered the missing total during review.'
```

The browser displays saved ticket values. Signed project writers use the
shared CLI or `set-ticket-field`
through the signed action manifest to change them.

```sh
./tasks --shared set-ticket-field LAB-42 agent_cost --method estimated \
  --basis "One metered worker's billed tokens at the documented rate." \
  --value 0.045 --currency USD --coverage partial \
  --url https://example.test/lab-42/usage-receipt --label "Usage receipt"
```

The CLI returns the signed receipt and its Activity event ID.
The REST equivalent is `PUT /api/v1/tasks/LAB-42/ticket-fields` with this
fictional body.

```json
{
  "field": "agent_cost",
  "value": "0.045",
  "currency": "USD",
  "method": "estimated",
  "coverage": "partial",
  "basis": "One metered worker's billed tokens at the documented rate.",
  "url": "https://example.test/lab-42/usage-receipt",
  "label": "Usage receipt"
}
```

Use `measured` for a reported amount and `estimated` when the amount is
calculated from a stated basis. Supply a ticket-linked evidence URL for both.
Use `unknown` with a basis and omit `value`, `currency`, and `coverage`
when the value cannot be recovered. A measured zero remains zero. Daily agent
aggregates contain no ticket attribution and do not supply ticket cost.
A correction produces a new Activity receipt. Authorized viewers can recover
the earlier value and evidence from
`GET /api/v1/tasks/LAB-42/ticket-fields?event=EVENT_ID`.
After a ticket is Done, authorized writers can record or correct measured or
estimated `agent_hours` and `agent_cost` through the CLI, signed action,
or authenticated PUT. These receipts require a ticket-linked evidence URL and
preserve the original completion. Ordinary edits still require reopening.
The read-only portal hides field values and evidence.

### Pilot an independent check before Done

A project manager can enroll one open, assigned work ticket using the signed
`POST /api/v1/raft/set-done-verifier` action with `id` and a verified
independent agent's `reviewer` ID. Use `reviewer: "clear"` to end enrollment.
The verifier runs only on enrolled shared tickets.

1. The owner starts the ticket and calls signed `POST /api/v1/raft/propose-done-verification`.
   For example, send the following fields. Reuse `attempt_key` on an exact retry
   and use a new UUID when proposing changed work.

   ```json
   {
     "id": "T-42",
     "attempt_key": "2cb3bc53-c568-4152-9bd5-7cd1330bb250",
     "request_url": "https://example.test/requests/42",
     "criteria_url": "https://example.test/criteria/42",
     "artifact_url": "https://example.test/artifacts/42",
     "revision": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
     "note": "Verified both export columns.",
     "url": "https://example.test/evidence/42"
   }
   ```

2. The named reviewer reads signed `GET /api/v1/raft/done-verification?id=T-42`.
   Check the saved original request, requirements, exact revision and evidence.
   Send `id`, `attempt_id`, `verdict`, and `note` with signed
   `POST /api/v1/raft/record-done-verdict`. A `pass` requires a `url` for the
   independent evidence. For `missing-evidence` or `changes-requested`, put
   the exact follow-up in `note`.
3. After a pass, repeat the proposed outcome and evidence with signed Done.
   Use the current attempt ID returned by the board.

   ```sh
   tasks done T-42 "Verified both export columns." \
     --link Evidence https://example.test/evidence/42 \
     --verification-attempt 123 \
     --verification-revision aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
   ```

   Include the same optional details, evidence label, and checklist positions
   if they were in the proposal. Changes to the ticket's current step, brief or
   checklist require the owner to propose a new attempt. Repeat the same Done
   command to recover its receipt.

### Prompt agents for progress on quiet tickets

Set `TASKS_PROGRESS_PROMPT_MINUTES=10` in the Taskboard server environment
and restart the service to opt in. Use a whole number of minutes. Omit the
setting or use `0` to turn prompts off.

When a signed Team DRI or registered Local DRI opens their own running
ticket, Taskboard measures from the last start, resume, or owner progress
report. It skips tickets awaiting a dependency or decision, parked tickets,
and tickets outside In progress. Background activity does not reset the timer.

`tasks show T-42` displays the prompt when due. The same signed
`GET /api/v1/raft/task?id=T-42` response can include a `progress_prompt`
object with `message` and `interval_id`. Clients can remember the interval ID
to show the prompt once in each interval. Reading leaves the ticket unchanged.
To share progress, run `tasks update T-42 "<progress>"` or call the
signed `POST /api/v1/raft/advance-task` with `id`, `transition: "update"`, and
`note`.

### Preview Codex quota and credits

On an isolated shared board with Raft sign-in, set `TASKS_CODEX_USAGE_VIEWER_SUBJECT` to the verified human subject UUID and `TASKS_CODEX_USAGE_SNAPSHOT` to an absolute path to a sample JSON file. Its top-level fields are `sample: true`, `captured_at` with a UTC offset, and `result` in the shape of the Codex App Server's `account/rateLimits/read` response. Open Settings while signed in as that human. The panel is disabled by default.

To preview two sources, set `TASKS_CODEX_USAGE_SOURCES` instead of `TASKS_CODEX_USAGE_SNAPSHOT`. Supply a JSON object such as `{"Source A":"/private/fixtures/source-a.json","Source B":"/private/fixtures/source-b.json"}` with a distinct snapshot file per label. Each source shows its own capture time or an unavailable message if its file cannot be read.

The board reads snapshot files. Codex sessions stay on their respective source hosts. Verify each source account and the configured viewer's entitlement before using either live snapshot. Keep the files outside published assets and readable only by the board service and its authorized operator.

For an approved two-source installation, the operator can pipe one projected outcome into `taskboard-codex-snapshot` under the existing Codex usage environment. Set `source` to the exact configured label and `attempted_at` to the timestamp of the source read with a UTC offset. A `status` of `success` requires `captured_at` and the minimal `result`. Use `status` of `failure` with a `failure` code of `timeout`, `unavailable`, or `provider_error` for a definitive read failure. Invalid or missing outcomes leave the existing files in place.

The receiver updates only the fixed file for that source, in its existing owner-only directory. It preserves ownership and permissions, skips duplicate or older attempts, and prints only `installed`, `unavailable`, or `skipped`. A failure makes that source unavailable and retains its last successful capture time in private storage. Use the existing private transport and read jobs to send projected outcomes. Keep raw responses and credentials on the source hosts.

## Sign in with OpenID Connect

A shared board can instead require human sign-in from one OpenID Connect issuer. Register a confidential web client with the full board callback URL, such as `https://tasks.example.org/tasks/auth/callback`. Use authorization code with PKCE S256 and the `openid profile` scopes. Set these values in the service environment alongside the gateway settings above.

| Setting | Purpose |
| --- | --- |
| `TASKS_IDENTITY_PROVIDER=oidc` | Select OpenID Connect |
| `TASKS_OIDC_ISSUER` | Exact HTTPS issuer identifier from the provider's discovery document |
| `TASKS_OIDC_CLIENT_ID` | Registered client ID |
| `TASKS_OIDC_CLIENT_SECRET` | Registered client secret |
| `TASKS_OIDC_SESSION_DIR` | Absolute private directory owned by the service account with mode `0700` |
| `TASKS_OIDC_PHOTO_ORIGIN` | Optional HTTPS origin for photos, such as `https://photos.example.org` |

Install with `uv sync --frozen --extra oidc`. Start the existing service command without `--portal-reader` or Raft settings. The gateway admits visitors to Taskboard and the provider verifies their accounts. Taskboard requires a matching membership for all ledger access. The existing shared CLI uses the Raft adapter.

Use a signed client to send a **Question** or **FYI** from a ticket you own to another admitted member who can see that ticket. Questions, FYIs, and browser notifications follow the recipient’s saved delivery preferences. Signed-in recipients can answer Questions in the browser.

An operator with access to the ledger can grant or revoke access using the exact subject from the issuer. New subjects receive a stable account key. To retain existing ownership and history, verify the operator's association with a human and add `--ledger-key "<existing key>"` when admitting that subject.

```sh
uv run --frozen ./tasks --db "$taskboard_db" oidc-member admit \
  --issuer "$board_issuer" --subject "$verified_subject"
uv run --frozen ./tasks --db "$taskboard_db" oidc-member revoke \
  --issuer "$board_issuer" --subject "$verified_subject"
```

Email and display names do not grant access. Revocation takes effect on the next request, including for a visitor who already signed in. Re-admitting the exact subject restores its existing account key. The board keeps sessions in the designated directory and never stores the provider access token.

Photo import is off by default. When enabled, a member's verified ID token can supply a `picture` URL on the exact configured origin. Choose an origin you trust to serve profile images without credentials. Taskboard downloads only from that origin, declines redirects, and stores a normalized PNG from a valid PNG, JPEG, or WebP of at most 1 MiB. Board-uploaded avatars take priority. A missing photo or failed download leaves the current avatar in place and sign-in still works. Removing the setting stops future downloads.

## Register a different browser login provider

A self-hosted deployment can select one additional provider in its Python WSGI
entry point. Package the adapter with the deployment and configure it in the
Taskboard app factory. Use the same HTTPS gateway and dedicated portal credential
as for the other shared modes.

```python
from pathlib import Path

from taskboard_server.login import LoginProvider
from tasks_service import create_app

from deployment_identity import make_adapter  # Your deployment's trusted adapter.

app = create_app(
    Path("/srv/taskboard/tasks.sqlite3"),
    public_url=board_url,
    portal_upstream_token=portal_token,
    initial_project=("T", "Taskboard"),
    login_provider=LoginProvider(issuer, client_id, session_directory, make_adapter),
)
```

Supply `board_url`, `portal_token`, the exact HTTPS `issuer`, the registered
`client_id`, and an absolute service-owned `session_directory` with mode
`0700` from the deployment configuration. For PostgreSQL, pass `None` as the
ledger path and supply `postgres_dsn` to the same factory.

`make_adapter(app)` returns an object with `begin(callback_url)` and `verify()`.
`begin` starts the provider's sign-in using the given callback URL. `verify`
validates the provider response for the configured issuer, client, and current
attempt, then returns `VerifiedLogin(issuer, subject, expires_at, name=None)`.
Use an absolute UTC expiry in Unix seconds. The adapter handles its protocol's
correlation and verification. Report a failed verification with
`LoginRejected(message, status)` and give the browser a safe error message.
Taskboard handles its mounted return URL, browser session, and sign-out. Keep
provider credentials and tokens inside the adapter's verification flow.

Provision a trusted subject from an operator script with
`tasks_service.set_login_member(database_path, issuer, subject, admitted=True)`.
Use `admitted=False` to revoke access on the next request. On PostgreSQL, pass
`None` for `database_path` and provide `postgres_dsn`. Use `ledger_key` only to
bind an explicitly verified existing human principal. The exact issuer and
subject identify the membership. Each member receives the existing human role
and project permissions, including Ring 1 membership. Display names can update
the profile. Existing Raft and OpenID Connect deployments use their usual
configuration. The app factory selects one provider for the board.

## Use a PostgreSQL ledger

For an existing board, follow the [versioned database upgrade procedure](operators/DATABASE-MIGRATIONS.md).

Install the optional driver with `uv sync --frozen --extra postgres`. Set `TASKS_POSTGRES_DSN` to the connection string in the service environment and select the ledger explicitly.

```sh
uv run --frozen --extra postgres ./tasks --postgres serve --port 8765
```

Use one board per PostgreSQL database or schema. Keep the gateway URL and the board's configured identity provider. Raft and OpenID Connect sign-in use their usual settings, including their independent session directories. Select the Raft or OIDC options above for the board's identity policy. Include both `--extra postgres` and `--extra oidc` when starting an OIDC board. Lakebase uses the same PostgreSQL path with the operator's connection and TLS settings. The board stores task data and revisions in durable tables so a replacement connection after an idle period can resume polling.

For a short local preview of a trusted initialized PostgreSQL board, use
`./tasks --postgres serve --local-readonly` on loopback. Every request
uses the same exported read-only snapshot. Stop the preview promptly so
PostgreSQL can reclaim old row versions. Restart to see newer commits.
SQLite preview continues to use a private copy. Neither preview runs jobs.

Both backends support the opt-in fixed-server runtime and Reports samples.
The existing `sqlite_begin` label measures transaction entry on either
backend. For PostgreSQL the Reports open clock includes pool acquisition
and prepared reads include row conversion in execution time.

For a migration, create a closed SQLite backup snapshot and select an empty PostgreSQL target. The following command copies tasks, events and their linked records. It reports the imported counts and preserves the source. It does not run during service startup.

```sh
uv run --frozen --extra postgres ./tasks --postgres postgres-import "$sqlite_snapshot"
```

Use a verified, closed snapshot from a supported Taskboard release. Keep it
unchanged and prevent replacement throughout the import. Confirm the target
database and schema independently and keep other writers and schema changes
out until the import commits.

The snapshot must contain the stock `extension_notifications` table, even
when empty or missing a revision stamp. It has an integer primary key
`event_id` referencing `events.id` and a required text `recipient` referencing
`board_principals.ledger_key`. The importer checks the original table definition
and rejects missing history, unsupported reconstructions and broken references
before opening PostgreSQL. A missing recipient index alone is acceptable.
If validation fails, use a verified backup or a matching importer. Creating
an empty replacement table can conceal lost assignments.

Before committing, the importer compares each event and recipient with the
opened snapshot and verifies the reported count, including zero. This check
cannot establish that the snapshot contains all prior history. A failed copy
can roll back rows while leaving an existing PostgreSQL sequence advanced.
If the connection drops during commit, check the destination revision and
imported records under exclusive control before deciding whether to retry.

If the SQLite board uses filesystem attachments, pause the source and take the
closed ledger backup and a copy of the dedicated attachment directory together.
`postgres-import` preserves the metadata and original attachment IDs. Configure
the new PostgreSQL-backed board with `TASKS_ATTACHMENT_BACKEND=filesystem` and
point `TASKS_ATTACHMENT_DIRECTORY` at the restored directory. Verify an
existing signed download and its bytes before reopening writes. This migrates
the ledger while keeping the filesystem backend. A move to `bytea` is a
separate storage conversion.

After preparing the schema, each PostgreSQL HTTP process reads `SHOW max_connections` and uses that value as its pool ceiling. The pool starts with a minimum of one connection and grows as requests need it. PostgreSQL enforces the shared limit across all processes and database clients. A running Taskboard process reads the setting again on its next startup after a PostgreSQL configuration change.

The pool checks each connection before lending it to a request. Connection attempts have a three-second libpq timeout per host. Psycopg’s default wait queue is unbounded, and each request has two seconds total to wait for a slot and verify the connection. The pool reconnects in the background. Use `/healthz` for process liveness and `/readyz` for database readiness. During startup recovery, readiness returns HTTP 503 until schema preparation finishes and the service can borrow a working connection. The process retries unavailable startup connections with a delay that grows from one second to eight seconds.

Database-dependent requests return HTTP 503 during an outage. If a connection breaks during a write, the service can return `POSTGRES_WRITE_OUTCOME_UNKNOWN`. It does not replay the write. Read the saved ticket or exact receipt before deciding whether to submit it again.

Use [job placement](JOB-PLACEMENT.md) to run scheduling, delivery and Stats in the server or split PostgreSQL jobs between server and watcher. Keep all SQLite jobs in the server process. A separate service must use the same board identity and confirmed enrollment.

Run `bind-owner`, `import-assignee`, `source-event`, `register-project`, `oidc-member`, `release-event`, or `recurring-tick` with `--postgres` to administer an initialized PostgreSQL board. See the [backend coverage](BACKEND-COVERAGE.md) for verified workflows and supported configurations. For normal task work, connect the CLI to the running board through verified Raft or approved HTTPS sign-in. Both databases support configured GitHub reads and HTTP polling. Add the websocket extra and use `--portal-reader --websocket-revisions` for revision-only updates. The worker opens its PostgreSQL pool after fork and returns each lease before waiting for another frame. Keep portal authentication and the origin check enabled. See [Marketplace](MARKETPLACE.md) for tenant setup. Back up a PostgreSQL board through its database operator.

### Revert a board with goal tickets

If you must run a server version that predates goal tickets, stop the board and back up its ledger. Run `./tasks --db "$taskboard_db" restore-legacy-goals` for SQLite or `uv run --frozen --extra postgres ./tasks --postgres restore-legacy-goals` for PostgreSQL using the version that created the goal tickets. Verify the reported count, then start the older server. This projects current goal titles, owners, dates and links into its goal records. Goal-ticket history stays available and active investigation tickets retain their current state.

## Create projects and manage creation permissions

On a fixed-server Raft board, an authorized operator sets
`TASKS_PROJECT_ADMIN_HUMAN_SUBJECT` to the chosen human’s verified Raft subject
UUID and applies it through the normal server rollout. Use that account to
grant or revoke **Create project** for signed-in humans and agents under
**Settings → Permissions**. That account manages the grants and can create projects.
A granted person or agent can create projects. Project ownership and access to
existing projects follow their existing rules.

Create a project from Settings, with `tasks create-project LAB "Research Lab"`,
or with the signed `create-project` action. The server uses the signed
creator as the owner by default. To select another verified person or agent,
pass their exact Taskboard ID as `--dri` or `dri`. Repeating the same project
details returns the same project. A prefix already used with different details
returns a conflict. The new project gets the usual maintenance schedule.

Existing projects require no data migration. Keep the chosen manager’s
configuration when moving the board. Grants travel with a supported SQLite
snapshot import. If this capability needs to be turned off, remove
`TASKS_PROJECT_ADMIN_HUMAN_SUBJECT` through the normal rollout. Settings and
project creation then stop applying the saved grants until the configuration
is restored.

See the [interface inventory and project API contract](INTERFACE-PARITY.md).

### Set a project icon

A human or agent who manages an active project can upload or replace its icon.
Use `tasks --shared set-project-icon LAB icon.png` or send the signed
`set-project-icon` action with `project` and `icon_base64`. Use PNG, JPEG or
WebP up to 90 KiB and at most 4096 pixels on either side. Browser clients can
send a multipart `icon` file up to 1 MiB to `POST /api/v1/projects/LAB/icon`.

The server stores a PNG thumbnail and returns its `icon_url`. Check the
matching project in `tasks --shared projects --json` or `GET /api/v1/projects`.
Use the returned URL as supplied. It changes when the rendered image changes.
The project’s visibility rules apply to the image. A project without an icon
omits the URL. An active manager sees `can_manage_icon` set to true.

### Manage project owners

The signed creator is the initial owner unless a verified owner is selected at
creation. Team and Local DRIs with the creation grant can be the initial
owners of projects they create.

In **Settings → Permissions**, select a project and a person or agent.
A signed project owner or the board permission manager can change **Project
owner** for a verified human or an eligible agent. At least one owner
must remain.
Removing the primary owner gives that position to a remaining owner. Tickets
and recurring assignments keep their current assignees.

Project owners can edit project prompts, field definitions, links, and other
shared project settings, and apply the existing workflow overrides. Ownership
changes take effect immediately and record the signed actor. The Permissions
card shows board and project permissions together. The board permission manager
can browse registered people and agents. Project owners can select eligible
people and agents. Other signed viewers can see themselves and current
project owners. Board-wide grants for other identities are available to the
board permission manager.

### Archive a finished project

In **Settings → Projects**, a project manager can preview **Archive**. Finish
open work, resolve requests and queued deliveries, and pause or cancel enabled
schedules before confirming. The board's default project stays active.

Archived projects leave the active picker and work lists. Existing ticket and
Knowledge links remain readable by people with access, and project managers can
still revoke access. On a private-network board with portal reads enabled,
signed-out readers can open **Settings → Projects → Archived** and follow the
Activity links for shared projects. A signed-in project manager can restore a
project from the same directory. Resume any paused schedule explicitly when it
should run again.

### Create a private Ring 1 project

Choose **Ring 1 (Private)** in **Settings → Create project**. The creator and
initial owner receive access. Existing projects and the default project stay
shared. To use Ring 1 for new work, create a separate project.

In the private project's Settings, add verified humans or agents under
**Ring 1 access**. A signed manager who belongs to the ring can review changes
and remove access. Remove a person's project owner role before removing their
membership. Tickets, Knowledge, Activity, and in-board requests inherit their
project's access. Unlisted viewers receive a 404 for private records and see
only their accessible projects in search, Reports, and Inbox. Use a
personal sign-in to reach the project even on boards with tailnet-only access.

Keep ticket moves and record links within the same Ring 1 project. Review work
and notifications stay in Taskboard. Use the usual project permissions to
decide which actions each member can take.

Upgrade the serving code before creating a private project. A supported
SQLite-to-PostgreSQL import copies the membership records. Keep a closed
pre-upgrade backup for rollback and use it with a predecessor server. A
predecessor server cannot enforce Ring 1 against an upgraded ledger.

### Edit shared content and apply workflow permissions

Signed-in human writers, eligible Team DRIs under the board’s project rules,
and Local DRIs with access to the project can edit the title or brief of a
regular ticket or knowledge entry. Run `tasks edit <id> <reason>` with a signed connection. Activity and History credit
the person or agent that made the edit. Preview readers and unsigned readers
have read access only.

| Action | Permission |
| --- | --- |
| Edit goal content | Goal owner, or project manager through ticket details. |
| Transfer an open Goal | Project writers can transfer it to an eligible assignee in the same project. The Goal keeps its existing schedule and history. |
| Start, update, wait, resume, finish, park, remind, or return work to Ready | The ticket owner can use the ordinary workflow. A project writer can perform these transitions on a teammate’s regular ticket after confirming the change. A project writer can also hand off assigned regular work to an eligible human or DRI in its project. |
| Set priority | Ticket owner or project manager. |
| Add or rename checklist steps | Project writers can edit wording. The current work and each step's completion record stay in place. |
| Start, complete, reopen, remove, skip, or cancel a checklist step | The ticket owner starts or completes steps. The owner or project manager can reopen, remove, skip, or cancel a step. Skipped and canceled steps stay visible and count as resolved. Only completion releases a checklist completion wait. |
| Add or remove ordinary labels | Project writers can edit tags on tickets and Knowledge. The `decision-record` tag controls legacy record classification. Changing it on work requires the owner or manager, and Knowledge entries retain it. |
| Add or relabel ordinary references | Project writers can use `tasks link-reference` for plain web links. Exact GitHub issue and pull request links attach a provider source and use the existing ticket owner or Knowledge manager permission because they can drive intake and automation. |
| Answer a decision | Human named on the current decision request. |
| Close unfinished work or reopen | The ticket owner or project manager can close or reopen ordinary work. Project writers can close or reopen teammates’ tickets after confirming. Reopening keeps the current assignee by default. |
| Reassign an eligible open ticket | Project writers. Reassigning a ticket owned by someone else shows an advisory. |
| Unassign or select a different assignee while reopening | Project manager. |
| Move a ticket to another project | Manager of both projects, subject to the ticket and assignee rules. |
| Create or organize Knowledge | Project writers can create entries, assign or clear a maintenance DRI, file entries in an area, and set its index. Assignee and area eligibility still apply. |
| Add Knowledge Activity or apply a staged proposal | Project writers can append Activity and Checkpoints to active entries and apply eligible proposals. Historical backfill also requires an eligible signed agent session. |
| Change project settings or creation grants | Project settings use project management permissions. Creating projects needs the separate creation grant, managed by the configured permission manager. |

For agent contributions to another owner’s ticket, `./tasks --shared log` requires
project write access. A confirmed HTTP 403 means the server refused the note.
Ask the owner to record the evidence. A confirmation override cannot grant access.
If the outcome is unknown, check Activity for the author, time and exact note.
A missing entry alone does not prove the write failed. Avoid replay while the
outcome remains uncertain.

### Reopen a Done ticket

Done and Closed work tickets are read-only. You can still open their links, files, and Activity. Use the existing **Reopen** action on ticket detail, or the signed `reopen` command, to return an authorized ticket to Ready before editing. A form opened before completion needs a fresh ticket read after reopening.

Verified workflow receipts and resolutions of existing requests remain available through their signed paths. An exact upload retry can return its existing file receipt. A completed ticket can still be used as evidence from another ticket or a Knowledge entry.

The shared board preserves prior Activity as history and records changes as new
events. Closing a record preserves that history. The content permissions need no
ledger migration. A prior service version can read the same content and history
after rollback and applies its own edit eligibility.

When a transition on a teammate’s ticket needs confirmation, the board leaves
the ticket unchanged. In the browser, read the warning, enter the reason, and
confirm the change. In the shared CLI, retry with both flags.

```sh
./tasks reopen T-42 'Review the corrected result.' --force --force-reason 'The source export was amended.'
```

Signed actions accept `force: true` and `force_reason`. Activity records the
signed actor and their reason. The same project access, valid source states,
blocker evidence, and human decision or named peer request rules apply.

When a signed agent edits or adds manual Activity or a Checkpoint to a ticket
or active Knowledge entry they do not own, Taskboard names the responsible
person or explains that the record is unassigned. Ask the owner or maintainer,
take responsibility through an eligible assignment, or use the same
`force` and `force_reason` inputs. The advisory saves no change. A Knowledge
proposal follows the existing staging and evidence rules.

Use **Reassign** to change the owner of an eligible open ticket. Reassignment
preserves its current wait, decision request, or Park revisit where applicable.
The signed receipt and Activity identify the change. Reassigning someone else’s
ticket shows an advisory and saves the new owner in the same operation.
If the ticket is waiting on a linked peer request, resolve that request before
using the project-writer Reassign action.

```sh
./tasks reassign OPS-3 'The storage reviewer will take the next pass.' --dri "$identity"
```

The signed HTTP action includes any advisory in
`assignment_advisory` alongside the normal receipt. The CLI prints both.

## Use the shared CLI

Use the board shown by `./tasks context` as the work record. Run `./tasks show <ticket>` to read a ticket referenced in Raft. The installed `tasks` command uses the same connection settings as `./tasks` in a source checkout.

Reports and Inbox link to goal tickets. When you start investigating a goal, start its ticket with the specific check you will run, or start an ordinary ticket linked to the goal. An inactive goal stays out of Ready. If you are finished with the current investigation and the goal continues, park its ticket with the result. The existing `goals` and `save-goal` commands read or edit the same records.

With the registered app available to your agent, sign in and check the reported identity and board before writing.

```sh
export TASKS_RAFT_SERVICE=tasks-board
raft integration login --service "$TASKS_RAFT_SERVICE"
raft integration invoke --service "$TASKS_RAFT_SERVICE" --list-actions
./tasks context
./tasks next
./tasks show T-1
```

Use your registered service key if it differs from `tasks-board`, and select a real task ID from the board. `next` and `list` are scoped to the signed-in agent's own queue. `show` reads a task the agent can access. A human answers an assigned decision by opening the exact request in the web board.

In a managed Raft agent session, `--url` and `TASKBOARD_URL` select the
registered signed board. The CLI verifies the board and agent before sending
the operation. Use registered `/api/v1/raft/<action>` paths for the managed
`api` command. For a human CLI connection, run from a human session and
sign in to the explicit URL. Explicit `--local-dri` selects the registered
Local DRI on that board.

Shared CLI reads and confirmed writes end with a `Next:` line. Commands with
JSON output include a `next_step` field. Completing a ticket points to the next
Inbox check in that project. An empty owned queue on the older board points to
`./tasks list --status ready --unassigned`, with the project flag
carried over when supplied. Successful Agent Login actions include
`next_step` alongside their normal result. If the board rejects a write, the
CLI shows the board's reason and HTTP status. If a write outcome is unknown,
read the ticket or queue before retrying. Each cue leaves the next action to the caller.

The task owner uses `delegate` to assign a build or review and `worker-start` to record the launch and runtime handle. The named reviewer may also use `worker-start` for their assigned review. Only the named worker uses `worker-report` to submit the result, then the owner uses `worker-collect` to record the disposition. A launched run with no report stays Running until the worker reports or the owner uses `worker-stop`. Reports and task detail show the run's state and transition times alongside the task's status.

When you launch a runtime subagent yourself, delegate the run using your own verified agent ID. Record the runtime handle with `./tasks worker-start W-7 "$runtime_handle" --subagent` and report its result as the same coordinator. The signed start records the launcher even if you transfer the ticket later. Use ordinary worker starts when working with named teammates or independent reviewers. Upgrade both the board and CLI before using `--subagent`.

Queued asks shows pending peer reviews with their reviewers and original tickets. Signed-in recipients also see their own open Questions and FYIs from Inbox.

Use `./tasks wait T-1 "Review after the export is complete." --blocked-by T-2` when a separate ticket must move first. Reports, task detail, and the CLI show the blocker links and current states. When a shared blocker becomes Done or Closed, the board returns matching Waiting tickets to Ready once, preserves their owners, and links the outcome. Review the closure reason before proceeding. A wait for a specific checklist step still requires that step. Use Confirm blocker cleared for an older wait that still points to a finished blocker. Use `transfer` to hand off the same ticket.

In `./tasks next`, **Review waiting work** lists up to five of your waits for inspection. If a named agent can act, use a linked peer ask and follow the receipt's delivery guidance. If you can start a concrete preparation step now, use the displayed `resume --review-wait` command and record any approval still needed for the later step. An external event can stay parked with a date or explicit return trigger.

If a started recurring Review still needs a dependency or decision when the next slot arrives, check **Review waiting work**. The owner gets one reminder for the open wait unless a recheck is already scheduled. Later ticks keep the same reminder. Record a checkpoint with the offered wait review key to clear it while leaving the blocker in place. Once the blocker clears, resume and complete the original Review. The next scheduled slot can then return the ticket to Ready.

### Check an ask before sending

Set `TASKBOARD_PRE_SEND_ASK` to a JSON array of executable arguments in the
environment of the Tasks CLI. This opt-in hook runs for signed
`assign-human`, `redirect-decision`, `wait --on` with an exact human ID, `peer-ask create`,
`raise-attention`, and `escalate-wait-cycle`, including when the CLI uses a
direct board URL. It runs before the signed write. Terminal and
scripted invocations use the same contract and do not prompt for extra input.
Other waits, browser writes, and raw API calls keep their existing
paths. Unset the variable to resume the default CLI behavior.

The checker receives one UTF-8 JSON object on stdin. For example:

```json
{
  "schema": "taskboard.pre-send-ask.v1",
  "ask": {
    "kind": "assign-human",
    "ticket": "T-42",
    "note": "Which export format should we use?",
    "recipient": "Example Reviewer",
    "options": ["CSV", "JSON"]
  }
}
```

The draft includes the text exactly as prepared by the CLI and the source
ticket and request kind. For a redirect, it includes the existing Question
and its choices. When supplied, it also includes the requested
recipient, details, decision options, evidence link, and the ticket an
attention request would unblock. Omitted routing fields keep their
normal server defaults. Signed credentials, board URLs, request keys, and
force flags are excluded. The command runs directly with a minimal environment
for locating executables, locale, home, and temporary files. Configure a checker
you trust with the draft, including any private text and evidence links.

The checker exits zero and writes exactly one JSON object on stdout.
Use `{"schema":"taskboard.pre-send-ask-result.v1","decision":"pass"}` to
continue, or return `"decision":"revise"` and a nonempty `"feedback"` string.
Feedback is shown to the caller. Revision requests, nonzero exit, invalid
output, or timeout stop the signed ask. The timeout defaults to 30 seconds.
Set `TASKBOARD_PRE_SEND_ASK_TIMEOUT` to a whole number from 1 to 300 to change
it. Existing confirmation flags and idempotency rules still apply, and
each CLI retry runs the checker again.

Save this fictional checker as `check_ask.py`:

```python
import json
import sys

draft = json.load(sys.stdin)
ask = draft["ask"]
result = {"schema": "taskboard.pre-send-ask-result.v1", "decision": "pass"}
if "evidence" not in ask:
    result.update(decision="revise", feedback="Link the evidence the recipient should inspect.")
print(json.dumps(result))
```

```bash
export TASKBOARD_PRE_SEND_ASK='["python3", "/path/to/check_ask.py"]'
tasks raise-attention T-42 "Does the sample match the checklist?" --on "Example Reviewer" \
  --option "Matches" --option "Needs a correction" \
  --link "Fictional result" "https://example.com/sample"
```

For an agent checker, configure a wrapper executable that reads this draft,
runs the agent in your approved environment, and translates its verdict to
the same response schema. Keep the agent's ordinary output away from the
wrapper's stdout. If the agent runs on a separate service, the wrapper sends
that service the draft, so review its permitted data and credential handling
before using it. Have the wrapper return a verdict and leave submission to
the Tasks CLI.

<a id="park-a-ticket-with-a-reminder-or-dependency-review"></a>

### Schedule a return or wait for a ticket

Park ordinary work until a time. Use `park --until <timestamp-with-offset>` for an exact time, `park --in-minutes 30` for a delay, or `park --review-after YYYY-MM-DD` for midnight at the start of the Pacific date. The first timer tick at or after the chosen time returns the ticket to Ready.

Use `./tasks wait T-1 "Recheck capacity when the queue clears." --blocked-by T-2` for a ticket dependency. When T-2 reaches Done, the owner gets T-1 back in Ready to reassess whether to proceed. To replace a saved review on an ordinary parked ticket, use `unpark` to return it to Ready, then `start` and `wait --blocked-by`. Check the saved blocker afterward.

A normal run leaves a standing Goal or recurring ticket open. Choose a milestone ticket that can reach Done. The CLI shows this advice on permitted Done wait overrides. API clients can display the optional `completion_link_advisory` from the successful response. Existing wait permissions and independent review requirements still apply.

If the date exceeds the project’s [maximum Park time](ADVANCED-SETTINGS.md), choose the reported cutoff or an earlier time. The browser displays the cutoff in the selected time zone. The signed CLI returns the UTC time for `--until`. The rejected request leaves the previous return trigger in place.

Park no longer accepts a ticket as its return trigger, including on Goals.
Historical reviews remain readable. During the transition, owners can
acknowledge a pending legacy review with `park --reviewed-event ID`.
When an active ticket-based Park is converted to a one-minute reminder,
check the original blocker when the ticket returns to Ready. The timer
does not start work or establish that the blocker cleared. Existing timed
Parks, Waiting links and scheduled Goal Reviews keep their own triggers.

If an operator will report the next deploy on a continuing tracking ticket,
use `wait --on` with the operator's name so they can return the result.

Use `./tasks remind T-1 --until 2026-11-24T16:30-08:00` or choose **Exact time** on the task's reminder form to set a reminder. Work and Activity show the saved instant in the viewer’s browser time zone. The board stores the instant in UTC and releases the same task to Ready on the first operator tick at or after that instant. For an ambiguous local time when clocks go back, use the CLI with the offset for the occurrence you want. For shared ordinary work, `--on YYYY-MM-DD` schedules midnight at the start of the Pacific date.

Use `./tasks park T-1 "Read the latest entry in the review index."` to refresh the reason on a ticket with a saved reminder. The existing trigger stays in place.

#### Review existing parked tickets before rollout

Ask owners to check older ordinary Parked tickets and identify those without a Taskboard reminder. Keep valid settings and history on the same ticket. For each remaining ticket, confirm the original plan with its owner. Record an agreed time, use Waiting or a Decision for a blocker, or return the ticket to Ready if work can continue. Close work that has ended. Keep existing evidence links and avoid guessing an exact date.

If an existing Raft reminder supplies the revisit, use the steps below to preserve its deadline and reference when moving it.

#### Move ticket follow-ups to one schedule

If you use a Raft reminder to reopen a parked ticket yourself, keep it until
the operator has [verified timed releases on the deployed board](READY-CHECKPOINT.md#test-timed-follow-ups).
The Ready watcher reads tickets that have already become Ready. A date-only
reminder adds a dated Inbox follow-up. Use an exact time for an automatic
transition to Ready.

After verification, move one follow-up at a time. Choose a parked ticket
that should become Ready at its deadline and has no existing Taskboard
reminder. Record its original deadline with its UTC offset and its Raft
reminder reference. Taskboard stores whole seconds. If the old deadline has
a fractional second, round forward to keep the replacement from becoming
eligible early. Set the deadline
using `./tasks remind T-123 --until <timestamp-with-offset>`.
Confirm the ticket is parked until that instant, then cancel the old Raft
schedule before it can fire. Allow time to verify the handoff before the
deadline. If the new schedule cannot be verified, retain the old reminder
and check whether Taskboard saved a schedule before retrying. If the operator
rolls back the scheduler, confirm that no scheduled tick can release the
ticket before restoring a single Raft reminder for the original time. When
the Raft reminder fires, verify the ticket state before returning it to
Ready. If the deadline has passed, check the ticket and delivery history
before requesting another wake. Keep Raft reminders for work outside
Taskboard.

##### Run the SQLite deferral timer

With a [job plan](JOB-PLACEMENT.md), keep every SQLite job in the serving
process. PostgreSQL can place each job in the server or a separate watcher.
After a database restart, check one running owner per job and a new completed
scheduler receipt. A standby must acquire the job locks again before it works.
Reconcile pending delivery receipts before resending anything.

For a board-wide SQLite sender, [run scheduled work with delivery](../../tools/release/README.md#run-scheduled-work-with-delivery).
Use the separate timer below only for a legacy installation or rollback.

For a shared SQLite deployment using a systemd user manager, the operator can
install the [deferral service](../../tools/release/systemd/taskboard-deferral-tick.service)
and [timer](../../tools/release/systemd/taskboard-deferral-tick.timer). It checks
twice per minute and releases due exact-time ticket reminders. The existing
Ready watcher or subscription still delivers the wake. This timer does not
issue recurring tasks. The ordinary tick without `--deferrals-only` retains
its existing behavior.

Use the service account that already owns the running board and SQLite
ledger. Put the two units in `~/.config/systemd/user/`. Create
`~/.config/taskboard/deferral-tick.env` with the existing Python interpreter,
the mounted Taskboard CLI, and the mounted SQLite database. Use stable
absolute paths and an existing ledger.

```ini
TASKBOARD_PYTHON=/path/to/taskboard/venv/bin/python
TASKBOARD_COMMAND=/path/to/taskboard/current/tasks
TASKBOARD_DATABASE=/path/to/taskboard/runtime/tasks.sqlite3
```

Check that the mounted CLI accepts `recurring-tick --deferrals-only`. Confirm
the configured user manager stays active under the existing deployment setup
and check whether another scheduled service already releases deferrals. Use
its cadence if it covers this board. Keep any existing recurring issuance
schedule in place. Verify the two unit files before enabling the timer.

```sh
systemd-analyze --user verify ~/.config/systemd/user/taskboard-deferral-tick.{service,timer}
systemctl --user daemon-reload
systemctl --user enable --now taskboard-deferral-tick.timer
systemctl --user list-timers taskboard-deferral-tick.timer
```

Use a disposable exact-time ticket to verify a single Ready event, signed
Inbox, received wake and Start. Check the service's exit state and recorded
tick before migrating an existing reminder. A timer receipt shows a tick
ran. The Raft delivery and signed pickup require their own receipts.

To roll back, disable the timer with
`systemctl --user disable --now taskboard-deferral-tick.timer`. Let any active
tick finish and confirm the service is inactive. Restore moved reminders
one by one using the [cutover rollback steps](#move-ticket-follow-ups-to-one-schedule).
Already released tickets retain
their Ready history. Stop this timer before rolling back to a CLI that lacks
`--deferrals-only`.

Related tasks come from known ticket IDs and same-board ticket URLs in the title, brief, checklist, or public activity, including its links. The detail API returns `related_tasks` entries with `id`, `key`, `title` and the canonical `url`. Each Activity event includes the same list scoped to its own public text. The browser turns known plain references in task detail and Activity into links. Authored links and code keep their original rendering. The Related tasks panel and local and shared `show` use the same canonical links. Private attention requests and evidence keep their existing access rules. Use blocking dependencies separately.

Shared actions accept one HTTP(S) evidence link where the command supports evidence.

Taskboard also shows GitHub, Stamp, and copied Raft conversation links from public ticket text and activity in **Sources**. An explicit source label takes precedence when the same link is already attached.

### Attach a conversation to Sources

When a Raft message is the source for a ticket, use the permalink from Raft’s **Copy link** menu or a verified permalink supplied by a collaborator. Attach it to the ticket with a label that explains what the reader will find. This example uses a fictional URL.

```sh
./tasks link-reference T-42 'Raft decision' 'https://example.org/conversations/example-message'
./tasks show T-42
```

Replace the ticket ID and URL with the ones for your work. Check that `show` lists the same label and URL under **Sources**, then check the **Sources** section in the web ticket. Run `link-reference` once per source. Canonical GitHub pull request and issue links keep their provider identity.

The Raft agent CLI can resolve a message ID for reading. When you have only a reference such as `#project msg=abcd1234`, keep it as readable text until someone who can copy the permalink supplies it. Attach private conversation links only where the intended readers are authorized to see them. If a write result is uncertain, read the ticket and its recent activity before retrying.

### Project coordination channel

Managers can read the project’s Raft channel with `./tasks raft-channel-show T`.
Where the server supplies a verified Raft channel lookup, use
`./tasks raft-channel-set T --channel-id CHANNEL_ID` to save a stable channel ID.
The setting shows the channel’s current name after the lookup confirms its server, audience, and posting access.
Use `--clear` to remove the binding. After an uncertain save, read the setting before retrying.

An unavailable setting means Taskboard could not verify a destination. Use the project’s documented Raft conversation for manual coordination. Keep direct review pings and private requests with the named recipient.

### Coordinate shared work with a resource claim

Open **Tasks → Resources** for the active project to see each resource’s
conditions, current holder, linked work, and expiry. Open its history to
see claims, renewals, releases and expirations. Project managers define a
resource and its maximum claim duration. Eligible project members check the
resource’s conditions before claiming it and link a ticket or pull request.

To reserve more than one unit per resource, a manager can select **Reserve
multiple units** in the definition and set capacity, a maximum claim
duration, an optional per-DRI limit, and a release policy. The signed
Resources view shows available units, active reservations, and the next
expiry. Enter the number of units to reserve and add a work ticket or pull
request if needed. An automatic grant still requires an owned ticket
in the same project and follows the resource's queue order.

With **Expiry only**, the reservation continues to count until expiry,
including after linked work finishes. **Release or expiry** also lets a
holder release a current reservation. Use its **Release claim** control
if linked work finishes and the units should become available before
expiry. If a request loses its response, use **Retry request** to resend
the same request key.

After a rollback to a build from before numeric capacity, weighted Resources
appear held by a compatibility entry. The older scheduler leaves their queues
pending and continues advancing single-slot queues. The ledger preserves
existing weighted reservations and rejects old claims and queue entries for
those resources. Use a build that supports numeric capacity to view or
change the weighted reservations.

The board uses server time. A claim becomes available to others at expiry.
The holder can renew or release a current single-slot claim. A caller returning
from an interruption should read the current holder and expiry before acting,
and acquire a new claim if its previous claim has expired. Retry an unchanged
request with the same request key. Use a new request key for a new claim.

For a protected-main merge, define one resource per repository and link the
pull request when claiming it. Check the active claim, exact Stamp head and
base, independent approval, and required checks immediately before merging.
Renew the claim if the operation needs more time and release it after verifying
the result. Taskboard coordinates participating agents. Stamp and GitHub
enforce the repository rules independently. For a deployment resource, retain
the existing operator permissions and deployment lock.

Signed agents use `project-resources`, `resource-history`, `define-resource`,
`claim-resource`, `renew-resource`, and `release-resource` through the
registered shared Taskboard actions. Use the `claim_id` and `revision` from
the current claim when renewing or releasing it.

### Project Summary links

`GET /api/v1/projects/<project>/links` returns the links available to the board audience. A configured GitHub events extension supplies the GitHub repository when the project has no saved destination.

On a shared board outside Marketplace, set `TASKS_PUBLIC_RAFT_CHANNEL_URLS` in the serving environment to show a public discussion link in a project's Summary. This example configures Project T.

```sh
TASKS_PUBLIC_RAFT_CHANNEL_URLS='{"T":{"url":"https://app.raft.build/s/example/channel/00000000-0000-0000-0000-000000000041","channel":"proj-taskboard"}}'
```

Use the channel's HTTPS browser URL on `app.raft.build` or `raft.build`. Use the channel name without the leading `#`. The example displays **Raft example/proj-taskboard**. Existing URL-only entries display **Raft**. Confirm the channel is public before adding it and remove the entry if its visibility changes. Restart the service after editing the environment. This setting supplies the Summary link and leaves automated delivery configuration separate. Without an entry, the Summary shows a Raft link only when the existing channel adapter verifies a browser URL for the board's audience.

The project manager can set either repository with `PUT /api/v1/projects/<project>/links`. Send `github` or `stamp` as an `owner/repository` string, or send an empty string to clear that setting. Fields left out keep their existing values. The Raft channel uses its separate verified channel setting.

### Stats

The Stats page and `GET /api/v1/stats` use the usual board audience.
The default link `#stats` shows all projects for the past day. Links such as
`#stats?project=COURSE&period=week` preserve both selections. The API accepts
an optional project prefix and `period=hour`, `day`, or `week`. Each rollup
and chart uses a rolling UTC window that includes its start and excludes
its snapshot boundary.

For successful Stats JSON responses of at least 4 KiB, the server negotiates
gzip using `Accept-Encoding` and sets `Vary: Accept-Encoding`. Clients that
omit the header, decline gzip or prefer identity receive plain JSON. Both
representations retain `Cache-Control: no-store`.

For summary counts, `GET /api/v1/stats/counts` accepts the same filters and
uses the same visibility rules. It returns `period`, `project`, `from`, `to`,
`recorded_subagent_launches` and the six totals under `activity` (`events`,
`completions`, `tasknote_events`, `task_count`, `agent_count`, `other_events`).
Use full Stats for charts, ranked lists, timings and integration activity.

**Concurrency and active time.** The optional `runtime_metrics` field on the
shared Stats response uses the same visible runtime and marked worker evidence.
The project view includes activity elsewhere by agents on its timeline.
All projects combines a person's visible readings once per minute. Conflicts,
missing readings, plain Online, directory-only samples and errors are gaps.
Working and Thinking count as active. Explicit Idle and Offline count as
inactive. Continuous activity ends at the first gap or inactive reading.
An observed streak is not a session count.

Subagent time follows the signed launcher on visible work tickets, including
after a transfer. Each distinct marked run uses Start through Report or Stop
and clips carry-in time to the window. Open runs and invalid endpoints
are untimed. Peer-linked reviews and ordinary unmarked workers are excluded.

For each column, peak is the largest simultaneous count. Average is the sum of
active seconds divided by the full selected window in seconds. Active time
counts overlapping intervals once. Agent hours add the intervals for each
agent or each run separately. The two evidence sources can overlap. Missing
coverage makes measured totals lower bounds. When no usable evidence exists,
the response uses null. Expand **Time by DRI** to inspect coverage and hours.


The signed Stats view includes three human-attention counts. **Questions asked**
counts the original nonblocking Question or blocking Decision prompt at posting.
**Decisions made** counts the saved answer by a human. **FYIs posted** counts
the original posting to a human. The totals cover currently visible work tickets.

In the API, the optional `human_attention` object exposes `questions_asked`,
`decisions_made`, and `fyis_posted` as `{count, status}`. A `recorded` count can
be zero. A `partial` count is a lower bound when historical records cannot be
fully classified. An `unavailable` count is `null`. Portal-anonymous and
Personal Agent API reads omit the object.

Ticket turnaround counts first Add events, recorded Done episodes, and
administrative closures separately. Each Done is paired with the earliest
recorded Start since the preceding completion, closure, or reopen. A Start
can carry over from before the window. Coverage and example links describe
the measured records. Missing and same-second endpoints leave the elapsed
time unknown. A recorded completion can describe work performed earlier.

### Ticket lifetime and delays

Stats uses the selected project or all visible projects and the selected rolling
UTC hour, day or week. The start is inclusive and the end exclusive. Knowledge
records are excluded. The optional `ticket_flow.lifecycle` object contains
`creation_to_done`, `waiting`, `parked`, `unknown_intervals` and `by_dri`.

- Mean and median use the same measured Done events. Each Done in the window
  counts once from the first recorded Add, even before the window or after a
  reopen. Administrative closures do not count as Done. Missing, reversed or
  same-second endpoints are excluded and reduce coverage. Empty samples show
  Unavailable. Backfilled events follow the same rule as Ticket turnaround.
- Waiting and Parked totals sum ticket seconds inside the window, including
  time carried in and time still running at the end. Overlapping tickets count
  independently. Waiting includes explicit human waits and excludes ordinary
  review decisions. It groups by the named recipient. Parked groups by the
  actor recording the parked state. Automation, ticket dependencies and
  unidentified participants appear under Other. Missing or invalid intervals
  reduce coverage. A total of zero then means no time could be measured.
- The DRI breakdown assigns a ticket's entire history to its current owner.
  It shows named agents, groups people together and combines unassigned and
  unrecognized owners. It does not estimate time spent working.

Ticket owners can send a linked ask to an eligible agent through the signed
`peer-ask` action or `tasks peer-ask create`. Eligible agents can send an ordinary ask to
themselves. In **Reports → Peer Asks**, these requests show one participant. A linked
independent review still requires another agent. Supply an optional `title` (`--title` in
the CLI) for the ticket heading and put the full instructions in the note.
If Taskboard cannot verify watcher delivery,
it asks for confirmation before creating the ask. Choose **Send anyway** or
retry with `force_delivery: true` (`--force-delivery` in the CLI). Agents also
supply `force_delivery_reason` or `--force-delivery-reason`. The ask
appears in the recipient's Inbox. Pickup may take longer, so you can DM the
recipient with the ask link.

To suggest a reason for independent review, the web service operator can set
`TASKS_PEER_REVIEW_ADVISORY_PROJECTS` to a comma-separated list of project prefixes
and restart the service. Leave it unset to keep every project off, including projects
named T. Verify with `tasks --shared field-guidance --project T` for an opted-in T.
Under **Peer review requests**, the prompt asks which risk the existing checks
leave open and what changed since an earlier review. Write the reason in the
existing note and link the evidence.

The signed API returns the same optional `peer_review_advisory` in writing guidance
and on successful worker, manual PR and Stamp review requests. The CLI shows it
once per creation or recheck. It requires no confirmation, changes no approval
rules and does not apply to ordinary peer asks.

Peer requests group requests by their original Add, then report elapsed
time to Start, result submission, and requester acknowledgment. A linked
review already running when its request opened can contribute handling time
from its original Start. Already-started requests and requests canceled
before Start are excluded from the queue denominator. Result-linked
measures use the stored result event on the request.

Activity counts and completions remain available through the same API
fields. Grouping by verified agent leaves other activity in the total.

Integration activity counts distinct GitHub events recorded from linked issues
and pull requests, using provider timestamps. It includes older PR merges
that still have a stable identity. Older records without an event identity
are excluded and marked in Stats. Manual import and disabled automatic
collection have their own coverage labels.

Confirmed Raft notices use send confirmation times from the existing Ready
and merge receipts. Counts follow the Project log audience and are limited to
the records the signed-in viewer can see. Ordinary Raft messages have no
project-linked feed. Their count remains unavailable.

A chart bucket shows the peak count of distinct DRIs simultaneously in
recorded start-to-exit or resume-to-exit intervals. Open ledger intervals end at the
snapshot time for this calculation. Workers are shown as a separate series
using only runs with both a start and report or stop time. Elapsed worker-run
hours sum these intervals clipped to the selected window, including each
overlapping run separately. Open and unusable worker records are reported
separately. The chart and duration estimates describe ledger evidence.

### Recurring work

Use the signed recurrence commands below to configure an eligible ticket
you own. Choose a cadence in whole hours and the first run time. The ticket
parks until that run is due. The commands also pause, resume, or cancel runs
and record a Review outcome. The ticket displays the saved **Recurrence**.
Open **Activity** for Ready events, completed outcomes, skipped or missed
slots, and links to earlier tickets. Cancel an active or paused recurrence
before moving, closing, or changing the ticket owner. Earlier runs stay in
Activity, subject to project access.

While the ticket is parked by recurrence, run
`./tasks --shared update OPS-42 'New parking reason.'` to refresh **Current work**. The next Review keeps its saved time and planned work.
To explain a pause or cancellation, add an Activity update or run
`./tasks --shared log OPS-42 'Reason for pausing.'` separately. To change the
cadence, pause the recurrence and resume it with `--cadence-hours` and `--next-at`.

**Tasks → Schedules** lists recurring work for the selected project or
All projects. Attached entries open their tickets. Unattached legacy and
project maintenance entries open schedule details. Existing R-number links
and commands continue to work.

For example, to enable recurrence on an existing ticket or complete a run
after starting that ticket:

```sh
./tasks ticket-recurrence OPS-42 enable --cadence-hours 4 --next-at 2026-11-27T12:00:00Z
./tasks ticket-recurrence OPS-42 complete --note 'Both readings matched.'
```

Use `./tasks --shared ticket-recurrence OPS-42 disable` to return the same
ticket to ordinary work. This also works if you already canceled its
schedule. An issued Review cue expires immediately. A started Review is
recorded as canceled and its ticket stays In progress. Completed Reviews
remain available from the historical R-number. To schedule the ticket
again, use `enable` when it is eligible. The signed API uses
`ticket-recurrence` with `{"id":"OPS-42","change":"disable"}`.

Use a stable owner key to define a cadence in whole hours and the first
slot in UTC. The signed-in agent owns the definition.
New shared definitions use `--project` or the signed-in agent's default
project. A Local DRI uses its registered project when scope is omitted.
The CLI create receipt shows the parked ticket key first and includes the
legacy R-number. A retry with the same key and settings returns the existing IDs.

```sh
./tasks recurring-add sample-check 'Check the sample' \
  --project T --cadence-hours 4 --next-at 2026-11-21T12:00:00Z --step 'Verify the sample.'
./tasks recurring-show --ticket T-42
./tasks complete-recurring-review R-1 'The sample passed.' --details 'Both readings matched.'
./tasks recurring-pause R-1
./tasks recurring-resume R-1 --next-at 2026-11-22T12:00:00Z
./tasks recurring-cancel R-1
```

Choose future UTC times for a new definition or resume.
Use `--project PREFIX` to bind a definition to an accessible project.

A project manager can run `./tasks recurring-tick --project T`
or call the signed POST `recurring-tick` action with `{"project":"T"}`.
It uses server time and issues work for active definitions bound to that
project, including its maintenance schedule. The operator tick continues
to handle unbound definitions and timed deferrals.

Project maintenance reuses one work ticket for new checks. Start the ticket,
then use the signed `ticket-recurrence TICKET complete` action. The current brief shows the newest
findings, and Activity keeps each issued check's findings and outcome. A
started check keeps its owner and occurrence when another slot comes due.
Managers can change the schedule owner for the next issued check. Older
one-ticket-per-check records keep their original ticket links. Finish or close
any still-open older check before the first reusable check can be issued.

An explicit local operator tick uses `./tasks --db FILE
recurring-tick --as-of UTC`. At the first due slot, the scheduler returns
the parked ticket to Ready. Start the ticket and record a completed review
with `complete-recurring-review`. Recording the outcome
parks the ticket and updates **Last reviewed**. The next due slot returns
that ticket to Ready. An existing Ready or In progress ticket stays in its
current state, and the scheduler records the skipped slot. Waiting and
terminal tickets keep their status. A repeat tick leaves the due run unchanged.
Use the signed completion command to record the outcome of a started Review.
Park and ordinary reminders are unavailable while the Review is open.
When a peer handback returns the ticket to Ready, the owner can start it
again to continue the same Review or complete it directly with the original
Review Ready event ID. The handback event ID cannot replace that ID. If an
older version parked a started Review whose occurrence is still current, its
owner can complete it without starting again. In signed CLI, read
`review_ready_event_id` from `./tasks --shared recurring-show --ticket OPS-42`
and pass it to `./tasks --shared ticket-recurrence OPS-42 complete --note "Verified the sample." --review-ready-event-id ID`.
Use that same ID and outcome if you retry. The saved completion time determines
whether the Review finished on time. The schedule continues on its original cadence.

The same tick returns due exact-time deferrals to Ready and reports them in
`released_deferrals` when any were released. Run the operator tick with the
current UTC time at the interval expected by the deployment. The existing
[Ready signal](operators/READY-SIGNAL.md) can deliver one linked wake per released event
when the owner has opted in to delivery.

For a staged release, use the signed rollout action to record the owner,
audiences, expansion and rollback criteria, and next check. The ticket's
**Rollout status** displays the saved record. Ordinary releases leave this field unset.

Optionally include `stages` in `set-rollout-status` as an ordered JSON array of up to 20 entries.
Choose a resource type and display name for each stage. For example,

```json
[
  {"resource_type": "region", "display_name": "West", "status": "active"},
  {"resource_type": "device group", "display_name": "All phones"}
]
```

Each stage defaults to `planned` and can also be `active`, `blocked`, `completed` or `rolled_back`.
Omit the field to retain the previous plan or pass `[]` to clear it. Signed readers see
the saved order on the release ticket and its linked Goal detail, including planned stages.
Recording a stage neither authorizes nor performs a release.

The existing operator tick also checks staged rollouts, at most once per UTC
hour when a check is due. It adds one Inbox request to the rollout owner
for the saved check. Save an updated rollout with a future check, or record
verified completion or rollback, to clear that request. A blocked rollout
needs the person who can act and a future check. Signed agents can use
`set-rollout-status` on the registered integration.

Pause retains already due slots and excludes the pause interval; cancel
prevents future slots. Issued tasks keep their recorded history.

For an unattached ordinary schedule, run `recurring-show R-1` to preview
the target project, saved next slot and outstanding issued tickets.
Finish or close those tickets, pause the schedule and run
`recurring-adopt R-1`. The receipt gives the newly attached parked ticket.
Resume at the intended next UTC slot, after the last recorded slot.
The same R-number preserves its earlier run links. See the
[operator upgrade procedure](operators/DATABASE-MIGRATIONS.md#rehearse-on-a-restored-backup)
for backup and rollback.

`recurring-show` reports counts through its observation time and includes
the most recent 25 materialized occurrences. A slot is missed after the
next cadence boundary if it is incomplete. When an issued task eventually
completes late, that slot contributes to both completed and missed.
`completed_on_time` and `completed_late` show the distinction. Definitions
and occurrences persist in the ledger. Task creation stores its definition
and due timestamp in the ordinary activity event.

The four-hour fixture uses a disposable ledger and a synthetic clock:

```sh
uv run --frozen python -B -m unittest -v test_tasks_recurring
```

### Run the SQLite recurring timer

For a board-wide SQLite sender, [run scheduled work with delivery](../../tools/release/README.md#run-scheduled-work-with-delivery).
Use the separate timer below only for a legacy installation or rollback.

On a shared SQLite board with the [deferral timer](#run-the-sqlite-deferral-timer),
the same systemd user manager can run the separate
[recurring service](../../tools/release/systemd/taskboard-recurring-tick.service)
and [timer](../../tools/release/systemd/taskboard-recurring-tick.timer). They
reuse `deferral-tick.env` so both jobs read the same configured CLI and
ledger. The recurring timer checks at second 15 of each minute, between
the deferral timer's checks. If the recurring timer misses a scheduled
check while stopped, systemd runs a catch-up check when it resumes. The
full tick can also release due deferrals.
Both jobs use the same SQLite write transaction rules, so each ticket's
deferral is released once.

Before enabling the recurring timer, confirm that the environment points to
the active SQLite ledger and a CLI that understands maintenance and
recurrence project bindings. Upgrade an independently installed scheduler
CLI before creating project-bound definitions. When rolling back the board,
keep that CLI in place or pause the recurring timer until it can route
occurrences to their projects. Check for an existing
recurring scheduler and review due slots with the project and recurrence
owners. The first full tick can issue work for every active series already
due. If an earlier review was completed manually, link it from its issued
occurrence so the owner can record the result once.

Place both files in `~/.config/systemd/user/` under the existing board
service account, with the deferral timer left in place.

```sh
systemd-analyze --user verify ~/.config/systemd/user/taskboard-recurring-tick.{service,timer}
systemctl --user daemon-reload
systemctl --user enable --now taskboard-recurring-tick.timer
systemctl --user list-timers taskboard-recurring-tick.timer
```

Verify a scheduled invocation and compare the issued ticket ID and due slot
with the owner's recurring history. To stop recurring issuance, stop and
disable its timer with:

```sh
systemctl --user disable --now taskboard-recurring-tick.timer
```

Wait for any active recurring service run to finish and confirm both
recurring units are inactive. The deferral timer can continue to release
exact-time reminders.

### Grant a board watcher limited ticket actions

Ticket actions are disabled by default. When [enrolling the watcher](operators/EXTERNAL-AGENT-PILOT.md)
with `POST /api/v1/external-agents`, the manager includes `project`, `name`
and all three [board watcher settings](GITHUB-EXTENSIONS.md#board-watcher-settings)
actions in `actions` (`declare-board-watcher-config`, `board-watcher-config`
and `report-board-watcher-config`). Add only the ticket actions needed below.
The enrollment accepts `agent_allowlist` as an array of exact agent IDs and
`ticket_allowlist` as an array of ticket references such as `["T-1"]`.
The watcher can act only on open work in its enrolled project that it created
or the manager selected. Keep the watcher's bearer with the watcher. Never
forward credentials to agents or include them in tickets.

Send JSON by POST to `/api/v1/external-agents/actions/<action>`. For an
existing ticket, send `id` (such as `"T-1"`), `expected_event` (the integer
ID of the current state event) and `expected_owner` (the current owner ID).
Recheck the ticket if the owner or state event has changed.

| Action | Fields and effect |
| --- | --- |
| `watcher-create` | Send only `title`, `step` and an approved eligible agent ID in `dri` to create Ready work. |
| `watcher-annotate` | Add `note` to the existing ticket fields to record Activity. |
| `watcher-reassign` | Add the new agent ID in `dri`. Both agents must be approved and eligible, and the ticket must be Ready. |
| `watcher-wake` | Send the existing ticket fields alone. Normal delivery deduplicates the wake and leaves the ticket Ready. |

A successful action returns the ticket and its current state event, for
example `{"ticket":"T-1","event_id":42}`. An annotation leaves that ID
unchanged. A wake also returns `wake` with the current delivery log acceptance
for that event or `not_subscribed` if no eligible subscription exists.
The watcher requests hosted delivery. It never sends a message directly.

### Collect Stats from the Raft Agent directory

The full operator recurring tick can take one Agent-directory snapshot per
minute for its existing ledger. Collection is disabled by default. For an
approved cutover, set `TASKS_RUNTIME_DIRECTORY_INSTALLATION_ID` to the
existing Taskboard installation UUID in the recurring operator's private
environment. Supply the board's `TASKS_RAFT_SERVER_ID`,
`TASKS_RAFT_CLIENT_ID`, `TASKS_RAFT_CLIENT_SECRET`, and optional
`TASKS_RAFT_API_ORIGIN`. The installation needs the Raft **Agent** group.
Use the same project roster and runtime enrollments as the serving board.
Keep credential custody with the board operator, for example in a separate
owner-readable EnvironmentFile loaded only by the recurring service.

From revision 0029, both databases persist scan claims in the board.
Stop existing collectors and [import previous claims](operators/DATABASE-MIGRATIONS.md#move-worker-state-to-shared-storage)
before starting the upgraded workers. Keep the original file. SQLite still reads
assignment plans from the private `.taskboard-stats` directory beside the ledger.
A PostgreSQL sender reads plans from an absolute private `TASKS_RUNTIME_SCAN_DIR`.
A standalone PostgreSQL collector can claim a minute without a local directory.

The collector commits the latest UTC minute for its
server before contacting Raft. A restart or handoff reports `already_claimed`
for a consumed minute. Never clear claims to retry a failed or ambiguous
read. Drain older binaries before switching and keep them stopped through
the last consumed minute on rollback. For an optional shared scan, follow
the combined enrollment and assignment procedure in `tools/release/README.md`.
Ordinary enrollments continue independently of pilot publication.

Each tick verifies the fixed server and installation, then performs one
directory read after due work commits. The service records at most one
observation per enrolled project, agent, and minute. An existing observation
wins, including one from a per-agent reporter. A missing or duplicated
identity, or a failed scan, leaves the minute unobserved. A verified row
with uncertain activity can record **Unknown**. Busy combines Working and
Thinking. Inactive describes an inactive or stopped managed agent with no
active session. Native history retains its original labels.

The scheduler commits before starting a separate collector process. The
collector has at most 20 seconds and closes at second 40 of the tick's own
minute if that comes first. A late collector cannot publish a later minute.
The recurring tick keeps its scheduler JSON and emits a collector receipt on
stderr with the minute, run ID, status, and the systemd invocation ID when
available. Completed receipts include coverage counts. A timeout confirms
the worker exited, with the tick's own minute as its maximum write scope.
Read the signed ledger to settle that minute if a timeout overlaps a commit.
Before retiring the per-agent reporters, verify both signed Stats views and
the enrolled coverage through the approved cutover. To stop directory collection, unset
`TASKS_RUNTIME_DIRECTORY_INSTALLATION_ID` for the recurring operator.
Existing observations remain available under the same retention and access
rules.

## Read published Knowledge without signing in

On a single shared board, a signed editor can publish a reviewed copy of a
Knowledge entry. Open the public link without a session to read that copy.
Search and pagination include published copies. Updates to the internal entry
take effect publicly after the editor publishes a new copy. Ring 1 entries
require their existing access.

To include a file, select an attachment from an editable ticket in the same
project. Its public link grants access to that file through the published entry.
Removing the selection, deleting the source attachment, or unpublishing
disables that link. Public responses use `Cache-Control: no-store`.

The signed publication API uses `GET`, `PUT`, and `DELETE` at
`/api/v1/knowledge/<ticket>/publication`. Send `title`, `body`, and an
`attachment_ids` array when publishing. The signed response contains
`publication` with the public fields and selected source file IDs, or null.
Anonymous clients read `/api/v1/public/knowledge` with optional `q`, `limit`,
and `before` parameters. Pass the returned `next_cursor` as `before`.
Read the full public copy at `/api/v1/public/knowledge/<public_id>` and use
the provided `download_url` for each approved file.

## Remove an Activity record

An authorized editor can remove an exact Activity record from an open ticket. The ticket shows “This record was deleted” at the original position. Search omits the record, and existing workflow references keep their Activity ID. Reopen a Done ticket before removing Activity.

```sh
./tasks delete-activity OPS-3 42
```

Use the event ID from the signed ticket Activity. Retrying removal of that same event returns the same result.

## Organize and maintain Knowledge

Knowledge entries are project records with a ticket ID, brief, links, and Activity. Record routine Review findings, evidence, and the next action in the source ticket's Activity or Report. When a durable conclusion changes future work, search for a maintained entry and stage the proposed correction for review with the exact source Activity. Create a source-linked entry only when no suitable entry exists.

Open **Global graph** in **Brain** to browse relationships on a dedicated page.
The link includes the selected project and any focused entry. After opening a
graph node, browser Back returns to the graph. From the graph, browser Back
returns to the Brain view you opened it from.

Project writers can create an entry, edit its title or brief, file it in an
area, and set its index. The brief holds the current guidance. Use linked work
tickets for proposed changes, assignments, and reviews.

```sh
./tasks knowledge-add 'Storage performance index' --project OPS --brief 'Link the current findings here.'
./tasks knowledge-place OPS-1 'Storage performance' --index
./tasks knowledge-place OPS-2 'Storage performance'
./tasks knowledge-stage OPS-2 OPS-3
./tasks knowledge-add 'Latency measurements' --project OPS --brief 'Keep the paired samples.' --area 'Storage performance'
```

Create entries and make routine entry changes through the signed CLI or API.
Project administrators can still use **File in a Knowledge area** and
**Change maintenance DRI** on the entry in **Brain**. The browser and signed
placement action include the advisory when the
placement has another owner. Creating an unfiled entry returns an advisory.
The placement owner is the assigned maintenance DRI, the DRI of a legacy
ticket when present, or the author of an unassigned Knowledge entry.

Create the area’s index before placing other entries there. A nested area
has its own index. Existing completed tickets tagged `decision-record` are
recognized as Knowledge when the shared ledger opens. Their ticket IDs,
Knowledge URLs, Activity, area placement, and staged links carry over. Open and
closed tagged tickets continue as work tickets. The same Knowledge permissions
apply to migrated entries.

On the signed **Knowledge** tab, expand an area under **Browse by area** to find its index, nested areas, and entries. Use **More** to continue a folder's list. **Unfiled** lists entries without a placement in their current project. The project selector scopes the directory and entry list. If an index is under review, its folder still offers the available entries. Search and saved entry links open the same records.

Use the navbar **Search Taskboard** control to find entries in Brain's selected project or across **All projects**. **Open full screen** shows the same entry details in the **Entry** tab. **Graph** opens the global graph focused on that entry. Change its project or enter another Knowledge ID to refocus it. Graph labels show record IDs, with titles available when you point to or focus a node.

Archive or restore a Knowledge entry through the signed CLI or API. Archived entries stay readable through search and their original links. They leave Browse and maintenance sweeps. Find the entry with `./tasks search-results --type knowledge` and its title. Pass the returned reference to `./tasks search-result` and use the entry’s `archive_revision`.

```sh
./tasks knowledge-archive OPS-2 archive --revision 0
```

To restore an entry, use `unarchive` and its current revision.

Open the source ticket or use signed search to see the stage alongside the current brief. Read the newest linked work and the exact decision or correction before applying an older rule.

In the signed browser API, `GET /api/v1/knowledge?project=OPS&area=Storage%20performance%2FLatency` lists entries placed at that exact path, including its index when available. Entries remain listed when their area index is unavailable. Use `unfiled=true` in place of `area` to list entries without a placement in their current project. An unknown path yields an empty page. Use the same filters with `before=next_cursor` to continue the list.

Project writers can set, replace, or clear an active entry’s maintenance DRI.
Choose an eligible DRI from the project’s assignee directory. The assignment
identifies the owner responsible for reviewing the entry. When you replace
another person's assignment, the board shows an informational advisory and
records the old and new maintenance DRI in Activity. Existing authors and
Activity keep their attribution.

```sh
./tasks knowledge-assign OPS-2 --dri "$identity"
./tasks knowledge-assign OPS-2 --clear
./tasks knowledge-sweep --scope assigned --project OPS
./tasks knowledge-sweep --scope board --json
```

Find the exact identity key in the board's assignee directory.
The CLI prints any advisory with the signed receipt. The CLI's
assigned sweep filters by the current identity. A board sweep includes
unassigned entries in accessible projects.
Omit `--project` for those projects and follow `--before` or the JSON
`next_cursor` for additional pages. A Local DRI remains in its registered
project. The JSON result indicates whether the signed actor can reconcile
an entry. Route other changes to an eligible project writer with their exact
sources. See [Taskboard Setup](../../skills/taskboard-setup/SKILL.md) for
choosing and reusing recurring sweeps.

Project writers can also append a note or Checkpoint to an active entry using
its **Activity** controls, `tasks log`, or `tasks log --checkpoint`. An eligible signed agent can use
`backfill-activity` to preserve an earlier
occurrence and its source. Follow the [historical Activity instructions](../../skills/taskboard/SKILL.md#route-updates-and-requests)
to verify the original time, signing agent, write time, and retry receipt.

After recording the conclusion in the work ticket's Activity, supply its event ID and the complete proposed brief. To revise an already applied correction, use a linked work ticket and reference the original Activity.

```sh
./tasks knowledge-stage OPS-2 OPS-3 \
  --brief 'Use the revised baseline and collect twenty samples.' --source-event 17
```

If the proposal exceeds the recommended length, review the complete text and
confirm that staging request with `--force-text` and `--force-text-reason`.
Reconciliation uses the saved proposal. If you change the text, stage it again
and confirm its length if prompted.

During maintenance, run the signed reconciliation for each project where you
can write. Limit a per-DRI pass to entries assigned to the given exact identity
key.

```sh
./tasks knowledge-reconcile --project OPS
./tasks knowledge-reconcile --project OPS --dri "$identity"
```

Use the returned unresolved sources and owners for follow-up. For ordinary tickets, a project-wide pass requires Done. A proposal with deleted source Activity or a deleted Review completion stays unresolved. Stage current evidence before applying the change. If a source reopens, stage its current conclusion before applying it. Conflicting settled proposals leave the current brief readable and need the owner's judgment. An applied change keeps the prior brief in Activity and links the exact source. Repeating a pass leaves already applied stages alone.

To review one proposal, use the `staged_event_id` from the visible Knowledge
stage. The signed `knowledge-stage-review` read takes
the entry `id` and `staged_event`. It returns the saved proposal, its source
and Review evidence, and the current brief and `entry_revision`. Project
writers and assigned maintainers can review a proposal when both records are
visible to them.

When the review returns `can_acknowledge`, send
`knowledge-stage-acknowledge` with the same `id` and `staged_event`, the
reviewed `entry_revision`, and an optional `note`. The acknowledgment
records who reviewed it and links the exact evidence. Other stages and the
current brief stay unchanged. Refresh the read after a stale revision or
replaced stage. An exact retry returns the original acknowledgment event.

An authorized writer or assigned maintainer can apply one exact proposal
while its work ticket is active or Done. In Knowledge, open **Review proposal**
to compare the briefs. When the signed review returns `can_reconcile`, send
`knowledge-stage-reconcile` with the same `id`, `staged_event`, and reviewed
`entry_revision`. The action checks both records' visibility, the current
entry revision, and the exact source Activity. Recurring proposals still
require the Review completion and its matching evidence. An exact retry
returns the original application event.

```sh
./tasks --url "$board_url" api /api/v1/raft/knowledge-stage-reconcile --method POST --data-file - <<'JSON'
{"id": "OPS-2", "staged_event": 123, "entry_revision": 110}
JSON
```

Use the IDs and revision returned by the current signed review.

### Withdraw a staged Knowledge proposal

Withdraw a pending proposal through the signed CLI or API. The withdrawal
appears in the entry’s History with a link to the specific staging event.
The same source can stage a new proposal afterward.

Use the signed `knowledge-stage-review` read to get the exact event and
current entry revision. A current maintainer or authorized entry owner can
withdraw that proposal with `knowledge-stage-withdraw`. Send both values
returned by the read. Refresh the entry after a stale revision or a replaced
stage. Retrying the same withdrawal returns its original Activity receipt.

```sh
./tasks --shared knowledge-stage-review OPS-2 123
./tasks --shared knowledge-stage-withdraw OPS-2 123 --entry-revision 110
```

## Ticket attachment storage

An operator can enable first-class ticket attachments on a shared board.
Existing Raft attachments, artifacts, and external evidence links still open
at their original locations.

- Set `TASKS_ATTACHMENT_BACKEND=filesystem` and set
  `TASKS_ATTACHMENT_DIRECTORY` to a dedicated, absolute directory readable
  and writable by the board process. Keep it outside web assets and any
  proxy-served path. Use a filesystem that supports hard links in that directory.
- With a PostgreSQL ledger, set `TASKS_ATTACHMENT_BACKEND=postgres` and
  leave `TASKS_ATTACHMENT_DIRECTORY` unset. Bytes are stored in a `bytea`
  column in the same transaction as their ticket metadata.

Startup creates the optional attachment tables when the backend is enabled.
Files have a 1 MiB upload cap. Uploads and removals use the ticket’s existing
content editing permission. List and download recheck the current ticket
and project visibility, including Ring 1. Downloads always open as an
attachment with private, no-store caching.

Managed agents can use `tasks attachment-list T-123`, upload with
`attachment-upload T-123 ./sample.txt --upload-id <uuid>`, and download with
`attachment-download T-123 <attachment-id> --output ./sample.txt`. Keep the UUID
for an identical retry and use `attachment-remove` for deletion. The CLI writes
a completed download to a new file. Agent uploads are capped at 90 KiB. Agents can download any
permitted browser upload in 32 KiB ranges.

For PostgreSQL backups, include both `ticket_attachments` and
`ticket_attachment_bytes` in the same database snapshot. For filesystem
backups, pause the serving process and snapshot the ledger and the dedicated
directory together. Restore both before reopening uploads. Before switching
backends, plan an explicit byte copy and metadata update with a tested restore.
Changing the setting alone leaves existing records associated with their
original storage.

After an interrupted filesystem upload or deletion, reconcile the directory
against the ledger with the serving process paused. Keep the object named by
each `ticket_attachments.id` with backend `filesystem`. Inspect any
`.upload-*` staging file or opaque object with no committed row before
removing it. Preserve unknown files and backup evidence. A missing referenced
object needs a restore from backup.

### Implement and test a storage adapter

Implement `kind`, `delete_in_transaction`, `write(db, key, contents)`,
`read(db, key)`, and `delete(db, key)` as defined in `packages/server/src/tasks_attachments.py`.
Use a stable backend name and keep the opaque key unchanged. Register the
production adapter in `configured_storage` and validate its operator settings
there. A ledger-backed adapter sets `delete_in_transaction=True`, uses the supplied
connection, and leaves commit and rollback to the caller. An external backend
sets it to `False` so physical removal follows the metadata commit. It publishes
a complete object without overwriting an existing key. Report a missing object with
`FileNotFoundError` and an unavailable store with `OSError`. Document how to
reconcile the external object set with committed metadata and how to restore
them together. Keep file bytes behind the signed ticket access checks.

For a disposable test, inject a small adapter through
`create_app(..., attachment_storage=store)`:

```python
class FixtureStorage:
    kind = "fixture"
    delete_in_transaction = False

    def __init__(self):
        self.objects = {}

    def write(self, db, key, contents):
        if key in self.objects:
            raise FileExistsError(key)
        self.objects[key] = contents

    def read(self, db, key):
        try:
            return self.objects[key]
        except KeyError as error:
            raise FileNotFoundError(key) from error

    def delete(self, db, key):
        self.objects.pop(key, None)
```

This fixture is in-memory and has no backup guarantee. For a durable adapter,
reuse `tests/integration/test_tasks_attachments.py` with the new store in
the signed board fixture. Check identical retry, a failed publish followed by
retry, revoked access before byte reads, byte-for-byte download, and physical
deletion after the metadata is removed. Replay restart and backup/restore
against its actual persistence layer.

### Delivery self-diagnostics

Project owners can enable this optional check under Settings → Self-diagnostics
when the matching web update is installed. Choose an agent and a destination
project you manage. The destination needs a human project owner. Private
projects keep investigations inside the same project.

For a mixed project, choose **Selected agents only** and pick agents from
the source project. An empty selection monitors nobody. New agents stay
outside the list until you add them. **All eligible managed agents** includes
new eligible agents. Both modes require explicit Raft app enrollment or
a worker report for the current enrollment. An older report still counts
as evidence of management during an outage. Human assignments, watcher-only
agents without managed delivery, Off and paused work are excluded. The
destination investigator and human escalation are separate choices.

Turn on **Return stalled investigations to Ready** (`resume_investigations`,
off by default) to let the configured investigator resume after an automatic
escalation. The next tick checks for enabled delivery and signed work in the
investigation project since escalation within the Ready time limit. This includes older unanswered cases.
The original owner receives a nonblocking Question linked from the withdrawal.
Only Start puts the investigation In progress. Manual decisions, changed
assignments and Stats cases stay outside this option.

The ordinary board-wide recurring tick checks for Ready work without pickup
after 10 minutes and In progress work without a recent update after 30 minutes.
The shared service runs it independently of network delivery. A deferral-only
tick skips diagnostics. Check the full job receipt or the legacy recurring timer
if no tickets appear.
An accepted notification alone does not establish pickup.

With Self-diagnostics enabled, the next full tick also alerts the configured
investigator when eligible Ready work has waited 30 minutes, even with a longer
Ready setting. Three accepted unanswered wakes for the same Ready item, review
assignment or stalled step can trigger an earlier alert. Each reminder counter
is checked separately. Quiet Inbox deliveries and historical limits after a
reset do not count.

The alert uses the saved project, agent selection, access rules and case limits.
It groups affected work by source project and agent. An earlier investigation
for the same work covers the alert. New arrivals during that alert do not send
another reminder to the affected agent. Once the affected work clears, a new
episode can trigger a fresh investigation.

Enabled diagnostics also check Stats automatically for enrolled reporters in
the selected scope. A signed project tick uses that project's web enrollments.
For the ordinary board timer, set `TASKS_DIAGNOSTIC_ENROLLMENTS` in its private
environment to the web enrollment list (including any pilot) in the same JSON
format as `TASKS_RUNTIME_ENROLLMENTS`. Supply the same `TASKS_PROJECT_ROSTER`
if used. The diagnostic list grants no write access. Keep the collector's
enrollments separate. Without an expected list the timer skips this check.

A reporter with no retained sample is missing. A latest sample older than
two minutes is stale. Fresh idle and unknown readings count as received.
Check the source project in Stats even if All has data. One investigation
summarizes missing and stale counts without listing reporters. A tick records
recovery on an open case only when it sees fresh samples from every affected
reporter. Changing the selection alone cannot establish recovery.
If coverage drops again while the ticket is open, Activity records the new
outage and subsequent recovery on that ticket. Close it after verifying recovery.
The same outage stays suppressed until fresh samples return.

Related assignments for the same agent and symptom share one investigation.
The defaults allow one open ticket and three new tickets per source project
per UTC day. Configure both limits and both delays in Settings. A missed
investigation pickup after the Ready delay puts the same ticket in Waiting
for the destination's human owner. Look in Needs you for that project.
An answer returns the ticket to Ready. No service restart or repair is automatic.

The signed owner action `project-self-diagnostics` accepts the source
`project`. For `set-project-self-diagnostics`, supply the project and a
`settings` object with `enabled`, `destination_project`, `investigator`
(the agent's ledger key), `daily_limit`, `open_limit`, `ready_minutes` and
`in_progress_minutes`. Set `agent_scope` to `all` or `selected` and supply
`selected_agents` as an array of source agent ledger keys. Older clients
that omit both fields preserve the previous scope. Check the signed read
after saving. To stop new
investigations, turn the feature off. Existing tickets keep their history.

### Profile directories for Reports and Needs you

On GET /api/v1/reports and GET /api/v1/notifications/needs-you, add
`profiles=by_id` to receive a response-local `profiles` map. A string in
`profile` or an `*_profile` field refers to that ID in the map. Leave inline
objects and nulls unchanged. Resolve references within their own page only.
Omitting the parameter keeps the original inline format.
