import assert from 'node:assert/strict'
import test from 'node:test'
import { BOARD_SYNC_STALE_MS, reloadFrontend, request, signOut, watchBoardRevision, watchFrontendBuild } from './data.js'

test('signs out through the mounted same-origin POST and requires confirmation', async t => {
  const originalFetch = globalThis.fetch
  t.after(() => { globalThis.fetch = originalFetch })
  const statuses = [204, 403]
  globalThis.fetch = async (path, options) => {
    assert.equal(path, './auth/logout')
    assert.deepEqual(options, { method: 'POST', credentials: 'same-origin' })
    return new Response(null, { status: statuses.shift() })
  }
  await signOut()
  await assert.rejects(signOut(), /Sign out failed/)
  assert.equal(statuses.length, 0)
})

test('only a matching first poll confirms reads started after the session', async t => {
  const saved = { document: globalThis.document, fetch: globalThis.fetch, window: globalThis.window }
  t.after(() => Object.assign(globalThis, saved))
  let tick
  globalThis.document = { visibilityState: 'visible', hasFocus: () => true, addEventListener() {}, removeEventListener() {} }
  globalThis.window = { setInterval(callback) { tick = callback; return 1 }, clearInterval() {}, addEventListener() {}, removeEventListener() {} }
  for (const token of ['same', 'changed', undefined, null]) {
    const confirmations = []
    let polls = 0
    globalThis.fetch = async path => {
      polls++
      assert.equal(path, polls === 1 || (token === null && polls === 2) ? './api/v1/revision?viewer=true' : './api/v1/revision')
      if (token === null && polls === 1) throw new Error('offline')
      return Response.json({ revision: String(polls), viewer_revision: polls === 1 ? token : 'same' })
    }
    const watcher = watchBoardRevision(match => confirmations.push(match), undefined, { sessionRevision: 'same' })
    try {
      await new Promise(setImmediate)
      await tick()
      await watcher.retry()
      assert.deepEqual(confirmations, token === null ? [false, false] : [token === 'same', false, false])
    } finally {
      watcher.stop()
    }
  }
})

test('keeps the previous board while disconnected and refreshes on recovery', async () => {
  const host = { document: globalThis.document, fetch: globalThis.fetch, window: globalThis.window }
  let tick
  const replies = ['initial', null, 'initial', 'after-write']
  const statuses = []
  let refreshes = 0
  globalThis.document = { visibilityState: 'visible', hasFocus: () => true, addEventListener() {}, removeEventListener() {} }
  globalThis.window = { setInterval(callback) { tick = callback; return 1 }, clearInterval() {}, addEventListener() {}, removeEventListener() {} }
  globalThis.fetch = async path => {
    assert.equal(path, './api/v1/revision')
    const revision = replies.shift()
    if (revision === null) throw new Error('connection lost')
    return Response.json({ revision })
  }
  const { stop } = watchBoardRevision(() => { refreshes += 1 }, status => statuses.push(status))
  try {
    await new Promise(setImmediate)
    assert.equal(refreshes, 1)
    assert.deepEqual(statuses[0], { checking: true })
    assert.match(statuses[1].checkedAt, /Z$/)
    assert.equal(statuses[1].source, 'poll')
    await tick()
    assert.equal(refreshes, 1)
    assert.deepEqual(statuses.slice(-2), [{ checking: true }, { stale: true, backendUnavailable: false, checking: false }])
    await tick()
    assert.equal(refreshes, 2)
    assert.equal(statuses.at(-1).stale, false)
    assert.equal(statuses.at(-1).checking, false)
    await tick()
    assert.equal(refreshes, 3)
    assert.equal(statuses.at(-1).stale, false)
    assert.match(statuses.at(-1).checkedAt, /Z$/)
  } finally {
    stop()
    Object.assign(globalThis, host)
  }
})

