import React, { useState } from 'react'
import InboxWorkDetails from './InboxWorkDetails.jsx'
import { BackLink, BoardLink } from './BoardNavigation.jsx'
import { queryPath, useLoadedPages, useResource } from './data.js'
import DeliveryCoverage, { DeliveryIndicator } from './DeliveryCoverage.jsx'
import { DeliveryEnrollment } from './DeliveryEnrollment.jsx'
import { wakeReason, wakeSourceEvent } from './NotificationLog.jsx'
import { projectHref } from './projectScope.js'
import { LoadMore, ResourceStatus, TaskLink, Timestamp, eventHref } from './shared.jsx'
import { AppDeliveryHistory, InboxDeliveryPreview } from './DeliveryViews.jsx'
import { agentDeliveryHref, wakeDiagnosticsHref } from './deliveryRoutes.js'

const cueLabels = {
  'owned-ready': 'Ready work',
  'goal-occurrences': 'Explore and Review',
}
const acceptanceLabels = {
  pending: 'Dispatch pending',
  accepted: 'Accepted',
  unknown: 'Acceptance unconfirmed',
  rejected: 'Rejected',
  unsendable: 'Cue could not be prepared',
}

function WakeDiagnostics({ project, agent }) {
  const scoped = project && project !== 'all'
  return <>
    <BoardLink href={wakeDiagnosticsHref(project, agent)}>
      {scoped ? `Wake diagnostics for ${project}` : 'Wake diagnostics'}
    </BoardLink>
    {scoped && <span>These records cover this project only.</span>}
  </>
}

export function AppDelivery({ data, pause, project, agent }) {
  const { cues, latest, last_signed_activity: activity } = data
  const goal = latest?.reason === 'goal_review' || latest?.reason === 'goal_explore' || latest?.reason === 'goal_advance'
  const outcome = latest?.goal_outcome || latest?.request_acknowledgment
  const startLabel = latest?.next_result === 'different_work' ? 'Other work started' : 'Signed pickup'
  const sourceEvent = latest && wakeSourceEvent(latest)
  const sourceHref = sourceEvent ? projectHref(eventHref(sourceEvent), project) : null
  return <>
    <p className="event-meta">
      <strong>{cues.length ? 'Saved cue preferences' : 'No saved cue preferences'}</strong>
      {cues.length > 0 && <span>{cues.map(cue => cueLabels[cue] || cue).join(' · ')}</span>}
      <WakeDiagnostics project={project} agent={agent} />
    </p>
    {pause?.paused && <p className="event-meta">
      <strong>{project} delivery paused</strong>
      <span>{pause.accepted_count} accepted notifications since the last reset</span>
      <Timestamp at={pause.paused_at} />
    </p>}
    {!pause?.paused && pause?.latest_recovery_at && <p className="event-meta">
      <span>{pause.recovery_kind === 'operator_resume' ? 'Operator resumed app delivery' : 'Signed work recorded'}</span>
      <Timestamp at={pause.latest_recovery_at} />
    </p>}
    {latest ? <dl className="notification-log-times">
      <div><dt>Latest app record</dt><dd>{wakeReason(latest)}{' · '}
        <TaskLink id={latest.task_id} reference={latest.task} />{' · '}
        <Timestamp at={latest.acceptance_at} />
        {sourceHref && <> · <BoardLink href={sourceHref}>Source activity</BoardLink></>}
      </dd></div>
      <div><dt>Dispatch</dt><dd>{acceptanceLabels[latest.acceptance]}
        {latest.carrier === 'raft_app' && ' · Raft app event'}
      </dd></div>
      {latest.delivery && <div><dt>Delivery</dt><dd>
        {latest.delivery === 'delivered' ? 'Delivered' : 'Suppressed'}
        {latest.delivery_at && <> · <Timestamp at={latest.delivery_at} /></>}
      </dd></div>}
      {outcome && <div><dt>{goal ? 'Signed outcome' : 'Request acknowledged'}</dt><dd>
        <BoardLink href={projectHref(eventHref(outcome.id), project)}><Timestamp at={outcome.at} /></BoardLink>
      </dd></div>}
      {latest.started_at && <div><dt>{startLabel}</dt><dd>
        <BoardLink href={projectHref(eventHref(latest.start_event_id), project)}>
          <Timestamp at={latest.started_at} />
        </BoardLink>
      </dd></div>}
      {latest.acceptance === 'accepted' && !latest.delivery && <div><dt>Delivery</dt><dd>Unconfirmed</dd></div>}
    </dl> : <p className="event-meta">No recent dispatch is shown for this project.</p>}
    {activity && <p className="event-meta">Last verified signed wake activity in {project}{' '}
      {activity.event_id ? <BoardLink href={projectHref(eventHref(activity.event_id), project)}>
        {activity.ticket} · <Timestamp at={activity.at} />
      </BoardLink> : <Timestamp at={activity.at} />}
    </p>}
  </>
}

