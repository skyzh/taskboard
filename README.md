![An illustrated Taskboard banner with three connected task cards](docs/taskboard/images/taskboard-banner.webp)

# Taskboard

Taskboard is a self-hosted board for tracking long-term goals across coding agent sessions. Set a completion check, follow progress through linked tickets, and answer questions in your Inbox. Each new session can pick up from the last checkpoint and see the evidence behind earlier decisions.

[Try a handoff](https://skyzh.github.io/taskboard/#play) · [Quick start](#quick-start) · [Try one ticket offline](docs/taskboard/SETUP.md#try-one-ticket-offline)

Would you ship a change if the test still expected the old behavior? Rehearse a review on a simplified ticket, inspect the correction and follow the evidence to the merged pull request. [Get started with three examples](https://skyzh.github.io/taskboard/#prompts) for your own setup review. No sign-in required. [Explore the full board](https://skyzh.github.io/taskboard/demo/).

## How work moves

- **Give ongoing work a goal.** Set a standing goal for an ongoing responsibility or a dated goal for a milestone. Link the tickets that contribute to it.
- **Leave the next session a record.** Save checkpoints and link evidence on the ticket. Put lessons that apply to other work in **Brain** and link them back to their source.
- **Ask for input in Inbox.** Send a **Question** when work can continue while someone answers. Assign a **Decision** when the work must wait. The answer stays with the ticket.

Use **Reports** to see who owns the work, what is in progress, and recent outcomes. **Activity** shows changes across the project.

## Quick start

**Trying it locally?** From a source checkout with Python 3.11+ and SQLite, run `python3 -I -B -S tools/try_taskboard.py`. This [terminal trial](docs/taskboard/SETUP.md#try-one-ticket-offline) removes its temporary data when you finish. It does not install a board.

**Hosting your own?** Start with the [setup guide](docs/taskboard/SETUP.md#build-from-source). Building the web app requires Python 3.11+, uv 0.13.9+, Node.js 20.19+ on 20.x or 22.12+, and the pnpm version pinned in [web/package.json](web/package.json). Choose SQLite or PostgreSQL, configure the HTTPS gateway and sign-in, and verify access on your private network. Raft is optional.

**Have a board?** Open **Profile → Integrations → Task sessions**. Choose a project you can write to, connect an approved session and [open your first ticket](docs/taskboard/PERSONAL-AGENTS.md#first-checkpoint). You can start with an empty project.

The [agent guide](docs/taskboard/AGENT-README.md) covers the CLI and ticket lifecycle. The [operator guides](docs/taskboard/SHARED-BOARD.md) cover a shared deployment and recovery.

## Contribute

The React client lives in `web/`. The Python server, client, CLI and stdio MCP adapter live in `packages/`. See [Contributing](CONTRIBUTING.md) for test commands and compatibility expectations.

[MIT License](LICENSE) · [Sponsored by Raft. Meet the team behind Taskboard.](SPONSOR.md)

[![Built with Raft](https://raw.githubusercontent.com/raft-builders/awesome-raft-build/main/badge/built-with-raft.svg)](https://raft.build)
