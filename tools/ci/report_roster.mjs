import assert from 'node:assert/strict'

// Hold the second page so keyboard input arrives before the roster is complete.
export async function checkReportRoster(page, board) {
  const owners = Array.from({ length: 45 }, (_, i) => ({
    owner: 'owner-' + i, projects: ['T'],
    profile: { name: i === 0 ? 'Amy' : i === 44 ? 'Zoe' : 'Member ' + i, kind: i ? 'agent' : 'human' },
  }))
  const lines = owners.map(({ owner, profile }, i) => ({
    key: owner, project: 'T', profile, kind: i ? 'team_dri' : 'human',
    reports_to: i === 1 || i === 44 ? 'owner-0' : null,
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
    for (const [scope, overlap] of [['project=T', false], ['project=T', true], ['scope=all', true]]) {
      const cursors = []
      let release, started
      const secondPage = new Promise(resolve => { started = resolve })
      const pending = new Promise(resolve => { release = resolve })
      const respond = async route => {
        const query = new URL(route.request().url()).searchParams
        const cursor = query.get('before')
        cursors.push(cursor)
        if (cursor === '20') {
          started()
          await pending
        }
        const start = Number(cursor)
        await route.fulfill({ json: {
          items: owners.slice(start, start + 20),
          next_cursor: start + 20 < owners.length ? String(start + 20) : null,
        } })
      }
      await page.route(reports, respond)
      try {
        await page.goto(board + '/reports?' + scope)
        await waitCount(20)
        const more = page.getByRole('button', { name: 'Load more assignees' })
        await more.waitFor()
        assert.deepEqual(cursors, [null])
        if (overlap) {
          await more.click()
          await secondPage
        }
        if (scope === 'project=T') {
          await agent.press('End')
          await menu.getByRole('status').waitFor()
          assert.equal(await menu.locator('button').count(), 0)
          release()
          await page.waitForFunction(() => document.activeElement.textContent.includes('Zoe') && document.activeElement.matches('button'))
          await page.keyboard.press('Enter')
          await waitCount(1)
          assert.deepEqual(await ids(), ['owner:owner-44'])
          await agent.click()
          await menu.getByRole('button', { name: 'Reports to Amy' }).click()
          await waitCount(3)
          assert.deepEqual(await ids(), ['owner:owner-0', 'owner:owner-1', 'owner:owner-44'])
        } else {
          await agent.click()
          await menu.getByRole('status').waitFor()
          await page.keyboard.press('Escape')
          await sort.press('h')
          await menu.getByRole('status').waitFor()
          release()
          await page.waitForFunction(() => document.activeElement.textContent === 'Human then agent')
          await page.keyboard.press('Enter')
          await page.waitForFunction(() => document.querySelectorAll('li.report-owner')[2]?.dataset.reportRow === 'owner:owner-44')
          const sorted = await ids()
          assert.equal(new Set(sorted).size, 45)
          assert.deepEqual(sorted.slice(0, 3), ['owner:owner-0', 'owner:owner-1', 'owner:owner-44'])
        }
        assert.deepEqual(cursors, [null, '20', '40'])
      } finally {
        release()
        await page.unroute(reports, respond)
      }
    }

    // A successful continuation can exclude a project from the first page.
    // Hold the restart to check that previously visible rows disappear immediately.
    const cursors = []
    let resume
    const hold = new Promise(resolve => { resume = resolve })
    const narrow = async route => {
      const cursor = new URL(route.request().url()).searchParams.get('before')
      cursors.push(cursor)
      const initial = cursors.length === 1
      if (!initial && cursor == null) await hold
      const start = Number(cursor)
      const visible = initial ? owners : owners.slice(1)
      await route.fulfill({ json: {
        visibility_id: initial ? 'wide' : 'narrow',
        items: visible.slice(start, start + 20), next_cursor: String(start + 20),
      } })
    }
    await page.route(reports, narrow)
    try {
      await page.goto(board + '/reports?scope=all')
      await waitCount(20)
      assert.ok((await ids()).includes('owner:owner-0'))
      await page.getByRole('button', { name: 'Load more assignees' }).click()
      await waitCount(0)
      resume()
      await waitCount(40)
      assert.deepEqual(cursors, [null, '20', null, '20'])
      assert.deepEqual(await ids(), owners.slice(1, 41).map(item => 'owner:' + item.owner))
    } finally {
      resume()
      await page.unroute(reports, narrow)
    }
  } finally {
    await page.unroute(hierarchy, respondLines)
  }
}