test('revision socket refreshes on change, confirms a quiet stream and falls back on disconnect', async t => {
  const saved = { document: globalThis.document, fetch: globalThis.fetch, window: globalThis.window }
  const sockets = []
  const statuses = []
  let initialPoll
  let timer
  let polls = 0
  let refreshes = 0
  let httpRevision = '1-1'
  let httpStatus = 200
  class FixtureSocket {
    constructor(url) {
      assert.equal(url.href, 'wss://fixture.example.test/tasks/api/v1/revisions')
      this.readyState = 0
      sockets.push(this)
    }
    connect() {
      this.readyState = 1
      this.onopen()
    }
    close() {
      this.readyState = 3
      this.onclose()
    }
    sendRevision(revision) {
      this.onmessage({ data: JSON.stringify({ revision }) })
    }
  }
  globalThis.document = {
    baseURI: 'https://fixture.example.test/tasks/', visibilityState: 'visible', hasFocus: () => true,
    addEventListener() {}, removeEventListener() {},
  }
  globalThis.window = {
    location: { href: 'https://fixture.example.test/tasks/tickets/1' }, WebSocket: FixtureSocket,
    setInterval(next) { timer = next; return 1 }, clearInterval() {}, addEventListener() {}, removeEventListener() {},
  }
  globalThis.fetch = async (path, { signal }) => {
    if (path === './api/v1/reports') return new Response(null, { status: 500 })
    assert.equal(path, './api/v1/revision')
    polls += 1
    if (polls === 1) return new Promise(resolve => { initialPoll = { resolve, signal } })
    if (httpStatus !== 200) return new Response(null, { status: httpStatus })
    if (httpRevision === null) throw new Error('connection lost')
    return Response.json({ revision: httpRevision })
  }
  const { stop, retry } = watchBoardRevision(() => { refreshes += 1 }, status => statuses.push(status), { websocket: true })
  try {
    assert.deepEqual(statuses, [{ checking: true }])
    sockets[0].connect()
    assert.equal(initialPoll.signal.aborted, true)
    assert.equal(statuses.length, 1)
    sockets[0].sendRevision('1-1')
    assert.equal(refreshes, 1)
    assert.equal(statuses.at(-1).source, 'socket')
    assert.equal(statuses.at(-1).checking, false)
    assert.match(statuses.at(-1).checkedAt, /Z$/)
    initialPoll.resolve(Response.json({ revision: 'aborted' }))
    await new Promise(setImmediate)
    assert.equal(refreshes, 1)
    assert.equal(statuses.length, 2)
    sockets[0].sendRevision('2-2')
    assert.equal(refreshes, 2)
    await timer()
    assert.equal(polls, 1)
    sockets[0].close()
    httpRevision = '3-3'
    await timer()
    assert.equal(sockets.length, 2)
    assert.equal(polls, 2)
    assert.equal(refreshes, 3)
    assert.equal(statuses.at(-1).source, 'poll')
    assert.equal(statuses.at(-1).checking, false)
    sockets[1].close()
    httpRevision = null
    await timer()
    assert.deepEqual(statuses.at(-1), { stale: true, backendUnavailable: false, checking: false })
    assert.equal(refreshes, 3)
    sockets[2].connect()
    sockets[2].sendRevision('3-3')
    assert.equal(statuses.at(-1).source, 'socket')
    assert.equal(statuses.at(-1).stale, false)
    assert.equal(statuses.at(-1).checking, false)
    assert.equal(refreshes, 4)

    httpStatus = 503
    await assert.rejects(request('/reports'), /Taskboard could not complete this request/)
    await new Promise(setImmediate)
    assert.equal(statuses.at(-1).backendUnavailable, true)
    sockets[2].sendRevision('4-4')
    assert.equal(statuses.at(-1).backendUnavailable, true)
    assert.equal(refreshes, 4)
    httpStatus = 200
    httpRevision = '4-4'
    await retry()
    assert.equal(statuses.at(-1).backendUnavailable, false)
    assert.equal(refreshes, 5)

    const confirmed = Date.parse(statuses.at(-1).checkedAt)
    const quietSince = t.mock.method(Date, 'now', () => confirmed + BOARD_SYNC_STALE_MS / 2 - 1)
    const beforeProbe = polls
    await timer()
    assert.equal(polls, beforeProbe)
    quietSince.mock.mockImplementation(() => confirmed + BOARD_SYNC_STALE_MS / 2)
    await timer()
    assert.equal(polls, beforeProbe + 1)
    assert.equal(statuses.at(-1).source, 'poll')
    assert.equal(refreshes, 5)

    assert.equal(window.location.href, 'https://fixture.example.test/tasks/tickets/1')
  } finally {
    stop()
    Object.assign(globalThis, saved)
  }
})

