import React, { useEffect, useEffectEvent, useId, useRef, useState } from 'react'
import { BackLink, BoardLink } from './BoardNavigation.jsx'
import { request, useLoadedPages, useResource } from './data.js'
import ResourceTimeline from './ResourceTimeline.jsx'
import { LoadMore, ResourceStatus, TaskLink, Timestamp } from './shared.jsx'

const actions = { claim: 'Claimed', renew: 'Renewed', release: 'Released', expire: 'Expired' }
const writeMessages = {
  define: 'Resource saved.', claim: 'Resource claimed.', renew: 'Resource renewed.',
  release: 'Resource released.', cancel: 'Queue request canceled.',
}
const ticketKey = /^[A-Z][A-Z0-9]{0,7}-[1-9]\d{0,18}$/
const identity = () => crypto.randomUUID()
const releasePolicies = { explicit_or_expiry: 'Release or expiry', expiry_only: 'Expiry only' }
const integerLimit = 2 ** 31 - 1

export function scheduleResourceExpiry(data, refreshedThrough, refresh) {
  const asOf = Date.parse(data.as_of)
  if (!Number.isFinite(asOf)) return
  let earliest = Infinity
  for (const { claim, claims } of data.items) {
    for (const reservation of claims ?? [claim]) {
      const expiry = Date.parse(reservation?.expires_at)
      if (expiry > asOf && expiry > refreshedThrough) earliest = Math.min(earliest, expiry)
    }
  }
  if (!Number.isFinite(earliest)) return

  // Servers report whole seconds. Leave time for that clock to cross the boundary.
  const maxTimeout = 2 ** 31 - 1
  let timer
  function arm(remaining) {
    const delay = Math.min(remaining, maxTimeout)
    timer = setTimeout(() => {
      if (remaining > delay) arm(remaining - delay)
      else refresh(earliest)
    }, delay)
  }
  arm(earliest - asOf + 1000)
  return () => clearTimeout(timer)
}

export function resourceRequest(previous, path, body, createKey = identity) {
  const signature = JSON.stringify([path, body])
  return previous?.signature === signature ? previous : { signature, key: createKey() }
}

export function matchesResourceReadback(data, project, key, operation, submitted, receipt) {
  if (data.project !== project) return false
  const resource = data.items.find(item => item.key === key)
  if (!resource) return false
  if (operation === 'define') {
    return resource.title === submitted.title && resource.conditions === submitted.conditions
      && resource.max_minutes === submitted.max_minutes
      && ['capacity', 'per_dri_cap', 'release_policy'].every(field => !(field in submitted) || resource[field] === submitted[field])
  }
  if (receipt?.project !== project || receipt.key !== key) return false
  const weighted = Array.isArray(resource.claims)
  const reservations = resource.claims ?? (resource.claim ? [resource.claim] : [])
  if (operation === 'release') {
    const released = receipt.released_claim
    return Boolean(submitted.claim_id && !reservations.some(item => item.claim_id === submitted.claim_id)
      && (released ? released.claim_id === submitted.claim_id && released.revision === submitted.revision : !weighted))
  }
  const entry = receipt.queue
  if (operation === 'cancel') {
    return entry?.id === submitted.queue_id && entry.state === 'canceled'
      && Array.isArray(resource.queue) && !resource.queue.some(item => item.id === entry.id)
  }
  if (operation === 'enqueue') {
    if (!entry || entry.ticket !== submitted.ticket || entry.minutes !== submitted.minutes
      || (weighted && entry.units !== (submitted.units ?? 1))) return false
    if (entry.state === 'waiting') {
      return resource.queue?.some(item => item.id === entry.id && item.ticket === entry.ticket
        && item.minutes === entry.minutes && item.state === 'waiting' && (!weighted || item.units === entry.units)) === true
    }
    if (entry.state !== 'granted' || !entry.ready_event_id) return false
  }
  const claim = operation === 'enqueue' ? entry.claim : receipt.claim
  if (!claim || (weighted && operation !== 'renew' && claim.units !== (submitted.units ?? 1))) return false
  return reservations.some(item => item.claim_id === claim.claim_id && item.revision === claim.revision
    && (!weighted || (item.units === claim.units && item.expires_at === claim.expires_at)))
}

