import assert from 'node:assert/strict'
import { test } from 'node:test'
import { elapsed, orderedBlockers } from './blockerOrder.js'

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
