import test from 'node:test'
import assert from 'node:assert/strict'
import { readPreviewLimit } from './reportPreview.js'

test('Reports accepts only saved whole numbers from 1 to 10 and tolerates blocked storage', () => {
  assert.equal(readPreviewLimit('viewer'), 3)
  for (const saved of [null, '', '0', '-1', '2.5', '11', 'abc', ' 7', '01', '1', '3', '10']) {
    globalThis.window = { localStorage: { getItem: () => saved } }
    assert.equal(readPreviewLimit('viewer'), ['1', '10'].includes(saved) ? Number(saved) : 3)
  }
  delete globalThis.window
})
