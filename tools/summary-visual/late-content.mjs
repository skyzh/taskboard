import assert from 'node:assert/strict'

async function holdResponse(page, path, response) {
  const match = url => url.pathname.endsWith(`/api/v1${path}`)
  const isLeave = request => path === '/reports/presence' && request.postDataJSON()?.leave
  const received = page.waitForRequest(request => match(new URL(request.url())) && !isLeave(request))
  let release
  const gate = new Promise(resolve => { release = resolve })
  async function handler(route) {
    if (isLeave(route.request())) {
      await route.fulfill({ status: 204 })
      return
    }
    await gate
    await route.fulfill(response)
  }
  await page.route(match, handler)
  return {
    received,
    release,
    async clear() {
      release()
      await page.unroute(match, handler)
    },
  }
}

async function checkStableControl(control, before) {
  const after = await control.boundingBox()
  assert.ok(before && after)
  for (const key of ['x', 'y', 'width', 'height']) {
    assert.ok(Math.abs(before[key] - after[key]) <= 0.5, `${key}: ${before[key]} → ${after[key]}`)
  }
  await checkFocusAndOverflow(control)
}

async function checkFocusAndOverflow(control) {
  assert.ok(await control.evaluate(node =>
    document.activeElement === node && document.documentElement.scrollWidth <= window.innerWidth + 1))
}

