import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'
import { rankSearchHits } from './searchRoutes.js'

let vite
let App
let BoardViews
let WorkQueue
let TaskDetail
let Assignee
let notificationLogFilters
let NotificationLogEntry
let ResourceStatus
let BoardOutageContext
const resourceFixture = Symbol.for('tasks.layout.resources')
before(async () => {
  vite = await createServer({
    root: fileURLToPath(new URL('..', import.meta.url)),
    configFile: false,
    optimizeDeps: { noDiscovery: true },
    server: { middlewareMode: true, hmr: false, ws: false, watch: null },
    plugins: [{
      name: 'layout-resource-fixture',
      enforce: 'pre',
      resolveId(source) {
        if (source === './data.js') return '\0layout-resource-fixture'
      },
      load(id) {
        if (id !== '\0layout-resource-fixture') return
        return `
          import { revisionInterval as liveInterval, useResource as useLiveResource, useLoadedPages as useLivePages } from '/src/data.js'
          export function revisionInterval(...args) {
            const interval = liveInterval(...args)
            globalThis[Symbol.for('tasks.layout.interval')]?.(interval)
            return interval
          }
          export function useLoadedPages(...args) {
            const read = globalThis[Symbol.for('tasks.layout.pages')]
            return read ? read(...args) : useLivePages(...args)
          }
          export * from '/src/data.js'
          export function useResource(path, ...args) {
            const read = globalThis[Symbol.for('tasks.layout.resources')]
            return read ? read(path) : useLiveResource(path, ...args)
          }
        `
      },
    }],
  })
  const app = await vite.ssrLoadModule('/src/App.jsx')
  App = app.default
  BoardViews = (await vite.ssrLoadModule('/src/BoardViews.jsx')).default
  const work = await vite.ssrLoadModule('/src/Work.jsx')
  WorkQueue = work.WorkQueue
  TaskDetail = work.TaskDetail
  ;({ Assignee, notificationLogFilters, ResourceStatus } = await vite.ssrLoadModule('/src/shared.jsx'))
  ;({ NotificationLogEntry } = await vite.ssrLoadModule('/src/NotificationLog.jsx'))
  ;({ BoardOutageContext } = await vite.ssrLoadModule('/src/BoardOutage.jsx'))
})
after(() => vite?.close())

const teamSections = ['in-progress-title', 'ready-title', 'waiting-title', 'parked-title', 'decisions-title',
  'recent-done-title', 'closed-title', 'outcomes-title']

function render(fragment, { welcomeHidden, briefing, tabOrder, storage, readResource, readPages, ...props } = {}) {
  const previous = { window: globalThis.window, document: globalThis.document }
  try {
    globalThis.window = {
      location: { hash: fragment }, matchMedia: () => ({ matches: false }),
      localStorage: storage ?? { getItem: key => key === 'tasks-board.reports-welcome-hidden' ? welcomeHidden : key === 'tasks-board.team-briefing' ? briefing : key === 'tasks-board.report-tab-order' ? tabOrder : null },
    }
    globalThis.document = { baseURI: 'https://example.org/tasks/', documentElement: { dataset: {} } }
    globalThis[resourceFixture] = readResource
    globalThis[Symbol.for('tasks.layout.pages')] = readPages
    return renderToStaticMarkup(React.createElement(App, props))
  } finally {
    delete globalThis[resourceFixture]
    delete globalThis[Symbol.for('tasks.layout.pages')]
    Object.assign(globalThis, previous)
  }
}

test('public readers can reach populated Blockers from Reports and direct links', () => {
  for (const route of ['#reports?project=T&view=blockers', '#reports-all?view=blockers']) {
    const markup = render(route, { readResource(path) {
      if (path === '/session') return { data: { actor: null } }
      if (path === '/projects') return { data: { items: [{ prefix: 'T' }] } }
      if (path?.startsWith('/reports/blockers')) return { data: { groups: [{
        blocker_id: 'T-1', title: 'Approve export', affected_count: 1,
        next_actor: 'Sam', next_actor_profile: { id: 'a', name: 'Sam', kind: 'human', avatar_url: '/actor.png' },
        tickets: [{ id: 'T-2', title: 'Publish report', owner: { id: 'b', name: 'Sam', kind: 'agent', avatar_url: '/owner.png' } }],
      }] } }
      return {}
    } })
    assert.match(markup, /<span>Blockers<\/span>/)
    assert.match(markup, /Approve export/)
    assert.match(markup, /Next .*src="\/actor.png".*Sam.*Publish report.*src="\/owner.png".*Sam/)
    assert.match(markup, /blocker-selectors.*People and agents.*Sort by/)
    assert.doesNotMatch(markup, /<span>Watching<\/span>/)
  }
})

test('only Ongoing, Reports Tasks and Team use ten-second revision checks', t => {
  const key = Symbol.for('tasks.layout.interval')
  let interval
  globalThis[key] = value => { interval = value }
  t.after(() => { delete globalThis[key] })
  const readResource = path => path === '/session' ? { data: { actor: { kind: 'human', name: 'Sam', id: 'sam' } } } : {}
  for (const [expected, routes] of [
    [10_000, ['#reports', '#reports-all?view=home', '#team-overview?project=T', '#reports?view=tasks', '#waiting-title']],
    [60_000, ['#reports?view=watching', '#reports?view=goals', '#reports?view=blockers', '#task-T-1', '#board']],
  ]) {
    for (const route of routes) {
      interval = undefined
      render(route, { readResource })
      assert.equal(interval, expected, route)
    }
  }
})

test('board routes share one keyboard-focusable main scroll region beneath the header', () => {
  for (const fragment of ['', '#board', '#task-COURSE-1', '#team-overview', '#activity', '#settings', '#stats']) {
    const markup = render(fragment)
    assert.equal((markup.match(/<main\b/g) || []).length, 1, fragment)
    assert.match(markup, /<\/header><main tabindex="0" aria-label="Taskboard content"><div class="main-content">/)
  }
})

test('a board outage reserves space for missing reads and keeps specific errors actionable', () => {
  const unavailable = { status: 502, message: 'Upstream failed' }
  const renderStatus = (resource, outage = true) => renderToStaticMarkup(
    React.createElement(BoardOutageContext.Provider, { value: outage },
      React.createElement(ResourceStatus, { resource, label: 'task activity' })),
  )

  const placeholder = renderStatus({ error: unavailable })
  assert.match(placeholder, /class="read-placeholder"/)
  assert.match(placeholder, /task activity could not be loaded/)
  assert.doesNotMatch(placeholder, /Upstream failed|<button/)
  assert.equal(renderStatus({ error: unavailable, data: { items: [] } }), '')
  assert.match(renderStatus({ error: unavailable }, false), /Upstream failed.*<button/)
  assert.match(renderStatus({ error: { status: 403, message: 'Sign in as the ticket owner' } }),
    /Sign in as the ticket owner.*<button/)
  const loading = renderStatus({ pending: true }, false)
  assert.match(loading, /data-section-loading=""[^>]*>.*<svg.*aria-hidden="true".*Loading task activity…<\/p>/)
  assert.equal(renderStatus({ pending: true, data: {} }, false), '')
  assert.equal(renderStatus({ pending: true, loadingMore: true, data: {} }, false), '')
  const retrying = renderStatus({ pending: true, retryError: unavailable }, false)
  assert.match(retrying, /Unable to load task activity\. Upstream failed.*aria-disabled="true"/)
  assert.doesNotMatch(retrying, /Retrying|<svg/)
})

