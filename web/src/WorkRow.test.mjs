import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const task = {
  id: 43,
  key: 'COURSE-4',
  title: 'Review the release',
  state: 'in_progress',
  note: 'Check the rollback plan.',
  checklist_completed: 2,
  checklist_total: 5,
}

let vite
let TaskRow
let PriorityCue
before(async () => {
  vite = await createServer({
    root: fileURLToPath(new URL('..', import.meta.url)),
    configFile: false,
    optimizeDeps: { noDiscovery: true },
    server: { middlewareMode: true, hmr: false, ws: false, watch: null },
  })
  TaskRow = (await vite.ssrLoadModule('/src/WorkRow.jsx')).TaskRow
  PriorityCue = (await vite.ssrLoadModule('/src/PriorityCue.jsx')).default
})
after(() => vite?.close())

test('task rows use text for priority and retain the full ticket and step', () => {
  const cases = [['high', 'High'], ['normal'], ['low', 'Low'], [undefined]]
  for (const compactQueue of [false, true]) {
    for (const [priority, label] of cases) {
      const row = renderToStaticMarkup(React.createElement(TaskRow, {
        task: { ...task, priority }, owner: false, compactQueue,
      }))
      if (label) {
        assert.match(row, new RegExp(`<span class="priority-cue" data-priority="${priority}"><span class="visually-hidden">Priority </span>${label}</span>`))
      } else {
        assert.doesNotMatch(row, /priority-cue|Priority Normal/)
      }
      assert.doesNotMatch(row, /task-priority-(strip|segment)/)
      assert.match(row, /href="#task-COURSE-4"/)
      assert.match(row, /Check the rollback plan/)
    }
  }
  assert.equal(renderToStaticMarkup(React.createElement(PriorityCue, { priority: 'unexpected' })), '')
})

test('Reports read status, ticket and step in order, with waiting context after the step', () => {
  const render = (record, report) => renderToStaticMarkup(React.createElement(TaskRow, {
    task: record, owner: false, report,
  }))
  const waiting = { ...task, priority: 'high', state: 'waiting', wait_kind: 'person', waiting_on: 'Morgan' }
  for (const report of ['summary', true]) {
    for (const [record, label] of [[task, 'In progress'], [waiting, 'Waiting']]) {
      const row = render(record, report)
      const status = `class="report-work-status"><span class="status ${record.state}">${label}</span>`
      const title = 'href="#task-COURSE-4"'
      const note = 'Check the rollback plan.'
      assert.ok(row.includes(status) && row.includes(title) && row.includes(note))
      assert.ok(row.indexOf(status) < row.indexOf(title) && row.indexOf(title) < row.indexOf(note))
      assert.equal(row.split(`class="status ${record.state}"`).length, 2)
      if (record === waiting) {
        assert.ok(row.indexOf('Priority') > row.indexOf(title))
        const dependency = 'Waiting on <strong>Morgan</strong>'
        assert.ok(row.indexOf(dependency) > row.indexOf(note))
      }
    }
  }
  const summary = render(waiting, 'summary')
  assert.match(summary, /class="priority-cue" data-priority="high"><span[^>]+>Priority <\/span>High<\/span>/)
  assert.doesNotMatch(summary, /task-priority-strip/)
  assert.doesNotMatch(render(task, 'summary'), /priority-cue|Priority Normal/)
})

test('Waiting rows distinguish exact ticket triggers and unavailable prerequisites', () => {
  const waiting = { ...task, state: 'waiting' }
  const blockers = { tickets: [{ id: 44, key: 'COURSE-5', state: 'in_progress' }] }
  const render = fields => renderToStaticMarkup(React.createElement(TaskRow, {
    task: { ...waiting, ...fields }, owner: false,
  }))
  const done = render({ blockers, wait_trigger: { kind: 'done' } })
  assert.match(done, /Waiting for Done.*href="#task-COURSE-5"/)
  const step = render({ blockers, wait_trigger: { kind: 'checklist', step: { position: 2, label: 'Export verified' } } })
  assert.match(step, /Waiting for a checklist step.*Step 2\. Export verified/)
  const activity = render({ blockers, wait_trigger: { kind: 'ticket_activity', condition: 'Two signed views match.' } })
  assert.match(activity, /Waiting for new activity.*href="#task-COURSE-5".*Two signed views match\./)
  const unavailable = render({ wait_trigger: { kind: 'unavailable' } })
  assert.match(unavailable, /Prerequisite unavailable/)
  assert.doesNotMatch(unavailable, /COURSE-5/)
})

