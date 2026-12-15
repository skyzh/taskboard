import React, { useState } from 'react'
import { queryPath, useResource } from './data.js'
import { projectFilters, projectHref } from './projectScope.js'
import { ResourceStatus, TaskLink, taskHref, useSectionRetry } from './shared.jsx'
import { blockerImpact, elapsed, movesOnDone, orderedBlockers } from './blockerOrder.js'
import './blockers.css'

const metrics = {
  age_seconds: 'Age',
  wait_seconds: 'Total waiting',
  in_progress_seconds: 'Time marked In progress',
}

function Ticket({ id, title, project }) {
  return <TaskLink id={id} title={title} detailHref={projectHref(taskHref(id), project || 'all')} />
}

function WaitBar({ ticket, range }) {
  const wait = ticket.current_wait_seconds
  const last = ticket.last_activity_seconds
  const position = seconds => (range ? seconds / range * 100 : 0) + '%'
  return <>
    <small>{wait == null ? 'Wait unknown' : elapsed(wait) + ' waiting'} · {last == null ? 'Last activity unknown' : 'Last active ' + elapsed(last) + ' ago'}</small>
    <div className="wait-track" aria-hidden="true">
      {wait != null && <span style={{ width: position(wait) }} />}
      {last != null && <i style={{ right: position(last) }} />}
    </div>
  </>
}

function BlockerGroup({ group, project, impact, timeline, attention }) {
  const count = group.affected_count
  const { prerequisites, range } = impact
  const released = group.tickets.filter(ticket => movesOnDone(ticket, prerequisites)).length
  return <article className="blocker-group">
    <h2><Ticket id={group.blocker_id} title={group.title} project={project} /></h2>
    <div className="blocker-impact">
      <span>Next · {group.next_actor || 'Unassigned'}</span>
      {!timeline && released > 0 && group.tickets.every(ticket => ticket.release_on_done != null) &&
        <strong>{released} ready on completion</strong>}
    </div>
    <div className="blocker-impact">
      <strong>Attention {group.score}</strong>
      {group.planned_hold && <span>Planned hold · ranked last</span>}
      <span>{count} affected {count === 1 ? 'ticket' : 'tickets'}</span>
      {(group.overdue_review_count > 0 || attention) && <span className={group.overdue_review_count ? 'blocker-overdue' : undefined}>
        {group.overdue_review_count} overdue {group.overdue_review_count === 1 ? 'review' : 'reviews'}
      </span>}
      {attention && <span>{group.current_wait_seconds == null ? 'Current wait unknown' : 'Longest current wait ' + elapsed(group.current_wait_seconds)}</span>}
    </div>
    <ul role="list">
      {group.tickets.map(ticket => {
        const remaining = [...prerequisites.get(ticket.id)].filter(id => id !== group.blocker_id)
        return <li key={ticket.id}>
          {ticket.id !== group.blocker_id && <Ticket {...ticket} project={project} />}
          {timeline && <WaitBar ticket={ticket} range={range} />}
          <details>
            <summary>
              {ticket.planned_hold && 'Planned hold · '}
              {remaining.length ? 'Still needs ' + remaining.join(', ') : movesOnDone(ticket, prerequisites)
                ? 'Ready when ' + group.blocker_id + ' is done' : ticket.prerequisite_label || 'Release condition unknown'}
              {!timeline && <small> · {ticket.current_wait_seconds == null ? 'Wait unknown' : elapsed(ticket.current_wait_seconds) + ' waiting'}</small>}
            </summary>
            <dl>{Object.entries(metrics).map(([field, label]) => <div key={field}>
              <dt>{label}</dt>
              <dd>{ticket.partial_history && '≥ '}{elapsed(ticket[field])}</dd>
            </div>)}</dl>
            {ticket.partial_history && <small>Partial history · durations are lower bounds</small>}
          </details>
        </li>
      })}
    </ul>
  </article>
}

export default function Blockers({ project, revision, view }) {
  const resource = useResource(queryPath('/reports/blockers', projectFilters(project)), revision)
  const { heading, retry } = useSectionRetry(resource)
  const [sort, setSort] = useState('attention')
  const groups = resource.data?.groups
  const impact = blockerImpact(groups ?? [])
  const timeline = view === 'wait'
  return <section className="reports report-blockers" aria-labelledby="reports">
    <h1 ref={heading} className="visually-hidden" id="reports" tabIndex={-1}>Blockers</h1>
    <ResourceStatus resource={{ ...resource, retry }} label="blockers" />
    {groups?.length === 0 && <p role="status">No blocked tickets in this view.</p>}
    {groups?.length > 0 && <>
      <div className="blocker-controls">
        <strong>{timeline ? 'Wait time' : 'Impact map'} · {impact.prerequisites.size} blocked</strong>
        <label>Sort by <select value={sort} onChange={event => setSort(event.target.value)}>
          <option value="attention">Attention</option>
          {Object.entries(metrics).map(([field, label]) => <option key={field} value={field}>{label}</option>)}
        </select></label>
      </div>
      <details className="blocker-sort"><summary>How tickets are ranked</summary>
        <p>{sort === 'attention'
        ? 'Most affected tickets first, then overdue reviews and longest current wait. This order does not change ticket priority.'
        : 'Groups with the longest individual duration come first. Total waiting includes time waiting or assigned to a human.'} Planned holds appear last.</p>
        <p>Attention scores start at 1. Add one point for each blocker ranked lower in this view by affected tickets, overdue reviews, then longest current wait. Planned holds rank below other blockers. Ties share a score. Changing the sort keeps the same scores.</p>
      </details>
      {timeline && <>
        <p>Bars show current waits. Ticks mark last activity.</p>
        <div className="blocker-controls"><small>{impact.range ? elapsed(impact.range) + ' ago' : ''}</small><small>Now</small></div>
      </>}
      {orderedBlockers(groups, sort).map(group => <BlockerGroup key={group.blocker_id} group={group} project={project} impact={impact} timeline={timeline} attention={sort === 'attention'} />)}
    </>}
  </section>
}
