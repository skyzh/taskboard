import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

let vite
let ResourcesContents
let ResourceHistoryRows
let matchesResourceReadback
let resourceRequest
let scheduleResourceExpiry

before(async () => {
  vite = await createServer({
    root: fileURLToPath(new URL('..', import.meta.url)),
    configFile: false,
    optimizeDeps: { noDiscovery: true },
    server: { middlewareMode: true, ws: false, hmr: false, watch: null },
  })
  ;({ ResourcesContents, ResourceHistoryRows, matchesResourceReadback, resourceRequest, scheduleResourceExpiry } =
    await vite.ssrLoadModule('/src/Resources.jsx'))
})

after(() => vite?.close())

const path = '/projects/T/resources'
const claim = {
  claim_id: 'claim-1', holder: { id: 'private-principal', name: 'Avery' }, ticket: 'T-42', url: null,
  claimed_at: '2030-04-01T16:00:00Z', expires_at: '2030-04-01T16:30:00Z', revision: 1,
}
const resource = {
  key: 'staging-slot', title: 'Staging slot', conditions: '<verify staging>\nHold the slot while tests run.',
  max_minutes: 30, can_claim: false, can_renew: false, can_release: false, claim,
}
const reservation = { ...claim, units: 4, can_renew: true, can_release: true }
const otherReservation = { ...claim, claim_id: 'claim-2', holder: { name: 'Blake' },
  ticket: null, units: 2, expires_at: '2030-04-01T16:31:00Z', can_renew: false, can_release: false }
const weighted = {
  ...resource, claim: null, claims: [reservation, otherReservation], capacity: 6, per_dri_cap: 4,
  release_policy: 'explicit_or_expiry', used_units: 6, available_units: 0,
  my_used_units: 4, my_available_units: 0, next_expiry_at: reservation.expires_at,
  queue: [], can_enqueue: true, can_renew: true, can_release: true,
}

function render(items, canDefine) {
  return renderToStaticMarkup(React.createElement(ResourcesContents, {
    data: { project: 'T', can_define: canDefine, items }, writeContext: { project: 'T', listPath: path }, revision: 1,
  }))
}

test('shows the project claim, plain-text conditions, and no unauthorized writes', () => {
  const html = render([resource], false)
  assert.match(html, /Staging slot/)
  assert.match(html, /&lt;verify staging&gt;\nHold the slot while tests run\./)
  assert.match(html, /<dd>Avery<\/dd>/)
  assert.match(html, /href="#task-T-42"/)
  assert.match(html, /dateTime="2030-04-01T16:00:00Z"/)
  assert.match(html, /dateTime="2030-04-01T16:30:00Z"/)
  assert.match(html, /<summary>Claim history<\/summary>/)
  assert.doesNotMatch(html, /Define resource|Edit definition|Claim resource|Renew claim|Release claim|private-principal/)
})

test('renders manager definition and only the available claim actions', () => {
  const available = { ...resource, claim: null, can_claim: true }
  const claimHtml = render([available], true)
  assert.match(claimHtml, /Edit definition/)
  assert.match(claimHtml, /Define resource/)
  assert.match(claimHtml, /<input type="number" min="1" max="30" required="" name="minutes"/)
  assert.match(claimHtml, /<input type="checkbox" required="" name="checked_conditions"/)
  assert.match(claimHtml, /I checked the claim conditions\./)
  assert.doesNotMatch(claimHtml, /Renew claim|Release claim/)
  const holderHtml = render([{ ...resource, can_renew: true, can_release: true }], false)
  assert.match(holderHtml, /Renew claim/)
  assert.match(holderHtml, /Release claim/)
  assert.doesNotMatch(holderHtml, /Claim resource|Define resource/)
})

test('offers ticket-linked claims during an active lease and shows the signed queue in order', () => {
  const queue = [
    { id: 5, ticket: 'T-50', minutes: 4, state: 'waiting', can_cancel: false },
    { id: 6, ticket: 'T-49', minutes: 3, state: 'waiting', can_cancel: true },
  ]
  const html = render([{ ...resource, queue, can_enqueue: true }], false)
  assert.match(html, /Claim with ticket/)
  assert.doesNotMatch(html, /Claim resource|Pull request/)
  assert.match(html, /href="#task-T-50".*4 min.*href="#task-T-49".*3 min/)
  assert.match(html, /aria-label="Cancel claim request for T-49"/)
  assert.doesNotMatch(html, /Cancel claim request for T-50/)
  const holder = render([{ ...resource, queue, can_release: true }], false)
  assert.doesNotMatch(holder, /Claim with ticket/)
  const publicQueue = queue.map(entry => ({ ...entry, can_cancel: false }))
  const publicHtml = render([{ ...resource, queue: publicQueue, can_enqueue: false }], false)
  assert.match(publicHtml, /Claim queue/)
  assert.doesNotMatch(publicHtml, /Claim with ticket|Cancel request/)
})

