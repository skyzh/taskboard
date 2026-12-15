import assert from 'node:assert/strict'
import test from 'node:test'
import { createOngoingTrace } from './ongoingTrace.js'

const origin = 'https://board.example.test'
const config = () => ({ origin, build: 'a'.repeat(40), expires_at: new Date(Date.now() + 60_000).toISOString() })
const filters = { history: true, stale: false, owners: ['private name'] }
function setup(t, response = () => new Response(null, { status: 204 })) {
  const before = globalThis.window
  globalThis.window = { location: new URL(origin) }
  t.after(() => { globalThis.window = before })
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    calls.push({ url, ...options })
    return response()
  })
  t.mock.timers.enable({ apis: ['setTimeout'] })
  return calls
}

test('no session opt-in, wrong origin, insecure host, invalid build or expired config disables tracing', t => {
  const calls = setup(t)
  for (const candidate of [undefined, null, {}, { ...config(), origin: origin + '.invalid' },
    { ...config(), build: 'url' }, { ...config(), expires_at: 'not a date' },
    { ...config(), expires_at: new Date(Date.now() - 1000).toISOString() }]) {
    assert.equal(createOngoingTrace(candidate), undefined)
  }
  window.location = new URL('http://board.example.test')
  assert.equal(createOngoingTrace({ ...config(), origin: window.location.origin }), undefined)
  t.mock.timers.tick(500)
  assert.equal(calls.length, 0)
})

test('page-local aliases link receipts and commits without exposing records or filter values', t => {
  const calls = setup(t)
  const trace = createOngoingTrace(config())
  const item = { id: 7291421, title: 'private name', key: 'T-410', url: origin, note: 'private data' }
  const read = trace.report(2)
  read('receive', { tasks: { items: [item], next_cursor: 'secret' } })
  read('apply')
  trace.commit(2, filters, [{ kind: 'task', item }])
  trace.commit(2, { ...filters, history: false }, [])
  t.mock.timers.tick(300)
  const [call] = calls
  assert.equal(call.url, './api/v1/reports/ongoing-trace')
  assert.equal(call.mode, 'same-origin')
  assert.equal(call.redirect, 'error')
  assert.equal(call.referrerPolicy, 'origin')
  assert.doesNotMatch(call.body, /7291421|private|T-410|secret|https:/)
  const { page, events: all } = JSON.parse(call.body)
  assert.deepEqual(all.filter(e => e.phase === 'receive').map(e => e.source), ['tasks', 'outcomes', 'goals', 'schedules'])
  const events = all.filter(e => e.source === 'tasks' || e.source === 'view')
  assert.match(page, /^[a-f0-9]{32}$/)
  assert.deepEqual(events.map(e => e.phase), ['start', 'receive', 'apply', 'commit', 'commit'])
  assert.deepEqual(all.map(e => e.seq), Array.from({ length: 14 }, (_, i) => i + 1))
  assert.deepEqual(events.map(e => e.page_index), [0, 0, 0, 0, 0])
  assert.deepEqual(events[1].visible, events[3].added)
  assert.deepEqual(events[4].removed, events[3].visible)
  assert.equal(events[4].filter_bits, 4)
})

test('ordered batches respect event, alias and byte limits and use fresh page IDs', t => {
  const calls = setup(t)
  for (let page = 0; page < 2; page++) {
    const trace = createOngoingTrace(config())
    for (let i = 0; i < 36; i++) {
      trace.commit(i, filters, Array.from({ length: 300 }, (_, k) => ({ kind: 'task', item: { id: i * 300 + k } })))
    }
    for (let i = 0; i < 16; i++) t.mock.timers.tick(250)
  }
  assert.equal(new Set(calls.map(c => JSON.parse(c.body).page)).size, 2)
  let total = 0
  for (const { body } of calls) {
    assert.ok(Buffer.byteLength(body) <= 16384)
    const { events } = JSON.parse(body)
    assert.ok(events.length <= 32)
    assert.ok(events.every(e => e.visible.length === 256 && e.added.length <= 256 && e.removed.length <= 256))
    total += events.length
  }
  assert.equal(total, 72)
})

test('turning tracing off or reaching expiry discards unsent events', t => {
  const calls = setup(t)
  const trace = createOngoingTrace(config())
  trace.report(0)
  trace.stop()
  trace.commit(0, filters, [])
  const expiring = createOngoingTrace(config())
  expiring.report(0)
  t.mock.method(Date, 'now', () => Date.parse('2099-12-14T12:00:00Z'))
  t.mock.timers.tick(500)
  assert.equal(calls.length, 0)
})

test('telemetry failure stops the trace without retry or error propagation', async t => {
  const calls = setup(t, () => { throw new Error('offline') })
  const trace = createOngoingTrace(config())
  trace.report(3)('abort')
  t.mock.timers.tick(300)
  await new Promise(setImmediate)
  trace.report(4)
  t.mock.timers.tick(300)
  assert.equal(calls.length, 1)
})

test('history refits record visibility changes once within the same refresh', t => {
  const calls = setup(t)
  const trace = createOngoingTrace(config())
  const history = { kind: 'history', item: { id: 20 } }
  const ready = { kind: 'task', item: { id: 10 } }
  trace.commit(1, filters, [ready])
  for (const rows of [[ready], [history, ready], [history, ready], [ready]]) {
    trace.commit(1, filters, rows, true)
  }
  t.mock.timers.tick(300)
  const { events } = JSON.parse(calls[0].body)
  assert.deepEqual(events.map(e => e.visible), [[1], [2, 1], [1]])
  assert.deepEqual(events[1].added, [2])
  assert.deepEqual(events[2].removed, [2])
})
