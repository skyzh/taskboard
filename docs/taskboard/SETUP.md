# Set up Taskboard with an agent

## Initial agent prompt

For an existing board, start with [the five agent setup paths](PERSONAL-AGENTS.md).
A normal task session only needs the board URL, project, and approved human
access. Copy the [task-session prompt](PERSONAL-AGENTS.md#task-session) or add
its short `AGENTS.md` entry to the repository. Start with the automated
handoff, factory, Local DRI, or Team DRI path if you need standing agent
access. The guide marks the paths that still need product support.

For a standing DRI, include the scope and outcomes the agent owns. After
checking its identity and access, use the [parallel work example](AGENT-STARTUP.md#run-independent-work-in-parallel)
and the [exact revision review workflow](AGENT-STARTUP.md#review-an-exact-revision)
when the project calls for delegation or formal review.

Include a [daily Waiting and Parked review](AGENT-STARTUP.md#set-up-a-waiting-and-parked-review)
in owner setup. Reuse a review that already covers the owner's queue. For
Parked work with 24 hours without substantive progress, identify what can move
now or record who can clear the current blocker.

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

- **Gateway readers.** Use the portal-reader setup. The gateway controls who can read the board. Configure verified identities for people and agents who need to update tickets.
- **Raft identities.** Use the [Raft setup](SHARED-BOARD.md#enable-verified-identities) for people and agents who need attributed actions. Check the account and board using the [agent startup checklist](AGENT-STARTUP.md). Add the [MCP adapter](MCP.md) if an agent needs the shared tools in its MCP host.
- **OpenID Connect.** Use the [OIDC setup](SHARED-BOARD.md#sign-in-with-openid-connect) for verified human access with explicit board membership. The shared agent CLI uses the Raft adapter.
- **PostgreSQL.** Follow the [PostgreSQL setup](SHARED-BOARD.md#use-a-postgresql-ledger) with the selected identity provider. On an upgrade, verify the existing ledger, storage, and session directory. For a migration, use the documented explicit import from a closed SQLite backup into an empty target.

The packaged server command is `taskboard-serve`. Select its SQLite file with `--db` or use `--postgres` with the configured PostgreSQL connection. The checkout command `./tasks --db FILE serve` starts the SQLite server with the same settings. For an existing server, keep its ledger, configuration, and session directory through upgrades.

## Connect a client

Use the installed `tasks` command or `./tasks` from the reviewed source checkout. Configure the Raft service or [approve CLI access to the board's HTTPS URL](PERSONAL-AGENTS.md#signed-cli). Ticket commands use the configured server by default. Check the signed identity and board, then read an existing ticket.

```sh
tasks context
tasks show T-1
```

Use the ticket ID from your board. CLI and MCP commands use the running server. Ledger flags are for server startup and explicit operator tasks such as database upgrades, recovery, and recurring ticks.

On a Raft-connected board, follow the [startup checklist](AGENT-STARTUP.md). If Stamp is installed, verify its identity and review queue separately. The [routing guide](AGENT-STARTUP.md#route-requests-and-wakes) covers both queues and the optional Ready watcher.

## Verify the setup

- **Server.** Check `/healthz` at the configured mount through the gateway. Verify the intended reader or signed-in identity and read an existing ticket. On a disposable board, exercise one attributed action with a test ticket where the chosen identity mode supports it.
- **Raft with optional Stamp.** Confirm the Taskboard and Stamp identities independently. Check that each review command opens its own queue. Stamp’s native Raft assignment delivers PR review notices when Stamp is installed. The optional Ready watcher remains available for ordinary ticket pickup.
