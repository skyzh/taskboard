import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

let vite
let ScheduleContents
let ScheduleDetail
let RecurringRunList
let signInHref

before(async () => {
  vite = await createServer({
    root: fileURLToPath(new URL('..', import.meta.url)),
    configFile: false,
    optimizeDeps: { noDiscovery: true },
    server: { middlewareMode: true, ws: false, hmr: false, watch: null },
  })
  ;({ ScheduleContents, ScheduleDetail } = await vite.ssrLoadModule('/src/Schedules.jsx'))
  ;({ RecurringRunList } = await vite.ssrLoadModule('/src/RecurringRuns.jsx'))
  ;({ signInHref } = await vite.ssrLoadModule('/src/shared.jsx'))
})

after(() => vite?.close())

const schedule = {
  id: 'R-1', title: 'Review samples', owner: 'owner-id', owner_name: 'River', editable: true,
  state: 'active', cadence_hours: 24, next_at: '2026-11-23T10:00:00Z',
  recent_occurrences: [
    { due_at: '2026-11-21T10:00:00Z', completed_at: '2026-11-21T11:00:00Z',
      status: 'completed_on_time', task_id: 5, task_key: 'COURSE-1' },
    { due_at: '2026-11-20T10:00:00Z', deadline_at: '2026-11-21T10:00:00Z', status: 'missed', task_id: null },
  ],
}

function content(project, recurring, maintenance, returning) {
  return renderToStaticMarkup(React.createElement(ScheduleContents, {
    project, data: { recurring, maintenance }, returning, onChanged() {},
  }))
}

function overviewRows(html) {
  return (html.match(/<li class="overview-list-row">.*?<\/li>(?=<li class="overview-list-row">|<\/ol>)/g) || [])
}

test('shows recurring schedules and issued ticket links without editor controls', () => {
  const html = content('COURSE', [schedule], { editable: false, schedule: null })
  assert.match(html, /Review samples/)
  assert.match(html, /href="#schedule-R-1\?project=COURSE" data-schedule-id="R-1">Review samples<\/a>/)
  assert.match(html, /class="overview-list-row"><h2>.*?<\/h2><div class="goal-list-meta schedule-timing">.*?Next run.*?River<\/span>/)
  assert.match(html, /dateTime="2026-11-23T10:00:00Z"/)
  assert.match(html, /href="#task-COURSE-1">COURSE-1<\/a>/)
  assert.match(html, /No ticket issued/)
  assert.doesNotMatch(html, />Pause<\/button>|Cancel schedule/)
  assert.match(html, /Last activity <time dateTime="2026-11-21T11:00:00Z"/)
  assert.match(html, /Schedule owner <span class="inline-profile"><span class="inline-media inline-avatar">.+<\/span>River<\/span>/)
  assert.doesNotMatch(html, /Edit maintenance schedule|owner-id/)
})

test('shows authorized maintenance edits and handles a project with no schedule', () => {
  const maintenance = {
    editable: true, schedule: { ...schedule, state: 'paused', members: ['owner-id'] },
    owner_choices: [{ id: 'owner-id', name: 'River' }],
  }
  const html = content('COURSE', [], maintenance)
  assert.match(html, />Paused<\/strong>/)
  assert.match(html, /Edit maintenance schedule/)
  assert.match(html, /Cadence in hours/)
  assert.match(html, /href="#task-COURSE-1"/)
  assert.doesNotMatch(html, /No schedules in this project/)
  const empty = content('COURSE', [], { editable: true, schedule: null })
  assert.match(empty, /No schedules in this project/)
  assert.match(empty, /This project has no maintenance schedule/)
  assert.match(empty, /No recent schedule activity\./)
})

test('shows inline owners on each flat row and preserves the All projects detail link', () => {
  const html = renderToStaticMarkup(React.createElement(ScheduleContents, {
    allProjects: true,
    data: {
      recurring: [
        { ...schedule, project: 'COURSE', editable: false },
        { ...schedule, id: 'R-2', title: 'Send the report', project: 'T', editable: false },
        { ...schedule, id: 'R-3', owner: 'other-id', owner_name: 'Sam', project: 'T', editable: false },
      ],
      maintenance: { editable: false, schedule: null }, project_maintenance: [],
    },
  }))
  const rows = overviewRows(html)
  assert.equal(rows.length, 3)
  assert.match(rows[0], />River<\/span>/)
  assert.match(rows[1], />River<\/span>/)
  assert.match(rows[2], />Sam<\/span>/)
  assert.match(html, /href="#schedule-R-1\?scope=all" data-schedule-id="R-1">Review samples<\/a>/)
  assert.match(html, /href="#schedule-R-2\?scope=all" data-schedule-id="R-2">Send the report<\/a>/)
  assert.match(rows[0], /<span>COURSE<\/span>/)
  assert.match(html, /href="#task-COURSE-1">COURSE-1<\/a>/)
  assert.match(html, />Recent activity<\/h2>/)
  assert.doesNotMatch(html, />Pause<\/button>|Cancel schedule|Your recurring work/)
})

