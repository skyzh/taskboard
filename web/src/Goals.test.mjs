import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

let vite
let GoalRuns
let GoalSchedules

before(async () => {
  vite = await createServer({
    root: fileURLToPath(new URL('..', import.meta.url)),
    configFile: false,
    optimizeDeps: { noDiscovery: true },
    server: { middlewareMode: true, ws: false, hmr: false, watch: null },
  })
  ;({ GoalRuns, GoalSchedules } = await vite.ssrLoadModule('/src/Goals.jsx'))
})

after(() => vite?.close())

test('Goal run history counts Review and Advance by day with a single count for a combined run', () => {
  const completed = '2030-04-03T12:00:00Z'
  const runs = [
    { key: 'advance', action: 'advance', started_at: completed, completed_at: completed },
    { key: 'review', action: 'review', completed_at: completed },
    { key: 'combined', action: 'review', includes_advance: true, completed_at: completed },
    { key: 'missed', action: 'review', missed_at: '2030-04-04T12:00:00Z' },
  ]
  const html = renderToStaticMarkup(React.createElement(GoalRuns, { runs, finished: true, hasReviewHistory: true }))
  assert.match(html, /aria-label="Review and Advance runs by day"/)
  assert.match(html, /aria-label="Apr 3, 2030, 3 goal runs"/)
  assert.match(html, /aria-label="Apr 4, 2030, 0 goal runs"/)
  assert.match(html, /<summary>Run details<\/summary>/)
  for (const label of ['Advance', 'Review', 'Advance with Review']) assert.ok(html.includes(`<h3>${label}</h3>`))
  const reviewOnly = renderToStaticMarkup(React.createElement(GoalRuns, {
    runs: [runs[1]], finished: true, hasReviewHistory: true,
  }))
  assert.match(reviewOnly, /aria-label="Apr 3, 2030, 1 goal run"/)
  assert.match(reviewOnly, /<summary>Run details<\/summary>.*<h3>Review<\/h3>/)
})

test('a combined run counts once on its start day even if it finishes the next day', () => {
  const combined = { key: 'combined', action: 'review', includes_advance: true, started_at: '2030-04-03T12:00:00Z' }
  const completedAt = '2030-04-04T12:00:00Z'
  const missed = { key: 'missed', action: 'review', missed_at: completedAt }
  for (const run of [combined, { ...combined, completed_at: completedAt }]) {
    const html = renderToStaticMarkup(React.createElement(GoalRuns, { runs: [run, missed], finished: true }))
    assert.match(html, /aria-label="Apr 3, 2030, 1 goal run"/)
    assert.match(html, /aria-label="Apr 4, 2030, 0 goal runs"/)
  }
})

const review = {
  schedule_id: 'G-1-review', action: 'review', state: 'active', cadence: 'daily',
  local_time: '09:30', time_zone: 'America/Los_Angeles', legacy_ticket: 'T-1',
}
const native = {
  schedule_id: 'S-1', action: 'review', state: 'active', cadence: 'daily',
  local_time: '10:30', time_zone: 'America/Los_Angeles',
}

function content(schedules, canEdit = true, signedIn = true, goal = {}) {
  return renderToStaticMarkup(React.createElement(GoalSchedules, {
    goal: { ...goal, can_edit: canEdit, schedules }, signedIn,
  }))
}

test('shows saved schedules without editing controls even for the signed owner', () => {
  const html = content([review, native])
  assert.match(html, /href="#task-T-1">Review schedule on T-1<\/a>/)
  assert.match(html, /Daily at <time dateTime="10:30">10:30<\/time> PT/)
  assert.doesNotMatch(html, /<summary>(Edit|Add) schedule<\/summary>/)
  const reader = content([review, native], false)
  assert.match(reader, /href="#task-T-1">Review schedule on T-1<\/a>/)
  assert.doesNotMatch(reader, /Who advances the goal|Keep exploring when idle/)
  assert.doesNotMatch(reader, /<summary>(Edit|Add) schedule<\/summary>/)
  const publicGoal = content([review, { ...native, time_zone: 'America/New_York' }], false, false)
  assert.match(publicGoal, /Daily at <time dateTime="09:30">09:30<\/time> PT<\/dd>/)
  assert.match(publicGoal, /Daily at <time dateTime="10:30">10:30<\/time> America\/New_York<\/dd>/)
  assert.doesNotMatch(publicGoal, /<dt>Time zone<\/dt>/)
  assert.doesNotMatch(publicGoal, /Review schedule on T-1|<summary>(Edit|Add) schedule<\/summary>/)
})

