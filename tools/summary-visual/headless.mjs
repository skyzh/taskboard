import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
import { checkGoalAlignment } from './goal-alignment.mjs'
import { checkLateContent } from './late-content.mjs'
import { checkReportReturn } from './report-return.mjs'
import { checkReadSlot } from './read-slot.mjs'

const [module, url, evidence, ...layouts] = process.argv.slice(2)
const { chromium, devices, webkit } = await import(pathToFileURL(module).href)
const phone = devices['iPhone 16 Pro']
const viewports = {
  desktop: { viewport: { width: 1280, height: 850 } },
  compact: phone,
  wide: { ...phone, viewport: { ...phone.viewport, width: 768 } },
}

async function checkReportScroll(page) {
  const positions = await page.locator('.report-navigation').evaluate(async row => {
    const settle = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
    window.scrollTo(0, 0)
    await settle()
    const header = document.querySelector('.app-header')
    const boundary = row.getBoundingClientRect().top - header.getBoundingClientRect().bottom
    window.scrollTo(0, Math.floor(boundary) - 5)
    await settle()
    const sample = () => ({
      y: window.scrollY,
      pinned: row.hasAttribute('data-pinned'),
      content: row.nextElementSibling.getBoundingClientRect().top + window.scrollY,
    })
    const steps = [sample()]
    for (const direction of [1, -1]) {
      for (let step = 0; step < 10; step++) {
        window.scrollBy(0, direction)
        await settle()
        steps.push(sample())
      }
    }
    return steps
  })
  assert.deepEqual([positions[0].pinned, positions[10].pinned, positions[20].pinned], [false, true, false])
  for (const [index, step] of positions.entries()) {
    assert.equal(step.y, positions[0].y + Math.min(index, 20 - index), 'Scroll reversed at the sticky tabs')
    assert.ok(Math.abs(step.content - positions[0].content) < 1, 'Reports shifted when the tabs changed height')
  }
}

async function checkTimelineTimes(page, base, layout) {
  const now = Date.parse('2026-12-13T18:07:00Z')
  const at = minutes => new Date(now - minutes * 60_000).toISOString()
  await page.addInitScript(value => { Date.now = () => value }, now)
  await page.route(url => url.pathname.endsWith('/api/v1/reports/ongoing'), route => route.fulfill({ json: {
    tasks: { items: [0, 6, 59, 1500].map((minutes, i) => ({
      id: i + 1, key: 'T-' + (i + 1), title: 'Review the sample', state: 'in_progress', dri: 'Avery',
      at: at(minutes), reported_progress: { at: at(minutes) },
    })) },
    outcomes: { items: [{ id: 22, task_key: 'T-5', task_title: 'Check the sample', actor: 'Avery', action: 'done', at: at(8) }] },
    goals: { items: [] },
    schedules: { recurring: [] },
  } }))
  await page.goto(base + '#reports?project=T&view=home')
  await page.getByLabel('Show stale').check()
  const active = page.locator('.timeline-row[data-state="in_progress"]')
  await active.nth(3).waitFor()
  assert.match(await active.last().locator('.timeline-time').innerText(), /just now/)
  const colors = await active.first().evaluate(row => {
    const root = document.documentElement
    const marker = row.querySelector(':scope > .activity-mark')
    const now = document.querySelector('#timeline-now')
    const original = getComputedStyle(now).color
    const previous = root.dataset.projectColor
    root.dataset.projectColor = 'berry'
    row.setAttribute('data-blocker-highlight', '')
    const result = {
      original,
      tab: getComputedStyle(document.querySelector('.board-section-views [aria-current]')).color,
      line: getComputedStyle(now, '::after').borderTopColor,
      checkbox: getComputedStyle(document.querySelector('.timeline-toggles input')).accentColor,
      background: getComputedStyle(marker).backgroundColor,
      gap: parseFloat(getComputedStyle(row, '::after').top) - parseFloat(getComputedStyle(row, '::before').height),
      markerHeight: marker.getBoundingClientRect().height,
    }
    row.removeAttribute('data-blocker-highlight')
    if (previous) root.dataset.projectColor = previous
    else delete root.dataset.projectColor
    return result
  })
  assert.notEqual(colors.tab, colors.original)
  assert.equal(colors.line, colors.tab)
  assert.equal(colors.checkbox, colors.tab)
  assert.equal(colors.background, 'rgba(0, 0, 0, 0)')
  assert.ok(Math.abs(colors.gap - colors.markerHeight) < 1, 'Timeline rail overlaps the marker')
  const widths = layout === 'desktop' ? [1280, 1600, 800] : [320]
  for (const width of widths) {
    await page.setViewportSize({ width, height: 900 })
    const done = page.locator('.timeline-row[data-state="history"]')
    await done.waitFor()
    await page.locator('.timeline').evaluate(async list => {
      await Promise.all(list.getAnimations({ subtree: true }).map(animation => animation.finished))
    })
    const heights = await active.evaluateAll(rows => rows.map(row => row.offsetHeight))
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.locator('.report-navigation:not([data-pinned])').waitFor()
    const timeline = await page.locator('.timeline').boundingBox()
    for (const selector of ['.timeline-filters', '.board-section-views']) {
      const frame = await page.locator(selector).boundingBox()
      assert.equal(timeline.x, frame.x, selector)
      assert.equal(timeline.width, frame.width, selector)
    }
    if (width > 880) {
      const height = await done.evaluate(row => row.offsetHeight)
      assert.ok(heights.every(value => value === height), JSON.stringify({ width, heights, height }))
      assert.equal(timeline.width, await page.evaluate(() => Math.min(82 * 16, document.body.clientWidth - 64)))
    }
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
    await page.screenshot({ path: join(evidence, 'timeline-' + width + '.png'), scale: 'css' })
  }
}