test('Ongoing checks on a slightly early timer tick without overlapping a slow request', async t => {
  const host = { document: globalThis.document, fetch: globalThis.fetch, window: globalThis.window }
  let tick
  let now = 0
  let requests = 0
  t.mock.method(Date, 'now', () => now)
  globalThis.document = Object.assign(new EventTarget(), { visibilityState: 'visible', hasFocus: () => true })
  globalThis.window = Object.assign(new EventTarget(), {
    setInterval(callback, delay) { tick = callback; assert.equal(delay, 10_000); return 1 },
    clearInterval() {},
  })
  globalThis.fetch = async () => Response.json({ revision: String(++requests) })
  const watcher = watchBoardRevision(() => {}, undefined, { interval: 10_000 })
  t.after(() => { watcher.stop(); Object.assign(globalThis, host) })
  await new Promise(setImmediate)
  now = 9998
  const pending = tick()
  assert.equal(requests, 2)
  now = 20000
  await tick()
  assert.equal(requests, 2)
  await pending
  now = 30000
  await tick()
  assert.equal(requests, 3)
})

test('slower revision polling pauses in hidden or unfocused documents and resumes without replaying missed polls', async t => {
  const host = { document: globalThis.document, fetch: globalThis.fetch, window: globalThis.window }
  t.after(() => Object.assign(globalThis, host))
  let focused = true
  let now = 0
  let polls = 0
  let tick
  let interval
  t.mock.method(Date, 'now', () => now)
  globalThis.document = Object.assign(new EventTarget(), { visibilityState: 'visible', hasFocus: () => focused })
  globalThis.window = Object.assign(new EventTarget(), {
    setInterval(callback, delay) { tick = callback; interval = delay; return 1 },
    clearInterval() { interval = undefined },
  })
  globalThis.fetch = async path => path === './api/v1/revision'
    ? Response.json({ revision: String(++polls) }) : new Response(null, { status: 503 })
  const watcher = watchBoardRevision(() => {}, undefined, { interval: 60_000 })
  try {
    await new Promise(setImmediate)
    assert.equal(interval, 60_000)
    assert.equal(polls, 1)
    await assert.rejects(request('/tasks'), /Taskboard could not complete this request/)
    assert.equal(polls, 1)

    now += 10_000
    focused = false
    window.dispatchEvent(new Event('blur'))
    assert.equal(interval, undefined)
    await tick()
    assert.equal(polls, 1)
    focused = true
    window.dispatchEvent(new Event('focus'))
    assert.equal(polls, 1)
    assert.equal(interval, 60_000)

    document.visibilityState = 'hidden'
    document.dispatchEvent(new Event('visibilitychange'))
    now += 180_000
    await tick()
    assert.equal(polls, 1)
    document.visibilityState = 'visible'
    document.dispatchEvent(new Event('visibilitychange'))
    window.dispatchEvent(new Event('focus'))
    await new Promise(setImmediate)
    assert.equal(polls, 2)
    assert.equal(interval, 60_000)
    await watcher.retry()
    assert.equal(polls, 3)
    now += 20_000
    await tick()
    assert.equal(polls, 4)
    now += 40_000
    await tick()
    assert.equal(polls, 5)
  } finally {
    watcher.stop()
  }
})