test('shows one unboxed row per trigger across actors, ordered by trigger time', () => {
  const frequent = {
    ...schedule, project: 'T',
    recent_occurrences: [
      { status: 'completed_late', due_at: '2030-04-01T14:00:00Z', completed_at: '2030-04-02T16:00:00Z',
        actor: 'frequent', actor_profile: { name: 'Avery' } },
      { status: 'missed', due_at: '2030-04-02T13:00:00Z', deadline_at: '2030-04-02T14:00:00Z' },
    ],
  }
  const html = renderToStaticMarkup(React.createElement(ScheduleContents, {
    project: 'T', projects: [{ prefix: 'T', title: 'Team workspace' }],
    data: {
      recurring: [frequent],
      goal_reviews: [{
        ticket: 'T-2', title: 'Review older samples', project: 'T', owner: 'second-owner', owner_name: 'Casey',
        recent_reviews: [{
          event_id: 25, due_at: '2030-04-01T15:00:00Z', at: '2030-04-02T17:00:00Z',
          actor: 'older', actor_profile: { name: 'Blake' },
          url: '#event-25-log', note: 'Review completed.',
        }, {
          event_id: 24, at: '2030-04-01T13:00:00Z', url: '#event-24-log', note: 'Older Review.',
        }],
      }],
      maintenance: { editable: false, schedule: null },
    },
  }))
  assert.match(html, /<section class="feed-section schedule-overview-activity"/)
  const recent = html.split('aria-labelledby="schedule-activity-title"')[1]
  assert.equal((recent.match(/<ol /g) || []).length, 1)
  assert.match(recent, />Avery<\/span>/)
  assert.match(recent, />Blake<\/span>/)
  assert.equal((recent.match(/>Review samples<\/a>/g) || []).length, 2)
  assert.deepEqual([...recent.matchAll(/dateTime="([^"]+)"/g)].map(match => match[1]), [
    '2030-04-02T13:00:00Z', '2030-04-01T15:00:00Z', '2030-04-01T14:00:00Z', '2030-04-01T13:00:00Z',
  ])
  assert.match(recent, /Recorded <time dateTime="2030-04-01T13:00:00Z"/)
  assert.match(recent, /href="#event-25-log">Review older samples<\/a>/)
  assert.match(recent, /Schedule owner .*Casey<\/span>/)
  assert.match(html, /Last reviewed <time dateTime="2030-04-02T17:00:00Z"/)
  assert.equal((html.match(/<span>Team workspace<\/span>/g) || []).length, 2)
})

test('shows goal review times and date-only deadlines with owner and reader payloads', () => {
  const html = renderToStaticMarkup(React.createElement(ScheduleContents, {
    allProjects: true,
    data: {
      recurring: [{ ...schedule, ticket: 'COURSE-12', reusable_ticket: { id: 12, key: 'COURSE-12' },
        last_reviewed_at: '2026-11-22T10:00:00Z' }],
      goal_reviews: [
        { ticket: 'T-4', project: 'T', owner: 'peer-id', owner_name: 'Casey',
          title: 'Review **handoffs**', review_time: '09:15', deadline: null, editable: false },
        { ticket: 'COURSE-8', project: 'COURSE', owner: 'owner-id', owner_name: 'River',
          title: 'Ship the fixture', review_time: null, deadline: '2026-12-06', editable: true,
          review_schedule: { state: 'paused', review_time: '10:00', next_at: null } },
      ],
      maintenance: { editable: false, schedule: null },
    },
  }))
  const [casey, river, recurring] = overviewRows(html)
  assert.match(casey, />Casey<\/span>/)
  assert.match(river, /Ship the fixture.*>River<\/span>/)
  assert.match(recurring, /Review samples.*>River<\/span>/)
  assert.match(html, /href="#task-T-4\?view=goal&amp;scope=all"><span class="ticket-id">T-4<\/span> Review <strong>handoffs<\/strong>/)
  assert.match(html, />09:15<\/time> Pacific/)
  assert.match(html, /href="#task-COURSE-8\?view=goal&amp;scope=all"><span class="ticket-id">COURSE-8<\/span> Ship the fixture<\/a>/)
  assert.match(html, /dateTime="2026-12-06">2026-12-06<\/time>/)
  assert.match(river, />10:00<\/time> Pacific daily.*>Paused<\/strong>/)
  assert.doesNotMatch(html, /Edit review schedule|Save review schedule|>Resume<\/button>|Cancel schedule/)
  assert.match(html, /<h2><a href="#task-COURSE-12\?view=schedule&amp;scope=all" data-schedule-id="#task-COURSE-12"><span class="ticket-id">COURSE-12<\/span> Review samples<\/a><\/h2>/)
  assert.match(html, /<span>Last reviewed <time dateTime="2026-11-22T10:00:00Z"/)
})