function useResourceWrite({ project, listPath, onReadback, onReadFailure }, allowExactRetry = false) {
  const saving = useRef(false)
  const retry = useRef(null)
  const [pending, setPending] = useState(false)
  const [result, setResult] = useState(null)

  async function save(key, operation, submitted) {
    if (saving.current) return false
    saving.current = true
    setPending(true)
    setResult(null)
    const defining = operation === 'define'
    const source = `${listPath}/${encodeURIComponent(key)}`
    const path = defining ? source : `${source}/${operation}`
    let written = false
    try {
      let body = submitted
      if (!defining && operation !== 'cancel') {
        retry.current = resourceRequest(retry.current, path, submitted)
        body = { ...submitted, request_key: retry.current.key }
      }
      const receipt = await request(path, { method: defining ? 'PUT' : 'POST', body })
      written = true
      retry.current = null
      const data = await request(listPath, { cache: 'no-store' })
      const verified = matchesResourceReadback(data, project, key, operation, submitted, receipt)
      onReadback(data)
      const message = operation === 'enqueue'
        ? receipt.queue?.state === 'granted' ? 'Resource claimed. Your ticket is Ready.' : 'Ticket added to the claim queue.'
        : writeMessages[operation]
      setResult({ message: verified ? message : 'Change saved. The current resource differs from the saved result.' })
      return verified
    } catch (error) {
      const retryable = allowExactRetry && !written && !defining && operation !== 'cancel'
        && (error.status == null || error.status >= 500)
      setResult(written
        ? { message: 'Change saved. The updated resource could not be loaded.' }
        : { message: error.message, error: true, retry: retryable ? () => save(key, operation, submitted) : undefined })
      if (written || [401, 403, 404, 409].includes(error.status)) onReadFailure()
      return false
    } finally {
      saving.current = false
      setPending(false)
    }
  }
  return { pending, result, save }
}

function WriteResult({ result, pending }) {
  return result && <>
    <p role={result.error ? 'alert' : 'status'}>{result.message}</p>
    {result.retry && <button type="button" disabled={pending} onClick={result.retry}>Retry request</button>}
  </>
}

function ClaimLink({ claim }) {
  if (ticketKey.test(claim.ticket || '')) return <TaskLink reference={claim.ticket} />
  if (claim.url && URL.canParse(claim.url)) {
    const link = new URL(claim.url)
    if (link.protocol === 'https:' && !link.username && !link.password) {
      return <BoardLink href={link.href}>Pull request</BoardLink>
    }
  }
  return 'Unavailable link'
}

export function ResourceClaimDetails({ claim }) {
  if (!claim) return <p className="schedule-muted">Available</p>
  return (
    <dl className="schedule-summary">
      <div><dt>Holder</dt><dd>{claim.holder?.name || 'Unavailable assignee'}</dd></div>
      {claim.units != null && <div><dt>Units</dt><dd>{claim.units}</dd></div>}
      {(claim.units == null || claim.ticket || claim.url) && <div><dt>Linked work</dt><dd><ClaimLink claim={claim} /></dd></div>}
      <div><dt>Claimed</dt><dd><Timestamp at={claim.claimed_at} /></dd></div>
      <div><dt>Expires</dt><dd><Timestamp at={claim.expires_at} /></dd></div>
    </dl>
  )
}

export function ResourceHistoryRows({ items }) {
  if (!items.length) return <p className="schedule-muted">No claim history yet.</p>
  return (
    <ol className="resource-history-list">
      {items.map(item => (
        <li key={item.event_id}>
          <p><strong>{actions[item.action]}</strong> · <Timestamp at={item.at} />
            {item.actor?.name && <> · {item.actor.name}</>}</p>
          {item.claim && <ResourceClaimDetails claim={item.claim} />}
        </li>
      ))}
    </ol>
  )
}

function ResourceHistoryContent({ path, revision }) {
  const page = useLoadedPages(`${path}/history`, {}, revision, { limit: 10 })
  return <>
    <ResourceStatus resource={page} label="claim history" />
    {page.data && <>
      {!page.data.claims && <ResourceTimeline items={page.data.items} current={page.data.claim} asOf={page.data.as_of} />}
      <ResourceHistoryRows items={page.data.items} />
    </>}
    <LoadMore page={page} label="claim history" />
  </>
}

function ResourceHistory({ path, revision }) {
  const [open, setOpen] = useState(false)
  return (
    <details onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>Claim history</summary>
      {open && <ResourceHistoryContent path={path} revision={revision} />}
    </details>
  )
}