test('shows signed numeric availability and the permitted control beside each reservation', () => {
  const html = render([weighted], false)
  assert.match(html, /<dt>Available units<\/dt><dd>0 of 6<\/dd>/)
  assert.match(html, /<dt>Your reserved units<\/dt><dd>4<\/dd>/)
  assert.match(html, /<dt>Next expiry<\/dt><dd><time dateTime="2030-04-01T16:30:00Z"/)
  assert.match(html, /<dt>Units<\/dt><dd>4<\/dd>/)
  assert.match(html, /<dt>Units<\/dt><dd>2<\/dd>/)
  assert.equal(html.match(/>Release claim</g).length, 1)
  assert.equal(html.match(/>Renew claim</g).length, 1)
  assert.doesNotMatch(html, /Unavailable link|>Claim resource</)
  assert.match(html, />Claim with ticket</)

  const expiryOnly = render([{ ...weighted, release_policy: 'expiry_only',
    claims: [{ ...reservation, can_release: false }, otherReservation] }], false)
  assert.match(expiryOnly, /<dt>Release policy<\/dt><dd>Expiry only<\/dd>/)
  assert.doesNotMatch(expiryOnly, />Release claim</)
})

test('renders historical claim phases, actorless expiry, and safe ticket and PR links', () => {
  const rows = [
    { event_id: 4, action: 'expire', at: claim.expires_at, actor: null, claim },
    { event_id: 3, action: 'release', at: claim.claimed_at, actor: claim.holder,
      claim: { ...claim, ticket: null, url: 'https://github.com/fictional/repo/pull/3' } },
    { event_id: 2, action: 'renew', at: claim.claimed_at, actor: claim.holder,
      claim: { ...claim, ticket: null, url: 'javascript:unsafe()' } },
    { event_id: 1, action: 'claim', at: claim.claimed_at, actor: claim.holder, claim },
  ]
  const html = renderToStaticMarkup(React.createElement(ResourceHistoryRows, { items: rows }))
  for (const label of ['Expired', 'Released', 'Renewed', 'Claimed']) assert.match(html, new RegExp(`<strong>${label}<\/strong>`))
  assert.match(html, /href="#task-T-42"/)
  assert.match(html, /href="https:\/\/github\.com\/fictional\/repo\/pull\/3"/)
  assert.doesNotMatch(html, /javascript:|private-principal/)
})

test('an ambiguous submission reuses its key only for the exact operation and payload', () => {
  let counter = 0
  const next = () => `key-${++counter}`
  const body = { claim_id: claim.claim_id, revision: claim.revision, minutes: 20 }
  const renew = `${path}/staging-slot/renew`
  const first = resourceRequest(null, renew, body, next)
  assert.equal(resourceRequest(first, renew, { ...body }, next), first)
  assert.notEqual(resourceRequest(first, renew, { ...body, revision: 2 }, next).key, first.key)
  assert.notEqual(resourceRequest(first, `${path}/staging-slot/release`, body, next).key, first.key)
})

test('checks each saved result against the signed project list', () => {
  const receipt = { project: 'T', key: resource.key, claim }
  const data = { project: 'T', items: [resource] }
  for (const action of ['claim', 'renew']) {
    assert.equal(matchesResourceReadback(data, 'T', resource.key, action, {}, receipt), true)
    assert.equal(matchesResourceReadback(data, 'T', resource.key, action, {},
      { ...receipt, claim: { ...claim, revision: 2 } }), false)
  }
  assert.equal(matchesResourceReadback(data, 'LAB', resource.key, 'claim', {}, receipt), false)
  const release = { claim_id: claim.claim_id, revision: claim.revision }
  const released = { ...receipt, claim: null }
  assert.equal(matchesResourceReadback(data, 'T', resource.key, 'release', release, released), false)
  assert.equal(matchesResourceReadback({ ...data, items: [{ ...resource, claim: null }] },
    'T', resource.key, 'release', release, released), true)
  assert.equal(matchesResourceReadback({ ...data, items: [{ ...resource, claim: { ...claim, claim_id: 'successor' } }] },
    'T', resource.key, 'release', release, released), true)
  assert.equal(matchesResourceReadback({ ...data, items: [{ ...resource, claim: null }] },
    'T', resource.key, 'release', release, { ...released, released_claim: { ...claim, revision: 2 } }), false)
  assert.equal(matchesResourceReadback(data, 'T', resource.key, 'define', resource, {}), true)
  assert.equal(matchesResourceReadback(data, 'T', resource.key, 'define', { ...resource, max_minutes: 60 }, {}), false)
})

