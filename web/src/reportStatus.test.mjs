import assert from 'node:assert/strict'
import test from 'node:test'
import { activitySlots, advanceProgress, groupTimelineRows, timeline, timelinePair, visibleTimeline } from './reportStatus.js'

const now = Date.parse('2026-12-13T07:00:00Z')
const at = minutes => new Date(now + minutes * 60000).toISOString()

test('the timeline interleaves reports, Ready work, scheduled actions and untimed waits', () => {
  const tasks = [
    { id: 1, state: 'in_progress', at: at(-40), reported_progress: { at: at(-2) } },
    { id: 2, state: 'ready', at: at(-10) },
    { id: 3, state: 'waiting', context: { review_after: at(8) }, dri: 'Sam' },
    { id: 4, state: 'parked', context: { defer_until: at(30) }, dri: 'Sam' },
    { id: 5, state: 'waiting', at: at(-60) },
    { id: 6, state: 'in_progress', at: at(-5) },
    { id: 7, state: 'done' },
  ]
  const goals = [{ goal_id: 'G-1', owner: 'Avery', state: 'open', schedules: [
    { action: 'review', state: 'active', next_at: at(10) },
    { action: 'advance', state: 'paused', next_at: at(5) },
  ] }]
  const schedules = { recurring: [{ id: 'R-1', owner: 'Avery', state: 'active', next_at: at(15) }] }
  const rows = timeline(tasks, goals, schedules, now)
  assert.deepEqual(rows.map(r => r.item.id || r.item.goal_id), [6, 1, 2, 5, 3, 'G-1', 'R-1', 4])
  assert.equal(rows[3].waitStart, Infinity)
  assert.equal(rows[4].label, 'Recheck')
  assert.equal(rows[5].schedule, goals[0].schedules[0])
  assert.equal(rows[6].schedule, schedules.recurring[0])
  assert.equal(rows[7].label, 'Recheck once')
})

test('all scheduled work remains visible without active tasks or ready work', () => {
  const tasks = [40, 10, 30, 20].map((minutes, id) => ({
    id, state: id % 2 ? 'waiting' : 'parked', context: { review_after: at(minutes) },
  }))
  assert.deepEqual(timeline(tasks, [], {}, now).map(row => row.item.id), [1, 3, 2, 0])
})

test('only the ten newest outcomes join the timeline in chronological order', () => {
  const history = Array.from({ length: 12 }, (_, id) => ({
    id, at: at(-1 - id), action: id % 2 ? 'done' : 'decide',
  }))
  const rows = timeline([{ id: 42, state: 'in_progress', at: at(-4.5) }], [], {}, now, history)
  assert.deepEqual(rows.map(r => r.item.id), [9, 8, 7, 6, 5, 4, 42, 3, 2, 1, 0])
  assert.equal(rows[0].label, 'Done')
  assert.equal(rows.at(-1).label, 'Decided')
})

test('a ticket retains its identity through updates and completion without merging repeated outcomes', () => {
  const task = { id: 5, key: 'T-5', state: 'ready' }
  const done = { id: 42, action: 'done', task_key: task.key, at: at(-1) }
  const history = [done, { ...done, id: 40, at: at(-4) }, { ...done, id: 39, action: 'decide', at: at(-5) }]
  const active = timelinePair({ items: [task] }, { items: history.slice(1) })
  const completed = timelinePair({ items: [] }, { items: history }, active)
  assert.equal(completed.events.get(42), active.tasks.get(task.key))
  assert.equal(completed.events.get(40), active.events.get(40))
  const reopened = timelinePair({ items: [task] }, { items: history }, completed)
  assert.deepEqual(reopened.events, completed.events)
  assert.equal(new Set([...reopened.tasks.values(), ...reopened.events.values()]).size, 4)
  const reported = timelinePair({ items: [{ ...task, state: 'in_progress' }] }, { items: history }, reopened)
  assert.equal(reported.tasks.get(task.key), reopened.tasks.get(task.key))
})

