import assert from 'node:assert/strict'

async function holdResponse(page, path, response, filters = {}) {
  const match = url => url.pathname.endsWith(`/api/v1${path}`)
    && Object.entries(filters).every(([key, value]) => url.searchParams.get(key) === value)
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
  // Summary also loads Outcomes. Keep that section healthy while testing Reports retries.
  if (preview) {
    await page.route(url => url.pathname.endsWith('/api/v1/outcomes'), route =>
      route.fulfill({ json: { items: [], next_cursor: null } }))
    await page.route(url => url.pathname.endsWith('/api/v1/outcomes/days'), route =>
      route.fulfill({ json: { week: [] } }))
  }
  const reports = 'reports?project=T'
  const reportFilter = page.getByRole('radiogroup', { name: 'Assignees' }).getByRole('radio', { name: 'All', exact: true })
  const presence = page.locator('.reports-viewer-count')
  const inboxPanel = page.getByRole('region', { name: 'Inbox items' })
  const inboxControl = inboxPanel.getByRole('radiogroup', { name: 'Inbox presentation' })
    .getByRole('radio', { name: 'Verbose', exact: true })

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
      await reportFilter.focus()
      const before = await reportFilter.boundingBox()
      held.release()
      await page.getByText(text, { exact: false }).waitFor()
      assert.equal(await presence.getAttribute('aria-busy'), 'false')
      await checkStableControl(reportFilter, before)
    } finally {
      await held.clear()
    }
  }

  const needsResponse = { json: { items: [{ id: 1, key: 'request:1', kind: 'request', type: 'question',
    at: '2026-11-30T18:05:00Z', effective_priority: 'high',
    item: { task_id: 1, task_key: 'T-1', sender: 'Avery', reason: 'A delayed report' } }], actionable_count: 1, next_cursor: null } }
  const holdQuestions = response => holdResponse(page, '/notifications/inbox', response, { type: 'question' })
  const reportsRoute = url => url.pathname.endsWith('/api/v1/reports')
  const linksRoute = url => url.pathname.endsWith('/api/v1/projects/T/links')
  const projectLinks = page.getByRole('navigation', { name: 'Project links' })
  const questions = page.getByRole('region', { name: 'Needs you' })
  await page.route(reportsRoute, route => route.fulfill({ json: { items: [], next_cursor: null } }))
  await page.route(linksRoute, route => route.fulfill({
    json: { links: [{ kind: 'github', name: 'Sample', url: 'https://github.com/example/sample' }] },
  }))
  const needsYou = await holdQuestions(needsResponse)
  try {
    const reportLoaded = page.waitForResponse(response => reportsRoute(new URL(response.url())) && response.ok())
    const linksLoaded = page.waitForResponse(response => linksRoute(new URL(response.url())) && response.ok())
    await visit(reports)
    await Promise.all([needsYou.received, reportLoaded, linksLoaded])
    await page.getByText('No active assignees.').waitFor()
    assert.equal(await questions.count(), 0)
    await projectLinks.getByRole('link', { name: 'GitHub Sample' }).waitFor()
    await reportFilter.focus()
    const before = await reportFilter.boundingBox()
    needsYou.release()
    const row = questions.getByRole('link', { name: /A delayed report/ })
    await row.waitFor()
    assert.equal(await row.locator('[data-request-kind="ask"]').count(), 1)
    assert.equal(await row.locator('[data-priority="high"]').count(), 1)
    assert.equal(await row.locator('.needs-you-age time').count(), 1)
    assert.equal(await page.getByText('No active assignees.').count(), 1)
    await checkStableControl(reportFilter, before)
  } finally {
    await needsYou.clear()
    await page.unroute(reportsRoute)
    await page.unroute(linksRoute)
  }

  const noAccess = { status: 403, json: { error: 'Access changed' } }
  const activeSummary = await holdResponse(page, '/reports', noAccess, { view: 'active' })
  const allSummary = await holdResponse(page, '/reports', noAccess, { view: 'all' })
  const needsRoute = url => url.pathname.endsWith('/api/v1/notifications/inbox') && url.searchParams.get('type') === 'question'
  await page.route(needsRoute, route => route.fulfill(needsResponse))
  try {
    const personalRow = page.getByRole('link', { name: /A delayed report/ })
    const denied = page.getByText('Access changed', { exact: false })
    await visit(reports)
    await activeSummary.received
    await personalRow.waitFor()
    activeSummary.release()
    await denied.waitFor()
    await personalRow.waitFor({ state: 'detached' })
    await reportFilter.click()
    await allSummary.received
    await denied.waitFor()
    assert.equal(await personalRow.count(), 0)
    await checkFocusAndOverflow(reportFilter)
    allSummary.release()
    await page.locator('.reports-summary').getByRole('button', { name: 'Retry', exact: true }).waitFor()
    assert.equal(await personalRow.count(), 0)
  } finally {
    await activeSummary.clear()
    await allSummary.clear()
    await page.unroute(needsRoute)
  }

  const inbox = 'inbox?project=T'
  const emptyInbox = { json: { items: [], next_cursor: null } }
  const inboxHistory = url => url.pathname.endsWith('/api/v1/notifications/inbox') && url.searchParams.get('state') === 'history'
  await page.route(inboxHistory, route => route.fulfill(emptyInbox))
  const watched = {
    key: 'watched:10', kind: 'watched', id: 10, type: 'watched', state: 'open', at: '2026-11-30T18:05:00Z',
    item: { id: 10, task_id: 5, task_key: 'T-5', task_title: 'A delayed Inbox update', actor: 'Avery',
      label: 'Activity logged', note: 'Check the follow-up.' },
  }
  const fyi = {
    key: 'request:11', kind: 'request', id: 11, type: 'fyi', state: 'open', at: watched.at,
    item: { id: 11, task_id: 6, task_key: 'T-6', task_title: 'Fictional FYI', sender: 'Avery', reason: 'Read the handoff.' },
  }
  const decision = {
    key: 'decision:12', kind: 'decision', id: 12, type: 'question', state: 'open', at: watched.at,
    item: { id: 7, key: 'T-7', title: 'Fictional decision', actor: 'Avery', note: 'Choose a review window.' },
  }
  const mainText = row => row.evaluate(element => {
    const { color, fontSize } = getComputedStyle(element)
    return { color, fontSize }
  })
  for (const [response, text] of [
    [{ json: { items: [watched, fyi, decision], next_cursor: null } }, 'A delayed Inbox update'],
    [emptyInbox, 'No open Inbox items.'],
    [{ status: 403, json: {} }, 'Unable to load your inbox.'],
    [{ status: 500, json: {} }, 'Unable to load your inbox.'],
  ]) {
    const held = await holdResponse(page, '/notifications/inbox', response, { state: 'active' })
    try {
      await visit(inbox)
      await held.received
      const loading = inboxPanel.locator('p[data-section-loading]').filter({ hasText: /^\s*Loading your inbox…\s*$/ })
      await loading.waitFor()
      await inboxControl.focus()
      const before = await inboxControl.boundingBox()
      held.release()
      await inboxPanel.getByText(text, { exact: false }).waitFor()
      await loading.waitFor({ state: 'detached' })
      await checkStableControl(inboxControl, before)
      if (response.json?.items?.includes(fyi)) {
        const rows = [watched, fyi, decision].map(item => inboxPanel.locator(`[data-inbox-key="${item.key}"]`))
        const compact = await Promise.all(rows.map(row => mainText(row.locator('.compact-work-excerpt'))))
        for (const [index, row] of rows.entries()) {
          const kind = await mainText(row.locator('.request-kind'))
          const sender = await mainText(row.locator('.unified-inbox-sender-name'))
          assert.equal(compact[index].fontSize, kind.fontSize, 'Compact preview size should match its kind label')
          assert.equal(compact[index].fontSize, sender.fontSize, 'Compact preview size should match its sender')
        }
        await inboxControl.click()
        const verbose = await Promise.all(rows.map(row => mainText(row.locator('.unified-inbox-message .prose').first())))
        assert.deepEqual(compact.map(text => text.color), verbose.map(text => text.color),
          'All Compact previews should use the Verbose message foreground')
      }
    } finally {
      await held.clear()
    }

    if (response.status) {
      const retry = await holdResponse(page, '/notifications/inbox', emptyInbox, { state: 'active' })
      const retryButton = inboxPanel.getByRole('button', { name: 'Retry', exact: true })
      const errorMessage = inboxPanel.getByText(/^Unable to load your inbox\./)
      try {
        await retryButton.focus()
        const before = await retryButton.boundingBox()
        const beforeError = await errorMessage.textContent()
        await retryButton.press('Enter')
        await retry.received
        assert.equal(await retryButton.getAttribute('aria-disabled'), 'true')
        assert.equal(await errorMessage.textContent(), beforeError)
        assert.equal(await inboxPanel.locator('[data-section-loading]').count(), 0)
        await checkStableControl(retryButton, before)
        await inboxControl.focus()
        retry.release()
        await inboxPanel.getByText('No open Inbox items.').waitFor()
        assert.equal(await retryButton.count(), 0)
        await checkFocusAndOverflow(inboxControl)
      } finally {
        await retry.clear()
      }
    }
  }

  await page.unroute(inboxHistory)

  const revision = await holdResponse(page, '/revision', { json: { revision: 'delayed-layout-check' } })
  try {
    await visit(inbox)
    await revision.received
    await inboxControl.focus()
    const before = await inboxControl.boundingBox()
    const freshness = page.locator('.board-update-tooltip time')
    revision.release()
    await freshness.waitFor({ state: 'attached' })
    await checkStableControl(inboxControl, before)
  } finally {
    await revision.clear()
  }

  const title = 'Check the goal ' + 'LongUnbrokenReference'.repeat(14)
  const goal = page.getByRole('link', { name: title, exact: true })
  const goalRow = page.locator('.report-goals').getByRole('listitem').filter({ has: goal })
  await page.route(reportsRoute, route => route.fulfill({ json: { items: [{
    owner: 'avery',
    profile: { name: 'Avery', kind: 'agent' },
    goals: [{ kind: 'original', ticket: 'T-4', project: 'T', title, summary: title, state: 'open',
      deadline: '2030-04-01', health_status: 'at_risk' }],
    recent_outcomes: [{ id: 1, action: 'done', task_id: 1, task_key: 'T-1', task_title: 'Check the outcome',
      at: '2026-11-30T18:00:00Z' }],
  }], next_cursor: null } }))
  const emptyNeedsYou = await holdQuestions({ json: { items: [], next_cursor: null } })
  try {
    await visit(reports)
    await emptyNeedsYou.received
    emptyNeedsYou.release()
    const outcome = page.getByRole('link', { name: 'T-1 Check the outcome', exact: true })
    await goal.waitFor()
    const heading = goalRow.getByRole('heading')
    await heading.getByRole('link', { name: 'Open goal ticket T-4', exact: true }).waitFor()
    await page.locator('.reports-needs-you').waitFor({ state: 'detached' })
    const fontSize = locator => locator.evaluate(node => parseFloat(getComputedStyle(node).fontSize))
    const size = await fontSize(goal)
    assert.equal(size, await fontSize(outcome))
    assert.ok(await fontSize(goalRow.locator('time')) < size)
    assert.ok(await fontSize(goalRow.getByText('At risk', { exact: true })) < size)
    await goal.focus()
    const goalLink = new URL(await goal.getAttribute('href'), page.url())
    assert.equal(goalLink.pathname, '/tasks/tickets/T-4')
    assert.deepEqual(Object.fromEntries(goalLink.searchParams), {
      view: 'goal', project: 'T', agent: 'avery', from: 'active',
    })
    const lines = await heading.evaluate(node =>
      node.getBoundingClientRect().height / parseFloat(getComputedStyle(node).lineHeight))
    assert.ok(lines > 1.5 && lines <= 2.1, `Expected a wrapped goal heading, got ${lines} lines`)
    await checkFocusAndOverflow(goal)
  } finally {
    await emptyNeedsYou.clear()
  }

  let revisionValue = 'initial'
  const revisionRoute = url => url.pathname.endsWith('/api/v1/revision')
  await page.route(revisionRoute, route => route.fulfill({ json: { revision: revisionValue } }))
  // Changing the initial revision after the route settles mirrors a later board write.
  for (const status of [403, 500]) {
    const rejected = await holdQuestions({ status, json: {} })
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

    const retry = await holdQuestions({ json: { items: [], next_cursor: null } })
    try {
      const before = await goal.boundingBox()
      revisionValue += '-next'
      await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
      await retry.received
      assert.equal(await goal.count(), 1, 'The shown Reports card must stay mounted during a retry')
      await checkStableControl(goal, before)
      const recovered = page.waitForResponse(response =>
        needsRoute(new URL(response.url())) && response.ok())
      retry.release()
      await recovered
      await page.getByText('Unable to load work that needs you.', { exact: false }).waitFor({ state: 'detached' })
      assert.equal(await questions.count(), 0)
      await checkFocusAndOverflow(goal)
    } finally {
      await retry.clear()
    }
  }
  await page.unroute(revisionRoute)
  await page.unroute(reportsRoute)
}
