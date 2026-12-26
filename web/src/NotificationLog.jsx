import { useReportingLines } from './ReportingLines.jsx'
import { driFilter } from './driGroups.js'
import React from 'react'
import AgentFilter from './AgentFilter.jsx'
import { BoardLink, useBoardNavigation } from './BoardNavigation.jsx'
import { useLoadedPages } from './data.js'
import { ReportTime } from './ReportTime.jsx'
import { actions, LoadMore, ResourceStatus, TaskLink, eventHref } from './shared.jsx'
import { useTimeZone } from './timeZone.js'

const kinds = { ready: 'Ready notice', merge: 'Merge notice', wake: 'Wake' }

const states = {
  pending: 'Pending',
  send_confirmed: 'Send confirmed',
  delivered: 'Delivered',
  read: 'Read',
  acknowledged: 'Acknowledged',
  failed: 'Failed',
  unknown: 'Unknown',
}

const times = [
  ['requested_at', 'Requested'],
  ['send_confirmed_at', 'Send confirmation recorded'],
  ['delivered_at', 'Delivered'],
  ['read_at', 'Read'],
  ['acknowledged_at', 'Acknowledged'],
  ['failed_at', 'Failed'],
]

const acceptance = { pending: 'Queued', accepted: 'Accepted', rejected: 'Rejected' }
const wakeCarriers = {
  raft_app: 'Raft app event',
  raft_reminder: 'Raft reminder',
  local_command: 'Local delivery command',
}
const delivery = { delivered: 'Delivered', suppressed: 'Suppressed' }
const nextResults = { offered: 'This ticket offered', different_work: 'Other work offered', no_work: 'No eligible work' }
const wakeReasons = {
  ready: 'Ready assignment',
  timed_ready: 'Scheduled work became Ready',
  review_request: 'Review requested',
  review_result: 'Review result returned',
  follow_up: 'Peer follow-up',
  goal_review: 'Scheduled goal review',
  goal_advance: 'Scheduled Advance', goal_explore: 'Explore',
  in_progress: 'Stalled In progress',
  'resolved-wait': 'Blocker completed',
  ask_recheck: 'Request recheck',
  report: 'Worker report',
  worker_checkpoint: 'Worker checkpoint',
}

export function wakeReason(item) {
  return item.reason ? wakeReasons[item.reason] || 'Wake reason unrecorded' : 'Ready ticket'
}

export function wakeSourceEvent(item) {
  const goal = item.reason === 'goal_explore' || item.reason === 'goal_advance' || item.reason === 'goal_review'
  return item.source_event_id ?? (!goal && Number.isInteger(item.id) ? item.id : null)
}

function wakeStage(item) {
  if (item.goal_outcome) return 'Signed outcome recorded'
  if (item.acceptance === 'unsendable') return 'Cue could not be prepared'
  if (item.started_at) return item.next_result === 'different_work' ? 'Other work started' : 'Picked up'
  if (item.request_acknowledgment) return 'Acknowledged'
  if (item.next_result) return nextResults[item.next_result] || 'Queue checked'
  if (item.delivery === 'delivered') return 'Delivered · Start unconfirmed'
  if (item.delivery === 'suppressed') return 'Suppressed'
  if (item.acceptance === 'accepted') return 'Accepted · Delivery unconfirmed'
  if (item.acceptance === 'pending') return 'Queued for dispatch'
  if (item.acceptance === 'rejected') return 'Dispatch rejected'
  if (item.acceptance == null) return 'The sender has no dispatch record for this event.'
  return 'Dispatch unconfirmed'
}

function WakeEvidence({ item }) {
  const { formatDay, formatClock } = useTimeZone()
  const stages = [
    ['Dispatch', acceptance[item.acceptance], item.acceptance_at],
    ['Delivery', delivery[item.delivery], item.delivery_at],
    ['First signed queue check', nextResults[item.next_result], item.next_at],
    ...(item.request_acknowledgment ? [[
      item.reason === 'in_progress' ? 'Signed acknowledgment' : 'Request acknowledgment',
      'Acknowledged', item.request_acknowledgment.at,
      item.request_acknowledgment.id, 'Acknowledgment activity',
    ]] : []),
    ...(item.goal_outcome ? [[
      'Goal outcome', 'Completed', item.goal_outcome.at, item.goal_outcome.id, 'Outcome activity',
    ]] : []),
    ['Start', item.started_at && 'Started', item.started_at, item.start_event_id, 'Start activity'],
  ].filter(([, outcome]) => outcome)

  return (
    <>
      {item.cue && <p className="notification-log-cue">
        {item.trigger && <><strong>{actions[item.trigger] || 'Ready event'}</strong>{' · '}</>}
        {item.cue}
      </p>}
      {item.receipt_ref && <p className="event-meta"><span title={item.receipt_ref}>
        Receipt {item.receipt_ref.replace(/^taskboard-inbox-/, '').slice(0, 12)}
      </span></p>}
      {stages.length > 0 && <dl className="notification-log-times wake-log-times">
        {stages.map(([label, outcome, at, eventId, linkLabel]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>
              <span>{outcome}</span>
              {at && <time dateTime={at} title={at}>{formatDay(at)} · {formatClock(at)}</time>}
              {at && eventId && <BoardLink href={eventHref(eventId)}>{linkLabel}</BoardLink>}
            </dd>
          </div>
        ))}
      </dl>}
    </>
  )
}