async function checkWatchingOrder(page, base) {
  await page.route(url => url.pathname.endsWith('/notifications/needs-you'), route =>
    route.fulfill({ json: { items: [], next_cursor: null } }))
  const entry = (owner, at) => ({ owner, profile: { name: owner, kind: 'agent' },
    watching_person: true, tasks: [], last_activity: { id: 1, at } })
  await page.route(url => url.pathname.endsWith('/api/v1/session'), route => route.fulfill({
    json: { actor: { id: 'sam', kind: 'human', name: 'Sam' } },
  }))
  await page.route(url => url.pathname.endsWith('/api/v1/reports'), route => {
    const params = new URL(route.request().url()).searchParams
    assert.equal(params.get('limit'), '20', 'Reports caps each page at 20 rows')
    const more = params.has('before')
    return route.fulfill({ json: more
      ? { items: [entry('Blake', '2026-12-12T11:00:00Z')], next_cursor: null }
      : { items: [entry('Avery', '2026-12-12T10:00:00Z')], next_cursor: 'second' } })
  })
  await page.goto(base + '?watching=1#reports?project=T&view=watching')
  const trigger = page.getByRole('button', { name: /^Sort reports/ })
  await trigger.press('Enter')
  await page.keyboard.press('End')
  await page.keyboard.press('Enter')
  const rows = page.locator('.report-list > li')
  await rows.nth(1).waitFor()
  assert.match(await rows.first().innerText(), /Blake/)
  assert.ok(await trigger.evaluate(node => node === document.activeElement), 'Watching sort lost keyboard focus')
}

async function checkAccountMenu(page, layout) {
  const phone = layout === 'compact'
  await page.setViewportSize(phone ? { width: 320, height: 360 } : { width: 1100, height: 800 })
  if (phone) await page.evaluate(() => { document.documentElement.dir = 'rtl' })
  const trigger = page.locator('.profile-toggle')
  if (phone) await trigger.tap()
  else await trigger.press('Enter')
  const panel = page.locator('.profile-actions')
  await panel.waitFor()
  const initial = (await panel.boundingBox()).width
  await panel.locator('button[aria-keyshortcuts]').evaluate(button => {
    button.textContent = 'Keyboard shortcuts for navigation and account settings'
  })
  const box = await panel.boundingBox()
  assert.ok(box.x >= 0 && box.y >= 0 && box.x + box.width <= page.viewportSize().width &&
    box.y + box.height <= page.viewportSize().height, 'Account menu left the viewport')
  assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth))
  if (!phone) assert.ok(box.width > initial, 'Account menu should grow to fit the longest label')
  await page.keyboard.press('Escape')
  await panel.waitFor({ state: 'hidden' })
  assert.ok(await trigger.evaluate(node => node === document.activeElement))
}

