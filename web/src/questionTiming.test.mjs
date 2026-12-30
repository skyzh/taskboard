import assert from 'node:assert/strict'
import test from 'node:test'
import { appTimes, installQuestionTiming } from './questionTiming.js'

test('retain only numeric app durations for completed reads inside the interaction', () => {
  const read = (path, duration) => ({
    name: 'https://example.org/tasks/api/v1/' + path, initiatorType: 'fetch', startTime: 10, responseEnd: 30,
    serverTiming: [{ name: 'app', duration, description: 'private' }],
  })
  const ticket = read('tasks/ABC-123', 12)
  assert.deepEqual(appTimes([
    read('notifications/inbox?agent=private', 0), read('notifications/inbox', 2),
    read('notifications/requests?request_id=42', 4), ticket, read('tasks/ABC-123/activity', 10),
    { ...ticket, startTime: 9 }, { ...ticket, responseEnd: 31 }, { ...ticket, responseEnd: 0 },
    { ...ticket, serverTiming: [] }, { ...ticket, initiatorType: 'img' },
  ], 10, 30), { inbox: [0, 2], request: [4], ticket: [12] })
})

test('only an explicit Questions page starts measuring', t => {
  const before = globalThis.location
  t.after(() => { globalThis.location = before })
  for (const url of ['/inbox?type=question', '/reports?type=question#question-timing', '/inbox?type=fyi#question-timing']) {
    globalThis.location = new URL(url, 'https://example.org')
    installQuestionTiming() // No DOM or animation frame access without opt-in.
  }
})

test('measure one page, open and Next only after matching context and controls', t => {
  const listeners = {}
  const listen = (name, fn) => { listeners[name] = fn }
  let frame
  const entries = []
  const previous = { isConnected: true }
  const next = { getAttribute: () => null, closest: () => previous }
  const form = { querySelectorAll: () => [{}, {}], nextElementSibling: { querySelector: () => true } }
  let loaded = false
  const ticket = { contains: node => node === form, querySelector: () => loaded }
  const globals = {
    location: new URL('https://example.org/inbox?type=question#question-timing'),
    document: {
      addEventListener: listen, querySelector: () => true,
      getElementById: id => ({ 'task-2': ticket, 'attention-reply-3': form })[id],
    },
    window: { addEventListener: listen },
    requestAnimationFrame: fn => { frame = fn },
    cancelAnimationFrame: () => { frame = null },
  }
  for (const [key, value] of Object.entries(globals)) {
    const original = globalThis[key]
    t.after(() => { globalThis[key] = original })
    globalThis[key] = value
  }
  t.mock.method(performance, 'measure', name => entries.push(name))
  installQuestionTiming()
  frame()
  listeners.click({ target: { closest: selector => selector.includes('inbox-at') ? {} : null } })
  globalThis.location = new URL('https://example.org/tickets/2?attention-request=4')
  frame()
  location.search = '?attention-request=3'
  frame()
  assert.deepEqual(entries, ['Questions: initial page'])
  loaded = true
  frame()
  listeners.click({ target: { closest: selector => selector.includes('acknowledgment-next') && next } })
  frame()
  assert.equal(entries.length, 2)
  previous.isConnected = false
  frame()
  assert.deepEqual(entries, ['Questions: initial page', 'Questions: first open', 'Questions: next'])
})