const reportedOutcomes = {
  accepted: 'Reported accepted',
  rejected: 'Reported rejected',
  unknown: 'Acceptance unconfirmed',
  delivered: 'Reported delivered',
}
const reportedReasons = {
  'carrier-not-started': 'Carrier did not start',
  'carrier-no-reply': 'Carrier did not reply',
  'carrier-timeout': 'Carrier timed out',
  'carrier-rejected': 'Carrier rejected the cue',
}

function ExternalReport({ report, project }) {
  return <>
    <p className="event-meta">
      <strong>External watcher report</strong>
      <span>{report.carrier}</span>
      <BoardLink href={projectHref(eventHref(report.source_event), project)}>{report.ticket} Ready activity</BoardLink>
    </p>
    <dl className="notification-log-times">
      {[['Acceptance', report.acceptance], ['Delivery', report.delivery]].map(([label, observation]) =>
        observation && <div key={label}><dt>{label}</dt><dd>
          {reportedOutcomes[observation.outcome]} · <Timestamp at={observation.observed_at} />
          {observation.reason && <span> · {reportedReasons[observation.reason]}</span>}
        </dd></div>
      )}
    </dl>
  </>
}

export function ProjectDelivery({ row, project, splitRecovery = false }) {
  const watcher = row.watcher
  const state = watcher?.state === 'running' ? 'Running' : 'Exited'
  const pickup = row.pickup
  const showPickup = pickup && pickup.event_id !== row.app_delivery?.latest?.start_event_id
    && pickup.event_id !== row.app_delivery?.last_signed_activity?.event_id
  return (
    <details>
      <summary>{project} delivery records</summary>
      {row.app_delivery && <AppDelivery data={row.app_delivery} pause={splitRecovery ? undefined : row.app_pause}
        project={project} agent={row.agent} />}
      {row.external_report && <ExternalReport report={row.external_report} project={project} />}
      <details open={!row.app_delivery}>
      <summary>Managed watcher</summary>
      {watcher ? <>
        <p className="event-meta">
          <strong>{watcher.stale ? `Stale · last reported ${state.toLowerCase()}` : state}</strong>
          <span>Last report <Timestamp at={watcher.reported_at} /></span>
        </p>
        <dl className="notification-log-times">
          <div><dt>Revision</dt><dd>{watcher.revision ? <code title={watcher.revision}>{watcher.revision.slice(0, 12)}</code> : 'Unavailable'}</dd></div>
          <div><dt>Ready</dt><dd>{watcher.ready ? 'On' : 'Off'}</dd></div>
          <div><dt>Goal</dt><dd>{watcher.goals ? 'On' : 'Off'}</dd></div>
          <div><dt>Stalled work</dt><dd>{watcher.stalled ? 'On' : 'Off'}</dd></div>
        </dl>
      </> : <p className="event-meta">Watcher report unavailable</p>}
      </details>
      {showPickup && <p className="event-meta">Last verified pickup{' '}
        <BoardLink href={projectHref(eventHref(pickup.event_id), project)}>
          {pickup.ticket} · <Timestamp at={pickup.at} />
        </BoardLink>
      </p>}
    </details>
  )
}

export function RecoveryStatus({ row, project }) {
  const recovery = row.recovery
  const episodes = (row.backlog ?? []).filter(item => !project || item.project === project)
  if (row.delivery?.state === 'off' || row.runtime?.state === 'stopped') return null
  if (row.runtime?.state === 'unknown') {
    return <p className="event-meta">No current worker report. Idle recovery and backlog status are unknown.</p>
  }
  if (!recovery && !episodes.length) return null
  return (
    <section className="event-meta" aria-label="Recovery and backlog wakes">
      {recovery && <p>
        <strong>Idle recovery · {recovery.remaining} attempts remaining</strong> in the series with the most wakes.
        {recovery.paused ? <> Paused since <Timestamp at={recovery.paused_at} />.</>
          : recovery.pause_deadline && <> The final response window ends <Timestamp at={recovery.pause_deadline} />.</>}
        {recovery.remaining === 0 && <> Quiet Inbox delivery continues. New Ready items and reviews can still wake the agent.</>}
        {recovery.latest_recovery_at && <> {recovery.reset_kind === 'signed_work' ? 'Signed work' : 'Operator resume'} reset
          recovery at <Timestamp at={recovery.latest_recovery_at} />.</>}
        {recovery.last_exhausted && (!project || project === recovery.last_exhausted.project) &&
          <> Most recent limit reached by {recovery.last_exhausted.ticket} at <Timestamp at={recovery.last_exhausted.at} />.</>}
      </p>}
      {episodes.map(item => <p key={item.project}>
        <strong>{item.project} backlog wake #{item.episode}</strong> · {item.accepted
          ? <>Accepted {item.accepted_at ? <Timestamp at={item.accepted_at} /> : '(time unknown)'}</>
          : 'Pending'} · Observed <Timestamp at={row.runtime.observed_at} />
      </p>)}
    </section>
  )
}