async function checkPickerFocus(page, base) {
  await page.route(url => url.pathname.endsWith('/api/v1/projects'), route => route.fulfill({ json: {
    items: [{ prefix: 'T', title: 'Taskboard' }, { prefix: 'D', title: 'Design' }],
  } }))
  await page.setViewportSize({ width: 390, height: 500 })
  await page.goto(base + '?picker=1#reports?project=T')
  await page.locator('.report-current-work').first().waitFor()
  await page.evaluate(() => window.scrollTo(0, 0))
  const picker = page.locator('.project-switcher .queue-status-trigger')
  await page.locator('.report-project-slot .project-switcher').waitFor()
  const triggerWidth = (await picker.boundingBox()).width
  await picker.press('End')
  const menu = page.locator('.project-switcher :popover-open')
  const last = menu.locator('button').last()
  await last.waitFor()
  const initialWidth = (await menu.boundingBox()).width
  // Simulate a longer title arriving after the picker opened.
  await last.evaluate(node => { node.querySelector('span').textContent = 'Design'.repeat(20) })
  await page.waitForFunction(() => {
    const menu = document.querySelector('.project-switcher :popover-open')
    const box = menu.getBoundingClientRect()
    return box.width >= innerWidth - 17 && box.left >= 7 && box.right <= innerWidth - 7
  }, null, { timeout: 3000 })
  assert.ok((await menu.boundingBox()).width > initialWidth)
  assert.ok(await menu.evaluate(node => node.scrollWidth <= node.clientWidth))
  assert.ok(await last.evaluate(node => node === document.activeElement))
  assert.equal((await picker.boundingBox()).width, triggerWidth)
  await page.keyboard.press('Escape')
  await menu.waitFor({ state: 'hidden' })
  assert.ok(await picker.evaluate(node => node === document.activeElement))
  await page.evaluate(() => window.scrollTo(0, 180))
  for (const width of [390, 1100, 390]) {
    await page.setViewportSize({ width, height: 500 })
    const parent = width === 390 ? '.header-project' : '.report-navigation'
    await page.locator(parent + ' .project-switcher').waitFor()
    assert.equal(await picker.count(), 1)
    assert.ok(await picker.evaluate(node => node === document.activeElement), `Picker lost focus at ${width}px`)
  }
}

async function checkAgentJump(page, base) {
  // checkPickerFocus registered two projects. Start above the sticky threshold.
  await page.setViewportSize({ width: 1366, height: 800 })
  await page.route(url => url.pathname.endsWith('/api/v1/assignee'), route => route.fulfill({ json: {
    profile: { kind: 'agent', name: 'Avery' }, projects: ['T', 'D'], pending_reports: [],
    task_counts: { in_progress: 16, ready: 0, waiting: 16, parked: 0, human_review: 0, done: 0, closed: 0 },
  } }))
  await page.route(url => url.pathname.endsWith('/api/v1/tasks'), route => {
    const state = new URL(route.request().url()).searchParams.get('state')
    const items = Array.from({ length: 16 }, (_, i) => {
      const id = i + (state === 'waiting' ? 17 : 1)
      return { id, key: 'T-' + id, title: 'Sample ' + id, state, dri: 'Avery', project: 'T' }
    })
    return route.fulfill({ json: { items, next_cursor: null } })
  })
  await page.goto(base + '?agent=1#dri=Avery&project=T')
  await page.getByText(/Sample 32$/).first().waitFor({ state: 'attached' })
  await page.evaluate(() => window.scrollTo(0, 0))
  await page.locator('.report-project-slot .project-switcher').waitFor()
  const waiting = page.locator('.section-index a[href$="#waiting-title"]')
  await waiting.click()
  await page.locator('.report-navigation .project-switcher').waitFor()
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
  assert.equal(await waiting.getAttribute('aria-current'), 'location')
  assert.equal(await page.evaluate(() => document.activeElement.id), 'waiting-title')
}

async function checkReportColumns(page, sidebar, layout) {
  const panel = page.locator(sidebar)
  await panel.getByRole('link').first().waitFor({ timeout: 5000 })
  const main = await page.locator('.reports-layout > .reports-owners').boundingBox()
  const side = await panel.boundingBox()
  if (layout === 'desktop') {
    assert.ok(side.x >= main.x + main.width && Math.abs(side.y - main.y) < 1, sidebar)
  } else {
    assert.ok(side.y >= main.y + main.height && Math.abs(side.x - main.x) < 1, sidebar)
  }
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
  await panel.scrollIntoViewIfNeeded()
  await page.screenshot({ path: join(evidence, layout + sidebar + '.png'), scale: 'css' })
}

async function checkNavbarSearch(page, layout) {
  for (const colorScheme of ['light', 'dark']) {
    await page.emulateMedia({ colorScheme })
    await page.locator(`html[data-color-scheme="${colorScheme}"]`).waitFor()
    const search = page.locator('.task-search')
    if (!await search.isVisible()) await page.locator('.task-search-toggle').press('Enter')
    const submit = search.locator('button[type="submit"]')
    await submit.waitFor()
    await page.locator('.app-header').screenshot({ path: join(evidence, `search-${layout}-${colorScheme}.png`) })
    assert.equal(await submit.evaluate(node =>
      getComputedStyle(node).backgroundColor === getComputedStyle(node.form.querySelector('input')).backgroundColor
    ), true, 'Navbar Search should have the neutral input background')
    await search.locator('input').press('Tab')
    assert.ok(await submit.evaluate(node => node.matches(':focus-visible') && getComputedStyle(node).outlineStyle !== 'none'))
  }
}

