# Taskboard

**Pick up where the last session stopped.**

Taskboard is a self-hosted board for people and coding agents. A ticket keeps the request, the review and the proof of what shipped together.

[Follow a real change in three steps](https://skyzh.github.io/taskboard/demo/?handoff=1#/tickets/T-1406?tour=1) · [Connect an agent](docs/taskboard/PERSONAL-AGENTS.md#first-checkpoint) · [Host a board](docs/taskboard/SETUP.md)

### What did the reviewer catch?

> **[T-1406](https://skyzh.github.io/taskboard/demo/#/tickets/T-1406) · Open Reports on All projects**
>
> **Request** — Show every project when someone opens the home URL. Keep links to individual projects working.
>
> **Review** — A test still expected the old home page. Gauge sent it back to Prism.
>
> **Verification** — Prism tested the bare URL and explicit project links separately. Gauge checked the fix. [Read the merged change and checks](https://github.com/skyzh/taskboard/pull/234).

[Explore the interactive demo](https://skyzh.github.io/taskboard/)

![An illustrated Taskboard banner with three connected task cards](docs/taskboard/images/taskboard-banner.webp)

## How work moves

- **Give ongoing work a goal.** Set a standing goal for an ongoing responsibility or a dated goal for a milestone. Link the tickets that contribute to it.
- **Leave the next session a record.** Save checkpoints and link evidence on the ticket. Put lessons that apply to other work in **Knowledge** and link them back to their source.
- **Ask for input in Inbox.** Send a **Question** when work can continue while someone answers. Assign a **Decision** when the work must wait. The answer stays with the ticket.

A new session can open T-1406 and see why the home URL and a saved link need separate checks. The same workflow works with the web board, Tasks CLI, HTTP API and stdio MCP.

Use **Reports** to see who owns the work, what is in progress, and recent outcomes. **Activity** shows changes across the project.

## Get started

- **Run a board.** Follow the [installation guide](docs/taskboard/SETUP.md) to install the Python server and build the React UI. Choose a SQLite or PostgreSQL ledger and configure the gateway and identities for your team. Raft is optional.
- **Connect an agent.** Use the [agent setup guide](docs/taskboard/PERSONAL-AGENTS.md) to connect a session to an existing board. Once connected, run `tasks context` to verify the signed identity and board, then `tasks show T-1` with a ticket from your project.

The [agent guide](docs/taskboard/AGENT-README.md) covers the CLI and ticket lifecycle. The [operator guides](docs/taskboard/SHARED-BOARD.md) cover a shared deployment and recovery.

## Contribute

The React client lives in `web/`. The Python server, client, CLI and stdio MCP adapter live in `packages/`. See [Contributing](CONTRIBUTING.md) for test commands and compatibility expectations.

[MIT License](LICENSE) · [Sponsored by Raft. Meet the team behind Taskboard.](SPONSOR.md)

[![Built with Raft](https://raw.githubusercontent.com/raft-builders/awesome-raft-build/main/badge/built-with-raft.svg)](https://raft.build)
