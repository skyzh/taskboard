import assert from 'node:assert/strict'

export async function checkTeamReturn(page, board) {
  await checkRosterBack(page, board)
  const ready = url => url.pathname === '/tasks/api/v1/tasks' && url.searchParams.get('state') === 'ready'
  const closed = url => url.pathname === '/tasks/api/v1/tasks' && url.searchParams.get('state') === 'closed'
  const items = Array.from({ length: 20 }, (_, index) => ({
    id: index + 1, key: `T-${index + 1}`, title: `Example ${index + 1}`, state: 'ready', priority: 'normal',
  }))
  const source = page.locator('[aria-labelledby="ready-title"] a[data-ticket-fragment="#task-10"]')
  const refresh = page.locator('.page-loading-strip')
  const focused = link => link.evaluate(node => node === document.activeElement)
  const settle = () => page.evaluate(() => new Promise(resolve => {
    requestAnimationFrame(() => requestAnimationFrame(() => resolve()))
  }))
  const detail = url => /^\/tasks\/api\/v1\/tasks\/10(?:\/(?:activity|watch))?$/.test(url.pathname)
  const ticket = route => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/activity')) return route.fulfill({ json: { items: [] } })
    if (path.endsWith('/watch')) return route.fulfill({ json: { watching: false } })
    return route.fulfill({ json: { task: items[9], checklist: [], sources: [], workers: [] } })
  }
  const revisions = url => url.pathname === '/tasks/api/v1/revision'
  let revision = 'initial'
  const poll = route => route.fulfill({ json: { revision } })
  let rows = items
  let pending, release, lowerPending, releaseLower
  const lowerRows = items.map(row => ({ ...row, id: row.id + 20, key: `T-${row.id + 20}`, state: 'closed' }))
  const respondLower = async route => {
    await lowerPending
    await route.fulfill({ json: { items: lowerRows } })
  }
  const respond = async route => {
    await pending
    await route.fulfill({ json: { items: rows } })
  }
  await page.route(detail, ticket)
  await page.route(revisions, poll)
  await page.route(ready, respond)
  await page.route(closed, respondLower)
  try {
    for (const [scope, scenario] of [
      ['project=T', 'return'], ['scope=all#ready-title', 'clamp'],
      ['scope=all#ready-title', 'interact'], ['project=T', 'removed'],
    ]) {
      const clamp = scenario === 'clamp'
      rows = clamp ? items.slice(0, 10) : items
      if (clamp) await page.setViewportSize({ width: page.viewportSize().width, height: 1200 })
      const url = `${board}/team-overview?${scope}`
      await page.goto(url)
      await source.waitFor()
      await page.locator('main [data-section-loading]').first().waitFor({ state: 'hidden' })
      await settle()
      await source.evaluate(link => link.scrollIntoView({ block: 'center' }))
      if (clamp) await page.evaluate(() => window.scrollBy(0, 300))
      await source.focus()
      const top = (await source.boundingBox()).y
      await page.keyboard.press('Enter')
      await page.waitForURL('**/tickets/10')
      await page.locator('.record-ticket-title').waitFor()
      pending = new Promise(resolve => { release = resolve })
      if (clamp) lowerPending = new Promise(resolve => { releaseLower = resolve })
      if (scenario === 'removed') rows = items.filter(row => row.id !== 10)
      await page.goBack()
      await page.waitForURL(url)
      const other = page.locator('#in-progress-title')
      await other.waitFor()
      if (scenario === 'interact') await other.focus()
      release()
      await page.locator('[aria-labelledby="ready-title"] a[data-ticket-fragment="#task-9"]').waitFor()
      if (clamp) {
        await page.locator('main [data-section-loading]:not([aria-labelledby="closed-title"] *)').first().waitFor({ state: 'hidden' })
        await settle()
        releaseLower()
      }
      await page.locator('main [data-section-loading]').first().waitFor({ state: 'hidden' })
      await settle()
      if (scenario === 'return' || clamp) {
        assert.ok(await focused(source), 'Back should focus the original ticket')
        assert.ok(Math.abs((await source.boundingBox()).y - top) < 2, 'Back should preserve the row position')
        if (clamp) {
          await page.setViewportSize({ width: page.viewportSize().width, height: 850 })
          continue
        }
        revision = scope
        rows = items.map(row => row.id === 10 ? { ...row, title: 'Updated' } : row)
        await page.clock.fastForward(11_000)
        await source.filter({ hasText: 'Updated' }).waitFor()
        // The intercepted Ready response can beat the other six mounted section reads.
        await refresh.waitFor({ state: 'hidden' })
        assert.ok(await focused(source), 'Revision refresh should keep focus')
        await page.reload()
        await source.waitFor()
        await refresh.waitFor({ state: 'hidden' })
        await settle()
        assert.ok(!await focused(source), 'Reload should not replay Back')
      } else if (scenario === 'interact') {
        assert.ok(await focused(other), 'Late data should not steal focus')
      } else {
        assert.equal(await source.count(), 0)
        assert.equal(await page.locator('a[data-ticket-fragment]:focus').count(), 0)
      }
    }
  } finally {
    release?.()
    releaseLower?.()
    await page.unroute(closed, respondLower)
    await page.unroute(ready, respond)
    await page.unroute(detail, ticket)
    await page.unroute(revisions, poll)
  }
}

async function checkRosterBack(page, board) {
  const reports = url => url.pathname === '/tasks/api/v1/reports'
  const revision = url => url.pathname === '/tasks/api/v1/revision'
  const poll = route => route.fulfill({ json: { revision: 'stable' } })
  const activity = page.locator('li.report-owner a[aria-label^="Last activity"]').first()
  const reads = []
  const roster = route => {
    reads.push(new URL(route.request().url()).search)
    return route.fulfill({ json: { items: [{
      owner: 'owner', projects: ['T'], profile: { kind: 'agent', name: 'Owner' },
      last_activity: { id: 1, at: '2026-01-01T00:00:00Z' },
    }], next_cursor: null } })
  }
  await page.route(revision, poll)
  await page.route(reports, roster)
  try {
    for (const scope of ['project=T', 'scope=all']) {
      await page.goto(board + '/reports?' + scope)
      await activity.waitFor()
      // With one visible project, Reports resolves scope=all to that project.
      const initialQuery = reads.at(-1)
      const departure = page.waitForResponse(response => revision(new URL(response.url())))
      await activity.click()
      await departure
      await page.waitForURL('**/activity/events/1')
      reads.length = 0
      const returning = page.waitForResponse(response => revision(new URL(response.url())))
      await page.goBack()
      await (await returning).finished()
      await activity.waitFor()
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))))
      assert.equal(reads.length, 1, 'Unchanged revision should read the returning roster once')
      assert.equal(reads[0], initialQuery, 'Back should preserve the effective Reports query')
    }
  } finally {
    await page.unroute(reports, roster)
    await page.unroute(revision, poll)
  }
}