test('Reports links to Team overview without embedding the board-wide feed', () => {
  const home = render('#reports?view=home')
  assert.doesNotMatch(home, /id="briefing-title"/)
  assert.doesNotMatch(home, /id="waiting-title"|id="outcomes-title"/)
  assert.match(render('#briefing-title'), /id="briefing-title"/)
  assert.match(render('#outcomes-title'), /id="outcomes-title"/)
  const reports = render('#reports', { readResource(path) {
    if (path === '/session') return { data: { actor: { kind: 'human', name: 'Sam', id: 'sam' } } }
    if (path === '/projects') return { data: { items: [{ prefix: 'T' }] } }
    return {}
  } })
  assert.doesNotMatch(reports, /id="outcomes-title"|id="briefing-title"/)
  assert.match(reports, /id="reports"[^>]*>Team/)
  assert.match(reports, /class="board-section-views" aria-label="Reports views">.*href="#team-overview\?project=T"[^>]*>.*?<span>Tasks<\/span>/)
  assert.doesNotMatch(reports, /id="queue-heading"|class="section-index"/)

  for (const fragment of ['team-overview', ...teamSections, 'now-title', 'map', 'workstreams-title']) {
    const overview = render(`#${fragment}`)
    assert.match(overview, /id="team-overview"[^>]*>Tasks/)
    assert.match(overview, /href="#reports" aria-current="location"[^>]*>.*?<span>Reports<\/span>/)
    assert.match(overview, /href="#team-overview" aria-current="page"[^>]*>.*?<span>Tasks<\/span>/)
    assert.match(overview, /class="section-index"/)
    assert.doesNotMatch(overview, /id="queue-heading"|href="#queue-heading"|class="task-detail"/)
    assert.deepEqual(Array.from(overview.matchAll(/<h2 id="([^"]+)" tabindex="-1">/g), ([, id]) => id), teamSections)
    const index = overview.match(/<nav class="section-index"[^>]*>(.*?)<\/nav>/)[1]
    assert.deepEqual(Array.from(index.matchAll(/href="#([^"]+)"/g), ([, id]) => id), teamSections)
    assert.doesNotMatch(overview, /id="now-title"|href="#now-title"/)
    assert.doesNotMatch(overview, /Dependency map|Workstreams|href="#workstreams-title"/)
  }
})

test('Reports keeps one Project control and stacks task jumps after the report tabs', () => {
  const signed = { readResource(path) {
    if (path === '/session') return { data: { actor: { kind: 'human', name: 'Sam', id: 'sam' } } }
    if (path === '/projects') return { data: { items: [{ prefix: 'T', title: 'Test' }, { prefix: 'D', title: 'Design' }] } }
    return {}
  } }
  const tasks = render('#team-overview?project=T', signed)
  assert.equal((tasks.match(/class="project-switcher embedded-picker"/g) || []).length, 1)
  assert.match(tasks, /<main .*class="report-project-slot"><div class="project-scope-bar".*class="report-navigation"><nav [^>]*data-report-tabs.*?<\/nav><nav class="section-index"/)
  assert.match(tasks, /class="visually-hidden"><h1 id="team-overview">Tasks<\/h1>/)
  for (const [view, title] of [['all', 'Team'], ['watching', 'Watching'], ['goals', 'Goals'], ['home', 'Ongoing']]) {
    const html = render(`#reports?project=T&view=${view}`, signed)
    assert.doesNotMatch(html, /class="section-index"/)
    assert.match(html, new RegExp(`(?:class="visually-hidden"><h1|<h1[^>]*class="visually-hidden")[^>]*>${title}</h1>`))
  }
})

test('Agent detail keeps the Reports tabs and scoped work jumps in one navigation row', () => {
  for (const kind of ['portal', 'human']) {
    const readResource = path => {
      if (path === '/session') return { data: { actor: { kind, name: 'Sam', id: 'sam' } } }
      if (path === '/projects') return { data: { items: [{ prefix: 'T' }, { prefix: 'D' }] } }
      if (path?.startsWith('/assignee?')) return { data: {
        profile: { kind: 'agent', name: 'Avery' }, projects: ['T', 'D'], pending_reports: [],
        task_counts: { in_progress: 2, ready: 0, waiting: 0, parked: 0, human_review: 0, done: 3, closed: 0 },
      } }
      return {}
    }
    for (const scope of ['project=T', 'scope=all']) {
      const html = render(`#dri=Avery&section=waiting-title&${scope}`, { readResource })
      const row = html.match(/<div class="report-navigation" data-inline="true">(<nav .*?<\/nav>)(<nav .*?<\/nav>)<\/div>/)
      assert.ok(row, kind + ' ' + scope)
      assert.match(row[1], /aria-label="Reports views".*aria-current="page"/)
      assert.match(row[2], /aria-label="Avery’s work sections"/)
      assert.ok(row[2].includes(`href="#dri=Avery&amp;section=waiting-title&amp;${scope}"`))
      assert.doesNotMatch(row[2], /section=ready-title/)
      assert.equal(html.match(/class="section-index"/g)?.length, 1)
    }
  }
})

test('Needs you appears on Reports including Tasks and stays off the board and ticket detail', () => {
  const reads = []
  const signed = {
    readResource(path) {
      if (path === '/session') return { data: { actor: { kind: 'human', name: 'Sam', id: 'sam' } } }
      if (path === '/projects') return { data: { items: [{ prefix: 'T' }] } }
      return {}
    },
    readPages(path) {
      if (path !== '/notifications/needs-you') return {}
      reads.push(path)
      return { data: { items: [{ id: 'request:1', kind: 'request', ticket: 'T-1', title: 'Choose the format' }] } }
    },
  }
  for (const route of ['#reports?view=home&project=T', '#team-overview?project=T', '#reports?view=tasks']) {
    assert.match(render(route, signed), /Choose the format/, route)
  }
  reads.length = 0
  for (const route of ['#board', '#task-T-1']) {
    assert.doesNotMatch(render(route, signed), /Choose the format|report-question-title/, route)
  }
  assert.deepEqual(reads, [])
})

test('Team overview counts every visible ticket and links capped sections to filtered Tasks', () => {
  const reads = {}
  const counts = { in_progress: 3, ready: 5, waiting: 202, parked: 0, human_review: 1, done: 145, closed: 105 }
  const html = render('#team-overview?project=T', {
    readResource(path) {
      if (path === '/session') return { data: { actor: { kind: 'portal' } } }
      if (path === '/projects') return { data: { items: [{ prefix: 'T' }] } }
      if (path?.startsWith('/overview?')) {
        assert.match(path, /project=T/)
        return { data: { counts } }
      }
      return {}
    },
    readPages(path, filters, revision, options) {
      if (path !== '/tasks') return {}
      assert.equal(filters.project, 'T')
      reads[filters.state] = options
      return { data: { items: [], next_cursor: ['done', 'closed'].includes(filters.state) ? 'next' : null } }
    },
  })
  assert.deepEqual(Array.from(html.matchAll(/class="index-count">(\d+)</g), match => Number(match[1])), Object.values(counts))
  for (const state of Object.keys(counts)) {
    assert.equal(reads[state].loadAll, ['waiting', 'parked'].includes(state))
    assert.equal(reads[state].limit, 100)
  }
  assert.match(html, /href="#board\?project=T&amp;section=queue-heading&amp;state=done&amp;order=completed"[^>]*>View all Done tasks/)
  assert.match(html, /href="#board\?project=T&amp;section=queue-heading&amp;state=closed"[^>]*>View all Closed tasks/)
  assert.doesNotMatch(html, /View all Waiting tasks|Load more completed tasks|Load more closed tasks/)
})

test('history links load the matching Tasks list with the same scope, owner and order', () => {
  for (const state of ['done', 'closed']) {
    const query = new URLSearchParams({ scope: 'all', section: 'queue-heading', owner: 'Avery', state })
    if (state === 'done') query.set('order', 'completed')
    let tasks
    render(`#board?${query}`, {
      readResource(path) {
        if (path === '/session') return { data: { actor: { kind: 'portal' } } }
        if (path === '/projects') return { data: { items: [{ prefix: 'T' }, { prefix: 'LAB' }] } }
        return {}
      },
      readPages(path, filters) {
        if (path === '/tasks') tasks = filters
        return {}
      },
    })
    assert.equal(tasks.scope, 'all')
    assert.equal(tasks.dri, 'Avery')
    assert.deepEqual(tasks.state, [state])
    assert.equal(tasks.order, state === 'done' ? 'completed' : undefined)
  }
})

test('Ongoing renders all ten outcomes alongside current work', () => {
  const at = new Date().toISOString()
  const items = Array.from({ length: 10 }, (_, i) => ({
    id: i + 1, actor: 'Sam', action: i % 2 ? 'done' : 'decide', at, task_key: 'T-' + (i + 1), task_title: 'Outcome ' + i,
  }))
  const markup = render('#reports?view=home', {
    readResource(path) {
      if (path === '/session') return { data: { actor: { kind: 'portal' } } }
      if (path === '/projects') return { data: { items: [{ prefix: 'T' }] } }
      if (!path?.startsWith('/reports/ongoing?')) return {}
      return { data: { outcomes: { items }, tasks: { items: [
        { id: 11, key: 'T-11', state: 'in_progress', title: 'Current work', dri: 'Sam', at },
      ] } } }
    },
  })
  assert.equal(markup.match(/data-state="history"/g)?.length, 10)
  assert.match(markup, /data-ticket-key="T-11"/)
})

test('Ongoing distinguishes past decisions, pending handoffs and Ready work at Now', t => {
  const now = Date.parse('2026-12-14T18:00:00Z')
  t.mock.method(Date, 'now', () => now)
  const at = minutes => new Date(now - minutes * 60_000).toISOString()
  const markup = render('#reports?view=home', {
    readResource(path) {
      if (path === '/session') return { data: { actor: { kind: 'portal' } } }
      if (path === '/projects') return { data: { items: [{ prefix: 'T' }] } }
      if (!path?.startsWith('/reports/ongoing?')) return {}
      const outcomes = { items: [
        { id: 9, task_key: 'T-9', action: 'decide', task_title: 'Answered', actor: 'Sam', at: at(2) },
        { id: 8, task_key: 'T-8', action: 'done', task_title: 'Shipped', actor: 'Sam', at: at(4) },
      ] }
      const tasks = { items: [
        { id: 1, key: 'T-1', state: 'ready', title: 'Next task', dri: 'Sam', at: at(5) },
        { id: 2, key: 'T-2', state: 'human_review', title: 'Pending', dri: 'Sam', priority: 'high', at: at(3) },
        { id: 3, key: 'T-3', state: 'in_progress', title: 'Writing', dri: 'Sam', at: at(4),
          reported_progress: { id: 43, at: at(1) }, activity_marks: [
            { at: at(1), action: 'start', label: 'Started' },
            { at: at(1), action: 'log', context: { checkpoint: true } },
            { at: at(1), action: 'log', context: { audit: { at: at(1), action: 'tag-add' } } },
          ] },
      ] }
      return { data: { tasks, outcomes } }
    },
  })
  assert.match(markup, /data-done="true">Done<\/span>/)
  assert.doesNotMatch(markup, /data-done="true">Decided/)
  assert.match(markup, /activity-mark done.*activity-mark assign-human.*data-priority="high".*activity-mark decide.*Reported.*id="timeline-now".*Ready .*5m ago.*Now/s)
  assert.match(markup, /timeline-dot" role="img" aria-label="In progress".*Started.*Checkpoint.*Tag added.*Reported/s)
  assert.match(markup, /data-state="ready"><span class="activity-mark timeline-dot" role="img" aria-label="Ready"/)
  assert.doesNotMatch(markup, /New progress|<small>Due<\/small>/)
})

test('Ongoing links the visible blocker without exposing a restricted prerequisite', () => {
  const at = new Date().toISOString()
  const items = ['done', 'unavailable'].map((kind, index) => ({
    id: index + 1, title: 'Wait', state: 'waiting', at, waiting_since: at,
    wait_trigger: { kind, source: { id: 40 + index, key: 'LAB-' + (10 + index) } },
  }))
  const markup = render('#reports?view=home', {
    readResource(path) {
      if (path === '/session') return { data: { actor: { kind: 'portal' } } }
      if (path === '/projects') return { data: { items: [{ prefix: 'T' }] } }
      return path?.startsWith('/reports/ongoing?') ? { data: { tasks: { items } } } : {}
    },
  })
  assert.match(markup, /data-blocker="LAB-10"/)
  assert.match(markup, /Blocked by <a [^>]*href="[^"]*LAB-10[^"]*"[^>]*>LAB-10<\/a>/)
  assert.match(markup, /Prerequisite unavailable/)
  assert.doesNotMatch(markup, /LAB-11/)
})

test('Ongoing only labels Ready and Up next when they need independent disclosures', () => {
  const at = new Date(Date.now() - 60_000).toISOString()
  for (const count of [0, 1, 2, 3, 4, 5]) {
    const items = Array.from({ length: count }, (_, id) => ({
      id, key: `T-${id + 1}`, title: `Wait ${id}`, dri: 'Sam', state: 'waiting', at, waiting_since: at,
    }))
    const readyCount = 5 - count
    for (let i = 0; i < readyCount; i++) {
      items.push({ id: i + 20, key: 'T-' + (i + 20), title: 'Ready item', dri: 'Sam', state: 'ready', at })
    }
    const markup = render('#reports?view=home', {
      readResource(path) {
        if (path === '/session') return { data: { actor: { kind: 'portal' } } }
        if (path === '/projects') return { data: { items: [{ prefix: 'T' }] } }
        return path?.startsWith('/reports/ongoing?') ? { data: { tasks: { items } } } : {}
      },
    })
    assert.equal(markup.includes('data-timeline-group="waiting"'), count > 3)
    assert.equal(markup.includes('data-timeline-group="ready"'), readyCount > 3)
    assert.equal((markup.match(/data-state="ready"/g) || []).length, Math.min(readyCount, 3))
    if (readyCount > 3) assert.ok(markup.includes(`Expand · ${readyCount - 3} more`))
    assert.equal((markup.match(/data-wait="true"/g) || []).length, Math.min(count, 3))
    if (count > 3) assert.ok(markup.includes(`Expand · ${count - 3} more`))
  }
})

test('Ongoing restores each expansion independently and ignores invalid values', () => {
  const at = new Date().toISOString()
  const items = Array.from({ length: 8 }, (_, i) => ({
    id: i + 1, key: `T-${i + 1}`, title: 'Work', dri: 'Sam', at, waiting_since: at,
    state: i < 4 ? 'waiting' : 'ready',
  }))
  for (const expanded of ['waiting', 'ready']) {
    const markup = render('#reports?view=home', {
      storage: { getItem: key => key === `taskboard.ongoing.${expanded}.expanded` ? 'true' : 'invalid' },
      readResource(path) {
        if (path === '/projects') return { data: { items: [{ prefix: 'T' }] } }
        return path?.startsWith('/reports/ongoing?') ? { data: { tasks: { items } } } : {}
      },
    })
    for (const state of ['waiting', 'ready']) {
      assert.ok(markup.includes(`data-timeline-group="${state}" aria-expanded="${state === expanded}"`))
    }
  }
})

test('Ongoing keeps cadence separate from the next date for every run by an owner', () => {
  const next = '2030-01-01T17:00:00Z'
  const run = { owner: 'Sam', state: 'active', next_at: next, first_at: '2029-12-28T17:00:00Z' }
  const markup = render('#reports?view=home', {
    readResource(path) {
      if (path === '/session') return { data: { actor: { kind: 'portal' } } }
      if (path === '/projects') return { data: { items: [{ prefix: 'T' }] } }
      if (!path?.startsWith('/reports/ongoing?')) return {}
      const schedules = { recurring: [
        { ...run, id: 'R-1', title: 'Weekly review', cadence_hours: 168 },
        { ...run, id: 'R-2', title: 'Check the build' },
        { ...run, id: 'R-16', ticket: 'T-2954', title: 'Daily performance review', cadence: 'daily' },
      ] }
      const goals = { items: [
        { state: 'open', goal_id: 'G-1', owner: 'Sam', title: 'Release', schedules: [
          { ...run, action: 'review', cadence: 'daily' },
          { ...run, action: 'advance', cadence: 'interval', cadence_hours: 6 },
        ] },
      ] }
      const tasks = { items: [
        { id: 1, key: 'T-1', state: 'parked', title: 'One-off', dri: 'Sam', context: { defer_until: next } },
        { id: 2954, key: 'T-2954', state: 'parked', title: 'Daily performance review', dri: 'Sam' },
        { id: 2, key: 'T-2', state: 'parked', title: 'Event', dri: 'Sam', context: { readiness: {} } },
      ] }
      return { data: { tasks, schedules, goals } }
    },
  })
  assert.match(markup, /Parked.*Recheck once.*One-off/s)
  assert.match(markup, /On change.*Event/s)
  assert.match(markup, /Goal review · Daily/)
  assert.match(markup, /Goal advance · Every 6 hours/)
  assert.match(markup, /Runs every 7 days.*Weekly review/s)
  assert.match(markup, /Scheduled run.*Check the build/s)
  assert.match(markup, /Runs daily.*Daily performance review/s)
  assert.doesNotMatch(markup, /No recheck/)
  assert.doesNotMatch(markup, /Next scheduled|Runs every Tuesday/)
})

test('Reports ignores retired browser preferences and preserves demo navigation', () => {
  const enabled = { briefing: 'true', readResource(path) {
    if (path === '/session') return { data: { actor: { kind: 'portal' } } }
    if (path === '/projects') return { data: { items: [{ prefix: 'T' }] } }
    return {}
  } }
  for (const fragment of ['', '#reports?view=home']) {
    assert.match(render(fragment, enabled), />Ongoing<\/span>/)
    for (const briefing of [undefined, 'false', 'true']) {
      assert.match(render(fragment, { ...enabled, briefing }), />Ongoing<\/span>/)
      assert.doesNotMatch(render('#settings', { ...enabled, briefing }), /Try Reports v2/)
    }
  }
  assert.match(render('', enabled), /<h1[^>]*>Team<\/h1>/)
  const reordered = { ...enabled, tabOrder: 'home,summary,team-overview,goals' }
  assert.match(render('', reordered), /<h1[^>]*>Ongoing<\/h1>/)
  assert.match(render('#reports', reordered), /<h1[^>]*>Team<\/h1>/)
  assert.match(render('', { ...enabled, tabOrder: 'goals,summary,team-overview,home' }), /<h1[^>]*>Goals<\/h1>/)
  assert.match(render('', { ...enabled, tabOrder: 'team-overview,goals,summary,home' }), /<h1[^>]*>Tasks<\/h1>/)
  const progress = render('#reports?view=home', enabled)
  assert.match(progress, /<h1[^>]*>Ongoing<\/h1>/)
  assert.doesNotMatch(progress, /<nav[^>]*data-report-tabs(?:(?!<\/nav>).)*Jump to now/)
  assert.match(progress, /<div class="timeline-filters">.*<button[^>]*>Jump to now<\/button>/)
  assert.doesNotMatch(render('#reports', enabled), /Jump to now/)
  assert.match(progress, />Team<.*>Tasks<.*>Goals<.*>Ongoing</)
  assert.match(render('#reports?view=tasks&state=done', enabled), /<h1[^>]*>Tasks<\/h1>/)
  assert.match(render('#reports?view=goals', enabled), /<h1[^>]*>Goals<\/h1>/)
  assert.match(render('#reports', enabled), /<h1[^>]*>Team<\/h1>/)
  assert.match(render('#team-overview', enabled), /id="outcomes-title"/)
  assert.match(render('#outcomes-title', enabled), /id="outcomes-title"/)
  assert.match(render('#briefing-title', enabled), /id="briefing-title"/)
  assert.doesNotMatch(render('#reports', { ...enabled, previewNotice: 'Demo' }), />Ongoing<\/span>/)
})

test('the direct Reports tour waits for the configured project', () => {
  assert.match(render('#reports'), /class="reports-tour-trigger" disabled="">Take the tour/)
})

function assertWelcomeGuidance(markup) {
  const welcome = markup.match(/<aside class="reports-welcome".*?<\/aside>/s)?.[0] ?? ''
  assert.doesNotMatch(welcome, /<details|<summary|aria-expanded/)
  assert.match(welcome, /Start with an agent session you already use.*Keep work, decisions, and reusable knowledge on one board\./s)
  assert.match(welcome, /<h3>How it works<\/h3>/)
  assert.match(welcome, /With your own session.*Save what your agent tried.*Reports gives you one place/s)
  assert.match(welcome, /With a watcher.*a configured watcher can notify a session/s)
  assert.match(welcome, /With a team of agents.*Answer their questions in Inbox/s)
  assert.match(welcome, /<h3>Goals<\/h3>.*pursue a goal over days or weeks.*Schedule daily reviews/s)
}

test('the decorative checklist mark preserves the custom board name and credit', () => {
  const board = render('#board', { branding: { name: 'Field notes', credit: 'below-name' } })
  const brand = board.match(/<a class="brand"[^>]*>(.*?)<\/a>/s)?.[1] ?? ''
  assert.match(brand, /<svg class="brand-mark" aria-hidden="true" viewBox="0 0 32 32"/)
  assert.match(brand, /<path d="M8 9h16M8 15h12M8 21h6"/)
  assert.match(brand, /<path d="m18 22 3 3 5-7"/)
  assert.match(brand, /<span class="brand-name">Field notes<\/span>/)
  assert.match(brand, /<span class="visually-hidden">Powered by Taskboard<\/span>/)
})

test('the demo starts with the full welcome banner even when a real-board dismissal is saved', () => {
  const welcomeHidden = 'true'
  assert.doesNotMatch(render('#reports', { welcomeHidden }), /reports-welcome-title/)
  const demo = render('#reports', { welcomeHidden, previewNotice: 'Fictional demo' })
  const title = demo.match(/<h2 id="reports-welcome-title">(.*?)<\/h2>/)?.[1] ?? ''
  assert.equal(title.replace(/<[^>]+>/g, ''), 'Give every agent the context to keep going with Taskboard')
  assert.match(title, /Taskboard<svg class="brand-mark" aria-hidden="true"/)
  assertWelcomeGuidance(demo)
  const actions = demo.match(/class="reports-welcome-actions">(.*?)<\/div>/s)?.[1]
  assert.match(actions, /^<button[^>]*class="reports-tour-trigger reports-welcome-primary"[^>]*>Take the tour<\/button><a href="https:\/\/github\.com\/skyzh\/taskboard\/blob\/main\/docs\/taskboard\/SETUP\.md">Setup Your Own<\/a>$/)
  assert.doesNotMatch(demo, /Onboard your agent|Configure this way/)
  assert.match(demo, /aria-label="Dismiss welcome banner"/)
  assert.doesNotMatch(demo, /reports-welcome-toggle/)
})

test('the signed board keeps its existing onboarding actions', () => {
  const board = render('#reports', { readResource(path) {
    if (path === '/session') return { data: { actor: { id: 'Avery', name: 'Avery', kind: 'human' } } }
    if (path === '/projects') return { data: { items: [{ prefix: 'T', title: 'Taskboard' }], default_project: 'T' } }
    return {}
  } })
  assert.match(board, /class="reports-welcome-primary" href="#integrations\?project=T">Onboard your agent<\/a>.*class="reports-tour-trigger"[^>]*>Take the tour<\/button>/s)
  assertWelcomeGuidance(board)
  for (const workflow of ['task-session', 'automated-handoff', 'raft-dri']) {
    assert.ok(board.includes(`href="#integrations?workflow=${workflow}&amp;project=T"`))
  }
  assert.match(board, /aria-label="Configure this way for task sessions"/)
  assert.match(board, /See the demo \(opens the public example in a new tab\)/)
  assert.doesNotMatch(board, /Setup Your Own/)
})

test('the home URL and combined Reports link wait for the project list', () => {
  for (const fragment of ['', '#reports-all']) {
    const reports = render(fragment)
    assert.match(reports, /data-report-tab="summary"[^>]*aria-current="page"/)
    assert.match(reports, /<h1 id="reports">Reports/)
    assert.match(reports, /role="status">.*Loading Reports…/)
    assert.doesNotMatch(reports, /id="queue-heading"/)
  }
})

test('Tasks and a directly linked ticket have separate main content', () => {
  for (const fragment of ['#board', '#queue-heading']) {
    const tasks = render(fragment)
    assert.match(tasks, /<section id="board"[^>]*><h1 id="queue-heading">Queue/)
    assert.match(tasks, /aria-label="Work queue"/)
    assert.doesNotMatch(tasks, /<h2[^>]*>Work queue/)
    assert.doesNotMatch(tasks, /id="now-title"|id="outcomes-title"|class="section-index"/)
  }
  const ticket = render('#task-42')
  assert.match(ticket, /<article id="task-42"/)
  assert.match(ticket, /<h1 id="task-heading-42"[^>]*>Task T-42/)
  assert.match(ticket, /href="#board"[^>]*>.*?<span>Back to Tasks<\/span>/)
  assert.match(ticket, /href="#board" aria-current="page"[^>]*>.*?<span>Tasks<\/span>/)
  assert.doesNotMatch(ticket, /class="workspace"|id="queue-heading"|id="now-title"|id="outcomes-title"/)
})

test('the ticket heading puts the Goal label between its ID and Back to Tasks', () => {
  const ticket = (fields = {}) => render('#task-T-42', { readResource(path) {
    if (path === '/tasks/T-42') return { data: {
      task: { id: 42, key: 'T-42', title: 'Check the export', state: 'ready', record_kind: fields.recordKind },
      goal: fields.goal, sources: [], workers: [], checklist: [],
    } }
    return {}
  } })

  for (const [kind, label] of [['standing', 'Standing goal'], ['dated', 'Milestone']]) {
    const markup = ticket({ goal: { kind, tickets: [] } })
    assert.match(markup, new RegExp(
      `class="ticket-id">T-42</span><span class="ticket-heading-kind">${label}</span></p><a [^>]*class="navigation-link back-navigation-link back-link">`,
    ))
    assert.match(markup, /<span>Back to Tasks<\/span>.*<h1 id="task-heading-/)
    assert.equal((markup.match(/class="ticket-heading-kind"/g) || []).length, 1)
  }

  assert.doesNotMatch(ticket(), /ticket-heading-kind/)
  assert.match(ticket({ recordKind: 'knowledge' }), /<\/h1><p class="ticket-heading-kind detail-meta">Brain<\/p>/)
})

test('project views load for shared-board readers and the demo exposes only Goals', () => {
  const pages = [
    ['Dependencies', '#reports?view=dependencies', '/projects/T/dependency-edges'],
    ['Dependencies', '#reports?view=dependencies&scope=all', '/dependency-edges'],
    ['Schedules', '#scope=all&schedules=', '/schedules?view=team&scope=all'],
    ['Schedules', '#schedule-R-7?project=T', '/schedules/R-7?project=T'],
    ['Resources', '#resources?project=T', '/projects/T/resources'],
    ['Goals', '#reports?view=goals', '/goals?project=T'],
    ['Goals', '#reports?view=goals&goal=G-7', '/goals/G-7'],
  ]
  for (const [kind, previewNotice, available] of [
    ['human', undefined, true], ['agent', undefined, true], ['portal', undefined, true],
    ['local', undefined, false], ['portal', 'Fictional demo', false],
  ]) {
    const reads = []
    const readResource = path => {
      reads.push(path)
      if (path === '/session') {
        return { data: { actor: { kind, name: kind, ...(['human', 'agent'].includes(kind) && { id: kind }) } } }
      }
      if (path === '/projects') return { data: { items: [{ prefix: 'T', title: 'Taskboard' }], default_project: 'T' } }
      return { pending: Boolean(path) }
    }
    const options = { previewNotice, readResource }
    const nav = render('#board', options) + render('#reports', options)
    assert.ok(reads.includes('/session'))
    assert.match(nav, /<span>Queue<\/span><\/span><\/a>/)
    assert.ok(nav.includes(`<span>${previewNotice ? 'Team overview' : 'Tasks'}</span></span></a>`))
    for (const [title, fragment, path] of pages) {
      const canOpen = available || Boolean(previewNotice && title === 'Goals')
      assert.equal(nav.includes(`<span>${title}</span></span></a>`), canOpen, `${kind} ${fragment} link`)
      reads.length = 0
      const markup = render(fragment, options)
      assert.equal(reads.some(read => read === path), canOpen, `${kind} ${fragment} API`)
      if (!canOpen) {
        assert.doesNotMatch(reads.filter(Boolean).join('\n'), /\/dependency-edges|^\/(schedules|goals)|\/resources/m)
        assert.match(markup, /This view is available on shared boards\./)
      }
    }
  }
})

test('only Team overview section headings can receive programmatic focus', () => {
  for (const fragment of ['#reports', '#board', '#queue-heading', '#team-overview', '#workstreams-title',
    '#activity', '#stats', '#notifications', '#notifications-needs-me', '#notifications-log', '#settings', '#dri=Avery', '#search=fixture', '#schedules=']) {
    const markup = render(fragment)
    const otherHeadings = markup.replace(new RegExp(`<h2 id="(?:${teamSections.join('|')})" tabindex="-1">`, 'g'), '')
    assert.doesNotMatch(otherHeadings, /<h[1-6]\b[^>]*\btabindex=/, fragment)
    assert.doesNotMatch(markup, /<header id="assignee-title"[^>]*\btabindex=/, fragment)
  }
})

test('project ticket links open separate detail and return to the matching queue', () => {
  const ticket = render('#task-COURSE-1')
  assert.match(ticket, /<article id="task-COURSE-1"/)
  assert.match(ticket, /<h1 id="task-heading-COURSE-1"[^>]*>Task COURSE-1/)
  assert.match(ticket, /href="#project=COURSE"[^>]*>.*?<span>Back to Tasks<\/span>/)
  assert.doesNotMatch(ticket, /id="queue-heading"|id="now-title"/)
  assert.match(render('#project=COURSE'), /Loading projects…/)
})

test('search mixes result types by relevance and breaks ties by ledger order', () => {
  const hits = [
    { type: 'ticket', ref: 'ticket:1', order: '9007199254740992', score: 1 },
    { type: 'activity', ref: 'activity:2', order: '9007199254740993', score: 1 },
    { type: 'knowledge', ref: 'knowledge:3', order: '8', score: 3 },
    { type: 'ticket', ref: 'ticket:4', order: '9007199254740993', score: 1 },
  ]
  assert.deepEqual(rankSearchHits(hits).map(hit => hit.ref),
    ['knowledge:3', 'ticket:4', 'activity:2', 'ticket:1'])
})

test('a search result ticket returns to the exact query and keeps its project ticket route', () => {
  const query = 'Inventory & taxes 50%?'
  const ticket = render(`#task-COURSE-1?${new URLSearchParams({ 'from-search': query })}`)
  assert.match(ticket, /<article id="task-COURSE-1"/)
  const back = ticket.match(/<a href="([^"]+)" class="navigation-link back-navigation-link back-link">/)?.[1]
  assert.equal(new URLSearchParams(back.slice(1)).get('search'), query)
  assert.doesNotMatch(ticket, /Back to Tasks/)
  assert.match(render(back), /<h1 id="search-results">Results for/)
  const scoped = render(`#task-COURSE-1?${new URLSearchParams({
    'from-search': query, 'search-type': 'ticket', 'search-project': 'COURSE',
  })}`)
  const scopedBack = scoped.match(/<a href="([^"]+)" class="navigation-link back-navigation-link back-link">/)?.[1]?.replaceAll('&amp;', '&')
  assert.deepEqual(Object.fromEntries(new URLSearchParams(scopedBack.slice(1))),
    { search: query, type: 'ticket', project: 'COURSE' })
})

test('ticket owner links preserve the project in full and compact views', () => {
  const task = { id: 42, key: 'COURSE-1', dri: 'Avery' }
  for (const compact of [false, true]) {
    const markup = renderToStaticMarkup(React.createElement(Assignee, { task, compact }))
    assert.match(markup, /href="#dri=Avery&amp;project=COURSE">Avery/)
  }
  const legacy = renderToStaticMarkup(React.createElement(Assignee, { task: { id: 42, dri: 'Avery' } }))
  assert.match(legacy, /href="#dri=Avery&amp;project=T">Avery/)
})

test('a Taskboard ticket returns to Taskboard from a course queue', () => {
  const ticket = renderToStaticMarkup(React.createElement(TaskDetail, {
    id: 42, preferredProject: 'COURSE', session: {},
  }))
  const backLink = ticket.match(/<a href="([^"]+)" class="navigation-link back-navigation-link back-link">/)?.[1]
  assert.equal(backLink, '#project=T')
  assert.match(render(backLink), /Loading projects…/)
})

test('an invalid decision link stays unavailable instead of opening the current ticket form', () => {
  for (const pin of ['decision-request=', 'decision-request=oops', 'decision-request=12&decision-request=13']) {
    const markup = render(`#task-T-7?${pin}`)
    assert.match(markup, /This decision request is unavailable\./)
    assert.doesNotMatch(markup, />Reply</)
  }
  assert.doesNotMatch(render('#task-T-7'), /This decision request is unavailable/)
  assert.doesNotMatch(render('#task-T-7?decision-request=12'), /This decision request is unavailable/)
})

test('Settings remains a separate route alongside the layout views', () => {
  const settings = render('#settings')
  assert.match(settings, /id="settings"[^>]*>Settings/)
  assert.doesNotMatch(settings, /id="queue-heading"|id="now-title"|class="task-detail"/)
})

test('About has its own route and loads the running release', () => {
  const about = render('#about')
  assert.match(about, /id="about">About<\/h1>/)
  assert.match(about, /role="status">.*Loading release information…/)
  assert.doesNotMatch(about, /id="queue-heading"|github\.com\/skyzh\/taskboard\/commit\//)
})

test('the dashboard Inbox tab opens Inbox for all viewers', () => {
  for (const [identity, route] of [
    [{ isHuman: true }, 'inbox'],
    [{ isAgent: true }, 'inbox'],
    [{}, 'inbox'],
  ]) {
    for (const [projectScope, query] of [['COURSE', 'project=COURSE'], ['all', 'scope=all']]) {
      const markup = renderToStaticMarkup(React.createElement(BoardViews, {
        ...identity, current: 'notifications', reportsHref: '#reports', projectScope, showNotifications: true,
      }))
      assert.ok(markup.includes(`href="#${route}?${query}" aria-current="page" class="navigation-link"`))
      assert.match(markup, /<span>Inbox<\/span><\/span><\/a>/)
    }
  }
})

test('a filtered Project log has the Notifications route', () => {
  const agent = '00000000-0000-0000-0000-000000000028'
  for (const kind of ['ready', 'wake']) {
    const fragment = `notifications-log?project=T&status=pending&kind=${kind}&agent=${agent}`
    assert.deepEqual(notificationLogFilters(fragment), { project: 'T', state: 'pending', kind, agent })
    const projectLog = render(`#${fragment}`)
    assert.match(projectLog, /Loading projects…/)
    assert.doesNotMatch(projectLog, /id="queue-heading"/)
  }
})

test('wake evidence keeps request acknowledgment separate from delivery and Start', () => {
  const at = '2026-11-23T02:00:17Z'
  const item = {
    id: 42, task_id: 20, task: 'T-20', kind: 'wake', recipient: 'Avery',
    cue: 'A Ready ticket was assigned to you.', acceptance: 'accepted', acceptance_at: at,
    delivery: 'unknown', next_result: 'no_work', next_at: at,
  }
  const renderWake = fields => renderToStaticMarkup(React.createElement(NotificationLogEntry, { item: { ...item, ...fields } }))
  const accepted = renderWake({})
  assert.match(accepted, /A Ready ticket was assigned to you\./)
  assert.match(accepted, /href="#event-42-log">Source activity<\/a>/)
  assert.match(accepted, /Dispatch<\/dt><dd><span>Accepted<\/span><time [^>]*>[^<]*:00:17/)
  assert.match(accepted, /Delivery method not recorded/)
  assert.match(accepted, /First signed queue check<\/dt><dd><span>No eligible work<\/span><time /)
  assert.doesNotMatch(accepted, /<dt>(Start|Delivery)<|Start activity|Delivered|Acknowledgment activity/)

  const acknowledged = renderWake({ request_acknowledgment: { id: 53, at } })
  assert.match(acknowledged, /Request acknowledgment<\/dt><dd><span>Acknowledged<\/span><time /)
  assert.match(acknowledged, /href="#event-53-log">Acknowledgment activity<\/a>/)
  assert.doesNotMatch(acknowledged, /<dt>(Start|Delivery)<|Not observed/)

  const started = renderWake({
    carrier: 'raft_app', delivery: 'delivered', delivery_at: at, next_result: 'offered', started_at: at, start_event_id: 55,
  })
  assert.match(started, /Raft app event/)
  assert.match(started, /Delivery<\/dt><dd><span>Delivered<\/span><time /)
  assert.match(started, /First signed queue check<\/dt><dd><span>This ticket offered<\/span><time /)
  assert.match(started, /<dt>Start<\/dt><dd><span>Started<\/span><time /)
  assert.match(started, /href="#event-55-log">Start activity<\/a>/)
  assert.match(renderWake({ carrier: 'local_command', next_result: 'different_work', started_at: at }), /Other work started/)
  assert.match(renderWake({ carrier: 'raft_reminder' }), /Raft reminder/)
  assert.match(renderWake({ acceptance: 'unknown', next_result: null }), /Dispatch unconfirmed/)

  const goal = renderWake({
    reason: 'goal_review', carrier: 'raft_app', cue: null, next_result: null, goal_outcome: { id: 57, at },
  })
  assert.match(goal, /Scheduled goal review/)
  assert.match(goal, /Signed outcome recorded/)
  assert.match(goal, /<dt>Dispatch<\/dt><dd><span>Accepted<\/span>/)
  assert.match(goal, /href="#event-57-log">Outcome activity<\/a>/)
  assert.doesNotMatch(goal, /Source activity|<dt>(Start|Delivery)<|Picked up/)
  const unsendable = renderWake({ reason: 'goal_explore', acceptance: 'unsendable', next_result: null })
  assert.match(unsendable, /Cue could not be prepared/)
  assert.doesNotMatch(unsendable, /Raft app event|<dt>Dispatch<|Delivery method not recorded/)
})

test('a restored queue renders the selected filters and the friendly waiting label', () => {
  const queue = renderToStaticMarkup(React.createElement(WorkQueue, {
    filters: { dri: 'Avery', waiting_on: 'raft:human:fixture' },
    listStates: ['waiting'],
    waitingLabel: 'Legal team',
  }))
  assert.match(queue, /type="checkbox" checked=""\/>Waiting<\/label>/)
  assert.match(queue, /value="owner:Avery" selected=""/)
  assert.match(queue, /list="dependencies" value="Legal team"/)
})

test('the Work queue shows the Merge queue with or without legacy deployment data', () => {
  const taskboard = renderToStaticMarkup(React.createElement(WorkQueue, {
    project: 'T', overview: { merge_queue: true, release_queue: {} }, filters: {}, listStates: ['ready'],
  }))
  assert.match(taskboard, /<summary>Merge queue<\/summary>/)
  assert.doesNotMatch(taskboard, /<summary>Deploy queue<\/summary>/)
  assert.match(taskboard, /type="checkbox" checked=""\/>Ready<\/label>/)

  const course = renderToStaticMarkup(React.createElement(WorkQueue, {
    project: 'COURSE', overview: { release_queue: {} }, filters: {},
  }))
  assert.doesNotMatch(course, /<summary>(Merge|Deploy) queue<\/summary>/)
})

test('ticket navigation keeps the origin on retries and hides denied records', () => {
  for (const [resource, visible] of [
    [{ pending: true }, true],
    [{ pending: true, retryError: { status: 503 } }, true],
    [{ error: { status: 401 } }, false],
    [{ pending: true, retryError: { status: 403 } }, false],
    [{ error: { status: 404 } }, false],
  ]) {
    const markup = render('#task-T-7?project=T&from-search=two+words&search-type=ticket&decision-request=19', {
      readResource(path) {
        if (path === '/session') return { data: { actor: { kind: 'portal' } } }
        if (path === '/projects') return { data: { items: [{ prefix: 'T' }], default_project: 'T' } }
        return path === '/tasks/T-7' ? resource : {}
      },
    })
    assert.equal(markup.includes('aria-label="Ticket views"'), visible)
    if (visible) assert.match(markup, /from-search=two\+words&amp;search-type=ticket&amp;decision-request=19&amp;view=progression/)
  }
})

test('record detail keeps empty graph access for readers and long titles start at 70 characters', () => {
  for (const [kind, previewNotice, graph] of [['portal', undefined, true], ['agent', undefined, true], ['portal', 'Demo', false]]) {
    for (const length of [69, 70]) {
      const markup = render('#task-T-7?project=T', {
        previewNotice,
        readResource(path) {
          if (path === '/session') return { data: { actor: { kind, id: kind, name: kind } } }
          if (path === '/projects') return { data: { items: [{ prefix: 'T' }], default_project: 'T' } }
          if (path === '/tasks/T-7') return { data: {
            task: { id: 7, key: 'T-7', title: 'A'.repeat(length), state: 'ready' }, checklist: [], sources: [], workers: [],
          } }
          return {}
        },
      })
      assert.equal(markup.includes('long-ticket-title'), length === 70)
      assert.equal(markup.includes('class="record-relationships"'), graph)
      assert.equal(markup.includes('graph=true&amp;section=record-graph'), graph)
    }
  }
})

test('ticket sources are links only even when the API allows edits', () => {
  for (const [kind, allowed] of [
    ['agent', true], ['human', true], ['portal', true], ['human', false], ['agent', undefined],
  ]) {
    const ticket = sources => render('#task-T-7?project=T&decision-request=19', {
      readResource(path) {
        if (path === '/session') return { data: { actor: { kind, id: kind, name: kind } } }
        if (path === '/projects') return { data: { items: [{ prefix: 'T' }], default_project: 'T' } }
        if (path === '/tasks/T-7') return { data: {
          task: { id: 7, key: 'T-7', title: 'Link evidence', state: 'ready' },
          checklist: [], sources, workers: [], can_add_reference: allowed,
        } }
        return {}
      },
    })
    assert.doesNotMatch(ticket([]), /Add source|Sources · 0|Edit source/)
    const markup = ticket([{ url: 'https://example.org/', label: 'Spec', row_key: 's1' },
      { unavailable: true, label: 'Private file', row_key: 's2' }])
    assert.match(markup, /Sources · 2/)
    assert.doesNotMatch(markup, /Add source|Edit source|Save label/)
    const list = markup.match(/<ul class="evidence-links ticket-source-list".*?<\/ul>/s)[0]
    assert.match(list, /href="https:\/\/example\.org\/".*?>Spec<\/a>/)
    assert.match(list, /Private file/)
    assert.doesNotMatch(list, /<(button|input|form|textarea|select)\b|contenteditable|role="button"/i)
  }
})

test('Reports resolves visible project links regardless of retired preferences', () => {
  for (const briefing of ['true', 'false']) {
    const reads = []
    const readResource = path => {
      if (path === '/session') return { data: { actor: { kind: 'portal' } } }
      if (path === '/projects') return { data: { items: [
        { prefix: 'T', title: 'Taskboard' }, { prefix: 'S', title: 'Support' }, { prefix: 'E', title: 'Empty' },
      ] } }
      if (!path?.endsWith('/links')) return {}
      reads.push(path)
      const prefix = path.split('/')[2]
      return { data: { links: prefix === 'E' ? [] : [{ kind: 'raft', url: 'https://example.org/' + prefix }] } }
    }
    const all = render('', { briefing, readResource })
    assert.deepEqual(reads, ['/projects/T/links', '/projects/S/links', '/projects/E/links'])
    assert.match(all, /Project links for Taskboard.*href="https:\/\/example.org\/T".*Project links for Support.*href="https:\/\/example.org\/S"/)
    assert.doesNotMatch(all, /Project links for Empty/)
    reads.length = 0
    const scoped = render('#reports?project=S', { briefing, readResource })
    assert.deepEqual(reads, ['/projects/S/links'])
    assert.match(scoped, /href="https:\/\/example.org\/S"/)
    assert.doesNotMatch(scoped, /href="https:\/\/example.org\/T"/)
  }
})

test('Highlights renders shared text and unavailable blocks without exposing an editor to readers', async () => {
  const Highlights = (await vite.ssrLoadModule('/src/Highlights.jsx')).default
  const layout = { revision: 4, editable: true, blocks: [
    { id: 'a', type: 'title', width: 3, text: 'Project leads' },
    { id: 'b', type: 'ticket', width: 1, unavailable: true },
  ] }
  globalThis[resourceFixture] = path => {
    if (path) assert.equal(path, '/projects/T/highlights')
    return path ? { data: layout } : {}
  }
  try {
    const render = human => renderToStaticMarkup(React.createElement(Highlights, { project: 'T', human }))
    assert.match(render(false), /Project leads.*Unavailable in this project/)
    assert.doesNotMatch(render(false), /Edit board/)
    assert.match(render(true), /Edit board/)
    layout.editable = false
    assert.doesNotMatch(render(true), /Edit board/)
  } finally {
    delete globalThis[resourceFixture]
  }
})

test('Highlights keeps full remaining counts, scoped links and goal evidence on repeated cards', async () => {
  const Highlights = (await vite.ssrLoadModule('/src/Highlights.jsx')).default
  const pages = Symbol.for('tasks.layout.pages')
  const blocks = ['intro', 'recent', 'recent', 'ticket', 'goal', 'goals'].map((type, id) => ({
    type, id: String(id), width: 1, dri: 'Avery', ticket: type === 'ticket' ? 'T-8' : 'T-9',
  }))
  const goal = { ticket: 'T-9', owner: 'Avery', title: 'Ship', state: 'open', description: 'Release notes',
    health_status: 'at_risk', assessment: { reason: 'Needs testing', next_action: 'Check deployment', at: '2026-12-15T10:00:00Z', event_id: 42 } }
  const tasks = [1, 2, 3].map(id => ({ id, key: 'T-' + id, title: 'Work ' + id, state: 'in_progress', dri: 'Avery' }))
  globalThis[pages] = path => path === '/tasks/T-8/activity'
    ? { data: { items: [{ id: 77, at: '2026-12-15T10:00:00Z', headline: 'Updated scope' }] } }
    : path ? { data: { items: [{ owner: 'Avery', tasks, task_count: 14, recent_outcomes: [] }] } } : {}
  globalThis[resourceFixture] = path => ({ data: {
    '/projects/T/highlights': { blocks, editable: true },
    '/reporting-lines?project=T': { items: [
      { key: 'Sam', project: 'T', kind: 'human', profile: { name: 'Sam', avatar_url: '/sam.png' } },
      { key: 'Avery', project: 'T', kind: 'team_dri', reports_to: 'Sam', profile: { name: 'Avery', kind: 'agent', short_role: 'Project lead' } },
    ] },
    '/tasks/T-8': { task: { id: 8, title: 'Archived', state: 'done', context: { closure: {} } } },
    '/tasks/T-9/goal': { goal }, '/goals?project=T': { items: [goal] },
    '/reports/goal-activity?project=T': { items: [] },
  }[path] })
  try {
    const html = renderToStaticMarkup(React.createElement(Highlights, { project: 'T', human: true }))
    assert.doesNotMatch(html, /<button|Last reported unknown|Show all/)
    assert.equal(html.match(/href="#dri=Avery&amp;project=T">More \(11\)/g)?.length, 2)
    assert.equal(html.match(/<h3>Avery<\/h3><span class="highlight-intro">Project lead/g)?.length, 3)
    assert.match(html, /Tasks<.*Goals<.*Outcomes<.*Activity<.*View More about Avery/)
    assert.match(html, /highlight-kind">Task.*highlight-kind">Goal/)
    const recentCards = [...html.matchAll(/data-type="recent"[^>]*>(.*?)<\/article>/g)]
    assert.ok(recentCards.length)
    for (const [, card] of recentCards) assert.doesNotMatch(card, /class="assignee"/)
    assert.match(html, /Closed.*Archived.*#event-77-log.*Updated scope/)
    assert.match(html, /At risk.*Needs testing.*Release notes.*Check deployment/)
    blocks.push({ type: 'work', id: 'team', width: 1, dri_group: 'reports:Sam' })
    const renderTeam = () => renderToStaticMarkup(React.createElement(Highlights, { project: 'T', human: true }))
    assert.match(renderTeam(), /Reports to .*src="\/sam.png".* Sam<\/p>/)
    globalThis[pages] = () => ({ data: { items: [] } })
    assert.doesNotMatch(renderTeam(), /Reports to/)
  } finally {
    delete globalThis[pages]
    delete globalThis[resourceFixture]
  }
})

test('Inbox segments preserve order, show the next priority and expose a return at the end', async () => {
  const { InboxPreview } = await vite.ssrLoadModule('/src/InboxPreview.jsx')
  const render = rows => renderToStaticMarkup(React.createElement(InboxPreview, { rows, current: rows[0], next: rows[1], returnHref: '#inbox' }))
  const html = render([
    { kind: 'request', type: 'question', id: 4, item: { task_title: 'Approve copy' }, effective_priority: 'high' },
    { kind: 'request', type: 'fyi', id: 3, item: { task_title: 'Delivery' } },
  ])
  assert.match(html, /1. Ask, Approve copy, high priority.*2. FYI, Delivery, normal priority/)
  assert.match(html, /aria-current="step".*1. Ask/)
  assert.match(html, /Up next · FYI.*Delivery.*normal priority/)
  assert.match(render([]), /End of this pass/)
})

test('Ongoing uses snapshot time for ages and places current work above Now even at equality', t => {
  const at = '2026-12-14T18:00:00Z'
  t.mock.method(Date, 'now', () => Date.parse(at) - 300_000)
  t.mock.method(performance, 'now', () => 1000)
  const markup = render('#reports?view=home', {
    readResource(path) {
      if (path === '/session') return { data: { actor: { kind: 'portal' } } }
      if (path === '/projects') return { data: { items: [{ prefix: 'T' }] } }
      if (!path?.startsWith('/reports/ongoing?')) return {}
      return { data: { server_now: at, tasks: { items: [
        { id: 1, key: 'T-1', state: 'waiting', title: 'Scheduled', context: { review_after: at } },
        { id: 2, key: 'T-2', state: 'in_progress', title: 'Current', at, reported_progress: { at } },
        { id: 3, key: 'T-3', state: 'ready', title: 'Ready', at },
        { id: 4, key: 'T-4', state: 'waiting', title: 'Untimed', waiting_since: '2026-12-14T17:58:00Z' },
      ] } } }
    },
  })
  const [past, future] = markup.split('id="timeline-now"')
  assert.match(past, /data-ticket-key="T-2".*Reported .*just now/s)
  for (const id of [1, 3, 4]) assert.ok(future.includes('data-ticket-key="T-' + id + '"'))
  assert.match(future, /Waiting for 2 minutes/)
})
