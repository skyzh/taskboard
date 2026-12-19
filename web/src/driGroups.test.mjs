import test from 'node:test'
import assert from 'node:assert/strict'
import { groupAvatars, driFilter, matchesDri, groupChoices } from './driGroups.js'

const lines = [
  { project: 'T', key: 'sam', kind: 'human', profile: { name: 'Sam' } },
  { project: 'T', key: 'avery', kind: 'team_dri', reports_to: 'sam' },
  { project: 'T', key: 'local', kind: 'local_dri', reports_to: 'avery' },
  { project: 'LAB', key: 'avery', kind: 'team_dri' },
]
test('Reports to includes the selected human and direct reports within the visible scope', () => {
  const selection = 'group:reports:sam'
  assert.ok(matchesDri(selection, lines, 'avery', 'T'))
  assert.ok(matchesDri(selection, lines, 'avery', ['T', 'LAB']))
  assert.ok(!matchesDri(selection, lines, 'avery', 'LAB'))
  assert.ok(matchesDri(selection, lines, 'sam', 'T'))
  assert.ok(matchesDri(selection, lines, 'sam', ['T', 'LAB']))
  assert.ok(!matchesDri(selection, lines, 'sam', 'LAB'))
  assert.ok(!matchesDri(selection, undefined, 'sam', 'T'))
  assert.ok(!matchesDri('group:team', lines, 'sam', 'T'))
  assert.ok(!matchesDri('group:reports:avery', lines, 'avery', 'T'))
  assert.ok(!matchesDri(selection, lines, 'local', 'T'))
  assert.ok(!matchesDri('group:team', lines, 'local', 'T'))
  assert.ok(matchesDri('group:team', lines, 'avery', 'LAB'))
  assert.deepEqual(groupChoices(lines).map(([id]) => id), ['group:team', selection])
})
test('paged requests send either the original key or a group', () => {
  assert.deepEqual(driFilter('group:reports:raft:human:a'), { dri_group: 'reports:raft:human:a' })
  assert.deepEqual(driFilter('group:team', 'recipient'), { dri_group: 'team' })
  assert.deepEqual(driFilter('avery', 'recipient'), { recipient: 'avery' })
  assert.deepEqual(driFilter(''), {})
})

test('only people with a visible agent in the same project get a group', () => {
  const person = lines[0]
  const report = { project: 'LAB', kind: 'local_dri', key: 'local', reports_to: 'sam' }
  const team = ['group:team', 'All team DRIs']
  const sam = ['group:reports:sam', 'Reports to Sam']
  assert.deepEqual(groupChoices([]), [])
  assert.deepEqual(groupChoices([person]), [team])
  assert.deepEqual(groupChoices([person, report]), [team])
  assert.deepEqual(groupChoices([person, { ...person, key: 'pat', reports_to: 'sam' }]), [team])
  const lab = { ...person, project: 'LAB' }
  assert.deepEqual(groupChoices([report, lab]), [team, sam])
  assert.deepEqual(groupChoices([...lines, lab, report]), [team, sam])
  assert.deepEqual(groupChoices([person], sam[0]), [team, [sam[0], 'Selected group unavailable']])
  assert.deepEqual(groupChoices([person], 'sam'), [team])
  assert.deepEqual(groupChoices([person], ['sam', sam[0]]), [team, [sam[0], 'Selected group unavailable']])
})

test('group photos are stable, distinct and limited to three visible members', () => {
  const members = ['z', 'c', 'b', 'a', 'a'].map(key => ({
    key, kind: 'team_dri', profile: { name: key === 'z' ? 'A' : 'B' }, reports_to: 'sam',
  }))
  members.push({ ...members[0], kind: 'local_dri', key: 'local', reports_to: 'pat' })
  const avatars = groupAvatars(members)
  for (const id of ['group:team', 'group:reports:sam']) {
    assert.deepEqual(avatars.get(id).map(row => row.key), ['z', 'a', 'b'])
  }
  assert.deepEqual(avatars.get('group:reports:pat').map(row => row.key), ['local'])
})