test('decisions come before Ready, with timed and event-based waits kept distinct', () => {
  const rows = timeline([
    { id: 1, state: 'ready' },
    { id: 2, state: 'waiting', at: at(-20), context: { wait_kind: 'linked' } },
    { id: 3, state: 'human_review', at: at(-45) },
    { id: 4, state: 'in_progress', at: at(-2) },
    { id: 5, state: 'waiting', context: { defer_until: at(3) } },
  ], [], {}, now, [{ id: 6, state: 'ready', action: 'decide', at: at(-8), actor: 'Sam' }])
  assert.deepEqual(rows.map(row => row.item.id), [3, 6, 4, 1, 2, 5])
  assert.equal(rows[1].at, at(-8))
  assert.equal(rows[0].at, at(-45))
  assert.equal(rows[4].time, now)
  assert.equal(rows[5].at, at(3))
})

test('filtering uses report age at the three-hour boundary and includes selected people across work and history', () => {
  const rows = timeline([
    { id: 1, state: 'in_progress', dri: 'Avery', at: at(-2), reported_progress: { at: at(-180) } },
    { id: 2, state: 'ready', dri: 'Blake' },
    { id: 3, state: 'in_progress', dri: 'Casey', at: at(-90) },
  ], [], {}, now, [{ id: 4, action: 'decide', at: at(-3), actor: 'Sam' }])
  const filters = { owners: [], history: true, stale: false }
  const ids = (time, options) => visibleTimeline(rows, time, { ...filters, ...options }).map(row => row.item.id)
  assert.deepEqual(ids(now - 1000), [3, 4, 1, 2])
  assert.deepEqual(ids(now), [3, 4, 2])
  assert.deepEqual(ids(now, { owners: ['Sam', 'Avery'], stale: true }), [4, 1])
  assert.deepEqual(ids(now, { history: false }), [3, 2])
})

test('Ready age uses the latest transition even though the timeline places Ready at Now', () => {
  const ticket = { id: 1, state: 'ready', dri: 'Avery', at: at(-180), reported_progress: { at: at(-5) } }
  const unknown = { id: 2, state: 'ready', dri: 'Sam', at: 'unknown' }
  const filters = { owners: [], stale: false }
  const ids = (time, item, options) => visibleTimeline(timeline([item, unknown], [], {}, time),
    time, { ...filters, ...options }).map(row => row.item.id)
  assert.deepEqual(ids(now - 1, ticket), [1, 2])
  assert.deepEqual(ids(now, ticket), [2])
  assert.deepEqual(ids(now + 1, ticket, { stale: true, owners: ['Avery'] }), [1])
  assert.deepEqual(ids(now, { ...ticket, at: at(-1) }), [1, 2])
})

test('the Ready clock shows the transition time and sorts at Now', () => {
  const [ready] = timeline([{ state: 'ready', at: at(-5) }], [], {}, now)
  assert.equal(ready.at, at(-5))
  assert.equal(ready.time, now)
})

test('owner progress advances once despite missing, duplicate and out-of-order reads', () => {
  const first = { id: 12, at: at(-4) }
  const second = { id: 13, at: at(-4) }
  assert.equal(advanceProgress(null, first), first)
  assert.equal(advanceProgress(first, second), second)
  for (const stale of [null, {}, { at: at(-1) }, { id: 16, at: 'invalid' }, { ...second },
    { id: 14, at: at(-6) }, { id: 11, at: at(-1) }]) {
    assert.equal(advanceProgress(second, stale), second)
  }
})

