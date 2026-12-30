import assert from 'node:assert/strict'
import test from 'node:test'
import { questionSession } from './questionStartup.js'

const base = new URL('https://example.org/tasks/')
const path = '/session?revision=true'

test('only mounted Question entries begin a session read and only the first consumer reuses it', async t => {
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    calls.push([url, options.credentials, options.method])
    return Response.json({ viewer_revision: String(calls.length) })
  })
  for (const route of ['inbox?type=fyi', 'reports', 'public/knowledge', 'tickets/1?inbox-at=now',
    'tickets/T-2?decision-request=3&decision-request=4&inbox-at=now',
    'tickets/2?attention-request=1', '/inbox?type=question', 'https://elsewhere.test/tasks/inbox?type=question']) {
    assert.equal(questionSession(new URL(route, base), base), undefined)
  }
  assert.equal(calls.length, 0)
  for (const route of ['inbox?type=question', 'notifications?type=question',
    'tickets/12?attention-request=2&inbox-at=now', 'tickets/OPS-2?decision-request=3&inbox-at=now']) {
    calls.length = 0
    const read = questionSession(new URL(route, base), base)
    assert.deepEqual(calls, [['./api/v1/session?revision=true', 'same-origin', 'GET']])
    assert.equal((await read(path, new AbortController())).viewer_revision, '1')
    assert.equal((await read(path, new AbortController())).viewer_revision, '2')
  }
})

test('a session failure reaches the normal reader and retry fetches a new response', async t => {
  let calls = 0
  t.mock.method(globalThis, 'fetch', async () => ++calls === 1
    ? Response.json({ error: 'Sign in' }, { status: 401 }) : Response.json({ actor: null }))
  const read = questionSession(new URL('inbox?type=question', base), base)
  await new Promise(setImmediate)
  await assert.rejects(read(path, new AbortController()), { status: 401 })
  assert.deepEqual(await read(path, new AbortController()), { actor: null })
})

test('abandoning the route or aborting the consumer cancels the opening read', async t => {
  t.mock.method(globalThis, 'fetch', (url, { signal }) => url.endsWith('/session')
    ? Promise.resolve(Response.json({ actor: null }))
    : new Promise((_, reject) => signal.addEventListener('abort', () => reject(signal.reason))))
  const url = new URL('inbox?type=question', base)
  const changed = questionSession(url, base)
  assert.deepEqual(await changed('/session', new AbortController()), { actor: null })
  const controller = new AbortController()
  const pending = questionSession(url, base)(path, controller)
  controller.abort()
  await assert.rejects(pending, { name: 'AbortError' })
})