test('shows per-run outcome on schedule detail and preserves the earlier run tickets', () => {
  const runs = [
    { due_at: '2026-11-24T10:00:00Z', state: 'canceled', task_key: 'COURSE-12', task_id: 12,
      terminal_at: '2026-11-24T11:00:00Z' },
    { due_at: '2026-11-23T10:00:00Z', state: 'completed', task_key: 'COURSE-12', task_id: 12,
      terminal_at: '2026-11-23T11:00:00Z', outcome: { note: 'Both checks passed', details: '**Fictional evidence**' } },
    { due_at: '2026-11-22T10:00:00Z', state: 'missed' },
    { due_at: '2026-11-21T10:00:00Z', state: 'completed', task_key: 'COURSE-1', task_id: 5 },
  ]
  const data = {
    project: 'COURSE', kind: 'recurring', editable: true, runs,
    schedule: { ...schedule, can_complete_review: true, review_ready_event_id: 28 },
  }
  const renderDetail = payload => renderToStaticMarkup(React.createElement(ScheduleDetail, { data: payload }))
  const detail = renderDetail(data)
  assert.match(detail, /<dt>Cadence<\/dt><dd>Daily<\/dd>/)
  assert.match(detail, /Both checks passed/)
  assert.match(detail, /<strong>Fictional evidence<\/strong>/)
  assert.match(detail, />Missed<\/strong>/)
  assert.match(detail, />Canceled<\/strong>/)
  assert.match(detail, /href="#task-COURSE-1"[^>]*>.*?<span class="ticket-id">COURSE-1<\/span>/)
  assert.doesNotMatch(detail, /Complete review|Record outcome and park ticket|>Pause<\/button>|Cancel schedule/)
  const maintenance = { ...data, kind: 'maintenance', owner_choices: [{ id: 'owner-id', name: 'River' }] }
  assert.match(renderDetail(maintenance), /Edit maintenance schedule/)
  assert.doesNotMatch(renderDetail({ ...maintenance, editable: false }), /Edit maintenance schedule/)
  const compact = renderToStaticMarkup(React.createElement(RecurringRunList, { runs }))
  assert.doesNotMatch(compact, /Both checks passed|Fictional evidence/)
})

test('keeps an archived schedule linked to its own history after ticket conversion', () => {
  const retired = { ...schedule, state: 'canceled', former_ticket: { id: 5, key: 'COURSE-1' } }
  const html = content('COURSE', [retired], { editable: false, schedule: null }, { showCanceled: true })
  assert.match(html, /href="#schedule-R-1\?project=COURSE" data-schedule-id="R-1">Review samples<\/a>/)
  assert.doesNotMatch(html, /view=schedule/)
})

test('returns to both schedule pages after sign-in', () => {
  for (const [fragment, target] of [
    ['#schedules=&project=COURSE', '/schedules?project=COURSE'],
    ['#schedule-R-2', '/schedules/R-2'],
    ['#schedule-R-2?project=COURSE', '/schedules/R-2?project=COURSE'],
    ['#schedules=&scope=all', '/schedules?scope=all'],
    ['#schedule-R-2?scope=all', '/schedules/R-2?scope=all'],
  ]) {
    assert.equal(new URL(signInHref(fragment), 'https://example.test/tasks/').searchParams.get('return_to'), target)
  }
})