test('untimed waits use wait start then ticket key, with dated rechecks only on their clock', () => {
  const wait = { state: 'waiting', at: at(-1), waiting_since: at(-80) }
  const rows = timeline([
    { ...wait, key: 'T-10' },
    { ...wait, key: 'T-2' },
    { ...wait, key: 'T-3', waiting_since: at(-120) },
    { ...wait, key: 'T-4', waiting_since: null },
    { ...wait, key: 'T-5', context: { defer_until: at(12) } },
    { ...wait, key: 'T-6', context: { review_after: at(-8) } },
    { state: 'ready', key: 'T-7', at: at(-5) },
  ], [], {}, now)
  assert.deepEqual(rows.map(row => row.item.key), ['T-6', 'T-7', 'T-3', 'T-2', 'T-10', 'T-4', 'T-5'])
  assert.deepEqual(rows.filter(row => row.waitStart != null).map(row => row.time), [now, now, now, now])
  assert.deepEqual(rows.filter(row => row.label === 'Recheck').map(row => row.time), [now - 480000, now + 720000])
})

test('only untimed waits move to the stale tail at three hours, after filtering by owner', () => {
  const wait = { state: 'waiting', at: at(-1), waiting_since: at(-180), dri: 'Sam' }
  const tasks = [
    { ...wait, key: 'T-1' },
    { ...wait, key: 'T-2', waiting_since: at(-15) },
    { ...wait, key: 'T-3', waiting_since: undefined },
    { ...wait, key: 'T-4', context: { defer_until: at(8) } },
    { ...wait, key: 'T-5', dri: 'Avery', waiting_since: at(-181) },
    { state: 'ready', key: 'T-6', dri: 'Sam', at: at(-180) },
    { state: 'in_progress', key: 'T-7', dri: 'Sam', at: at(-1), reported_progress: { at: at(-180) } },
  ]
  const keys = (time, stale, owners = []) =>
    visibleTimeline(timeline(tasks, [], {}, time), time, { stale, owners }).map(row => row.item.key)
  assert.deepEqual(keys(now - 1, false), ['T-7', 'T-6', 'T-1', 'T-2', 'T-3', 'T-4'])
  for (const time of [now, now + 1]) {
    assert.deepEqual(keys(time, false), ['T-2', 'T-3', 'T-4'])
    assert.deepEqual(keys(time, true), ['T-7', 'T-6', 'T-2', 'T-3', 'T-4', 'T-5', 'T-1'])
    assert.deepEqual(keys(time, true, ['Sam']), ['T-7', 'T-6', 'T-2', 'T-3', 'T-4', 'T-1'])
  }
})

test('only fresh untimed waits beyond the oldest three need expansion', () => {
  const waits = Array.from({ length: 5 }, (_, id) => ({ id, state: 'waiting', waiting_since: at(-id - 1) }))
  const timed = { id: 6, state: 'waiting', context: { review_after: at(10) } }
  const stale = { id: 7, state: 'waiting', waiting_since: at(-180) }
  for (const count of [0, 1, 2, 3, 4, 5]) {
    const tasks = waits.slice(0, count)
    const filtered = visibleTimeline(timeline([...tasks, timed, stale], [], {}, now), now,
      { history: true, stale: true, owners: [] })
    const group = groupTimelineRows(filtered, false)
    assert.equal(group.waits.length, count)
    assert.deepEqual(group.rows.map(row => row.item), [...tasks.reverse().slice(0, 3), timed, stale])
    assert.equal(groupTimelineRows(filtered, true).rows, filtered)
  }
})

test('a visible recurring run replaces only the redundant parked row for the same ticket', () => {
  const task = { key: 'T-2954', state: 'parked' }
  const run = { id: 'R-16', ticket: task.key, state: 'active', next_at: at(60) }
  const rows = (context, changes) => timeline([{ ...task, context }], [], { recurring: [{ ...run, ...changes }] }, now)
  assert.deepEqual(rows().map(row => [row.label, row.at]), [['Scheduled run', at(60)]])
  assert.equal(rows()[0].parkedKey, task.key)
  assert.equal(rows({ review_after: at(30) })[1].parkedKey, undefined)
  assert.equal(rows({ defer_until: at(60) }).length, 1)
  assert.deepEqual(rows({ review_after: at(30) }).map(row => row.label), ['Recheck once', 'Scheduled run'])
  assert.deepEqual(rows({ readiness: {} }).map(row => row.label), ['Scheduled run', 'On change'])
  for (const changes of [{ state: 'paused' }, { state: 'canceled' }, { next_at: null }]) {
    assert.deepEqual(rows({}, changes).map(row => row.label), ['No recheck'])
  }
  assert.equal(timeline([task], [], undefined, now)[0].label, 'Schedule unknown')
  assert.equal(rows({}, { ticket: 'LAB-2954' }).length, 2)
})