test('native Advance implies Advance and Review and only active schedules show Next run', () => {
  const anchor = '2030-04-01T18:00:00Z'
  const next = '2030-04-02T18:00:00Z'
  const advance = { ...native, action: 'advance', next_at: next }
  const paused = { ...native, schedule_id: 'S-2', state: 'paused', cadence: 'interval',
    time_zone: 'America/New_York', cadence_hours: 6, anchor_at: anchor, next_at: next }
  const interval = { ...paused, schedule_id: 'S-3', state: 'active' }
  const html = content([advance, paused, interval], false, true, { owner: 'Avery' })
  assert.match(html, /Saved schedule<\/dt><dd>Advance and Review<\/dd>/)
  assert.doesNotMatch(html, /Who advances the goal/)
  assert.match(html, /Advance · Active.*Next run<\/dt><dd><time dateTime="2030-04-02T18:00:00Z"/)
  assert.match(html, /Review · Paused.*?Every 6 hours<div class="schedule-muted">Since <time dateTime="2030-04-01T18:00:00Z"/)
  assert.match(html, /Review · Active.*?Next run<\/dt><dd><time dateTime="2030-04-02T18:00:00Z"[^>]*>[^<]+<\/time><div class="schedule-muted">Since <time dateTime="2030-04-01T18:00:00Z"/)
  assert.doesNotMatch(html, /<dt>(Time zone|First run)<\/dt>/)
  assert.equal((html.match(/Next run<\/dt>/g) || []).length, 2)

  const idle = content([], false, true, { owner: 'Avery', idle_advance: { enabled: true } })
  assert.match(idle, /Saved schedule<\/dt><dd>Advance and Review<\/dd>.*Advance cadence<\/dt><dd>Keep exploring when idle<\/dd>/)
  assert.doesNotMatch(idle, /No schedules yet|Next run|<summary>Add schedule<\/summary>/)
})

test('saved Review-only setups stay visible without a work setup form', () => {
  const reviewSetup = { advance_mode: null, review: { local_time: '08:30', time_zone: 'America/Los_Angeles' } }
  for (const advance_owner of [undefined, null, 'others', 'agent']) {
    const goal = { owner: 'Avery', work_setup: { ...reviewSetup, advance_owner } }
    const html = content([review], false, true, { ...goal, can_edit_work_setup: true })
    assert.match(html, /Saved schedule<\/dt><dd>Review only<\/dd>/)
    assert.doesNotMatch(html, /Edit Goal schedule|<select|Advance cadence/)
    assert.doesNotMatch(content([review], true, true, goal), /Edit Goal schedule/)
  }
  const combined = content([review], false, true, {
    work_setup: { ...reviewSetup, advance_mode: 'with_review' }, can_edit_work_setup: true,
  })
  assert.match(combined, /Saved schedule<\/dt><dd>Advance and Review<\/dd>.*Advance cadence<\/dt><dd>With scheduled Review<\/dd>/)
  assert.doesNotMatch(combined, /Edit Goal schedule|<select/)
  assert.doesNotMatch(content([review]), /Edit Goal schedule/)
  assert.match(content([{ ...review, superseded: true }]), /Review · Superseded.*Review schedule on T-1/)
})

test('review-only setup hides the prior paused Advance for owners and readers', () => {
  const pausedAdvance = { ...native, action: 'advance', state: 'paused' }
  const setup = { advance_owner: 'others', advance_mode: null }
  for (const canEdit of [false, true]) {
    const html = content([review, pausedAdvance], canEdit, true, { work_setup: setup })
    assert.match(html, /Review only.*Review · Active/)
    assert.doesNotMatch(html, /Advance · Paused/)
  }
  assert.match(content([review, pausedAdvance], false, true, {
    work_setup: { advance_owner: 'agent', advance_mode: 'daily' },
  }), /Advance · Paused/)
  for (const advance_owner of [null, 'agent']) {
    const legacy = content([review, pausedAdvance], true, true, {
      work_setup: { advance_owner, advance_mode: null },
    })
    assert.match(legacy, /Saved schedule<\/dt><dd>Review only<\/dd>/)
    assert.match(legacy, /Advance · Paused/)
  }
  const independent = content([review, { ...pausedAdvance, state: 'active' }], false, true, { work_setup: setup })
  assert.match(independent, /Saved schedule<\/dt><dd>Advance and Review<\/dd>.*Advance · Active/)
})

test('saved idle setup distinguishes bounded and unbounded exploration', () => {
  const setup = { advance_owner: 'agent', advance_mode: 'idle', stopping_criterion: null }
  const goal = { owner: 'Avery', legacy_ticket: 'T-1', work_setup: setup, can_edit_work_setup: true }
  const unbounded = content([review], true, true, goal)
  assert.match(unbounded, /Saved schedule<\/dt><dd>Advance and Review<\/dd>.*Advance cadence<\/dt><dd>Keep exploring when idle<\/dd>/)
  assert.doesNotMatch(unbounded, /Keep exploring until|Edit Goal schedule/)

  const bounded = { ...goal, work_setup: { ...setup, stopping_criterion: 'Verify all three results.' } }
  for (const html of [content([review], true, true, bounded), content([review], false, false, bounded)]) {
    assert.match(html, /Advance cadence<\/dt><dd>Keep exploring when idle with a stop condition<\/dd>/)
    assert.match(html, /Keep exploring until<\/dt><dd>Verify all three results\.<\/dd>/)
    assert.doesNotMatch(html, /Edit Goal schedule|name="stopping_criterion"/)
  }
})
