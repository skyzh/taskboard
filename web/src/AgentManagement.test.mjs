import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

let vite
let AppDelivery
let ProjectDelivery
let RecoveryStatus

before(async () => {
  vite = await createServer({
    root: fileURLToPath(new URL('..', import.meta.url)),
    configFile: false,
    optimizeDeps: { noDiscovery: true },
    server: { middlewareMode: true, ws: false, hmr: false, watch: null },
  })
  ;({ AppDelivery, ProjectDelivery, RecoveryStatus } = await vite.ssrLoadModule('/src/AgentManagement.jsx'))
})

after(() => vite?.close())

test('labels the exact Start without crediting the offered ticket when other work started', () => {
  const at = '2030-04-01T16:00:00Z'
  const attempt = {
    id: 42, task: 'T-1', task_id: 1, acceptance: 'accepted', carrier: 'raft_app',
    acceptance_at: at, delivery: 'delivered', started_at: at, start_event_id: 44, reason: 'ready',
  }
  function render(next_result) {
    return renderToStaticMarkup(React.createElement(AppDelivery, {
      project: 'T', agent: 'sample', data: { cues: [], latest: { ...attempt, next_result } },
    }))
  }

  const matched = render('offered')
  assert.match(matched, /<dt>Signed pickup<\/dt>/)
  assert.match(matched, /href="#event-44-log/)
  const different = render('different_work')
  assert.match(different, /<dt>Other work started<\/dt>/)
  assert.match(different, /href="#event-44-log/)
  assert.doesNotMatch(different, /Signed pickup/)
})

test('opens wake diagnostics for the same agent and project, regardless of the latest wake', () => {
  const review = {
    id: 'goal:1', reason: 'goal_review', task: 'T-1', task_id: 1,
    acceptance: 'accepted', acceptance_at: '2030-04-01T16:00:00Z',
  }
  for (const latest of [undefined, review]) {
    const markup = renderToStaticMarkup(React.createElement(AppDelivery, {
      project: 'T', agent: 'sample', data: { cues: [], latest },
    }))
    assert.match(markup, /href="#activity\?action=wake&amp;wake_status=all&amp;actor=sample&amp;project=T">Wake diagnostics/)
  }
})

test('keeps the prior signed pickup visible after opening a later accepted offer', () => {
  const pickup = { ticket: 'T-1', event_id: 42, at: '2030-04-01T16:00:00Z' }
  const later = '2030-04-01T16:01:00Z'
  const row = {
    agent: 'sample',
    pickup,
    app_delivery: {
      cues: [],
      latest: { id: 43, task: 'T-2', acceptance: 'accepted', carrier: 'raft_app', acceptance_at: later },
      last_signed_activity: { ticket: 'T-2', at: later },
    },
  }
  function render() {
    return renderToStaticMarkup(React.createElement(ProjectDelivery, { row, project: 'T' }))
  }

  const opened = render()
  assert.match(opened, /Last verified signed wake activity/)
  assert.match(opened, /Last verified pickup.*href="#event-42-log/)
  assert.match(opened, /<dt>Delivery<\/dt><dd>Unconfirmed<\/dd>/)
  assert.doesNotMatch(opened, /<dt>Signed pickup<\/dt>/)

  row.app_delivery.last_signed_activity = pickup
  assert.doesNotMatch(render(), /Last verified pickup/)
})

test('project evidence never substitutes for board or Idle recovery status', () => {
  const paused_at = '2030-04-01T16:00:00Z'
  function render(paused, splitRecovery = false) {
    const row = {
      agent: 'sample', app_delivery: { cues: [] },
      app_pause: { paused, accepted_count: paused ? 4 : 0, paused_at: paused ? paused_at : null },
    }
    return renderToStaticMarkup(React.createElement(ProjectDelivery, { row, project: 'T', splitRecovery }))
  }

  const project = render(true)
  assert.match(project, /Wake diagnostics for T/)
  assert.match(project, /These records cover this project only/)
  assert.match(project, /T delivery paused/)
  assert.match(project, /No recent dispatch is shown for this project/)
  assert.doesNotMatch(project, /no dispatch record for this agent/)
  assert.match(project, /4 accepted notifications since the last reset/)
  assert.ok(project.includes(paused_at))
  assert.doesNotMatch(project, /across projects|without signed work|Resume/)
  for (const other of [render(false), render(true, true)]) {
    assert.doesNotMatch(other, /delivery paused|accepted notifications|2030-04-01/)
  }
})

test('distinguishes the final response window, pause and reset without exposing other backlog projects', () => {
  const at = '2030-04-01T16:00:00Z'
  const row = {
    runtime: { state: 'running', observed_at: at },
    delivery: { state: 'enabled' },
    recovery: { remaining: 0, paused: false, pause_deadline: at },
    backlog: [
      { project: 'T', episode: 12, accepted: false },
      { project: 'OTHER', episode: 57, accepted: true, accepted_at: at },
    ],
  }
  const render = () => renderToStaticMarkup(React.createElement(RecoveryStatus, { row, project: 'T' }))
  const before = render()
  assert.match(before, /0 attempts remaining.*series with the most wakes.*final response window/)
  assert.match(before, /Quiet Inbox delivery continues/)
  assert.match(before, /T backlog wake #12.*Pending/)
  assert.doesNotMatch(before, /OTHER|Paused since/)
  row.recovery = { remaining: 0, paused: true, paused_at: at }
  assert.match(render(), /Paused since/)
  row.recovery = { remaining: 3, latest_recovery_at: at, reset_kind: 'signed_work' }
  row.recovery.last_exhausted = { project: 'OTHER', ticket: 'OTHER-8', at }
  assert.doesNotMatch(render(), /OTHER-8/)
  row.recovery.last_exhausted = { project: 'T', ticket: 'T-9', at }
  assert.match(render(), /Most recent limit reached by T-9/)
  row.backlog[0].accepted = true
  assert.match(render(), /3 attempts remaining.*Signed work reset recovery.*Accepted \(time unknown\)/)
  row.backlog[0].accepted_at = '2030-04-01T15:58:00Z'
  assert.ok(render().includes(row.backlog[0].accepted_at))
  row.runtime.state = 'unknown'
  assert.match(render(), /No current worker report/)
  assert.doesNotMatch(render(), /Pending|Accepted|remaining/)
  row.delivery.state = 'off'
  assert.equal(render(), '')
})