test('a completion dependency follows the next visible run and preserves an independent review', () => {
  const parked = { key: 'T-3', state: 'parked', context: { readiness: { source_key: 'T-2' }, defer_until: at(8) } }
  const wait = { key: 'T-4', state: 'waiting', waiting_since: at(-500), wait_trigger: { kind: 'done' }, blockers: { tickets: [{ id: 2 }] } }
  const run = { ticket: 'T-2', state: 'active', next_at: at(30) }
  const goal = { ticket: 'T-2', state: 'open', schedules: [run, { ...run, next_at: at(10) }] }
  const rows = timeline([parked, wait], [goal], {}, now).filter(row => row.kind === 'task')
  assert.deepEqual(rows.map(row => [row.scheduledParent, row.at, row.waitStart]), [['T-2', at(10), undefined], ['T-2', at(10), undefined]])
  assert.equal(rows[0].recheckAt, at(8))
  assert.equal(rows[0].label, 'Review after done')
  assert.equal(rows[1].recheckAt, undefined)
  assert.deepEqual(timeline([parked], [], { recurring: [run] }, now).map(row => [row.kind, row.at]), [['schedule', at(30)], ['task', at(30)]])
  for (const kind of ['unavailable', 'ticket_activity', 'checklist']) {
    assert.equal(timeline([{ ...wait, wait_trigger: { kind } }], [goal], {}, now)[0].waitStart, Date.parse(at(-500)))
  }
  assert.equal(timeline([parked], [], null, now)[0].at, at(8))
  assert.equal(timeline([wait], [], { recurring: [{ ...run, state: 'paused' }] }, now)[0].scheduledParent, undefined)
})

test('Up next keeps waits in one list even with visible prerequisites', () => {
  const parents = [{ key: 'T-1', state: 'ready' }, { key: 'T-2', state: 'in_progress', at: at(-1) }]
  const waits = Array.from({ length: 4 }, (_, i) => ({
    key: 'T-' + (3 + i), state: 'waiting', waiting_since: at(-5 + i), dri: 'Sam',
    wait_trigger: { kind: 'done' }, blockers: { tickets: [parents[i % 2]] },
  }))
  const rows = timeline([...parents, ...waits], [], {}, now)
  const scheduled = timeline([...parents, ...waits], [], { recurring: [
    { ticket: 'T-1', state: 'active', next_at: at(25) },
  ] }, now)
  assert.equal(groupTimelineRows(scheduled, false).waits.length, 2)
  assert.equal(scheduled.find(row => row.item === waits[0]).recheckAt, undefined)
  assert.deepEqual(groupTimelineRows(rows, false).waits.map(row => row.item), waits)
  assert.equal(groupTimelineRows(rows, false).rows.length, 5)
  assert.equal(groupTimelineRows(rows, true).rows.length, 6)
  const filtered = visibleTimeline(rows, now, { owners: ['Sam'] })
  assert.deepEqual(groupTimelineRows(filtered, true).rows.map(row => row.item), waits)
})

