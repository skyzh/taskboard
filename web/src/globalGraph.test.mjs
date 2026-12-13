import assert from 'node:assert/strict'
import test from 'node:test'
import { appendGraph, graphPath } from './globalGraph.js'

test('Global graph keeps the project and opaque cursor separate from focused relationship paging', () => {
  assert.equal(graphPath('', ''), '/knowledge/graph?progressive=true')
  assert.equal(graphPath('T', '', 'x+/='), '/knowledge/graph?project=T&progressive=true&cursor=x%2B%2F%3D')
  assert.equal(graphPath('T', 'T-7', '40'), '/knowledge/graph?project=T&entry=T-7&after=40')
})

test('Global graph appends entries and tickets in order, keeping distinct directions and types across batches', () => {
  const entries = Array.from({ length: 61 }, (_, i) => ({ id: 'T-' + (i + 1), type: 'knowledge' }))
  const tickets = Array.from({ length: 61 }, (_, i) => ({ id: 'T-' + (i + 62), type: 'ticket' }))
  const edge = { from: 'T-1', to: 'T-62', type: 'source' }
  const first = appendGraph(null, { nodes: entries.slice(0, 60), edges: [], truncated: true, next_cursor: 'a' })
  const next = appendGraph(first, {
    nodes: [entries[60], ...tickets.slice(0, 59)], edges: [edge], truncated: true, next_cursor: 'b',
  })
  const last = appendGraph(next, {
    nodes: [entries[0], ...tickets.slice(-3)],
    edges: [{ ...edge }, { ...edge, type: 'content' }, { ...edge, from: 'T-62', to: 'T-1' }],
    truncated: false,
  })
  assert.equal(first.nodes.length, 60)
  assert.equal(next.edges.length, 1)
  assert.deepEqual(last.nodes, [...entries, ...tickets])
  assert.equal(last.edges.length, 3)
  assert.equal(last.next_cursor, undefined)
})