test('Summary shows current steps and waiting context for old and fresh progress reports', () => {
  const old = '2026-11-24T21:59:59Z'
  const fresh = '2026-11-24T23:00:00Z'
  const human = { kind: 'human' }
  const local = { kind: 'agent', dri_kind: 'local' }
  const team = { kind: 'agent', dri_kind: 'team' }
  const render = (profile, at, state) => renderToStaticMarkup(
    React.createElement(TaskRow, {
      task: {
        ...task, state, dri_profile: profile, reported_progress: at && { id: 71, at },
        ...(state === 'waiting' && { wait_kind: 'person', waiting_on: 'Morgan' }),
      },
      owner: false, report: 'summary',
    }),
  )
  for (const [profile, at, state] of [
    [human, old, 'in_progress'], [local, old, 'waiting'], [local, fresh, 'waiting'],
    [human, null, 'in_progress'], [undefined, old, 'in_progress'], [team, old, 'in_progress'],
  ]) {
    const row = render(profile, at, state)
    assert.doesNotMatch(row, /<details|Current step and context/)
    assert.match(row, /Check the rollback plan/)
    if (state === 'waiting') assert.match(row, /Waiting on <strong>Morgan<\/strong>/)
    if (at) {
      assert.match(row, state === 'waiting' ? /Progress last reported/ : /Last reported/)
      assert.match(row, /href="#event-71-log"/)
      assert.ok(row.includes(`dateTime="${at}"`))
    } else {
      assert.match(row, /Last reported unknown/)
    }
  }
})

test('a source row links to a peer request using its stored ticket reference', () => {
  for (const key of ['T-31', 'COURSE-12']) {
    const row = renderToStaticMarkup(React.createElement(TaskRow, {
      task: { ...task, context: { peer_ask_ticket: key } }, owner: false,
    }))
    assert.match(row, new RegExp(`Peer request <a href="#task-${key}">`))
  }
})

