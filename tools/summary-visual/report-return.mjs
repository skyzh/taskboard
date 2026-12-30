import assert from 'node:assert/strict'

export async function checkReportReturn(page, base) {
  const reports = url => url.pathname === '/tasks/api/v1/reports'
  const items = Array.from({ length: 40 }, (_, i) => ({
    owner: 'Agent' + (i + 1),
    last_activity: { id: i + 1, at: '2026-12-01T12:00:00Z' },
    tasks: [{ id: i + 1, key: 'T-' + (i + 1), state: 'in_progress', title: 'Example ' + (i + 1) }],
  }))
  let returning, releaseLines
  const lines = url => url.pathname === '/tasks/api/v1/reporting-lines'
  const delayed = new Promise(resolve => { releaseLines = resolve })
  const hierarchy = async route => {
    if (returning === 'sorted') await delayed
    await route.fulfill({ json: { items: [{ project: 'T', key: 'Agent40', reports_to: 'Agent1' }] } })
  }
  const respond = route => {
    if (returning === 'empty') return route.fulfill({ json: { items: [] } })
    if (returning === 'denied') return route.fulfill({ status: 403, json: { message: 'Unavailable' } })
    const second = new URL(route.request().url()).searchParams.get('before') === '20'
    const rows = returning === 'removed' ? items.slice(0, -1) : items
    return route.fulfill({ json: second ? { items: rows.slice(20), next_cursor: null } : { items: rows.slice(0, 20), next_cursor: '20' } })
  }
  const detail = url => /^\/tasks\/api\/v1\/(activity\/40|tasks\/40(\/(activity|watch))?)$/.test(url.pathname)
  const respondDetail = route => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/activity')) return route.fulfill({ json: { items: [] } })
    if (path.endsWith('/watch')) return route.fulfill({ json: { watching: false } })
    const entry = items[39]
    const task = entry.tasks[0]
    if (path.endsWith('/tasks/40')) return route.fulfill({ json: { task, checklist: [], sources: [], workers: [] } })
    return route.fulfill({ json: { ...entry.last_activity, task_id: task.id, task_key: task.key, task_title: task.title,
      actor: entry.owner, action: 'start', label: 'Started', note: '', headline: '' } })
  }
  await page.route(lines, hierarchy)
  await page.route(detail, respondDetail)
  await page.route(reports, respond)
  try {
    await page.route(url => url.pathname.endsWith('/api/v1/session'), route =>
      route.fulfill({ json: { actor: { kind: 'human', id: 'sam', name: 'Sam' } } }))
    await page.route(url => url.pathname.endsWith('/notifications/needs-you'), route =>
      route.fulfill({ json: { items: [], next_cursor: null } }))
    const row = page.locator('[data-report-row="owner:Agent40"]')
    const sort = page.locator('.report-sort > button')
    const more = page.getByRole('button', { name: 'Load more assignees' })
    for (const scenario of ['activity', 'ticket', 'sorted', 'filtered', 'removed', 'empty', 'denied']) {
      returning = null
      await page.goto(base + '?scenario=' + scenario + '#reports?project=T&view=all')
      await more.waitFor()
      assert.equal(await page.locator('.report-owner').count(), 20)
      await more.press('Enter')
      await row.waitFor()
      assert.equal(await page.locator('.report-owner').count(), 40)
      if (scenario === 'sorted') {
        await sort.click()
        await page.getByRole('button', { name: 'Human then agent', exact: true }).click()
      }
      if (scenario === 'filtered') {
        await page.locator('.agent-filter > button').click()
        await page.getByRole('button', { name: 'Agent40', exact: true }).click()
      }
      const url = page.url()
      const source = row.locator(scenario === 'ticket' ? 'a[data-ticket-fragment]' : 'a[aria-label^="Last activity,"]')
      await source.press('Enter')
      await page.locator(scenario === 'ticket' ? '.record-ticket-title' : '#event-40-log').waitFor()
      returning = scenario
      await page.goBack()
      await page.waitForURL(url)
      if (scenario === 'sorted') {
        // The reporting line moves Agent40 from the last row to the second.
        await row.waitFor()
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))))
        assert.equal(await source.evaluate(node => document.activeElement === node), false)
        releaseLines()
        await page.locator('.report-owner').nth(1).and(row).waitFor()
      }
      const fallback = {
        removed: sort,
        empty: page.locator('.reports-summary [role="status"][tabindex]'),
        denied: page.locator('.reports-summary [role="status"] button'),
      }[scenario]
      const target = fallback || source
      await target.and(page.locator(':focus')).waitFor()
      const box = await target.boundingBox()
      assert.ok(box.y >= 0 && box.y + box.height <= page.viewportSize().height)
      if (scenario === 'sorted') assert.equal(await sort.innerText(), 'Human then agent')
      if (scenario === 'filtered') assert.equal(await page.locator('.report-owner').count(), 1)
      if (fallback) assert.equal(await row.count(), 0)
    }
  } finally {
    releaseLines()
    await page.unroute(lines, hierarchy)
    await page.unroute(reports, respond)
    await page.unroute(detail, respondDetail)
  }
}