test('due first and recurring reviews stay at Now with Ready and keep their original dates', () => {
  const goal = { state: 'open', first_review_at: at(-50), ticket: 'T-1' }
  const scheduled = { state: 'open', schedules: [
    { state: 'active', action: 'review', next_at: at(0) },
    { state: 'active', action: 'review', next_at: at(5) },
    { state: 'active', action: 'advance', next_at: at(-10) },
  ] }
  const rows = timeline([{ state: 'ready' }, { state: 'in_progress', at: at(-1) },
    { state: 'waiting', wait_trigger: { kind: 'done' }, blockers: { tickets: [{ key: goal.ticket }] } },
    { state: 'waiting', waiting_since: at(-2) }], [goal, scheduled], {}, now)
  assert.deepEqual(rows.map(row => row.time), [-10, -1, 0, 0, 0, 0, 0, 5].map(n => Date.parse(at(n))))
  assert.deepEqual(rows.filter(row => row.dueReview).map(row => row.at), [at(-50), at(0), at(-50)])
  assert.equal(rows[5].scheduledParent, goal.ticket)
  assert.equal(rows[6].waitStart, Date.parse(at(-2)))
})

test('Ongoing cycles only the latest five minutes in chronological groups of three', () => {
  const marks = [-6, -5, -4, -3, -2, -1, -1, 0].map((minute, id) => ({ at: at(minute), id }))
  const page = n => activitySlots(marks, now, n).map(mark => mark.id)
  assert.deepEqual([0, 1, 2, 3].map(page), [[5, 6, 7], [2, 3, 4], [1, 2, 3], [5, 6, 7]])
  assert.deepEqual(activitySlots(marks.slice(0, 3), now, 1), marks.slice(1, 3))
  assert.deepEqual(activitySlots(marks, now + 300_001, 0), [])
})

test('Ready and Up next each preview three after filtering, leaving due reviews visible', () => {
  const goals = [{ state: 'open', first_review_at: at(-60) }]
  const waiting = Array.from({ length: 5 }, (_, id) => ({ state: 'waiting', waiting_since: at(-id) }))
  for (const count of [0, 1, 3, 4, 12]) {
    const ready = Array.from({ length: count }, (_, id) => ({
      key: 'T-' + id, state: 'ready', dri: id % 2 ? 'Sam' : 'Avery', at: at(-id),
    }))
    const all = timeline([...ready, ...waiting, { state: 'in_progress', at: at(-1) }], goals, {}, now)
    for (const showReady of [false, true]) for (const showWaits of [false, true]) {
      const group = groupTimelineRows(all, showWaits, showReady)
      assert.deepEqual(group.ready.map(r => r.item), ready)
      assert.deepEqual(group.rows.filter(r => r.item.state === 'ready').map(r => r.item),
        showReady ? ready : ready.slice(0, 3))
      assert.equal(group.rows.filter(r => r.waitStart != null).length, showWaits ? 5 : 3)
      assert.equal(group.rows.filter(r => r.dueReview).length, 1)
      assert.equal(group.rows[0].item.state, 'in_progress')
    }
    const own = visibleTimeline(all, now, { owners: ['Sam'] })
    assert.deepEqual(groupTimelineRows(own, false, false).rows.map(r => r.item),
      ready.filter(t => t.dri === 'Sam').slice(0, 3))
  }
})

test('Ongoing filters each row by project before counting and combines people and groups without duplicates', () => {
  const lines = [{ project: 'T', key: 'sam', kind: 'team_dri', reports_to: 'lee' }]
  const group = 'group:reports:lee'
  const rows = ['T', 'LAB'].flatMap(project => [
    { kind: 'task', owner: 'sam', item: { key: project + '-1' } },
    { kind: 'history', owner: 'sam', item: { task_key: project + '-2' } },
    { kind: 'schedule', owner: 'sam', item: { ticket: project + '-3' } },
    { kind: 'goal', owner: 'sam', item: { project } },
  ])
  const visible = owners => visibleTimeline(rows, now, { history: true, owners }, lines)
  assert.deepEqual(visible([group]), rows.slice(0, 4))
  assert.deepEqual(visible([group, 'group:team']), rows.slice(0, 4))
  assert.deepEqual(visible([group, 'sam']), rows)
  assert.deepEqual(visible([]), rows)
  assert.deepEqual(visible(['group:reports:gone']), [])
})
