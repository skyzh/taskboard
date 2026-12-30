import assert from 'node:assert/strict'
import { test } from 'node:test'
import { identityOptions, identityPage, pageSize } from './identityOptions.js'

const people = Array.from({ length: 123 }, (_, index) => ({
  id: `principal-${index}`,
  name: index < 120 ? `Person ${index}` : 'Shared name',
  handle: index === 122 ? '@last' : '',
}))
const options = identityOptions(people, person => [person.name, person.handle].filter(Boolean).join(' · '))

test('all identities are reachable in bounded pages without changing the selected ID', () => {
  const visited = new Set()
  for (let offset = 0; offset < people.length; offset += pageSize) {
    const { rows, selected, total } = identityPage(options, 'principal-75', '', offset)
    assert.equal(total, 123)
    assert.ok(rows.length <= pageSize + 1)
    assert.equal(selected.id, 'principal-75')
    assert.ok(rows.includes(selected))
    for (const row of rows) visited.add(row.id)
  }
  assert.equal(visited.size, people.length)
})

test('disambiguate across the full directory and search by name, handle or stable ID', () => {
  const find = term => identityPage(options, '', term, 0).rows
  assert.deepEqual(find(' SHARED Name ').map(row => row.text), [
    'Shared name · principal-120', 'Shared name · principal-121', 'Shared name · @last',
  ])
  assert.deepEqual(find('@LAST'), [options[122]])
  assert.deepEqual(find('principal-121'), [options[121]])
})

test('no matches keep only the current selection and a narrower directory drops inaccessible IDs', () => {
  const { total, rows } = identityPage(options, 'principal-120', 'missing', 0)
  assert.equal(total, 0)
  assert.deepEqual(rows, [options[120]])
  const narrowed = identityPage(options.slice(0, 2), 'principal-120', '', 100)
  assert.equal(narrowed.selected, undefined)
  assert.equal(narrowed.start, 0)
  assert.deepEqual(narrowed.rows, options.slice(0, 2))
})
