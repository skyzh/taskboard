import assert from 'node:assert/strict'
import { test } from 'node:test'
import { blockerImpact, elapsed, movesOnDone, orderedBlockers, waitScale } from './blockerOrder.js'

test('attention prioritizes impact, then overdue reviews and current wait, with planned holds last', () => {
  const groups = [
    { affected_count: 8, planned_hold: true },
    { affected_count: 1, overdue_review_count: 1, current_wait_seconds: 30 },
    { affected_count: 1, overdue_review_count: 0, current_wait_seconds: 600 },
    { affected_count: 2, overdue_review_count: 0, current_wait_seconds: 10 },
    { affected_count: 1, overdue_review_count: 1, current_wait_seconds: 90 },
  ].map((group, id) => ({ planned_hold: false, ...group, id, tickets: [] }))
  assert.deepEqual(orderedBlockers(groups, 'attention').map(group => group.id), [3, 4, 1, 2, 0])
})

test('duration sorts groups and tickets without mutating server order', () => {
  const groups = [{ tickets: [{ wait_seconds: 3 }] }, { tickets: [{ wait_seconds: 1 }, { wait_seconds: 5 }] }]
  const ordered = orderedBlockers(groups, 'wait_seconds')
  assert.deepEqual(ordered.map(group => group.tickets[0].wait_seconds), [5, 3])
  assert.equal(groups[1].tickets[0].wait_seconds, 1)
  assert.deepEqual([null, 0, 60, 3660, 90000].map(elapsed), ['Unknown', '0s', '1m', '1h 1m', '1d 1h'])
})

test('shared prerequisites affect one ticket without independently releasing it', () => {
  const shared = { id: 'T-1', release_on_done: true, current_wait_seconds: 60 }
  const direct = { id: 'T-2', release_on_done: true, last_activity_seconds: 90 }
  const legacy = { id: 'T-3', current_wait_seconds: null }
  const { prerequisites, range } = blockerImpact([
    { blocker_id: 'T-4', tickets: [shared, direct, legacy] },
    { blocker_id: 'T-5', tickets: [shared] },
  ])
  assert.equal(prerequisites.size, 3)
  assert.equal(range, 90)
  assert.equal(movesOnDone(shared, prerequisites), false)
  assert.equal(movesOnDone(direct, prerequisites), true)
  assert.equal(movesOnDone(legacy, prerequisites), false)
})

test('attention scores count groups strictly below, including planned holds, independently of sort', () => {
  const group = (age, wait, planned_hold = false) => ({ affected_count: 1, overdue_review_count: 0,
    current_wait_seconds: wait, planned_hold, tickets: [{ age_seconds: age }] })
  const groups = [group(3, 10), group(1, 20), group(4, 20), group(7, 100, true)]
  assert.deepEqual(orderedBlockers(groups, 'attention').map(row => row.score), [3, 3, 2, 1])
  assert.deepEqual(orderedBlockers(groups, 'age_seconds').map(row => row.score), [3, 2, 3, 1])
  assert.equal(orderedBlockers([groups[0]], 'attention')[0].score, 1)
  assert.deepEqual(orderedBlockers(groups, 'age_seconds').map(row => row.tone), ['high', 'low', 'high', 'planned'])
  assert.equal(orderedBlockers([groups[0]], 'attention')[0].tone, 'neutral')
  assert.equal(groups[0].score, undefined)
})

test('a shared wait scale separates minutes from hours even alongside a three-month hold', () => {
  const hold = 90 * 86400
  const { position, ticks } = waitScale(hold)
  const samples = [0, 5, 30, 300, 3600, 86400, 604800, hold].map(value => parseFloat(position(value)))
  assert.equal(samples[0], 0)
  assert.equal(samples.at(-1), 100)
  assert.ok(samples.every((value, i) => !i || value > samples[i - 1]))
  assert.ok(samples[3] > 20 && samples[3] < 30)
  assert.ok(ticks.includes(3600) && ticks.includes(86400))
})

test('wait ticks leave room for both endpoints and handle zero or missing data', () => {
  assert.equal(waitScale(0).position(0), '0%')
  assert.deepEqual(waitScale(0).ticks, [])
  for (const range of [1, 30, 3600, 86400, 31536000]) {
    const { ticks, position } = waitScale(range)
    const marks = [0, ...ticks, range].map(seconds => parseFloat(position(seconds)))
    assert.ok(marks.every((at, i) => !i || at - marks[i - 1] >= 17.99))
    assert.ok(marks.at(-2) <= 75)
  }
})