async function checkTableKeyboard(page) {
  const fixtures = JSON.parse(await readFile(new URL('synthetic-api.json', import.meta.url), 'utf8'))
  const reports = fixtures['/tasks/api/v1/reports?project=T&limit=20']
  const task = reports.items.flatMap(report => report.tasks).find(item => item.key === 'T-1')
  task.note = '| First column | Environment | Verification | Last column |\n' +
    '| --- | --- | --- | --- |\n' +
    '| Start here | Fictional | LONG_UNBROKEN_REFERENCE_FOR_THE_COMPACT_TABLE_TEST | End here |'
  await page.route(url => url.pathname === '/tasks/api/v1/reports', route => route.fulfill({ json: reports }))
  await page.route(url => /^\/tasks\/api\/v1\/tasks\/(?:T-)?1$/.test(url.pathname), route => route.fulfill({
    json: { task, brief: '', checklist: [], sources: [], related_tasks: [], workers: [] },
  }))
  await page.goto(`${url}#reports?project=T`)

  const summaryRow = page.locator('.report-task-summary').filter({ has: page.getByRole('link', { name: /^T.1 / }) })
  const excerpt = summaryRow.locator('.summary-next-step')
  await excerpt.waitFor()
  assert.equal(await excerpt.locator('a, button, [tabindex]').count(), 0)
  assert.match(await excerpt.textContent(), /LONG_UNBROKEN_REFERENCE_FOR_THE_COMPACT_TABLE_TEST/)
  const titleLink = summaryRow.getByRole('link', { name: /^T.1 / })
  const weight = () => titleLink.locator('.navigation-label').evaluate(node => getComputedStyle(node).fontWeight)
  const steadyWeight = await weight()
  assert.ok(Number(steadyWeight) >= 600)
  await titleLink.focus()
  assert.equal(await weight(), steadyWeight)
  await titleLink.press('Enter')

  const region = page.getByRole('region', { name: 'Scrollable table' })
  await region.focus()
  const max = await region.evaluate(node => node.scrollWidth - node.clientWidth)
  assert.ok(max > 0)
  const lastColumn = region.getByRole('cell', { name: 'End here' })
  const showsLastColumn = () => lastColumn.evaluate(node =>
    node.getBoundingClientRect().right <= node.closest('.markdown-table').getBoundingClientRect().right + 1)
  assert.equal(await showsLastColumn(), false)
  for (let press = 0; press < Math.ceil(max / 40); press++) await region.press('ArrowRight')
  assert.equal(await showsLastColumn(), true)
  assert.ok(await region.evaluate(node => document.activeElement === node))
}

for (const engine of [chromium, webkit]) {
  const engineLayouts = layouts.filter(layout => (layout === 'desktop') === (engine === chromium))
  if (!engineLayouts.length) continue
  const browser = await engine.launch()
  try {
    for (const layout of engineLayouts) {
      const page = await browser.newPage(viewports[layout])
      try {
        const [, rendered] = await Promise.all([
          page.waitForResponse(response =>
            new URL(response.url()).pathname === `/tasks/__measure/${layout}` && response.ok(), { timeout: 30000 }),
          page.goto(`${url}?layout=${layout}#reports?project=T`),
        ])
        assert.ok(rendered.ok())
        await page.screenshot({ path: join(evidence, `${layout}.png`) })
        await checkReportColumns(page, '.queued-asks', layout)
        assert.equal(await page.locator('.request-summary-text').first().getAttribute('href'), '/tasks/tickets/T-4')
        if (layout === 'desktop') {
          const team = page.getByRole('navigation', { name: 'Reports views' }).getByRole('link', { name: 'Tasks', exact: true })
          const weight = () => team.locator('.navigation-label').evaluate(node => getComputedStyle(node).fontWeight)
          const resting = await weight()
          await team.hover()
          assert.equal(await weight(), resting, 'Hover should preserve navigation label weight')
        }
        await checkReportScroll(page)
        if (layout === 'compact') await checkTableKeyboard(page)
        await checkGoalAlignment(page, url, () => checkReportColumns(page, '.recent-goal-activity', layout))
        await checkNavbarSearch(page, layout)
        if (layout !== 'wide') {
          await checkTimelineTimes(page, url, layout)
          await checkPickerFocus(page, url)
          await checkWatchingOrder(page, url)
          if (layout === 'desktop') await checkAgentJump(page, url)
          await checkAccountMenu(page, layout)
        }
      } finally {
        await page.close()
      }
      if (layout !== 'wide') {
        const reports = await browser.newPage(viewports[layout])
        try {
          await checkReportReturn(reports, url)
        } finally {
          await reports.close()
        }
        const delayed = await browser.newPage(viewports[layout])
        try {
          await checkLateContent(delayed, url, { preview: true })
        } finally {
          await delayed.close()
        }
      }
      if (layout === 'desktop' || layout === 'compact') await checkReadSlot(browser, url, evidence, layout)
    }
    console.log(`Headless ${engine.name()} ${browser.version()}: ${engineLayouts.join(', ')}`)
  } finally {
    await browser.close()
  }
}
