---
name: taskboard-development
description: Implement, test, or review changes to the Taskboard source repository. Use for Taskboard's shared service, web UI, CLI, ledger migrations, and repository release checks.
---

# Taskboard Development

Work in the Taskboard checkout. Before setting scope or making a product decision, read the board’s Product decisions and check the original direction and subsequent corrections for the affected surface. Record the applicable decision on the ticket. Resolve conflicts before implementation. Repeat this check independently when reviewing the candidate. Read [Contributing](../../CONTRIBUTING.md) for setup, the required checks, and the pull request checklist. Use [Building Taskboard](../../docs/taskboard/BUILDING.md) for shared service changes and release verification.

For an explicit plan-only request, deliver the design and verification plan without changing code. For an implementation request, reproduce the issue, fix it, and verify the result. Delegate independent fixture or compatibility work in parallel when available. Follow CI and review through the authorized merge, then verify any requested release with its operator.

## Reuse the existing workflow

Trace the closest existing action from its source record through the service and each affected client. Reuse or extend the existing path when it meets the ticket's requirements. If a separate path is needed, record the concrete requirement the existing path cannot meet.

For example, when a new source needs a recheck, check whether it can supply its own due time and signed source link to the existing scheduling, Inbox selection, delivery, acknowledgment, and deferral code. Verify that the original workflow still works.

## Verify the affected contract

- For shared actions, check the mounted action manifest and exercise the affected HTTP and CLI entry points on a disposable ledger. Check the previous client or server where compatibility changes.
- For ledger changes, use the existing SQLite and PostgreSQL fixtures. Follow the [database migration guide](../../docs/taskboard/operators/DATABASE-MIGRATIONS.md) when upgrading or rolling back a ledger is part of the change.
- Read current product feedback and run phone and desktop Playwright checks before every frontend PR, including applicable keyboard and refresh cases. Record affected components, routes, states and results in the [PR template](../../.github/pull_request_template.md). Inspect screenshots before approval for reported visual bugs and risky navigation changes. Batch routine image review once daily across changed components and reuse verified evidence. Follow the [visual review schedule](../../CONTRIBUTING.md#critique-the-rendered-interface).
- For downstream behavior changes, add the affected users' next step and verification to the [development log](../../docs/taskboard/DEVELOPMENT_LOG.md#downstream-actions). Keep exact review, CI, and checked rollout evidence on the work ticket and pull request.