test('Summary places one current status first and the requester and source after the handoff', () => {
  const note = 'Resume after the operator restores access.'
  const askedAt = '2026-11-24T21:59:59Z'
  const render = record => renderToStaticMarkup(React.createElement(TaskRow, {
    task: record, owner: false, report: 'summary',
  }))
  for (const [state, phase, label] of [
    ['ready', 'asked', 'Ready'],
    ['ready', 'in_progress', 'Ready'],
    ['in_progress', 'in_progress', 'In progress'],
    ['waiting', 'in_progress', 'Waiting'],
    ['parked', 'asked', 'Parked'],
    ['parked', 'in_progress', 'Parked'],
  ]) {
    const record = { ...task, state, note }
    const status = `class="status ${state}">${label}<`
    const title = 'href="#task-COURSE-4"'
    const source = 'Request for <a href="#task-COURSE-2">'
    const html = render({ ...record, peer_request: {
      phase, requester: 'Avery', source_key: 'COURSE-2', asked_at: askedAt,
    } })
    const order = [status, title, note, 'Responding to Avery’s request', source].map(text => html.indexOf(text))
    assert.ok(order.every((at, index) => at > (order[index - 1] ?? -1)), html)
    assert.equal(html.match(/class="status /g)?.length, 1)
    if (phase === 'asked') assert.match(html, new RegExp(askedAt))

    const ordinary = render(record)
    assert.ok(ordinary.indexOf(status) < ordinary.indexOf(title))
    assert.doesNotMatch(ordinary, /Responding to|Request for/)
    if (state !== 'parked') assert.match(ordinary, /Resume after the operator restores access\./)
  }
})

test('the agent report expands update and evidence by default', () => {
  const row = renderToStaticMarkup(React.createElement(TaskRow, {
    task: { ...task, event_id: 42 }, owner: false, report: 'agent',
  }))
  assert.match(row, /<details class="report-details" open=""><summary[^>]*>Update and evidence/)
})

test('checklist counts remain visible and the report checklist remains an accessible disclosure', () => {
  const row = renderToStaticMarkup(React.createElement(TaskRow, { task, owner: false, report: true }))
  assert.match(row, /<button[^>]+aria-expanded="false"[^>]+aria-controls="row-checklist-43"[^>]+aria-label="Checklist for COURSE-4, 2 of 5 complete"/)
  assert.match(row, /<progress[^>]+value="2"[^>]+max="5"[^>]+aria-valuetext="2 of 5 complete"/)
  assert.match(row, />2\/5</)
  assert.match(row, /Check the rollback plan/)
  assert.match(row, /id="row-checklist-43" hidden/)
  const empty = renderToStaticMarkup(React.createElement(TaskRow, {
    task: { ...task, checklist_completed: 0, checklist_total: 0 }, owner: false, report: true,
  }))
  assert.doesNotMatch(empty, /<progress|class="task-checklist"/)
})

test('checklist progress counts resolved outcomes without counting them as complete', () => {
  const row = renderToStaticMarkup(React.createElement(TaskRow, {
    task: { ...task, checklist_resolved: 4, checklist_skipped: 1, checklist_canceled: 1 },
    owner: false, report: true,
  }))
  assert.match(row, /aria-label="Checklist for COURSE-4, 2 of 5 complete, 1 skipped, 1 canceled"/)
  assert.match(row, /<progress[^>]+value="4"[^>]+max="5"[^>]+aria-valuetext="2 of 5 complete, 1 skipped, 1 canceled"/)
  assert.match(row, />4\/5 resolved</)
})

test('Reports shows the exact receipt and prompts only the owner of an older step', () => {
  const result = {
    ...task, at: '2026-11-21T07:42:10Z', release_after_step: true,
    release_result: { status: 'released', at: '2026-11-21T07:43:11Z', release_number: 8,
      receipt_url: 'https://example.test/receipts/8' },
  }
  const show = (record, ownReport) => renderToStaticMarkup(React.createElement(TaskRow, {
    task: record, owner: false, report: true, ownReport,
  }))
  const owned = show(result, true)
  assert.match(owned, /Check the rollback plan/)
  assert.match(owned, /Step updated <span[^>]*><button[^>]*aria-describedby="[^"]+"[^>]*><time[^>]+dateTime="2026-11-21T07:42:10Z"/)
  assert.match(owned, /Released in #8<\/strong><span class="relative-time"><button[^>]+><time[^>]+dateTime="2026-11-21T07:43:11Z"/)
  assert.match(owned, /href="https:\/\/example.test\/receipts\/8">Release receipt/)
  assert.match(owned, /Review your next step/)
  assert.doesNotMatch(show(result, false), /Review your next step/)
  assert.doesNotMatch(show({ ...result, release_after_step: false }, true), /Review your next step/)
  const rolledBack = show({ ...result, release_result: { ...result.release_result, status: 'rolled_back',
    release_number: null } }, true)
  assert.match(rolledBack, /Rolled back/)
  assert.doesNotMatch(rolledBack, /Released in #/)
})

test('current work links owner progress independently of activity across all task rows', () => {
  const at = '2026-11-24T21:59:59Z'
  for (const props of [{}, { compactQueue: true }, { report: true }, { report: 'summary' }, { showStatus: false }]) {
    for (const profile of [{ kind: 'human' }, { dri_kind: 'local' }, { dri_kind: 'team' }]) {
      const render = (progress, state = 'in_progress') => renderToStaticMarkup(React.createElement(TaskRow, {
        ...props, task: { ...task, state, dri_profile: profile, last_activity_at: '2026-11-26T22:00:00Z',
          reported_progress: progress, local_watcher: profile.dri_kind === 'local' ? 'ready_only' : undefined },
      }))
      const row = render({ id: 51, at })
      assert.equal(row.match(/Last reported/g)?.length, 1)
      assert.match(row, /href="#event-51-log".*dateTime="2026-11-24T21:59:59Z"/)
      assert.equal(row.includes('Watcher handles Ready asks only'), profile.dri_kind === 'local')
      for (const missing of [undefined, null, { at }]) {
        assert.match(render(missing), /Last reported unknown/)
        assert.doesNotMatch(render(missing), /#event-undefined/)
      }
      assert.doesNotMatch(render(undefined, 'ready'), /Last reported/)
    }
  }
})

test('an active blocker links its own report only in the board', () => {
  const blocked = { ...task, state: 'waiting', blockers: { tickets: [{
    id: 17, key: 'T-17', state: 'in_progress', reported_progress: { id: 72, at: '2026-11-24T21:59:59Z' },
  }] } }
  const render = publicPreview => renderToStaticMarkup(React.createElement(TaskRow, { task: blocked, publicPreview }))
  assert.match(render(false), /T-17.*Last reported.*href="#event-72-log"/)
  assert.doesNotMatch(render(true), /Last reported|event-72-log/)
})
