import assert from 'node:assert/strict'
import test from 'node:test'
import { dependencyGraph } from './dependencyGraph.js'

const record = key => ({ key, title: key })
const ticketWait = (from, to) => ({ source: record(from), kind: 'ticket', target: record(to) })

test('places a chain toward one shared prerequisite and keeps legacy waits visible', () => {
  const graph = dependencyGraph([
    ticketWait('T-1', 'T-2'), ticketWait('T-2', 'T-3'), ticketWait('OPS-3', 'T-3'),
    { source: record('T-4'), kind: 'legacy', target: null },
  ])
  const nodes = new Map(graph.nodes.map(node => [node.record.key, node]))
  assert.equal(nodes.size, 5)
  assert.equal(graph.edges.length, 3)
  assert.ok(nodes.get('T-1').x < nodes.get('T-2').x)
  assert.ok(nodes.get('T-2').x < nodes.get('T-3').x)
  assert.equal(nodes.get('T-4').target, undefined)
  assert.equal(graph.edges.filter(edge => edge.to === 'ticket:T-3').length, 2)
})

test('retains the arrows for a cycle and a self-reference without duplicating nodes', () => {
  const graph = dependencyGraph([
    ticketWait('T-1', 'T-2'), ticketWait('T-2', 'T-1'), ticketWait('T-3', 'T-3'),
  ])
  assert.equal(graph.nodes.length, 3)
  assert.equal(graph.edges.length, 3)
  assert.ok(graph.edges.every(edge => edge.path.startsWith('M ') && !edge.path.includes('NaN')))
  assert.ok(graph.nodes.every(node => node.y + graph.cardHeight <= graph.height))
})