function DefinitionFields({ resource, pending, save }) {
  const isWeighted = resource?.capacity != null
  const [weighted, setWeighted] = useState(isWeighted)
  return (
    <form className="ownership-form resource-form" onSubmit={async event => {
      event.preventDefault()
      const form = event.currentTarget
      const data = new FormData(form)
      const key = resource?.key || data.get('key').trim()
      const saved = await save(key, 'define', {
        title: data.get('title').trim(), conditions: data.get('conditions').trim(),
        max_minutes: Number(data.get('max_minutes')),
        ...(weighted && {
          capacity: Number(data.get('capacity')),
          per_dri_cap: data.get('per_dri_cap') ? Number(data.get('per_dri_cap')) : null,
          release_policy: data.get('release_policy'),
        }),
      })
      if (saved && !resource) {
        form.reset()
        setWeighted(false)
      }
    }}>
      {!resource && <label>Resource key <input name="key" required pattern="[a-z][a-z0-9_\-]{0,63}"
        autoCapitalize="none" spellCheck={false} disabled={pending} /></label>}
      <label>Title <input name="title" required defaultValue={resource?.title} disabled={pending} /></label>
      <label>Conditions <textarea name="conditions" rows={4} required defaultValue={resource?.conditions}
        disabled={pending} /></label>
      <label>Maximum claim (minutes) <input name="max_minutes" type="number" min="1" required
        defaultValue={resource?.max_minutes} disabled={pending} /></label>
      {!isWeighted && <label className="resource-checkbox">
        <input type="checkbox" checked={weighted} disabled={pending} onChange={event => setWeighted(event.target.checked)} />
        Reserve multiple units
      </label>}
      {weighted && <>
        <label>Capacity (units) <input name="capacity" type="number" min="1" max={integerLimit} required
          defaultValue={resource?.capacity} disabled={pending} /></label>
        <label>Per-DRI limit (optional) <input name="per_dri_cap" type="number" min="1" max={integerLimit}
          defaultValue={resource?.per_dri_cap} disabled={pending} /></label>
        <label>Release policy
          <select name="release_policy" defaultValue={resource?.release_policy || 'explicit_or_expiry'} disabled={pending}>
            {Object.entries(releasePolicies).map(([policy, label]) => <option key={policy} value={policy}>{label}</option>)}
          </select>
        </label>
      </>}
      <button type="submit" disabled={pending}>{resource ? 'Save definition' : 'Define resource'}</button>
    </form>
  )
}

function ClaimActions({ claim, canRenew, canRelease, resource, pending, save }) {
  return (
    <>
      {canRenew && <form className="ownership-form resource-form" onSubmit={event => {
        event.preventDefault()
        save(resource.key, 'renew', {
          claim_id: claim.claim_id, revision: claim.revision,
          minutes: Number(new FormData(event.currentTarget).get('minutes')),
        })
      }}>
        <label>Renewal duration (minutes) <input name="minutes" type="number" min="1"
          max={resource.max_minutes} required disabled={pending} /></label>
        <button type="submit" disabled={pending}>Renew claim</button>
      </form>}
      {canRelease && <button type="button" disabled={pending}
        onClick={() => save(resource.key, 'release', { claim_id: claim.claim_id, revision: claim.revision })}>Release claim</button>}
    </>
  )
}