function AgentRow({ row, project, projectDelivery, roster, signedIn }) {
  const agent = new URLSearchParams({ dri: row.agent_id, scope: 'all' })
  const pauseReason = row.delivery?.state === 'paused' && row.delivery.reason
  return (
    <li className="event-row">
      <p className="event-ticket agent-delivery-heading">
        <BoardLink href={`#${agent}`}>{row.name}</BoardLink>
        <span className="agent-delivery-status">
          <DeliveryIndicator delivery={row.delivery} />
          {pauseReason && <span className="agent-delivery-reason">{pauseReason}</span>}
        </span>
      </p>
      {row.project_scopes?.length > 0 && <p className="event-meta">
        <strong>Visible projects</strong> <span>{row.project_scopes.join(', ')}</span>
      </p>}
      <DeliveryEnrollment agent={row} unavailable={roster.pending || Boolean(roster.error)} onChanged={roster.retry} />
      <RecoveryStatus row={row} project={project} />
      <DeliveryCoverage agentName={row.name} data={row} />
      <BoardLink href={agentDeliveryHref(project, row.agent_id)}
        aria-label={`${signedIn ? 'Delivery history and Inbox preview' : 'Delivery history'} for ${row.name}`}>
        {signedIn ? 'Delivery history and Inbox preview' : 'Delivery history'}
      </BoardLink>
      {projectDelivery && <ProjectDelivery row={projectDelivery} project={project} splitRecovery={Boolean(row.recovery)} />}
    </li>
  )
}

const workLabels = {
  ready: 'Ready to start',
  review: 'Independent review',
  report: 'Collect a worker report',
  readiness: 'Readiness check',
  request: 'Request',
  decision: 'Decision requested',
  reminder: 'Reminder due',
  in_progress: 'Continue work in progress',
  shared_ready: 'Unassigned Ready work',
  worker_checkpoint: 'Worker checkpoint',
  goal_review: 'Goal review due',
  'wait-review': 'Wait review due',
  'resolved-wait': 'Dependency resolved',
  ask_recheck: 'Request recheck due',
}

function InboxRows({ label, items }) {
  if (!items.length) return null
  return (
    <section aria-label={label}>
      <h3>{label}</h3>
      <ol className="event-list">
        {items.map(({ key, ticket, title, label: name, at, href, workDetails }) => (
          <li className="event-row" key={key}>
            <p className="event-ticket"><TaskLink reference={ticket} title={title} /></p>
            {workDetails ?? <p className="event-meta">
              {href ? <BoardLink href={href}>{name}</BoardLink> : name}
              {at && <Timestamp at={at} />}
            </p>}
          </li>
        ))}
      </ol>
    </section>
  )
}

