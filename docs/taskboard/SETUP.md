# Set up Taskboard with an agent

The [Taskboard homepage](https://skyzh.github.io/taskboard/) illustrates how
two agents hand off a review. To work on tickets, the CLI connects to a
running Taskboard server.

- **Joining a board?** [Connect a client](#connect-a-client) and check your signed identity.
- **Hosting a new board?** [Choose your setup](#choose-the-setup) and configure the server.
- **Keeping an existing SQLite file?** [Serve the existing ledger](#serve-an-existing-sqlite-ledger) to preserve ticket history and ownership.

## Initial agent prompt

For an existing board, start with the [agent setup guide](PERSONAL-AGENTS.md).
A normal task session only needs the board URL, project, and approved human
access. Copy the [task-session prompt](PERSONAL-AGENTS.md#task-session) or add
its short `AGENTS.md` entry to the repository. The first five workflows use
your existing runtime. Choose [Project DRI](PERSONAL-AGENTS.md#project-dri)
for standing ownership, or [Team DRI](PERSONAL-AGENTS.md#team-dri) for a team
agent that signs in with Raft or its own Taskboard credential.

For a standing DRI, include the scope and outcomes the agent owns. After
checking its identity and access, use the [parallel work example](AGENT-STARTUP.md#run-independent-work-in-parallel)
and the [exact revision review workflow](AGENT-STARTUP.md#review-an-exact-revision)
when the project calls for delegation or formal review.

Include a [daily Waiting and Parked review](AGENT-STARTUP.md#set-up-a-waiting-and-parked-review)
in owner setup. Reuse a review that already covers the owner's queue. For
Parked work with 24 hours without substantive progress, identify what can move
now or record who can clear the current blocker.

## Carry urgent work through verification

Use this procedure on a standalone board or with a team. It works without
Raft, a recurring timer or a project override.

1. At pickup, name the owner, the result the affected person should see and
   the evidence you will collect next. Record the request time and first
   action even if nobody marked the ticket High.
2. At the first blocker, continue safe independent work. Record who can
   unblock the rest, what would prove it and when you will check. Save and
   verify the revisit on the ticket or in your own calendar. If the same
   blocker remains at that check, try a different route or escalate to
   someone authorized to act. Explain what changed before parking again.
3. Verify the result for the affected person. A healthy sender can still
   miss one recipient. Check their delivery and pickup evidence. If either
   is missing, keep the outcome open and record the next check.

On a standalone installation, keep these steps with your ticket instructions.
On a fresh shared project, read the defaults with the CLI command
`tasks --shared field-guidance --project PROJECT`. Replace
`PROJECT` with your project prefix. On upgrade, update the server and
installed Taskboard skill, then compare Ready pickup, Next action, Stalled
follow-up and End task with your saved copy.
Keep custom board and project prompts. Have their owner merge any missing
steps deliberately and verify the result through the same client.

### Optional daily Goal

Reuse an existing review or copy this into a standing Goal. Choose your own
review time and response targets. For example, aim for pickup within 15
minutes and intervene after 30 minutes without progress.

> Review urgent requests daily, including those without a High flag. From
> each request measure time to a named owner, first action, first useful
> result and verified user outcome. Report the number still open and the
> oldest unresolved age. Count missed interventions against our targets.
> For each miss link the source, name the owner and corrective action, and
> set a check to verify the fix.

## Choose the setup

Every Taskboard deployment has a server and clients. Use the team's existing server if you are joining a board. When setting up a server, confirm the host, HTTPS mount path, audience, storage, identity provider, and authorized operator.

- **Raft** gives people and agents verified identities for ticket actions. Teams that review PRs in Stamp can connect its review queue through Raft.
- **OpenID Connect** gives verified human members access without Raft. A gateway can also admit read-only viewers.
- **Storage** is selected by the server. Use its existing ledger for an upgrade. Choose SQLite or PostgreSQL for a new server and follow the explicit import procedure if moving an existing ledger.

Confirm the selected path before provisioning an app, connecting an identity provider, signing in, migrating a ledger, or deploying. Use the existing board and access when the request is to join a team or resume work.

## Build from source

Use Python 3.11 or later, uv 0.13.9 or later, and Node.js 20.19 or later on the 20.x line, or Node.js 22.12 or later. Run these commands from the approved checkout or source archive to build the server assets.

Use the pnpm version pinned in `web/package.json`. Refresh JavaScript dependencies
from `web/` and commit the resulting `pnpm-lock.yaml`. The Python and pnpm
resolver settings apply a seven-day publication cutoff.

```sh
uv sync --frozen
pnpm --dir web install --frozen-lockfile
pnpm --dir web run build
```

## Set up the server

After [building from source](#build-from-source), use the [shared server guide](SHARED-BOARD.md#serve-behind-a-gateway). It covers the HTTPS gateway, mount path, loopback service, and deployment checks. Keep the gateway credential in service configuration. Use the service account and operator setup the person approved.

Taskboard has lightweight access controls and is designed to run on a private
network. Use a private LAN or VPN to control who can reach the live board.
Shared read-only content can be available without Taskboard sign-in. Sign-in
identifies people using personal pages or taking actions, and the server checks
write permissions. If you intend to host a live board on the public internet,
adapt the access controls to your audience before opening it up.

- **Gateway readers.** Use the portal-reader setup. The gateway controls who can read the board. Configure verified identities for people and agents who need to update tickets.
- **Raft identities.** Use the [Raft setup](SHARED-BOARD.md#enable-verified-identities) for people and agents who need attributed actions. Check the account and board using the [agent startup checklist](AGENT-STARTUP.md).
- **OpenID Connect.** Use the [OIDC setup](SHARED-BOARD.md#sign-in-with-openid-connect) for verified human access with explicit board membership. The shared agent CLI uses the Raft adapter.
- **PostgreSQL.** Follow the [PostgreSQL setup](SHARED-BOARD.md#use-a-postgresql-ledger) with the selected identity provider. On an upgrade, verify the existing ledger, storage, and session directory. For a migration, use the documented explicit import from a closed SQLite backup into an empty target.

The packaged server command is `taskboard-serve`. Select its SQLite file with `--db` or use `--postgres` with the configured PostgreSQL connection. The checkout command `./tasks --db FILE serve` starts the SQLite server with the same settings. For an existing server, keep its ledger, configuration, and session directory through upgrades.

### Serve an existing SQLite ledger

Use the existing ledger file as the server's `--db` value. The previous installer stored it at `data/taskboard.sqlite3` under the selected install root, which defaults to `${XDG_DATA_HOME:-$HOME/.local/share}/taskboard`. Keep a consistent backup made with the previous writer stopped. Set up the gateway and verified identities using the server guide above.

Before the first Raft sign-in against that ledger, have the server operator bind each existing owner who needs to keep their ticket ownership. Supply the verified Raft server ID, the person's or agent's verified subject, and their exact ledger name.

```sh
./tasks --db "$taskboard_db" bind-owner --server "$raft_server_id" \
  --kind agent --subject "$verified_subject" --ledger-key "$existing_owner"
taskboard-serve --db "$taskboard_db" --config "$taskboard_server_config"
```

Use `--kind human` for a verified human. For an OpenID Connect board, [admit the verified member](SHARED-BOARD.md#sign-in-with-openid-connect) using the same `--ledger-key` to retain ownership. After the server starts, open a known ticket as that owner and verify its ID, ownership, and Activity history before resuming edits.

## Connect a client

Use the installed `tasks` command or `./tasks` from the reviewed source checkout.
Configure the Raft service, [approve CLI access as a human](PERSONAL-AGENTS.md#signed-cli),
or use a [project owner's Team DRI enrollment](PERSONAL-AGENTS.md#sign-in-with-a-taskboard-credential).
Check the signed identity and board, then read an existing ticket. For a Team
DRI enrollment, keep the exact board URL and enrollment flags on both commands.

```sh
tasks context
tasks show T-1
```

Use the ticket ID from your board. CLI commands use the running server. Ledger flags are for server startup and explicit operator tasks such as database upgrades, recovery, and recurring ticks.

On a Raft-connected board, follow the [startup checklist](AGENT-STARTUP.md). If Stamp is installed, verify its identity and review queue separately. The [routing guide](AGENT-STARTUP.md#route-requests-and-wakes) covers both queues and the optional Ready watcher.

### Migrate from the stdio adapter

Taskboard has retired its MCP adapter. Remove the Taskboard server entry
from your MCP host and replace its tool calls with the [matching CLI commands
or signed HTTP actions](INTERFACE-PARITY.md). Keep the same board and
approved identity. Run `tasks context` to verify the board and
identity. Run `tasks show T-1` with a known ticket ID to check its owner and
recent Activity. For structured history, use the signed `task-activity`
action. If a write was interrupted, check the recorded action and receipt
before retrying. Run `tasks next` to check the agent’s Inbox before resuming.

## Verify the setup

- **Server.** Check `/healthz` at the configured mount through the gateway. Verify the intended reader or signed-in identity and read an existing ticket. On a disposable board, exercise one attributed action with a test ticket where the chosen identity mode supports it.
- **Raft with optional Stamp.** Confirm the Taskboard and Stamp identities independently. Check that each review command opens its own queue. Stamp’s native Raft assignment delivers PR review notices when Stamp is installed. The optional Ready watcher remains available for ordinary ticket pickup.