function ClaimControls({ resource, pending, save }) {
  const { key, claim, max_minutes: maxMinutes, capacity } = resource
  const weighted = capacity != null
  const canQueue = Array.isArray(resource.queue) && resource.can_enqueue === true
  const [kind, setKind] = useState(weighted ? 'none' : canQueue ? 'queued-ticket' : 'ticket')
  const queued = canQueue && (!resource.can_claim || kind === 'queued-ticket')
  return (
    <div className="resource-controls" data-reload-blocked={pending || undefined}>
      {(canQueue || resource.can_claim === true) && (
        <form className="ownership-form resource-form" onSubmit={async event => {
          event.preventDefault()
          const form = event.currentTarget
          const fields = new FormData(form)
          if (fields.get('checked_conditions') !== 'on') return
          const reference = fields.get('reference')?.trim()
          const saved = await save(key, queued ? 'enqueue' : 'claim', {
            minutes: Number(fields.get('minutes')), checked_conditions: true,
            ...((!weighted || reference) && {
              [queued || kind === 'ticket' ? 'ticket' : 'pr_url']: queued ? reference.toUpperCase() : reference,
            }),
            ...(weighted && { units: Number(fields.get('units')) }),
          })
          if (saved) form.reset()
        }}>
          {resource.can_claim === true && <label>Link type
            <select value={kind} disabled={pending} onChange={event => setKind(event.target.value)}>
              {weighted && <option value="none">No reference</option>}
              {canQueue && <option value="queued-ticket">Owned ticket with automatic grant</option>}
              <option value="ticket">Ticket reference</option>
              <option value="pr">Pull request</option>
            </select>
          </label>}
          {queued || kind === 'ticket'
            ? <label key={queued ? 'queued-ticket' : 'ticket'}>{queued ? 'Owned ticket key' : 'Ticket key'}
              <input name="reference" required disabled={pending} placeholder="T-123" />
            </label>
            : kind === 'pr' && <label key="pr">Pull request URL <input name="reference" type="url" required disabled={pending} /></label>}
          {queued && <p className="schedule-muted">Use a Ready or In progress ticket you own in this project. The claim starts when the ticket returns to Ready.</p>}
          {weighted && <label>Units <input name="units" type="number" min="1" max={integerLimit}
            defaultValue="1" required disabled={pending} /></label>}
          <label>Claim duration (minutes) <input name="minutes" type="number" min="1"
            max={maxMinutes} required disabled={pending} /></label>
          <label className="resource-checkbox"><input name="checked_conditions" type="checkbox" required disabled={pending} />
            I checked the claim conditions.</label>
          <button type="submit" disabled={pending}>{queued ? 'Claim with ticket' : 'Claim resource'}</button>
        </form>
      )}
      {!weighted && claim && <ClaimActions claim={claim} resource={resource}
        canRenew={resource.can_renew === true} canRelease={resource.can_release === true} pending={pending} save={save} />}
    </div>
  )
}

function ResourceQueue({ resource, pending, save }) {
  if (!resource.queue?.length) return null
  return (
    <div className="resource-controls" data-reload-blocked={pending || undefined}>
      <h3>Claim queue</h3>
      <ol className="resource-history-list">
        {resource.queue.map(entry => <li key={entry.id}>
          <TaskLink reference={entry.ticket} /> · {entry.units != null && <>{entry.units} units · </>}{entry.minutes} min
          {entry.can_cancel === true && <> · <button type="button" disabled={pending}
            aria-label={`Cancel claim request for ${entry.ticket}`}
            onClick={() => save(resource.key, 'cancel', { queue_id: entry.id })}>Cancel request</button></>}
        </li>)}
      </ol>
    </div>
  )
}

function WeightedReservations({ resource, pending, save }) {
  const { claims, capacity, available_units: available, used_units: used, my_available_units: mine,
    my_used_units: reserved, next_expiry_at: expiry, per_dri_cap: cap, release_policy: policy } = resource
  return (
    <>
      <dl className="schedule-summary">
        <div><dt>Available units</dt><dd>{available} of {capacity}</dd></div>
        <div><dt>Reserved units</dt><dd>{used}</dd></div>
        {cap != null && <div><dt>Per-DRI limit</dt><dd>{cap}</dd></div>}
        {resource.can_enqueue === true && <>
          <div><dt>Your available units</dt><dd>{mine}</dd></div>
          <div><dt>Your reserved units</dt><dd>{reserved}</dd></div>
        </>}
        <div><dt>Next expiry</dt><dd>{expiry ? <Timestamp at={expiry} /> : 'None'}</dd></div>
        <div><dt>Release policy</dt><dd>{releasePolicies[policy]}</dd></div>
      </dl>
      {claims.length > 0 ? <div>
        <h3>Active reservations</h3>
        <ol className="resource-reservations" aria-label="Active reservations" role="list">
          {claims.map(claim => <li key={claim.claim_id}>
            <ResourceClaimDetails claim={claim} />
            {(claim.can_renew === true || claim.can_release === true) &&
              <div className="resource-controls" data-reload-blocked={pending || undefined}>
                <ClaimActions claim={claim} resource={resource} canRenew={claim.can_renew === true}
                  canRelease={claim.can_release === true} pending={pending} save={save} />
              </div>}
          </li>)}
        </ol>
      </div> : <p className="schedule-muted">No active reservations.</p>}
    </>
  )
}

