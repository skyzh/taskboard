import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

let vite
let GoalSchedules

before(async () => {
  vite = await createServer({
    root: fileURLToPath(new URL('..', import.meta.url)),
    configFile: false,
    optimizeDeps: { noDiscovery: true },
    server: { middlewareMode: true, ws: false, hmr: false, watch: null },
  })
  ;({ GoalSchedules } = await vite.ssrLoadModule('/src/Goals.jsx'))
})

after(() => vite?.close())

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
    goal: { ...goal, can_edit: canEdit, schedules }, path: '/goals/G-1', onChanged() {}, signedIn,
  }))
}

test('links a ticket-owned Review to its schedule control and keeps native schedule editing', () => {
  const html = content([review, native])
  assert.match(html, /href="#task-T-1">Review schedule on T-1<\/a>/)
  assert.equal((html.match(/<summary>Edit schedule<\/summary>/g) || []).length, 1)
  assert.match(html, /<summary>Add schedule<\/summary>/)
  assert.doesNotMatch(content([review]), /<summary>Edit schedule<\/summary>/)
  const reader = content([review, native], false)
  assert.match(reader, /href="#task-T-1">Review schedule on T-1<\/a>/)
  assert.doesNotMatch(reader, /Who advances the goal|Continuously when idle/)
  assert.doesNotMatch(reader, /<summary>(Edit|Add) schedule<\/summary>/)
  const publicGoal = content([review, native], false, false)
  assert.match(publicGoal, /Daily at <time dateTime="09:30">09:30<\/time>/)
  assert.doesNotMatch(publicGoal, /Review schedule on T-1|<summary>(Edit|Add) schedule<\/summary>/)
})

test('saved Advance shows its owner and an interval schedule keeps its time zone when paused', () => {
  const anchor = '2030-04-01T18:00:00Z'
  const next = '2030-04-02T18:00:00Z'
  const advance = { ...native, action: 'advance', next_at: next }
  const paused = { ...native, schedule_id: 'S-2', state: 'paused', cadence: 'interval',
    time_zone: 'America/New_York', cadence_hours: 6, anchor_at: anchor, next_at: next }
  const html = content([advance, paused], false, true, { owner: 'Avery' })
  assert.match(html, /Who advances the goal<\/dt><dd>.*Avery/)
  assert.match(html, /Advance · Active.*Next run<\/dt><dd><time dateTime="2030-04-02T18:00:00Z"/)
  assert.match(html, /Review · Paused.*Every 6 hours<\/dd>.*Time zone<\/dt><dd>America\/New_York<\/dd>.*First run<\/dt><dd><time dateTime="2030-04-01T18:00:00Z"/)
  assert.equal((html.match(/Next run<\/dt>/g) || []).length, 1)

  const idle = content([], false, true, { owner: 'Avery', idle_advance: { enabled: true } })
  assert.match(idle, /Who advances the goal<\/dt><dd>.*Avery.*Idle Advance<\/dt><dd>Continuously when idle<\/dd>/)
  assert.doesNotMatch(idle, /No schedules yet|Next run|<summary>Add schedule<\/summary>/)
})

test('Goal schedule choices and nonblocking advisory come from saved work setup', () => {
  const reviewSetup = { advance_owner: 'others', advance_mode: null,
    review: { local_time: '08:30', time_zone: 'America/Los_Angeles' }, advance_schedule: null, advisory: null }
  assert.match(content([review], false, true, { work_setup: reviewSetup }), /Others<\/dd>.*Review only<\/dd>/)
  const blank = { ...reviewSetup, advance_owner: 'agent', advisory: {
    code: 'fixture-advisory', message: 'Make sure this goal is advanced by other agents.',
  } }
  assert.match(content([review], false, true, { owner: 'Avery', work_setup: blank, can_edit_work_setup: true }),
    /Advance unset<\/dd>.*role="status">Make sure this goal is advanced by other agents\.<\/p>.*Edit Goal schedule/)
  assert.doesNotMatch(content([review], true, true, { owner: 'Avery', work_setup: blank, can_edit_work_setup: false }),
    /Edit Goal schedule/)
  assert.match(content([review], false, true, { owner: 'Avery', work_setup: { ...blank, advance_mode: 'with_review', advisory: null } }),
    /With scheduled Review<\/dd>/)
  assert.doesNotMatch(content([review]), /Edit Goal schedule|Make sure this goal/)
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
})

test('idle setup distinguishes bounded and unbounded choices in the saved schedule and editor', () => {
  const setup = { advance_owner: 'agent', advance_mode: 'idle', stopping_criterion: null }
  const goal = { owner: 'Avery', legacy_ticket: 'T-1', work_setup: setup, can_edit_work_setup: true }
  const unbounded = content([review], false, true, goal)
  assert.match(unbounded, /Saved schedule<\/dt><dd>Continuously when idle<\/dd>/)
  assert.match(unbounded, /<option value="idle" selected="">Continuously when idle<\/option>/)
  assert.doesNotMatch(unbounded, /name="stopping_criterion"/)

  const bounded = { ...goal, work_setup: { ...setup, stopping_criterion: 'Verify all three results.' } }
  const editor = content([review], false, true, bounded)
  assert.match(editor, /Saved schedule<\/dt><dd>Continuously when idle with a stop condition<\/dd>/)
  assert.match(editor, /Keep exploring until<\/dt><dd>Verify all three results\.<\/dd>/)
  assert.match(editor, /<option value="idle_with_condition" selected="">Continuously when idle with a stop condition<\/option>/)
  const conditionInput = editor.match(/<input[^>]*name="stopping_criterion"[^>]*>/)?.[0] || ''
  assert.match(conditionInput, /required=""/)
  assert.match(conditionInput, /value="Verify all three results\."/)
  const reader = content([review], false, true, { ...bounded, can_edit_work_setup: false })
  assert.match(reader, /Keep exploring until<\/dt><dd>Verify all three results\.<\/dd>/)
  assert.doesNotMatch(reader, /Edit Goal schedule|name="stopping_criterion"/)

  const standalone = content([review], false, true, { ...goal, legacy_ticket: null })
  assert.match(standalone, /<option value="idle" selected="">Continuously when idle<\/option>/)
  assert.doesNotMatch(standalone, /idle_with_condition|name="stopping_criterion"/)
})
