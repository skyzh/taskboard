import assert from 'node:assert/strict'
import { test } from 'node:test'
import { orderReports } from './reportOrder.js'

const name = (key, profile) => profile?.name || key
const rows = [
  { owner: 'a', profile: { name: 'Zoe' }, projects: ['T', 'S'] },
  { owner: null },
  { owner: 'b', profile: { name: 'Kai' }, last_activity: { at: '2026-03-15T08:00:00Z' } },
  { owner: 'c', profile: { name: 'Ada' }, last_activity: { at: '2026-03-15T08:00:00Z' } },
  { owner: 'd', profile: { name: 'Lee' }, last_activity: { at: '2026-03-15T09:00:00Z' } },
]
const owners = (order, lines = []) => orderReports(rows, order, lines, name).map(row => row.owner)

test('Reports breaks activity ties by name and keeps unassigned last without changing default order', () => {
  assert.deepEqual(owners('latest'), ['d', 'c', 'b', 'a', null])
  assert.deepEqual(owners('name'), ['c', 'b', 'd', 'a', null])
  assert.deepEqual(owners(''), ['a', null, 'b', 'c', 'd'])
})

test('Combined Reports chooses one visible parent by name and ignores unrelated projects', () => {
  const lines = [
    { project: 'S', key: 'a', reports_to: 'd' },
    { project: 'T', key: 'a', reports_to: 'b' },
    { project: 'OTHER', key: 'a', reports_to: 'c' },
  ]
  assert.deepEqual(owners('human', lines), ['c', 'b', 'a', 'd', null])
  assert.deepEqual(owners('human', lines.reverse()), ['c', 'b', 'a', 'd', null])
})