test('checks the exact waiting, granted, and canceled queue receipts', () => {
  const entry = { id: 5, ticket: claim.ticket, minutes: 4, state: 'waiting' }
  const body = { ticket: entry.ticket, minutes: entry.minutes }
  const receipt = { project: 'T', key: resource.key, queue: entry }
  const data = { project: 'T', items: [{ ...resource, queue: [entry] }] }
  const emptyQueue = { project: 'T', items: [{ ...resource, queue: [] }] }
  assert.equal(matchesResourceReadback(data, 'T', resource.key, 'enqueue', body, receipt), true)
  assert.equal(matchesResourceReadback(emptyQueue, 'T', resource.key, 'enqueue', body, receipt), false)

  const granted = { ...receipt, queue: { ...entry, state: 'granted', claim, ready_event_id: 98 } }
  assert.equal(matchesResourceReadback(emptyQueue, 'T', resource.key, 'enqueue', body, granted), true)
  assert.equal(matchesResourceReadback(emptyQueue, 'T', resource.key, 'enqueue', body,
    { ...granted, queue: { ...granted.queue, ready_event_id: null } }), false)

  const canceled = { ...receipt, queue: { ...entry, state: 'canceled' } }
  assert.equal(matchesResourceReadback(emptyQueue, 'T', resource.key, 'cancel', { queue_id: entry.id }, canceled), true)
  assert.equal(matchesResourceReadback(data, 'T', resource.key, 'cancel', { queue_id: entry.id }, canceled), false)
  assert.equal(matchesResourceReadback(emptyQueue, 'T', resource.key, 'cancel', { queue_id: 8 }, canceled), false)
})

test('matches the numeric definition, reservation, and queue receipt against the signed list', () => {
  const data = { project: 'T', items: [weighted] }
  const receipt = { project: 'T', key: weighted.key, claim: reservation }
  assert.equal(matchesResourceReadback(data, 'T', weighted.key, 'define', weighted), true)
  assert.equal(matchesResourceReadback(data, 'T', weighted.key, 'define', { ...weighted, per_dri_cap: null }), false)
  assert.equal(matchesResourceReadback(data, 'T', weighted.key, 'claim', { units: 4 }, receipt), true)
  assert.equal(matchesResourceReadback(data, 'T', weighted.key, 'claim', { units: 2 }, receipt), false)
  assert.equal(matchesResourceReadback(data, 'T', weighted.key, 'renew', {},
    { ...receipt, claim: { ...reservation, expires_at: otherReservation.expires_at } }), false)

  const release = { claim_id: reservation.claim_id, revision: reservation.revision }
  const released = { ...receipt, claim: null, released_claim: reservation }
  assert.equal(matchesResourceReadback(data, 'T', weighted.key, 'release', release, released), false)
  const withoutReservation = { ...data, items: [{ ...weighted, claims: [otherReservation] }] }
  assert.equal(matchesResourceReadback(withoutReservation, 'T', weighted.key, 'release', release, released), true)
  assert.equal(matchesResourceReadback(withoutReservation, 'T', weighted.key, 'release', release, { ...released, released_claim: null }), false)

  const entry = { id: 27, ticket: reservation.ticket, minutes: 10, units: 4, state: 'waiting' }
  const queued = { ...data, items: [{ ...weighted, queue: [entry] }] }
  assert.equal(matchesResourceReadback(queued, 'T', weighted.key, 'enqueue', entry, { ...receipt, queue: entry }), true)
  assert.equal(matchesResourceReadback(queued, 'T', weighted.key, 'enqueue', entry,
    { ...receipt, queue: { ...entry, units: 2 } }), false)
})

test('refreshes at the earliest server-relative expiry and advances past an unchanged early response', t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const snapshot = {
    as_of: '2030-04-01T16:29:55Z',
    items: [{ ...resource, claim: { ...claim, expires_at: '2030-04-01T16:31:00Z' } }, resource],
  }
  const refreshed = []
  const record = expiry => refreshed.push(expiry)
  scheduleResourceExpiry(snapshot, -Infinity, record)
  t.mock.timers.tick(5999)
  assert.deepEqual(refreshed, [])
  t.mock.timers.tick(1)
  const firstExpiry = Date.parse(claim.expires_at)
  assert.deepEqual(refreshed, [firstExpiry])

  assert.equal(scheduleResourceExpiry({ ...snapshot, items: [resource] }, firstExpiry, record), undefined)
  scheduleResourceExpiry(snapshot, firstExpiry, record)
  t.mock.timers.tick(65999)
  assert.deepEqual(refreshed, [firstExpiry])
  t.mock.timers.tick(1)
  assert.deepEqual(refreshed, [firstExpiry, Date.parse(snapshot.items[0].claim.expires_at)])
})

test('cancels an obsolete expiry timer and leaves lists without a server clock on manual refresh', t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const unexpected = () => assert.fail('Expiry timer fired')
  const cancel = scheduleResourceExpiry({ as_of: claim.claimed_at, items: [resource] }, -Infinity, unexpected)
  cancel()
  assert.equal(scheduleResourceExpiry({ items: [resource] }, -Infinity, unexpected), undefined)
  t.mock.timers.tick(24 * 60 * 60 * 1000)
})

test('continues to the next numeric reservation after an earlier expiry has been refreshed', t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const refreshed = []
  const snapshot = { as_of: '2030-04-01T16:29:59Z', items: [weighted] }
  scheduleResourceExpiry(snapshot, Date.parse(reservation.expires_at), at => refreshed.push(at))
  t.mock.timers.tick(61999)
  assert.deepEqual(refreshed, [])
  t.mock.timers.tick(1)
  assert.deepEqual(refreshed, [Date.parse(otherReservation.expires_at)])
})
