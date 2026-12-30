import assert from 'node:assert/strict'

export async function checkTeamReturn(page, board) {
  const ready = url => url.pathname === '/tasks/api/v1/tasks' && url.searchParams.get('state') === 'ready'
  const items = Array.from({ length: 20 }, (_, index) => ({
    id: index + 1, key: `T-${index + 1}`, title: `Example ${index + 1}`, state: 'ready', priority: 'normal',
  }))
  const source = page.locator('[aria-labelledby="ready-title"] a[data-ticket-fragment="#task-10"]')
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
  let pending, release
  const respond = async route => {
    await pending
    await route.fulfill({ json: { items: rows } })
  }
  await page.route(detail, ticket)
  await page.route(revisions, poll)
  await page.route(ready, respond)
  try {
    for (const [scope, scenario] of [
      ['project=T', 'return'], ['scope=all#ready-title', 'return'],
      ['scope=all#ready-title', 'interact'], ['project=T', 'removed'],
    ]) {
      rows = items
      const url = `${board}/team-overview?${scope}`
      await page.goto(url)
      await source.waitFor()
      await page.locator('main [data-section-loading]').first().waitFor({ state: 'hidden' })
      await settle()
      await source.evaluate(link => link.scrollIntoView({ block: 'center' }))
      await source.focus()
      const top = (await source.boundingBox()).y
      await page.keyboard.press('Enter')
      await page.waitForURL('**/tickets/10')
      await page.locator('.record-ticket-title').waitFor()
      pending = new Promise(resolve => { release = resolve })
      if (scenario === 'removed') rows = items.filter(row => row.id !== 10)
      await page.goBack()
      await page.waitForURL(url)
      const other = page.locator('#in-progress-title')
      await other.waitFor()
      if (scenario === 'interact') await other.focus()
      release()
      await page.locator('[aria-labelledby="ready-title"] a[data-ticket-fragment="#task-11"]').waitFor()
      await page.locator('main [data-section-loading]').first().waitFor({ state: 'hidden' })
      await settle()
      if (scenario === 'return') {
        assert.ok(await focused(source), 'Back should focus the original ticket')
        assert.ok(Math.abs((await source.boundingBox()).y - top) < 2, 'Back should preserve the row position')
        revision = scope
        rows = items.map(row => row.id === 10 ? { ...row, title: 'Updated' } : row)
        await page.clock.fastForward(11_000)
        await source.filter({ hasText: 'Updated' }).waitFor()
        assert.ok(await focused(source), 'Revision refresh should keep focus')
        await page.reload()
        await source.waitFor()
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
    await page.unroute(ready, respond)
    await page.unroute(detail, ticket)
    await page.unroute(revisions, poll)
  }
}
