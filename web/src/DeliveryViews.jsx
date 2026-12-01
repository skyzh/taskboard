import React, { useEffect, useState } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { queryPath, useLoadedPages, useResource } from './data.js'
import { wakeReason } from './NotificationLog.jsx'
import { projectFilters, projectHref } from './projectScope.js'
import { eventHref, LoadMore, ResourceStatus, TaskLink, Timestamp, useSignInHref } from './shared.jsx'

const deliveryModes = {
  auto: 'Automatic',
  immediate: 'Immediate',
  deferred: 'Deferred',
  queued: 'Queued',
  wake: 'Wake agent',
  notify: 'Notification',
  inbox: 'Inbox only',
  silent: 'Silent',
  none: 'None',
}

const deliveryWindows = { '1h': 'Past hour', '24h': 'Past day', '7d': 'Past week' }

const pickupLabels = {
  opened: 'Opened in signed Inbox',
  started: 'Started',
  acknowledged: 'Acknowledged',
  goal_completed: 'Goal outcome recorded',
}

const inboxKinds = {
  review: 'Independent review',
  readiness: 'Readiness check',
  request: 'Request',
  decision: 'Decision requested',
  reminder: 'Reminder due',
  shared_ready: 'Unassigned Ready work',
  wait_review: 'Waiting work review',
}

const previewStates = {
  selected: 'Selected',
  pending: 'Pending',
  held: 'Held',
  disabled: 'Disabled',
  empty: 'No eligible items',
  unavailable: 'Unavailable',
}

function labelFor(labels, key, fallback) {
  const normalized = typeof key === 'string' ? key.toLowerCase().replaceAll('-', '_') : ''
  return Object.hasOwn(labels, normalized) ? labels[normalized] : fallback
}

function ReceiptLink({ event, project, children, label }) {
  return event ? <BoardLink href={projectHref(eventHref(event), project)} aria-label={label}>{children}</BoardLink>
    : children
}

function DeliveryMembers({ members, project, label }) {
  return (
    <ol className="event-list" role="list" aria-label={label}>
      {members.map((member, position) => {
        const ticket = member.ticket_ref || member.ticket
        const scope = member.project || project || member.ticket?.split('-')[0]
        const pickup = member.pickup
        const pickupLabel = labelFor(pickupLabels, pickup?.kind, 'Signed pickup recorded')
        return <li className="event-row" key={member.id ?? position}>
          <p className="event-ticket"><TaskLink reference={ticket} title={member.title} /></p>
          <p className="event-meta">
            <span>{labelFor(inboxKinds, member.cue_kind) || wakeReason({ reason: member.cue_kind })}</span>
            {member.source_event_id && <ReceiptLink event={member.source_event_id} project={scope}
              label={`Source activity for ${ticket}`}>Source activity</ReceiptLink>}
            {pickup && <ReceiptLink event={pickup.event_id} project={scope}>
              {pickupLabel}{pickup.at && <> · <Timestamp at={pickup.at} /></>}
            </ReceiptLink>}
          </p>
        </li>
      })}
    </ol>
  )
}

function DeliveryMode({ mode }) {
  return mode ? labelFor(deliveryModes, mode, 'Mode unrecognized') : 'Not recorded'
}

function AppDeliverySummary({ resource }) {
  if (resource.error?.status === 401) return null
  if (resource.error || !resource.data) return <ResourceStatus resource={resource} label="Delivery summary" />
  const { as_of: asOf, coverage, windows } = resource.data
  return <>
    <p className="event-meta">Snapshot as of <Timestamp at={asOf} /></p>
    <dl className="notification-log-times wake-log-times">
      <div><dt>Running workers</dt><dd>{coverage.handled} confirmed of {coverage.configured} configured</dd></div>
      {windows.map(window => <div key={window.window}>
        <dt>{deliveryWindows[window.window]}</dt><dd>{window.accepted} accepted</dd>
      </div>)}
    </dl>
    {coverage.unknown > 0 && <p className="event-meta">Current worker status unknown for {coverage.unknown}.</p>}
  </>
}

