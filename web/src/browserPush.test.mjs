import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { runInNewContext } from 'node:vm'

const script = readFileSync(new URL('../public/ask-sw.js', import.meta.url), 'utf8')
const scope = 'https://board.example/tasks/'
const endpoint = `${scope}api/v1/notifications/browser-push`
const generic = 'You have a new request.'
const inbox = '#notifications-needs-me'
const enrollment = 'enrolled-browser'
const decision = { enrollment, kind: 'decision', ask_id: 41, ticket: 7 }
const attention = { enrollment, kind: 'attention', ask_id: 42, ticket: 8 }
const decisionHref = '#task-7?decision-request=41'
const attentionHref = '#task-COURSE-14?attention-request=42'

function worker(settings, { ok = true, focusHref } = {}) {
  const listeners = {}
  const requests = []
  const notifications = []
  const navigations = []
  runInNewContext(script, {
    URL,
    URLSearchParams,
    async fetch(url, { credentials, cache }) {
      requests.push({ url: url.href, credentials, cache })
      return { ok, json: async () => ({ display_allowed: true, ...settings }) }
    },
    self: {
      registration: {
        scope,
        async showNotification(title, { body, data }) {
          notifications.push({ title, body, href: data?.href })
        },
      },
      clients: {
        async matchAll() {
          return focusHref ? [{
            url: scope + focusHref,
            async focus() { navigations.push(['focus', scope + focusHref]) },
          }] : []
        },
        async openWindow(url) { navigations.push(['open', url]) },
      },
      addEventListener(type, handler) { listeners[type] = handler },
    },
  })
  function dispatch(type, event) {
    let result
    listeners[type]({ ...event, waitUntil(work) { result = work } })
    return result
  }
  return {
    requests, notifications, navigations,
    push(payload) { return dispatch('push', { data: { json: () => payload } }) },
    click(href) { return dispatch('notificationclick', { notification: { data: { href }, close() {} } }) },
  }
}

test('legacy enrollment-only pushes keep the generic alert and Needs me destination', async () => {
  const browser = worker({ enrollment, include_details: true })
  await browser.push({ enrollment })
  assert.deepEqual(browser.requests, [{ url: endpoint, credentials: 'same-origin', cache: 'no-store' }])
  assert.deepEqual(browser.notifications, [{ title: 'Taskboard', body: generic, href: inbox }])
  await browser.click(browser.notifications[0].href)
  assert.deepEqual(browser.navigations, [['open', scope + inbox]])
})

test('authorized details are displayed as notification text and link to the exact request', async () => {
  for (const [payload, href] of [[decision, decisionHref], [attention, attentionHref]]) {
    const notification = { title: 'Review <sample>', body: 'Choose the next step.', href }
    const browser = worker({ enrollment, include_details: true, notification }, { focusHref: href })
    await browser.push(payload)
    assert.deepEqual(browser.requests, [{
      url: `${endpoint}?kind=${payload.kind}&ask_id=${payload.ask_id}&ticket=${payload.ticket}`,
      credentials: 'same-origin',
      cache: 'no-store',
    }])
    assert.deepEqual(browser.notifications, [notification])
    await browser.click(browser.notifications[0].href)
    assert.deepEqual(browser.navigations, [['focus', scope + href]])
  }
})

test('generic preference and missing details use generic text with the authorized request link', async () => {
  for (const settings of [
    { enrollment, include_details: false, notification: { title: 'Private', body: 'Private', href: decisionHref } },
    { enrollment, include_details: true, notification: { href: decisionHref } },
  ]) {
    const browser = worker(settings)
    await browser.push(decision)
    assert.deepEqual(browser.notifications, [{ title: 'Taskboard', body: generic, href: decisionHref }])
  }
})

test('unverifiable request details are discarded and unusable destinations fall back to Needs me', async () => {
  for (const href of [
    undefined, '#task-7?decision-request=40', '#task-8?decision-request=41',
    '#task-COURSE-14?attention-request=41', 'https://other.example/secret',
  ]) {
    const browser = worker({ enrollment, include_details: true, notification: { title: 'Private', body: 'Private', href } })
    await browser.push(decision)
    assert.deepEqual(browser.notifications, [{ title: 'Taskboard', body: generic, href: inbox }])
  }
  const browser = worker({ enrollment, include_details: true })
  await browser.push({ ...decision, ask_id: '41' })
  assert.deepEqual(browser.requests, [])
  assert.deepEqual(browser.notifications, [])
  await browser.click('https://other.example/secret')
  assert.deepEqual(browser.navigations, [['open', scope + inbox]])
})

test('queued request or legacy pushes never fall back after the signed display check denies them', async () => {
  for (const display_allowed of [false, undefined]) {
    for (const payload of [decision, attention, { enrollment }]) {
      const browser = worker({ enrollment, include_details: false, display_allowed })
      await browser.push(payload)
      assert.equal(browser.requests.length, 1)
      assert.deepEqual(browser.notifications, [])
    }
  }
})

test('revoked or mismatched enrollments suppress the alert', async () => {
  for (const browser of [worker({ enrollment: null }), worker({ enrollment: 'different' }), worker({}, { ok: false })]) {
    await browser.push(decision)
    assert.deepEqual(browser.notifications, [])
  }
})


test('watched notifications link to the exact still-visible Activity event', async () => {
  const watched = { enrollment, kind: 'watched', ask_id: 43, ticket: 7 }
  const href = '#event-43-log'
  const detailed = { title: 'Fictional ticket', body: 'A new note.', href }
  const browser = worker({ enrollment, include_details: true, notification: detailed })
  await browser.push(watched)
  assert.equal(browser.requests[0].url, `${endpoint}?kind=watched&ask_id=43&ticket=7`)
  assert.deepEqual(browser.notifications, [detailed])
  await browser.click(href)
  assert.deepEqual(browser.navigations, [['open', scope + href]])
  const generic = worker({ enrollment, include_details: false, notification: detailed })
  await generic.push(watched)
  assert.deepEqual(generic.notifications, [{ title: 'Taskboard', body: 'A ticket you follow has a new update.', href }])
  for (const notification of [undefined, { ...detailed, href: '#event-44-log' }]) {
    const stale = worker({ enrollment, include_details: true, notification })
    await stale.push(watched)
    assert.deepEqual(stale.notifications, [])
  }
})
