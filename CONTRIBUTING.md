# Contributing to Taskboard

Use Python 3.11 or later, uv 0.13.9 or later, and Node.js 20.19+ on the 20.x line or 22.12+ on newer supported lines. Follow [Build from source](docs/taskboard/SETUP.md#build-from-source) to build the web app, then use the disposable server and client fixtures below to test changes. The [server setup guide](docs/taskboard/SHARED-BOARD.md) describes the optional Raft adapter and its environment settings.

For agent-assisted changes to this repository, start with the [Taskboard Development skill](skills/taskboard-development/SKILL.md).

## Propose a change

Open an issue that explains how to reproduce the problem and what outcome you expect. Use fictional task records and example domains in reports and tests. Public screenshots can use independently verified public project facts. Keep credentials, ledger files, private URLs, and session files in your own environment.

Keep each pull request focused. For Taskboard-tracked work, start its title with the ticket ID, for example `[T-123] Keep the selected project on reload`. In the pull request description, explain the change and list the checks you ran and their outcomes. For interface changes, include a reproducible local browser check at the affected viewport and use keyboard navigation to verify changes to controls or focus. Use a commit subject that describes the behavior change.

Add a **Product feedback checked** entry to each Taskboard PR description. Read the current feedback named in the project's review guidance and the prior findings for the surfaces you changed. Name the surfaces, link applicable feedback tickets, and give the result and evidence for this revision. For a visual change, check the affected behavior at desktop and phone widths and record both widths. When no visual feedback applies, name the surfaces you checked and say why. Keep access-restricted evidence on the board and summarize the public result in the PR.

For changes that affect downstream workflows, review the [downstream actions in the development log](docs/taskboard/DEVELOPMENT_LOG.md#downstream-actions).

- [ ] The newest-first entry names the PR or roughly six-hour release group, the affected users or agents, what they need to do, and when it takes effect.
- [ ] The entry links the updated steps and explains how to verify changes to saved settings, schedules, skills, or API clients.
- [ ] Project T applies the same migration on the checked release. Link the signed readback or record the exact release dependency on the source ticket.

For changes to loading or refresh feedback, record the result of each applicable check in the review evidence.

- [ ] When a component has no content to show, such as on first load or after switching to an uncached Stats period, show the loading icon and text in the content area.
- [ ] With content visible, hold a refresh open. Only the fixed global indicator shows loading. Compare content, headings, controls, keyboard focus, and scroll position before, during, and after the refresh. Repeat for background refresh, manual refresh, pagination, and Retry where available, and check at phone and desktop widths.
- [ ] For shared loading changes, run these checks on each affected component, including Reports, Request log, Queue, Inbox, ticket detail, Activities search, Knowledge, Stats, and Settings.

### Critique the rendered interface

Before opening **every frontend PR**, run headless Playwright against the candidate build. Use representative fictional records and exercise the affected interactions at phone and desktop widths. Capture the initial view and the states reached, including applicable keyboard and refresh cases.

Open the images side by side with the approved design or, if none exists, the previous UI. What stands out first? Can a reader follow the work and find the next action? Look for missing relationships, repeated labels, clipping and misplaced focus. For example, step through a handoff with two owners and one with a single known stage. Check that the sequence is clear, each owner appears once per stage and no unsupported step appears. Passing assertions alone cannot answer these questions.

Use the [PR template](.github/pull_request_template.md) to record the revision, route, fixture, browser, widths, states, comparison and findings. Fix discrepancies and repeat the inspection with fresh captures after changes. If the result matches, say what you verified. For changes with no intended visual effect, exercise the affected surfaces and explain what stayed the same.

Share the exact build's phone and desktop evidence with reviewers before approval. Link the preview from the work ticket. Keep restricted captures on the authorized board and use only public-safe evidence in the PR or a public thread.

For Summary status and dependency styles, use the [Summary visual workflow](.github/workflows/summary-visual.yml). Pull requests that touch the affected files run desktop Chromium and headless WebKit at both phone widths. The check covers the waiting and in-progress rows, a wrapped title, and the compact status marker. For changes that affect native Safari layout or behavior, run **Summary visual checks** from Actions on the pull request branch. That uses the iPhone simulator. Include measured gaps and screenshots from the applicable runs in the review evidence.

For work within one owner's area, have an uninvolved subagent review the exact pull request head and base. Record its findings on the ticket and have the author submit the credited evidence when Stamp policy allows. If the work needs another owner's expertise or formal approval, or an uninvolved subagent is unavailable, ask an eligible reviewer to review and submit their own verdict. Follow the [review guide](docs/taskboard/AGENT-STARTUP.md#review-an-exact-revision) for the evidence format. Squash through Stamp after the exact revision has formal approval and both required checks pass against current `main`.

## Run the checks

The workspace and standalone MCP script resolve Python distributions after
seven days of publication. Use `uv lock` and `uv lock --script tasks_mcp.py`
to refresh their respective locks. Package build requirements are pinned in
the component manifests, and the MCP wheel smoke installs dependencies with
hashes exported from the script lock.

GitHub’s classic branch protection for `main` requires a pull request and both of the following checks against up-to-date `main`. Before merging, reviewers verify that both jobs in the [Taskboard CI workflow](.github/workflows/ci.yml) passed for the reviewed pull request.

- **Portable checks** builds the app, checks Python, JavaScript and HTML, and runs the Python, Node.js, disposable mount, and synthetic client compatibility tests. The workflow also runs the required OpenID Connect fixture tests with locked dependencies and fails if any are skipped.
- **SQLite and PostgreSQL preference replay** runs shared backend tests on a disposable PostgreSQL 16 service with the locked driver. The job also replays database upgrades, imports, mounted clients and server recovery. Both required jobs report test counts in their summaries.

To reproduce the core checks, install dependencies from the lockfiles and build the web assets before running the service tests. The workflow records the exact tool versions.

```sh
uv sync --locked --extra websocket --group lint
pnpm --dir web install --frozen-lockfile
pnpm --dir web run build
uv run --no-sync ruff check .
pnpm --dir web run lint
uv run --no-sync python -B -W error::ResourceWarning tools/test_python.py
(cd web && node --test)
uv run --no-sync python -B -m unittest discover -s tools/release/checks -p test_release_smoke.py
test -f tools/release/test_release_compatibility.py
uv run --no-sync python -B -m unittest discover -s tools/release -p test_release_compatibility.py
```

Run the shared backend cases on a disposable PostgreSQL instance with the locked
PostgreSQL, OIDC, WebSocket and Web Push extras. Point the test DSN to a
loopback database whose user can create and drop fixture schemas.

```sh
uv sync --locked --extra postgres --extra oidc --extra websocket --extra webpush
uv run --no-sync python -B -W error::ResourceWarning tools/test_python.py --backend postgres --matrix-summary matrix.md
```

The suite reads the disposable DSN from `TASKBOARD_TEST_POSTGRES_DSN`.
Shared fixtures create a unique schema per test. Keep local-ledger, backend-specific
and mounted compatibility checks in their existing suites. Name specific engine
exclusions where shared fixtures exercise both engines. The summary lists those
exclusions and cases outside the shared matrix.

Some release tests require separately pinned artifacts. The test output names any missing fixture. Use synthetic inputs for contributor runs. The [operator guide](tools/release/README.md) covers the exact artifacts and receipts used for deployment.

For a local service benchmark, run `uv run --frozen python -B tools/bench_tasks_service.py`. It uses a disposable ledger and loopback HTTP.

## Package layout

`packages/client` owns the shared Raft connection and request handling. `packages/cli` and `packages/mcp` depend on that client. `packages/server` owns the API, ledger storage, and React assets built from `web`. Package unit tests live in `packages/<component>/tests`. End-to-end fixtures live in `tests/integration`.

Build the web app, then run `uv run --no-sync python -B tools/build_packages.py --out-dir /path/to/wheels`. Run `uv run --no-sync python -B tools/check_package_installs.py` to build and verify the wheels in clean environments. Install the CLI with the client wheel. The MCP wheel needs the client wheel and its MCP SDK. Install the server wheel on the serving host. It includes the React assets and exposes `taskboard-serve --db /path/to/taskboard.sqlite3`. The checkout commands `./tasks` and `uv run --locked --script tasks_mcp.py` still use the source tree.

## Preserve compatibility

Keep existing CLI commands, shared actions, request defaults, and ledger meanings stable. Prefer optional fields and discover new shared actions through the action manifest. An older client that omits queue scope still sees project `T`. A project-aware CLI uses its cross-project default and can select `--project T` explicitly.

When changing shared behavior, cover the affected old-client contract with synthetic data. Check existing client operations against the candidate server. Check that the new client can use common operations on the preceding server and explains unavailable new actions. When frontend responses change, exercise the previous packaged web client against the new server. Test SQLite upgrade and predecessor readback separately on a disposable database.

Changes to the repository are offered under the [MIT License](LICENSE). Third-party dependencies retain their own license terms. The lockfiles identify the dependency versions.
