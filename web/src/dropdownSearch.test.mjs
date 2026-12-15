import assert from 'node:assert/strict'
import { test } from 'node:test'
import { dropdownSearch } from './dropdownSearch.js'

const options = [['T', 'Design and customer experience'], ['D', 'Design research']]
const design = { text: 'design', at: 1000 }

test('Space continues a recent project name across words', () => {
  const next = dropdownSearch(options, design, ' ', 1749)
  assert.equal(next.index, 0)
  assert.equal(dropdownSearch(options, next, 'R', 1800).index, 1)
})

test('standalone, expired and unmatched spaces leave button activation intact', () => {
  assert.equal(dropdownSearch(options, null, ' ', 1000), null)
  assert.equal(dropdownSearch(options, design, ' ', 1750), null)
  assert.equal(dropdownSearch(options, { text: 'des', at: 1000 }, ' ', 1100), null)
})