test('detects frontend builds without navigating and reloads the current route only when requested and safe', async t => {
  const host = { document: globalThis.document, fetch: globalThis.fetch, window: globalThis.window }
  t.after(() => Object.assign(globalThis, host))
  const initial = 'a'.repeat(64)
  const changed = 'b'.repeat(64)
  const requests = []
  const updates = []
  const reloads = []
  let tick
  let visibilityChanged
  const focusListeners = new Map()
  let focused = true
  let finishHiddenRequest
  const hiddenRequest = new Promise(resolve => { finishHiddenRequest = resolve })
  const replies = [
    Response.json({ build: initial }),
    new Error('connection lost'),
    Response.json({ build: 'invalid response' }),
    Response.json({ build: changed }),
    Response.json({ build: initial }),
    Response.json({ build: changed }),
    hiddenRequest,
    Response.json({ build: changed }),
  ]
  let editing = false
  globalThis.document = {
    visibilityState: 'visible',
    hasFocus: () => focused,
    addEventListener(event, listener) {
      assert.equal(event, 'visibilitychange')
      visibilityChanged = listener
    },
    removeEventListener(event, listener) {
      assert.equal(event, 'visibilitychange')
      assert.equal(visibilityChanged, listener)
    },
    querySelector(selector) {
      if (selector === 'meta[name="tasks-frontend-build"]') return { content: initial }
      if (selector === '[data-reload-blocked="true"]') return editing ? {} : null
      throw new Error(`Unexpected selector ${selector}`)
    },
  }
  const route = 'https://board.example.test/tasks/?view=shared#task-43'
  globalThis.window = {
    location: { href: route, reload(...args) { reloads.push([this.href, ...args]) } },
    addEventListener(event, listener) { focusListeners.set(event, listener) },
    removeEventListener(event) { focusListeners.delete(event) },
    setInterval(callback, interval) {
      assert.equal(interval, 5_000)
      tick = callback
      return 1
    },
    clearInterval(timer) { assert.equal(timer, 1) },
  }
  globalThis.fetch = async (path, options) => {
    requests.push({ path, ...options })
    const response = replies.shift()
    if (response instanceof Error) throw response
    return response
  }
  const stop = watchFrontendBuild(value => updates.push(value))
  try {
    await new Promise(setImmediate)
    assert.deepEqual(updates, [false])
    await tick()
    await tick()
    assert.deepEqual(updates, [false])
    assert.deepEqual(reloads, [])
    editing = true
    await tick()
    assert.equal(reloadFrontend(), false)
    await tick()
    await tick()
    assert.deepEqual(updates, [false, true, false, true])
    assert.deepEqual(reloads, [])

    editing = false
    const inFlight = tick()
    document.visibilityState = 'hidden'
    visibilityChanged()
    await tick()
    assert.equal(requests.length, 7)
    assert.equal(requests.at(-1).signal.aborted, true)
    finishHiddenRequest(Response.json({ build: changed }))
    await inFlight
    assert.deepEqual(reloads, [])

    focused = false
    document.visibilityState = 'visible'
    visibilityChanged()
    await tick()
    assert.equal(requests.length, 7)
    const lastPoll = Date.now()
    t.mock.method(Date, 'now', () => lastPoll + 5_000)
    focused = true
    focusListeners.get('focus')()
    await new Promise(setImmediate)
    assert.deepEqual(updates, [false, true, false, true, true])
    assert.deepEqual(reloads, [])
    assert.equal(reloadFrontend(), true)
    assert.deepEqual(reloads, [[route]])
    assert.equal(replies.length, 0)
    assert.equal(requests.length, 8)
    for (const { path, cache, credentials, method } of requests) {
      assert.deepEqual({ path, cache, credentials, method }, {
        path: './api/v1/frontend-build', cache: 'no-store', credentials: 'same-origin', method: 'GET',
      })
    }
  } finally {
    stop()
  }
})

