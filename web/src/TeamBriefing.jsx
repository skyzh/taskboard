import React from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { queryPath, useResource } from './data.js'
import { attentionTicketHref, decisionTicketHref } from './InboxReceiptActions.jsx'
import { projectFilters, projectHref, projectTitle } from './projectScope.js'
import { eventHref, profileName, ResourceStatus, taskHref, TaskLink } from './shared.jsx'
import { useTimeZone } from './timeZone.js'

function Sources({ tickets, project }) {
  return tickets.map(ticket => <React.Fragment key={ticket}>{' '}
    <TaskLink reference={ticket} detailHref={projectHref(taskHref(undefined, ticket), project || 'all')} />
  </React.Fragment>)
}

function BriefingRow({ item, project, decision, label }) {
  const { formatTimestamp } = useTimeZone()
  const href = item.ask_id
    ? decision ? decisionTicketHref({ key: item.ticket, decision_request_id: item.ask_id }, project)
      : attentionTicketHref(undefined, item.ticket, item.ask_id, project)
    : projectHref(taskHref(undefined, item.ticket), project || 'all')
  const more = item.release_count - item.releases.length
  return <div className="briefing-row">
    <div className="briefing-owner">
      {label || profileName(item.owner, item.owner_profile) || 'Unassigned'}
      {item.return_at && <time dateTime={item.return_at}>{item.return_at.length === 10
        ? 'On or after ' + item.return_at : formatTimestamp(item.return_at)}</time>}
    </div>
    <div>
      <div className="task-row-heading"><TaskLink reference={item.ticket} title={item.question || item.title} detailHref={href} /></div>
      {item.step && item.step !== item.title && item.step !== item.reason && <div>{item.step}</div>}
      {item.reason && !item.waiting_for?.length && (!item.ask_id || decision) && <div className="briefing-note">
        {item.reason}{item.ready_since && <> since <time dateTime={item.ready_since}>{formatTimestamp(item.ready_since)}</time></>}
      </div>}
      {item.waiting_for?.length > 0 && <div>Waiting for<Sources tickets={item.waiting_for} project={project} /></div>}
      {item.release_count > 0 && <div>Unlocks<Sources tickets={item.releases} project={project} />
        {more > 0 && <span> and {more} more</span>}
      </div>}
    </div>
  </div>
}

function Rows({ title, items, project, decision = false }) {
  if (!items.length) return null
  return <>
    <h3>{title}</h3>
    {items.map((item, index) => <React.Fragment key={item.ask_id ?? item.ticket}>
      {item.order_unset && !items[index - 1]?.order_unset && <div className="briefing-note">Order unset for tied actions</div>}
      <BriefingRow item={item} project={project} decision={decision} />
    </React.Fragment>)}
  </>
}

function Delivery({ delivery, project }) {
  const { formatTimestamp } = useTimeZone()
  const { status, observed_at, exceptions = [] } = delivery || {}
  const count = exceptions.length
  const labels = {
    current: 'Delivery · Current',
    no_delivery_due: 'Delivery · No delivery due',
    stopped: 'Delivery stopped for affected recipients',
  }
  const summary = status === 'exceptions' && count ? 'Delivery' : labels[status] || 'Delivery · Unknown'
  const line = <>
    {summary}
    {count > 0 && <> · {count} {count === 1 ? 'exception' : 'exceptions'}</>}
    {observed_at && <> · Last observed <time dateTime={observed_at}>{formatTimestamp(observed_at)}</time></>}
    {(status === 'stopped' || count > 0) && ' · Operator Lens'}
  </>
  if (!count) return <div>{line}</div>
  return <details>
    <summary>{line}</summary>
    {exceptions.map(item => <div className="briefing-row" key={item.ticket}>
      <div className="briefing-owner">
        {item.status === 'accepted_awaiting_start' ? 'Accepted, awaiting start' : 'Acceptance unconfirmed'}
        {item.observed_at && <time dateTime={item.observed_at}>{formatTimestamp(item.observed_at)}</time>}
      </div>
      <div>
        <TaskLink reference={item.ticket} detailHref={projectHref(taskHref(undefined, item.ticket), project || 'all')} />
        {item.event_id && <> · <BoardLink href={eventHref(item.event_id)} aria-label={'View evidence for ' + item.ticket}>View evidence</BoardLink></>}
        {item.retry_at && <div>Next retry <time dateTime={item.retry_at}>{formatTimestamp(item.retry_at)}</time></div>}
      </div>
    </div>)}
  </details>
}

export default function TeamBriefing({ revision, project, projects, enabled = true }) {
  const resource = useResource(enabled ? queryPath('/team-briefing', projectFilters(project)) : null, revision)
  const { data } = resource
  const next = data?.actions[0]
  const { formatTimestamp } = useTimeZone()
  return <section className="feed-section team-briefing" aria-labelledby="briefing-title">
    <h2 id="briefing-title" tabIndex={-1}>Team briefing</h2>
    <ResourceStatus resource={resource} label="team briefing" />
    {data && <>
      {next ? <div className="task-row-heading">
        <TaskLink reference={next.ticket} title={next.title}
          detailHref={projectHref(taskHref(undefined, next.ticket), project || 'all')} />
        <div className="task-row-meta">
          <span>{profileName(next.owner, next.owner_profile) || 'Unassigned'}</span>
          {next.order_unset && <span>Tied for next</span>}
        </div>
      </div> : <p>{data.partial ? 'No next task in the available records.' : 'No next task.'}</p>}
      <details className="briefing-more">
        <summary>More</summary>
        <div className="briefing-note">
          {project ? projectTitle(projects, project) : 'All projects'} · Observed{' '}
          <time dateTime={data.observed_at}>{formatTimestamp(data.observed_at)}</time>
          {' · '}{data.partial ? 'Partial coverage' : 'Complete coverage'}
        </div>
        <Delivery delivery={data.delivery} project={project} />
        <Rows title="Needs you" items={data.decisions} project={project} decision />
        <Rows title="Nonblocking questions" items={data.questions} project={project} />
        <Rows title="Next across the team" items={data.actions} project={project} />
        {data.owners.length > 0 && <h3>Now and next by owner</h3>}
        {data.owners.map(row => <details key={row.owner}>
          <summary>{profileName(row.owner, row.owner_profile) || 'Unassigned'}</summary>
          {row.now && <BriefingRow label="Now" item={row.now} project={project} />}
          {row.next && <BriefingRow label="Next" item={row.next} project={project} />}
        </details>)}
        {(data.timed.length > 0 || data.conditional.length > 0) && <h3>Coming up</h3>}
        {data.timed.length > 0 && <p className="briefing-note">Times show when work will be checked again. Completion may come later.</p>}
        <Rows title="Scheduled returns" items={data.timed} project={project} />
        <Rows title="Conditional waits" items={data.conditional} project={project} />
        {![data.decisions, data.questions, data.actions, data.owners, data.timed, data.conditional].some(rows => rows.length) &&
          <p>{data.partial ? 'No entries in the available records.' : 'No actions or waits in this view.'}</p>}
      </details>
    </>}
  </section>
}
