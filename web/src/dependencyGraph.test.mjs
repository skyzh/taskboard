import assert from 'node:assert/strict'
import test from 'node:test'
import { dependencyGraph } from './dependencyGraph.js'

const record = key => ({ key, title: key })
const ticketWait = (from, to) => ({ source: record(from), kind: 'ticket', target: record(to) })

test('places a shared prerequisite before the tickets it enables and keeps legacy waits visible', () => {
  const graph = dependencyGraph([
    ticketWait('T-1', 'T-2'), ticketWait('T-2', 'T-3'), ticketWait('OPS-3', 'T-3'),
    { source: record('T-4'), kind: 'legacy', target: null },
  ])
  const nodes = new Map(graph.nodes.map(node => [node.record.key, node]))
  assert.equal(nodes.size, 5)
  assert.equal(graph.edges.length, 3)
  assert.ok(nodes.get('T-3').x < nodes.get('T-2').x)
  assert.ok(nodes.get('T-2').x < nodes.get('T-1').x)
  assert.equal(nodes.get('T-4').target, undefined)
  assert.deepEqual(graph.edges.filter(edge => edge.from === 'ticket:T-3').map(edge => edge.to), [
    'ticket:T-2', 'ticket:OPS-3',
  ])
})

test('points from a scheduled trigger toward the waiting ticket', () => {
  const at = '2030-04-01T19:30:00Z'
  const graph = dependencyGraph([{ source: record('T-1'), kind: 'timed', target: { at } }])
  const [edge] = graph.edges
  assert.deepEqual([edge.from, edge.to], ['time:' + at, 'ticket:T-1'])
  const nodes = new Map(graph.nodes.map(node => [node.id, node]))
  assert.ok(nodes.get(edge.from).x < nodes.get(edge.to).x)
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


test('external waits are trigger nodes or safe placeholders', () => {
  const graph = dependencyGraph([
    { source: record('T-1'), kind: 'external', wait: { event_id: 42 }, target: { name: 'A review gateway' } },
    { source: record('T-2'), kind: 'external', wait: { event_id: 43 }, target: null },
  ])
  const trigger = graph.nodes.find(node => node.id === 'external:42')
  assert.equal(trigger.type, 'trigger')
  assert.equal(trigger.record.name, 'A review gateway')
  assert.deepEqual(graph.edges.map(({ from, to }) => [from, to]), [['external:42', 'ticket:T-1']])
})