export async function checkLateContent(page, base, { preview = false } = {}) {
  let sequence = 0
  function visit(fragment) {
    const url = new URL(base)
    url.searchParams.set('late-content-test', ++sequence)
    url.hash = fragment
    return page.goto(url.href)
  }
  if (preview) {
    await page.route(url => url.pathname.endsWith('/api/v1/session'), route => route.fulfill({
      json: { actor: { id: 'sam', kind: 'human', name: 'Sam' }, sign_in_available: true },
    }))
  }
  const reports = 'reports?project=T'
  const hideRequests = page.getByRole('checkbox', { name: 'Hide peer requests' }).first()
  const presence = page.locator('.reports-viewer-count')
  const inboxLink = page.getByRole('link', { name: 'Wake history' })
  const countSlot = page.locator('.notification-view-count')

  for (const [response, text] of [
    [{ json: { count: 12, active_agents: 7 } }, '12 people viewing · 7 agents active'],
    [{ json: { count: 0 } }, '0 people viewing'],
    [{ status: 403, json: {} }, 'Viewer count unavailable'],
    [{ status: 500, json: {} }, 'Viewer count unavailable'],
  ]) {
    const held = await holdResponse(page, '/reports/presence', response)
    try {
      await visit(reports)
      await held.received
      await presence.locator('.read-placeholder').waitFor()
      await hideRequests.focus()
      const before = await hideRequests.boundingBox()
      held.release()
      await page.getByText(text, { exact: false }).waitFor()
      assert.equal(await presence.getAttribute('aria-busy'), 'false')
      await checkStableControl(hideRequests, before)
    } finally {
      await held.clear()
    }
  }

  const needsResponse = { json: { items: [{ id: 'request:1', kind: 'request', intent: 'fyi', ticket: 'T-1',
    title: 'A delayed report' }], next_cursor: null } }
  const reportsRoute = url => url.pathname.endsWith('/api/v1/reports')
  const linksRoute = url => url.pathname.endsWith('/api/v1/projects/T/links')
  const projectLinks = page.getByRole('navigation', { name: 'Project links' })
  await page.route(reportsRoute, route => route.fulfill({ json: { items: [], next_cursor: null } }))
  await page.route(linksRoute, route => route.fulfill({
    json: { links: [{ kind: 'github', name: 'Sample', url: 'https://github.com/example/sample' }] },
  }))
  const needsYou = await holdResponse(page, '/notifications/needs-you', needsResponse)
  try {
    const reportLoaded = page.waitForResponse(response => reportsRoute(new URL(response.url())) && response.ok())
    const linksLoaded = page.waitForResponse(response => linksRoute(new URL(response.url())) && response.ok())
    await visit(reports)
    await Promise.all([needsYou.received, reportLoaded, linksLoaded])
    await page.locator('.reports > .read-placeholder').waitFor()
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
    assert.equal(await page.getByText('No open work to report.').count(), 0)
    assert.equal(await projectLinks.count(), 0, 'Project links must wait with the initial Reports body')
    await hideRequests.focus()
    const before = await hideRequests.boundingBox()
    needsYou.release()
    await page.getByRole('link', { name: /A delayed report/ }).waitFor()
    await page.getByText('No open work to report.').waitFor()
    await projectLinks.getByRole('link', { name: 'GitHub Sample' }).waitFor()
    await checkStableControl(hideRequests, before)
  } finally {
    await needsYou.clear()
    await page.unroute(reportsRoute)
    await page.unroute(linksRoute)
  }

  const inbox = 'notifications?project=T'
  for (const [response, count] of [
    [{ json: { count: 0 } }, 0],
    [{ json: { count: 123 } }, 123],
    [{ json: { count: 1234567890 } }, 1234567890],
    [{ status: 403, json: {} }, null],
    [{ status: 500, json: {} }, null],
  ]) {
    const held = await holdResponse(page, '/notifications/open-count', response)
    try {
      await visit(inbox)
      await held.received
      const placeholder = countSlot.locator('.read-placeholder')
      await placeholder.waitFor()
      await inboxLink.focus()
      const before = await inboxLink.boundingBox()
      held.release()
      await placeholder.waitFor({ state: 'detached' })
      if (count === null) await page.getByRole('link', { name: 'Needs me (count unavailable)' }).waitFor()
      else await page.getByRole('link', { name: `Needs me (${count})`, exact: true }).waitFor()
      await checkStableControl(inboxLink, before)
    } finally {
      await held.clear()
    }
  }

  const revision = await holdResponse(page, '/revision', { json: { revision: 'delayed-layout-check' } })
  try {
    await visit(inbox)
    await revision.received
    await inboxLink.focus()
    const before = await inboxLink.boundingBox()
    const freshness = page.locator('.board-update-tooltip time')
    revision.release()
    await freshness.waitFor({ state: 'attached' })
    await checkStableControl(inboxLink, before)
  } finally {
    await revision.clear()
  }

  const title = 'Check the goal ' + 'LongUnbrokenReference'.repeat(14)
  await page.route(reportsRoute, route => route.fulfill({ json: { items: [{
    owner: 'avery',
    profile: { name: 'Avery', kind: 'agent' },
    goals: [{ kind: 'original', ticket: 'T-4', summary: title, deadline: '2030-04-01', health_status: 'at_risk' }],
    recent_outcomes: [{ id: 1, action: 'done', task_id: 1, task_key: 'T-1', task_title: 'Check the outcome',
      at: '2026-11-30T18:00:00Z' }],
  }], next_cursor: null } }))
  const emptyNeedsYou = await holdResponse(page, '/notifications/needs-you', { json: { items: [], next_cursor: null } })
  try {
    await visit(reports)
    await emptyNeedsYou.received
    emptyNeedsYou.release()
    const goal = page.getByRole('link', { name: `T-4 ${title}`, exact: true })
    const titleText = goal.getByText(title, { exact: true })
    const outcome = page.getByRole('link', { name: 'T-1 Check the outcome', exact: true })
    await titleText.waitFor()
    assert.equal(await page.locator('.reports-needs-you').count(), 0)
    const fontSize = locator => locator.evaluate(node => parseFloat(getComputedStyle(node).fontSize))
    const size = await fontSize(titleText)
    assert.equal(size, await fontSize(outcome))
    assert.ok(await fontSize(page.locator('.report-goals time')) < size)
    assert.ok(await fontSize(page.getByText('At risk', { exact: true })) < size)
    await goal.focus()
    assert.match(await goal.getAttribute('href'), /\bT-4$/)
    const lines = await goal.evaluate(node =>
      node.getBoundingClientRect().height / parseFloat(getComputedStyle(node).lineHeight))
    assert.ok(lines > 1.5 && lines <= 2.1, `Expected a wrapped goal link, got ${lines} lines`)
    await checkFocusAndOverflow(goal)
  } finally {
    await emptyNeedsYou.clear()
  }

  let revisionValue = 'initial'
  const revisionRoute = url => url.pathname.endsWith('/api/v1/revision')
  await page.route(revisionRoute, route => route.fulfill({ json: { revision: revisionValue } }))
  // Changing the initial revision after the route settles mirrors a later board write.
  for (const status of [403, 500]) {
    const rejected = await holdResponse(page, '/notifications/needs-you', { status, json: {} })
    const goal = page.getByRole('link', { name: `T-4 ${title}`, exact: true })
    try {
      const confirmed = page.waitForResponse(response => revisionRoute(new URL(response.url())) && response.ok())
      await visit(reports)
      await Promise.all([rejected.received, confirmed])
      rejected.release()
      await page.getByText('Unable to load work that needs you.', { exact: false }).waitFor()
      await goal.focus()
    } finally {
      await rejected.clear()
    }

    const retry = await holdResponse(page, '/notifications/needs-you', { json: { items: [], next_cursor: null } })
    try {
      const before = await goal.boundingBox()
      revisionValue += '-next'
      await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
      await retry.received
      assert.equal(await goal.count(), 1, 'The shown Reports card must stay mounted during a retry')
      await checkStableControl(goal, before)
      const recovered = page.waitForResponse(response =>
        new URL(response.url()).pathname.endsWith('/api/v1/notifications/needs-you') && response.ok())
      retry.release()
      await recovered
      await page.locator('.reports-needs-you').waitFor({ state: 'detached' })
      await checkFocusAndOverflow(goal)
    } finally {
      await retry.clear()
    }
  }
  await page.unroute(revisionRoute)
  await page.unroute(reportsRoute)
}
