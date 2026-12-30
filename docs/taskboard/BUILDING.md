# Building Taskboard

Follow [Contributing](../../CONTRIBUTING.md) for development setup, test commands, and review. Track the intended outcome and the exact revision under review. Keep test records reproducible on a disposable ledger and include desktop and mobile checks when a change affects those interfaces.

Agents changing this repository can use the [Taskboard Development skill](../../skills/taskboard-development/SKILL.md) to trace existing implementation paths and choose the checks for the affected contract.

## Shared service changes

Preserve the CLI and shared API contract. If a change touches the action manifest, check the mounted paths and methods as well as the client behavior. For a provider integration, use a fixture provider with fictional actors and verify login, authorization, and scope before setting up a real registration.

When changing how Activity or release receipts are matched to tickets, run the affected read or sync on a disposable copy in the previous release’s format. Check that existing entries keep their links, a second sync leaves one copy of each entry, and a release receipt appears on its source ticket. Verify that the predecessor can still read the upgraded ledger when rollback uses that ledger.

## Verify a release

Merge the independently reviewed change into protected `main` through Stamp. The Pi timer deploys the tip of `main` after both required GitHub checks pass on that commit. Open **About** from the Taskboard account menu to verify the running commit, build time, and deployment time.

Use the [Pi operator guide](../../tools/release/README.md#run-protected-github-main-deployments-on-pi) for timer setup, rollout verification, and recovery.

## Measure Questions in one browser tab

With a signed recipient fixture and open Questions, load
`inbox?type=question#question-timing` under the board mount in a fresh tab.
Open a Question and use Next or Skip. In the developer console, read the
timings in milliseconds with

```js
performance.getEntriesByType('measure')
  .filter(entry => entry.name.startsWith('Questions: '))
  .map(({ name, duration, detail }) => ({ name, duration, ...detail }))
```

The initial page runs from navigation start to the first frame with an open
Question link. First open, later opens and Next start at click and stop at
the first frame with matching ticket status, answer choices, the current
preview step and either enabled navigation or the end of the pass. Hidden
tabs, interrupted navigation and waits over 30 seconds can leave gaps.
A fresh tab does not imply cold server caches.

The arrays show available Server-Timing app durations from completed Inbox,
request detail and ticket fetches within each interval. Reads can overlap
and include background refreshes. An empty array means no matching duration
was available, including when the browser resource timing buffer is full.
The timer neither submits nor persists samples. Reload without the fragment
to turn it off.