export function NotificationLogEntry({ item }) {
  const isWake = item.kind === 'wake'
  const sourceEvent = wakeSourceEvent(item)
  const wakeCarrier = wakeCarriers[item.carrier]
    || (['accepted', 'rejected'].includes(item.acceptance) || delivery[item.delivery] ? 'Delivery method not recorded' : null)
  return (
    <li className="event-row notification-log-entry">
      <p className="event-ticket"><TaskLink id={item.task_id} reference={item.task} /></p>
      <p className="event-meta">
        <span>{kinds[item.kind]} for {item.recipient}</span>
        {!isWake && <strong>{states[item.status]}</strong>}
        {!isWake && item.status === 'pending' && <span>Observed <ReportTime at={item.status_at} /></span>}
        {isWake && <strong>{wakeStage(item)}</strong>}
        {isWake && wakeCarrier && <span>{wakeCarrier}</span>}
        {isWake && item.source_at && <ReportTime at={item.source_at} />}
        {sourceEvent && <BoardLink href={eventHref(sourceEvent)}>Source activity</BoardLink>}
      </p>
      {isWake ? <><p className="event-meta">{wakeReason(item)}</p><WakeEvidence item={item} /></> : <dl className="notification-log-times">
        {times.map(([field, label]) => (
          <div key={field}>
            <dt>{label}</dt>
            <dd>{item[field] ? <ReportTime at={item[field]} /> : 'Unknown'}</dd>
          </div>
        ))}
      </dl>}
    </li>
  )
}

export default function NotificationLog({ project, state, kind, agent, allProjects, projects = [], revision }) {
  const navigate = useBoardNavigation()
  const lines = useReportingLines(allProjects ? undefined : project, revision)
  const selection = allProjects ? '' : project
  const page = useLoadedPages('/notifications/log', {
    ...(allProjects ? { scope: 'all' } : { project }), state, kind, ...driFilter(agent, 'recipient'),
  }, revision)
  const items = page.data?.items ?? []
  // Keep the focused trigger mounted while a new filter loads, without retaining another scope’s names.
  const agentOptions = page.data?.agent_options ?? (page.pending ? [] : null)
  const showEmpty = page.data && !page.error && items.length === 0
  const emptyMessage = page.data?.has_receipts
    ? 'No recorded notifications match these filters.'
    : allProjects ? 'No notification receipts have been recorded.' : 'No notification receipts have been recorded for this project.'

  function chooseFilters(changes) {
    const next = { project: selection, state, kind, agent, ...changes }
    const params = new URLSearchParams(next.project ? { project: next.project } : { scope: 'all' })
    if (next.state !== 'all') params.set('status', next.state)
    if (next.kind) params.set('kind', next.kind)
    if (next.agent && (!next.project || next.project === selection)) params.set('agent', next.agent)
    navigate(`notifications-log?${params}`)
  }

  return (
    <section className="feed-section" aria-labelledby="notification-log-title">
      <h2 id="notification-log-title">Project notification log</h2>
      <p>Recorded evidence for ticket-linked Ready notices, merge notices, and wakes.</p>
      <div className="filters log-filters">
        {projects.length > 1 && (
          <label>Project
            <select value={selection} onChange={event => chooseFilters({ project: event.target.value })}>
              <option value="">All projects</option>
              {projects.map(entry => <option key={entry.prefix} value={entry.prefix}>{entry.title}</option>)}
            </select>
          </label>
        )}
        <label>Status
          <select value={state} onChange={event => chooseFilters({ state: event.target.value })}>
            <option value="all">All records</option>
            <option value="pending">Pending</option>
            <option value="history">History</option>
          </select>
        </label>
        <label>Kind
          <select value={kind} onChange={event => chooseFilters({ kind: event.target.value })}>
            <option value="">All notices</option>
            {Object.entries(kinds).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        {agentOptions && <AgentFilter lines={lines.data?.items} agent={agent} options={agentOptions}
          onChange={value => chooseFilters({ agent: value })} />}
      </div>
      <ResourceStatus resource={page} label="project notifications" />
      {agent && [403, 404].includes(page.error?.status) && (
        <button type="button" onClick={() => chooseFilters({ agent: '' })}>Clear agent filter</button>
      )}
      {showEmpty && <p className="section-message">{emptyMessage}</p>}
      {items.length > 0 && (
        <ol className="event-list" aria-label="Project notifications" role="list">
          {items.map(item => <NotificationLogEntry key={`${item.kind}:${item.id}`} item={item} />)}
        </ol>
      )}
      <LoadMore page={page} label="project notifications" />
    </section>
  )
}
