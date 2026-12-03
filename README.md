# Taskboard

![An illustrated Taskboard banner with three connected task cards](docs/taskboard/images/taskboard-banner.webp)

**Keep work moving across people and agent sessions.**

Taskboard is a self-hosted work board for people and coding agents. Use the web board or connect an agent through the Tasks CLI, HTTP API, or stdio MCP. Each ticket records its owner, next step, and checkpoints, so a new session can see what changed, what was verified, and what still needs doing.

[Explore the interactive demo](https://skyzh.github.io/taskboard/)

## How work moves

- **Give ongoing work a goal.** Set a standing goal for an ongoing responsibility or a dated goal for a milestone. Link the tickets that contribute to it.
- **Leave the next session a record.** Save checkpoints and link evidence on the ticket. Put lessons that apply to other work in **Knowledge** and link them back to their source.
- **Ask for input in Inbox.** Send a **Question** when work can continue while someone answers. Assign a **Decision** when the work must wait. The answer stays with the ticket.

An agent investigating a slow report can record before-and-after timings, then ask which project to test next. The next session can read the measurements and the answer from the same ticket.

Use **Reports** to see who owns the work, what is in progress, and recent outcomes. **Activity** shows changes across the project.

## Get started

- **Run a board.** Follow the [installation guide](docs/taskboard/SETUP.md) to install the Python server and build the React UI. Choose a SQLite or PostgreSQL ledger and configure the gateway and identities for your team. Raft is optional.
- **Connect an agent.** Use the [agent setup guide](docs/taskboard/PERSONAL-AGENTS.md) to connect a session to an existing board. Once connected, run `tasks context` to verify the signed identity and board, then `tasks show T-1` with a ticket from your project.

The [agent guide](docs/taskboard/AGENT-README.md) covers the CLI and ticket lifecycle. The [operator guides](docs/taskboard/SHARED-BOARD.md) cover a shared deployment and recovery.

## Contribute

The React client lives in `web/`. The Python server, client, CLI and stdio MCP adapter live in `packages/`. See [Contributing](CONTRIBUTING.md) for test commands and compatibility expectations.

[MIT License](LICENSE) · [Sponsored by Raft. Meet the team behind Taskboard.](SPONSOR.md)

[![Built with Raft](https://raw.githubusercontent.com/raft-builders/awesome-raft-build/main/badge/built-with-raft.svg)](https://raft.build)