function AgentInbox({ agent, project, revision }) {
  const page = useLoadedPages('/reports/agent-inbox', { agent, project }, revision)
  const inbox = page.data
  const scheduledWaits = new Set(inbox?.wait_review.filter(item => item.due_at).map(item => item.key))
  return (
    <>
      <ResourceStatus resource={page} label="agent Inbox" />
      {inbox && <>
        <h3>{inbox.agent.name}’s Inbox</h3>
        <InboxRows label="Goal work" items={inbox.goal_occurrences.map(item => ({
          key: item.key, ticket: item.ticket, label: item.kind === 'review' ? 'Scheduled Review' : 'Explore',
          at: item.due_at,
        }))} />
        <InboxRows label="Actionable work" items={inbox.work
          .filter(item => item.kind !== 'wait-review' || !scheduledWaits.has(item.key))
          .map(item => ({
            key: `${item.kind}:${item.key}`, ticket: item.key, title: item.title,
            workDetails: <InboxWorkDetails item={item} project={project} fallback={workLabels[item.kind] || 'Actionable work'} />,
          }))} />
        <InboxRows label="Review waiting work" items={inbox.wait_review.map(item => ({
          key: item.wait_event, ticket: item.key, title: item.title,
          label: item.due_at ? 'Waiting review due' : 'Waiting activity', at: item.due_at,
          href: projectHref(eventHref(item.wait_event), project),
        }))} />
        <InboxRows label="Inbox updates" items={inbox.items.map(item => ({
          ...item, key: `${item.kind}:${item.id}`,
          href: ['watched', 'decision'].includes(item.kind) ? projectHref(eventHref(item.id), project) : undefined,
        }))} />
        <LoadMore page={page} label="Inbox updates" />
        <InboxRows label="Standing goals" items={inbox.standing_goals.map(goal => ({
          key: goal.ticket, ticket: goal.ticket, title: goal.summary, label: 'Standing goal',
        }))} />
        <InboxRows label="Dated goals" items={inbox.dated_goals.map(goal => ({
          key: goal.ticket, ticket: goal.ticket, title: goal.summary, label: 'Dated goal',
        }))} />
        {['work', 'goal_occurrences', 'wait_review', 'items', 'standing_goals', 'dated_goals']
          .every(field => inbox[field].length === 0) && <p className="section-message">This Inbox is empty.</p>}
      </>}
    </>
  )
}

function AgentInboxPicker({ project, revision }) {
  const [agent, setAgent] = useState('')
  const roster = useResource(queryPath('/reports/agent-inbox', { project }), revision)
  const agents = roster.data?.agents || []
  const selected = agents.some(person => person.id === agent) ? agent : ''
  return (
    <section className="feed-section" aria-labelledby="agent-inbox-title">
      <h2 id="agent-inbox-title">Agent Inbox</h2>
      <p>Read-only view for the selected project. You stay signed in as yourself.</p>
      <ResourceStatus resource={roster} label="agents for this project" />
      {roster.data && (agents.length > 0 ? (
        <label>
          Agent{' '}
          <select value={selected} onChange={event => setAgent(event.currentTarget.value)}>
            <option value="">Choose an agent</option>
            {agents.map(person => <option key={person.id} value={person.id}>{person.name}</option>)}
          </select>
        </label>
      ) : <p className="section-message">No agents can access this project.</p>)}
      {selected && <AgentInbox key={selected} agent={selected} project={project} revision={revision} />}
    </section>
  )
}

export default function AgentManagement({ project, revision, signedIn, sharedRead = signedIn, canViewInbox, selectedAgent }) {
  const [refresh, setRefresh] = useState(0)
  const readRevision = `${revision}:${refresh}`
  const roster = useResource(sharedRead ? '/agent-delivery' : null, readRevision)
  const health = useResource(sharedRead && project ? queryPath('/reports/watchers', { project }) : null, readRevision)
  const rows = roster.data?.items || []
  const selected = rows.find(row => row.agent_id === selectedAgent)
  const projectDelivery = new Map(health.data?.items.map(row => [row.agent, row]))
  return (
    <section className="feed-section" aria-labelledby="agent-management">
      <h1 id="agent-management">Agent management</h1>
      <h2>Delivery enrollment</h2>
      <p>Each agent has one saved choice. Project records and Inbox inspection follow the project filter.</p>
      {sharedRead && <button type="button" onClick={() => setRefresh(value => value + 1)} disabled={roster.pending || health.pending}>Refresh agent status</button>}
      <ResourceStatus resource={roster} label="agent delivery" />
      <ResourceStatus resource={health} label="project delivery records" />
      {selected && <section className="feed-section" aria-label={`Delivery for ${selected.name}`}>
        <h2>{selected.name}</h2>
        <BackLink href={agentDeliveryHref(project)}>Back to agents</BackLink>
        <AppDeliveryHistory project={project} recipient={selected.agent_id} revision={readRevision} />
        {signedIn && <InboxDeliveryPreview project={project} recipient={selected.agent_id} revision={readRevision} />}
        <p className="event-meta"><WakeDiagnostics project={project} agent={selected.agent_id} /></p>
      </section>}
      {selectedAgent && roster.data && !selected &&
        <p className="section-message">This agent is unavailable for the selected project.</p>}
      {roster.data && rows.length === 0 && <p className="section-message">No agents to manage.</p>}
      {rows.length > 0 && (
        <ul className="event-list" aria-label="Taskboard agents">
          {rows.map(row => <AgentRow row={row} project={project} projectDelivery={projectDelivery.get(row.agent_id)}
            roster={roster} signedIn={signedIn} key={row.agent_id} />)}
        </ul>
      )}
      {canViewInbox && <AgentInboxPicker project={project} revision={revision} />}
    </section>
  )
}