function ResourceCard({ resource, canDefine, revision, busy, writeContext }) {
  const label = useId()
  const weighted = resource.capacity != null
  const writer = useResourceWrite(writeContext, weighted)
  const pending = busy || writer.pending
  return (
    <section className={`panel resource-panel${weighted ? ' resource-weighted' : ''}`} aria-labelledby={label}>
      <header><h2 id={label}>{resource.title}</h2><p className="schedule-muted">{resource.key}</p></header>
      <div><h3>Claim conditions</h3><p className="resource-conditions">{resource.conditions}</p></div>
      <p className="schedule-muted">Maximum claim · {resource.max_minutes} minutes</p>
      {weighted ? <WeightedReservations resource={resource} pending={pending} save={writer.save} />
        : !resource.claim && resource.queue?.length
          ? <p className="schedule-muted">Grant pending</p>
          : <ResourceClaimDetails claim={resource.claim} />}
      {canDefine && <details><summary>Edit definition</summary>
        <DefinitionFields key={String(weighted)} resource={resource} pending={pending} save={writer.save} />
      </details>}
      <ResourceQueue resource={resource} pending={pending} save={writer.save} />
      <ClaimControls key={JSON.stringify([
        resource.conditions, resource.claim?.claim_id, resource.claim?.revision, resource.can_claim, resource.can_enqueue, weighted,
      ])}
        resource={resource} pending={pending} save={writer.save} />
      <WriteResult result={writer.result} pending={pending} />
      <ResourceHistory path={`${writeContext.listPath}/${encodeURIComponent(resource.key)}`} revision={revision} />
    </section>
  )
}

function DefineResource({ busy, writeContext }) {
  const writer = useResourceWrite(writeContext)
  return (
    <details className="panel resource-panel">
      <summary>Define resource</summary>
      <DefinitionFields pending={busy || writer.pending} save={writer.save} />
      <WriteResult result={writer.result} />
    </details>
  )
}

export function ResourcesContents({ data, revision, busy, writeContext }) {
  return (
    <div className="resource-list">
      {data.can_define === true && <DefineResource busy={busy} writeContext={writeContext} />}
      {data.items.map(resource => <ResourceCard key={resource.key} resource={resource}
        canDefine={data.can_define === true} revision={revision} busy={busy} writeContext={writeContext} />)}
      {!data.items.length && <p className="section-message">No resources in this project.</p>}
    </div>
  )
}

export default function Resources({ project, revision, projectsPending }) {
  const listPath = `/projects/${encodeURIComponent(project)}/resources`
  const resource = useResource(!projectsPending ? listPath : null, revision)
  const [checked, setChecked] = useState(null)
  const [historyRevision, setHistoryRevision] = useState(0)
  const refreshedThrough = useRef(-Infinity)
  const data = checked && checked.previous === resource.data && !resource.error ? checked.data : resource.data
  const refreshClaims = () => {
    resource.retry()
    setHistoryRevision(value => value + 1)
  }
  const refreshAfterExpiry = useEffectEvent(expiry => {
    refreshedThrough.current = expiry
    refreshClaims()
  })
  useEffect(() => {
    if (data?.project !== project || projectsPending || resource.pending || resource.error) return
    return scheduleResourceExpiry(data, refreshedThrough.current, expiry => refreshAfterExpiry(expiry))
  }, [data, project, projectsPending, resource.pending, resource.error])
  const writeContext = {
    project, listPath,
    onReadback: readback => {
      if (readback.project === project) setChecked({ data: readback, previous: resource.data })
      else resource.retry()
      setHistoryRevision(value => value + 1)
    },
    onReadFailure: refreshClaims,
  }
  return (
    <>
      <div className="page-heading schedule-heading">
        <h1>Resources</h1>
        <button type="button" disabled={resource.pending || projectsPending}
          onClick={() => {
            refreshedThrough.current = -Infinity
            refreshClaims()
          }}>Refresh claims</button>
        <BackLink href={'#' + new URLSearchParams({ project })}>Back to Tasks</BackLink>
      </div>
      <ResourceStatus resource={projectsPending ? { pending: true } : resource} label="project resources" />
      {data?.project === project && <ResourcesContents data={data} revision={`${revision}:${historyRevision}`}
        busy={resource.pending || Boolean(resource.error)} writeContext={writeContext} />}
    </>
  )
}
