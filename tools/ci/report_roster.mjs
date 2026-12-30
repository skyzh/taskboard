import assert from 'node:assert/strict'

// Hold the last page so keyboard input arrives before the roster is complete.
export async function checkReportRoster(page, board) {
  const owners = Array.from({ length: 22 }, (_, i) => ({
    owner: 'owner-' + i, projects: ['T'],
    profile: { name: i === 0 ? 'Amy' : i === 21 ? 'Zoe' : 'Member ' + i, kind: i ? 'agent' : 'human' },
  }))
  const lines = owners.map(({ owner, profile }, i) => ({
    key: owner, project: 'T', profile, kind: i ? 'team_dri' : 'human',
    reports_to: i === 1 || i === 21 ? 'owner-0' : null,
  }))
  const reports = url => url.pathname === '/tasks/api/v1/reports'
  const hierarchy = url => url.pathname === '/tasks/api/v1/reporting-lines'
  const respondLines = route => route.fulfill({ json: { items: lines } })
  const rows = page.locator('li.report-owner')
  const ids = () => rows.evaluateAll(items => items.map(item => item.dataset.reportRow))
  const agent = page.locator('.agent-filter > button')
  const sort = page.locator('.report-sort > button')
  const menu = page.locator('.report-order :popover-open')
  const waitCount = count => page.waitForFunction(n => document.querySelectorAll('li.report-owner').length === n, count)
  await page.route(hierarchy, respondLines)
  try {
    for (const scope of ['project=T', 'scope=all']) {
      const cursors = []
      let release
      const pending = new Promise(resolve => { release = resolve })
      const respond = async route => {
        const query = new URL(route.request().url()).searchParams
        const cursor = query.get('before')
        cursors.push(cursor)
        if (cursor) await pending
        await route.fulfill({ json: cursor ? { items: owners.slice(20), next_cursor: null }
          : { items: owners.slice(0, 20), next_cursor: 'more' } })
      }
      await page.route(reports, respond)
      try {
        await page.goto(board + '/reports?' + scope)
        await waitCount(20)
        await page.getByRole('button', { name: 'Load more assignees' }).waitFor()
        assert.deepEqual(cursors, [null])
        if (scope === 'project=T') {
          await agent.press('End')
          await menu.getByRole('status').waitFor()
          assert.equal(await menu.locator('button').count(), 0)
          release()
          await page.waitForFunction(() => document.activeElement.textContent.includes('Zoe') && document.activeElement.matches('button'))
          await page.keyboard.press('Enter')
          await waitCount(1)
          assert.deepEqual(await ids(), ['owner:owner-21'])
          await agent.click()
          await menu.getByRole('button', { name: 'Reports to Amy' }).click()
          await waitCount(3)
          assert.deepEqual(await ids(), ['owner:owner-0', 'owner:owner-1', 'owner:owner-21'])
        } else {
          await agent.click()
          await menu.getByRole('status').waitFor()
          await page.keyboard.press('Escape')
          await sort.press('h')
          await menu.getByRole('status').waitFor()
          release()
          await page.waitForFunction(() => document.activeElement.textContent === 'Human then agent')
          await page.keyboard.press('Enter')
          await page.waitForFunction(() => document.querySelectorAll('li.report-owner')[2]?.dataset.reportRow === 'owner:owner-21')
          const sorted = await ids()
          assert.equal(new Set(sorted).size, 22)
          assert.deepEqual(sorted.slice(0, 3), ['owner:owner-0', 'owner:owner-1', 'owner:owner-21'])
        }
        assert.deepEqual(cursors, [null, 'more'])
      } finally {
        release()
        await page.unroute(reports, respond)
      }
    }
  } finally {
    await page.unroute(hierarchy, respondLines)
  }
}