test('requested frontend reload waits for concurrent mutations after navigation removes their controls', async t => {
  const host = { document: globalThis.document, fetch: globalThis.fetch, window: globalThis.window }
  t.after(() => Object.assign(globalThis, host))
  const updates = []
  let reloads = 0
  let tick
  let finishWatch
  let finishHandling
  let finishRead
  const watchBody = new Promise(resolve => { finishWatch = resolve })
  const handlingResponse = new Promise(resolve => { finishHandling = resolve })
  const readResponse = new Promise(resolve => { finishRead = resolve })
  globalThis.document = {
    visibilityState: 'visible',
    hasFocus: () => true,
    addEventListener() {},
    removeEventListener() {},
    querySelector(selector) {
      return selector === 'meta[name="tasks-frontend-build"]' ? { content: 'a'.repeat(64) } : null
    },
  }
  globalThis.window = {
    location: { reload() { reloads += 1 } },
    setInterval(callback) { tick = callback },
    clearInterval() {},
    addEventListener() {},
    removeEventListener() {},
  }
  globalThis.fetch = async path => {
    switch (path) {
      case './api/v1/tasks/43/watch': return { status: 200, ok: true, json: () => watchBody }
      case './api/v1/notifications/requests/9/handled': return handlingResponse
      case './api/v1/reports': return readResponse
      case './api/v1/frontend-build': return Response.json({ build: 'b'.repeat(64) })
      default: throw new Error(`Unexpected path ${path}`)
    }
  }
  const watch = request('/tasks/43/watch', { body: { watch: true } })
  const handling = request('/notifications/requests/9/handled', { method: 'POST' })
  const read = request('/reports')
  const stop = watchFrontendBuild(value => updates.push(value))
  try {
    await new Promise(setImmediate)
    assert.deepEqual(updates, [true])
    assert.equal(reloadFrontend(), false)
    assert.equal(reloads, 0)

    finishHandling(Response.json({ error: 'Write failed' }, { status: 503 }))
    await assert.rejects(handling, /Write failed/)
    await tick()
    assert.deepEqual(updates, [true, true])
    assert.equal(reloadFrontend(), false)
    assert.equal(reloads, 0)

    finishWatch({ watching: true })
    await watch
    await tick()
    assert.deepEqual(updates, [true, true, true])
    assert.equal(reloads, 0)
    assert.equal(reloadFrontend(), true)
    assert.equal(reloads, 1)

    finishRead(Response.json({ items: [] }))
    await read
  } finally {
    stop()
  }
})

test('Team return checks the revision once and ignores the superseded Activity poll', async t => {
  const saved = { document: globalThis.document, fetch: globalThis.fetch, window: globalThis.window }
  let tick, delay, release, previousSignal
  globalThis.document = Object.assign(new EventTarget(), { visibilityState: 'visible', hasFocus: () => true })
  globalThis.window = Object.assign(new EventTarget(), {
    setInterval(callback, ms) { tick = callback; delay = ms; return 1 },
    clearInterval() { delay = undefined },
  })
  let polls = 0
  globalThis.fetch = async (path, { signal }) => {
    polls++
    if (polls === 2) {
      previousSignal = signal
      await new Promise(resolve => { release = resolve })
      return Response.json({ revision: 'obsolete' })
    }
    return Response.json({ revision: polls > 3 ? 'changed' : 'same' })
  }
  let changes = 0
  const watcher = watchBoardRevision(() => { changes++ }, undefined, { interval: 10_000 })
  t.after(() => { watcher.stop(); Object.assign(globalThis, saved) })
  await new Promise(setImmediate)
  watcher.setInterval(60_000)
  assert.equal(delay, 60_000)
  watcher.setInterval(10_000)
  assert.equal(previousSignal.aborted, true)
  release()
  await new Promise(setImmediate)
  assert.equal(delay, 10_000)
  assert.equal(polls, 3)
  assert.equal(changes, 1)
  await tick()
  assert.equal(changes, 2)
})