export function AppDeliveryHistory({ project, recipient, revision }) {
  const filters = { ...projectFilters(project), recipient }
  const page = useLoadedPages('/notifications/app-deliveries', filters, revision)
  const [refresh, setRefresh] = useState(0)
  const summary = useResource(queryPath('/notifications/app-delivery-summary', filters), `${revision}:${refresh}`)
  useEffect(() => {
    // Coverage and rolling totals can change without a ledger revision.
    const refreshVisible = () => {
      if (document.visibilityState === 'visible') setRefresh(value => value + 1)
    }
    const timer = window.setInterval(refreshVisible, 30_000)
    document.addEventListener('visibilitychange', refreshVisible)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', refreshVisible)
    }
  }, [])
  const login = useSignInHref('#notifications')
  const items = page.data?.items ?? []
  return (
    <section className="feed-section" aria-label="App delivery history">
      <h2>App delivery history</h2>
      <AppDeliverySummary resource={summary} />
      {page.error?.status === 401
        ? <p className="section-message"><a href={login}>Sign in with Raft to view App delivery history</a></p>
        : <ResourceStatus resource={page} label="App delivery history" />}
      {page.data && !page.pending && !page.error && items.length === 0 &&
        <p className="section-message">No accepted App deliveries for this selection.</p>}
      {items.length > 0 && <ol className="event-list" role="list" aria-label="Accepted App deliveries">
        {items.map(item => {
          const members = item.members ?? []
          return <li className="event-row notification-log-entry" key={`${item.recipient.id}:${item.id}`}>
            <p className="event-ticket"><strong>{item.recipient.name}</strong></p>
            <p className="event-meta">
              <span>App accepted{item.accepted_at && <> · <Timestamp at={item.accepted_at} /></>}</span>
              <span title={String(item.id)}>Receipt {String(item.id).replace(/^taskboard-inbox-/, '').slice(0, 12)}</span>
            </p>
            <dl className="notification-log-times wake-log-times">
              <div><dt>Requested delivery</dt><dd><DeliveryMode mode={item.requested_delivery} /></dd></div>
              <div><dt>Effective delivery</dt><dd><DeliveryMode mode={item.effective_delivery} /></dd></div>
              <div><dt>Delivered</dt><dd>{item.delivered_at ? <Timestamp at={item.delivered_at} /> : 'Unconfirmed'}</dd></div>
            </dl>
            {members.length === 0 ? <p className="event-meta">Member details unavailable for this receipt.</p> : <>
              {item.member_evidence === 'partial' && <p className="event-meta">Some member details are unavailable.</p>}
              <DeliveryMembers members={members} project={project} label="Delivery members" />
            </>}
          </li>
        })}
      </ol>}
      <LoadMore page={page} label="App deliveries" />
    </section>
  )
}

function PreviewSelection({ name, selection, project }) {
  const state = labelFor(previewStates, selection?.state, 'Unavailable')
  const reason = selection?.reason
  const members = selection?.members ?? []
  return (
    <section aria-label={name}>
      <h3>{name}</h3>
      <p className="event-meta"><strong>{state}</strong>{reason && <span>{reason}</span>}</p>
      {members.length > 0 && <DeliveryMembers members={members} project={project} label={`${name} items`} />}
    </section>
  )
}

export function InboxDeliveryPreview({ project, recipient, revision }) {
  const path = recipient ? queryPath('/notifications/inbox-preview', {
    ...projectFilters(project), recipient,
  }) : null
  const resource = useResource(path, revision)
  const preview = resource.data
  return (
    <section className="feed-section" aria-label="Inbox preview">
      <h2>Inbox preview</h2>
      {!recipient && <p className="section-message">Choose an agent to preview their Inbox.</p>}
      <ResourceStatus resource={resource} label="Inbox preview" />
      {preview && <>
        <p className="event-meta">
          <strong>{preview.agent.name}</strong>
          {preview.observed_at && <span>Checked <Timestamp at={preview.observed_at} /></span>}
          <span>Read-only preview</span>
        </p>
        <PreviewSelection name="App delivery" selection={preview.app} project={project} />
        <PreviewSelection name="Watcher Inbox" selection={preview.watcher} project={project} />
      </>}
    </section>
  )
}
