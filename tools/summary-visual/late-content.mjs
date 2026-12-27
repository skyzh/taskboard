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
  const teamTab = page.getByRole('navigation', { name: 'Reports views' }).getByRole('link', { name: 'Team', exact: true })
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
      await teamTab.focus()
      const before = await teamTab.boundingBox()
      held.release()
      await page.getByText(text, { exact: false }).waitFor()
      assert.equal(await presence.getAttribute('aria-busy'), 'false')
      await checkStableControl(teamTab, before)
    } finally {
      await held.clear()
    }
  }

  const needsResponse = { json: { items: [{ id: 'request:1', kind: 'request', intent: 'ask',
    asked_at: '2026-11-30T18:05:00Z', effective_priority: 'high',
    ticket: 'T-1', requester: 'Avery', detail: 'A delayed report' }], next_cursor: null } }
  const holdQuestions = response => holdResponse(page, '/notifications/needs-you', response)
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
    await page.getByText('No assignees.').waitFor()
    assert.equal(await questions.count(), 0)
    await projectLinks.getByRole('link', { name: 'GitHub Sample' }).waitFor()
    await teamTab.focus()
    const before = await teamTab.boundingBox()
    needsYou.release()
    const row = questions.getByRole('link', { name: /A delayed report/ })
    await row.waitFor()
    assert.equal(await row.locator('[data-request-kind="ask"]').count(), 1)
    assert.equal(await row.locator('[data-priority="high"]').count(), 1)
    assert.equal(await row.locator('.needs-you-age time').count(), 1)
    assert.equal(await page.getByText('No assignees.').count(), 1)
    await checkStableControl(teamTab, before)

    // Leaving Blockers must unmount the personal preview even when both use the same actor and scope.
    await page.getByRole('navigation', { name: 'Reports views' }).getByRole('link', { name: 'Blockers', exact: true }).press('Enter')
    // Let navigation finish focusing the heading before sending Enter to the question.
    await page.locator('.report-blockers h1#reports:focus').waitFor()
    await row.press('Enter')
    await page.waitForURL(url => url.pathname.includes('/tickets/'))
    await questions.waitFor({ state: 'detached' })
  } finally {
    await needsYou.clear()
    await page.unroute(reportsRoute)
    await page.unroute(linksRoute)
  }

  const noAccess = { status: 403, json: { error: 'Access changed' } }
  const teamSummary = await holdResponse(page, '/reports', noAccess, { view: 'all' })
  const watchingSummary = await holdResponse(page, '/reports', noAccess, { view: 'watching' })
  const needsRoute = url => url.pathname.endsWith('/api/v1/notifications/needs-you')
  await page.route(needsRoute, route => route.fulfill(needsResponse))
  try {
    const personalRow = page.getByRole('link', { name: /A delayed report/ })
    const denied = page.getByText('Access changed', { exact: false })
    await visit(reports)
    await teamSummary.received
    await personalRow.waitFor()
    teamSummary.release()
    await denied.waitFor()
    await personalRow.waitFor({ state: 'detached' })
    const watching = page.getByRole('link', { name: 'Watching', exact: true })
    await watching.press('Enter')
    await watchingSummary.received
    await denied.waitFor()
    assert.equal(await personalRow.count(), 0)
    // Tab navigation moves focus to the destination heading after the route settles.
    await page.locator('h1#reports:focus').waitFor()
    await checkFocusAndOverflow(page.getByRole('heading', { name: 'Watching', exact: true }))
    watchingSummary.release()
    await page.locator('.reports-summary').getByRole('button', { name: 'Retry', exact: true }).waitFor()
    assert.equal(await personalRow.count(), 0)
  } finally {
    await teamSummary.clear()
    await watchingSummary.clear()
    await page.unroute(needsRoute)
  }

  // Direct entry has no previous Team denial to carry across the tab change.
  const viewport = page.viewportSize()
  if (viewport.width < 500) await page.setViewportSize({ width: 320, height: 800 })
  const direct = await holdResponse(page, '/reports', noAccess, { view: 'watching' })
  const directFyi = { ...needsResponse.json.items[0], intent: 'fyi', detail: 'A personal update' }
  await page.route(needsRoute, route => route.fulfill({ json: { items: [directFyi], next_cursor: null } }))
  try {
    const personal = page.getByRole('link', { name: /A personal update/ })
    await visit(reports + '&view=watching')
    await direct.received
    await personal.waitFor()
    const heading = page.locator('h1#reports')
    async function checkHeading() {
      await page.waitForTimeout(300)
      await checkFocusAndOverflow(heading)
      const title = await heading.boundingBox()
      const tabs = await page.locator('[data-report-tabs]').boundingBox()
      assert.ok(title.y >= tabs.y + tabs.height, JSON.stringify({ title, tabs }))
    }
    await checkHeading()
    direct.release()
    const retry = page.locator('.reports-summary').getByRole('button', { name: 'Retry', exact: true })
    await retry.waitFor()
    await checkHeading()
    assert.equal(await personal.count(), 0)
    const restored = await holdResponse(page, '/reports', { json: { items: [], next_cursor: null } }, { view: 'watching' })
    try {
      await retry.press('Enter')
      await restored.received
      assert.equal(await personal.count(), 0)
      restored.release()
      await personal.waitFor()
      await page.getByText('Watch a person, DRI, ticket, or goal to see updates here.').waitFor()
      await checkHeading()
    } finally {
      await restored.clear()
    }
  } finally {
    await page.setViewportSize(viewport)
    await direct.clear()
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
    priority: 'high', urgency_level: 5, urgency_scale: 6,
    item: { id: 11, task_id: 6, task_key: 'T-6', task_title: 'Fictional FYI', sender: 'Avery', reason: 'Read the handoff.' },
  }
  const ask = {
    ...fyi, key: 'request:13', id: 13, type: 'question', priority: 'normal', effort: 'S', urgency_level: 3,
    item: { ...fyi.item, id: 13, reason: 'Approve the handoff?', choices: ['Yes', 'Other'] },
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
    [{ json: { items: [watched, fyi, ask, decision,
      { ...ask, id: 14, key: 'request:14', over_capacity: true, item: { ...ask.item, id: 14, reason: 'Extra Ask' } }],
      capacity: { used: 7, limit: 6 }, next_cursor: null } }, 'A delayed Inbox update'],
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
        const meter = inboxPanel.getByRole('meter', { name: 'Ask capacity' })
        assert.equal(await meter.getAttribute('aria-valuetext'), '7 of 6 points used · 1 over')
        const toggle = inboxPanel.locator('.ask-overflow > button')
        const extra = inboxPanel.locator('[data-inbox-key="request:14"]')
        assert.equal(await extra.isVisible(), false)
        await toggle.press('Enter')
        assert.equal(await extra.isVisible(), true)
        assert.match(await toggle.innerText(), /Show less/)
        await toggle.press('Space')
        assert.equal(await extra.isVisible(), false)
        assert.equal(await toggle.evaluate(el => document.activeElement === el), true)
        const summary = inboxPanel.locator('[data-inbox-key="request:11"]')
        const headline = summary.locator('.unified-inbox-title > a')
        assert.match(await headline.innerText(), /Fictional FYI[\s\S]*Read the handoff/)
        assert.equal(await summary.locator('.ask-bars [data-filled]').count(), 5)
        assert.equal(await summary.locator('.compact-work-excerpt, .ask-size, .ask-date').count(), 0)
        const question = inboxPanel.locator('[data-inbox-key="request:13"]')
        for (const selector of ['.request-lines-title', '.request-lines-detail', '.unified-inbox-sender-name']) {
          assert.deepEqual(await mainText(summary.locator(selector)), await mainText(question.locator(selector)))
        }
        const decisionRow = inboxPanel.locator('[data-inbox-key="decision:12"]')
        for (const row of [summary, question, decisionRow]) {
          const title = row.locator('.request-lines-title')
          const detail = row.locator('.request-lines-detail')
          assert.notEqual((await mainText(title)).color, (await mainText(detail)).color)
          for (const line of [title, detail]) {
            assert.equal(await line.evaluate(node => getComputedStyle(node).whiteSpace), 'nowrap')
          }
        }
        const watch = inboxPanel.locator('[data-inbox-key="watched:10"]')
        const compact = await mainText(watch.locator('.compact-work-excerpt'))
        assert.equal(compact.fontSize, (await mainText(watch.locator('.request-kind'))).fontSize)
        assert.equal(compact.fontSize, (await mainText(watch.locator('.unified-inbox-sender-name'))).fontSize)
        await inboxControl.click()
        assert.equal((await mainText(headline)).color, (await mainText(summary.locator('.unified-inbox-message .prose').first())).color)
        assert.equal(compact.color, (await mainText(watch.locator('.unified-inbox-message .prose').first())).color)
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

  // Team shows the goal preview on first load while outcomes stay on their own page.
  const title = 'Check the task ' + 'LongUnbrokenReference'.repeat(14)
  const task = page.locator('.report-task-summary .task-row-heading a').filter({ hasText: title })
  await page.route(reportsRoute, route => route.fulfill({ json: { items: [{
    owner: 'avery', tasks: [{ id: 5, key: 'T-5', title, state: 'in_progress' }],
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
    await task.waitFor()
    await page.locator('.reports-needs-you').waitFor({ state: 'detached' })
    await page.locator('.report-goals').waitFor()
    assert.ok((await page.locator('.report-goals').textContent()).includes(title))
    assert.equal(await page.getByText('Check the outcome').count(), 0)
    await task.focus()
    const taskLink = new URL(await task.getAttribute('href'), page.url())
    assert.equal(taskLink.pathname, '/tasks/tickets/5')
    await checkFocusAndOverflow(task)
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
      await task.focus()
    } finally {
      await rejected.clear()
    }

    const retry = await holdQuestions({ json: { items: [], next_cursor: null } })
    try {
      const before = await task.boundingBox()
      revisionValue += '-next'
      await page.evaluate(() => {
        // Reports checks at most once a minute, including on foreground changes.
        Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' })
        document.dispatchEvent(new Event('visibilitychange'))
        delete document.visibilityState
        const now = Date.now()
        Date.now = () => now + 61_000
        document.dispatchEvent(new Event('visibilitychange'))
      })
      await retry.received
      assert.equal(await task.count(), 1, 'The shown Reports card must stay mounted during a retry')
      await checkStableControl(task, before)
      const recovered = page.waitForResponse(response =>
        needsRoute(new URL(response.url())) && response.ok())
      retry.release()
      await recovered
      await page.getByText('Unable to load work that needs you.', { exact: false }).waitFor({ state: 'detached' })
      assert.equal(await questions.count(), 0)
      await checkFocusAndOverflow(task)
    } finally {
      await retry.clear()
    }
  }
  await page.unroute(revisionRoute)
  await page.unroute(reportsRoute)
}
