# Extend Reports in a downstream fork

To add a team convention to Reports, keep a small patch in your fork. For
example, a release team can remind readers how to follow up on a blocker.
The example below adds a sentence to **Reports → Blockers** when the
selected scope has blocked tickets. It works on both a single project and
All projects. It uses the existing response and makes no extra requests.

## Apply the example

In a clean branch at the repository root, save the following diff as
`/tmp/reports.patch`. Run `git apply --check /tmp/reports.patch`, then
`git apply /tmp/reports.patch`. The second change adds an assertion to
the populated, signed-out reader test.

```diff
--- a/web/src/Blockers.jsx
+++ b/web/src/Blockers.jsx
@@ -126,6 +126,7 @@
     {opened && <ResourceStatus resource={lines} label="reporting lines" />}
     {groups?.length === 0 && <p role="status">No blocked tickets in this view.</p>}
     {groups?.length > 0 && <>
+      <p>Before release, confirm the next step with each blocker owner.</p>
       <div className="blocker-controls">
         <strong>Wait time · {owners.length > 0 && matches.size + ' of '}{impact.prerequisites.size} blocked</strong>
         <div className="blocker-selectors">
--- a/web/src/layout.test.mjs
+++ b/web/src/layout.test.mjs
@@ -97,6 +97,7 @@
       return {}
     } })
     assert.match(markup, /<span>Blockers<\/span>/)
+    assert.match(markup, /Before release, confirm the next step with each blocker owner/)
     assert.match(markup, /Approve export/)
     assert.match(markup, /Next .*src="\/actor.png".*Sam.*Publish report.*src="\/owner.png".*Sam/)
     assert.match(markup, /blocker-selectors.*People and agents.*Sort by/)
```

## Preserve visibility

Anyone who downloads the browser bundle can read its strings. Use public
copy only. For live data, use the selected project's existing resource and
keep the loading, error and empty states. If you need additional fields,
enforce access on the server for both individual and combined project
reads. Keep personal data scoped to its viewer. Send edits through an
authorized API action and test that a reader cannot perform the write.

## Verify and upgrade

Use the tool versions in [Contributing](../../CONTRIBUTING.md#run-the-checks).
From the repository root, run the focused test and check the production build.

```sh
pnpm --dir web install --frozen-lockfile
(cd web && node --test --test-name-pattern='public readers can reach populated Blockers' src/layout.test.mjs)
pnpm --dir web run build
pnpm --dir web run lint
```

Serve the rebuilt assets on a disposable shared board. Use a public project
with a blocked ticket and a restricted project. Check the following at
phone and desktop widths, then reload each link.

- Open `#reports?project=T&view=blockers` (replace `T` with your prefix)
  as a signed-out reader and a signed-in writer. Both should see the
  sentence once above the controls. Reach the owner and sort controls by
  keyboard.
- Open `#reports-all?view=blockers`. Confirm each viewer sees only the
  tickets they can read. Try the restricted link directly as a reader
  without access and check the response for leaked titles or counts.
- Select a project with no blocked tickets. The empty state should appear
  without the sentence.

Commit the view and test together. When upgrading, replay that commit
onto the new upstream release in a test branch. If the component moved,
locate the current Blockers data and visibility checks before reapplying
the change. Repeat the checks above and your [release checks](BUILDING.md#verify-a-release)
before deploying. This patch needs no layout conversion or database edits.
