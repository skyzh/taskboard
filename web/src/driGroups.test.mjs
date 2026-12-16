import test from 'node:test'
import assert from 'node:assert/strict'
import { driFilter, matchesDri, groupChoices } from './driGroups.js'

const lines = [
  { project: 'T', key: 'sam', kind: 'human', profile: { name: 'Sam' } },
  { project: 'T', key: 'avery', kind: 'team_dri', reports_to: 'sam' },
  { project: 'T', key: 'local', kind: 'local_dri', reports_to: 'avery' },
  { project: 'LAB', key: 'avery', kind: 'team_dri' },
]
test('direct reports stay project-specific and exclude the parent and nested reports', () => {
  const selection = 'group:reports:sam'
  assert.ok(matchesDri(selection, lines, 'avery', 'T'))
  assert.ok(matchesDri(selection, lines, 'avery', ['T', 'LAB']))
  assert.ok(!matchesDri(selection, lines, 'avery', 'LAB'))
  assert.ok(!matchesDri(selection, lines, 'sam', 'T'))
  assert.ok(!matchesDri(selection, lines, 'local', 'T'))
  assert.ok(!matchesDri('group:team', lines, 'local', 'T'))
  assert.ok(matchesDri('group:team', lines, 'avery', 'LAB'))
  assert.deepEqual(groupChoices(lines).map(([id]) => id), ['group:team', selection, 'group:reports:avery'])
})
test('paged requests send either the original key or a group', () => {
  assert.deepEqual(driFilter('group:reports:raft:human:a'), { dri_group: 'reports:raft:human:a' })
  assert.deepEqual(driFilter('group:team', 'recipient'), { dri_group: 'team' })
  assert.deepEqual(driFilter('avery', 'recipient'), { recipient: 'avery' })
  assert.deepEqual(driFilter(''), {})
})
