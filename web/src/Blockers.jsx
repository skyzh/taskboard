import React, { useState } from 'react'
import { queryPath, useResource } from './data.js'
import { projectFilters, projectHref } from './projectScope.js'
import { ResourceStatus, TaskLink, taskHref, useSectionRetry } from './shared.jsx'
import { elapsed, orderedBlockers } from './blockerOrder.js'
import './blockers.css'

const metrics = {
  age_seconds: 'Age',
  wait_seconds: 'Total waiting',
  in_progress_seconds: 'Time marked In progress',
}

function Ticket({ id, title, project }) {
  return <TaskLink id={id} title={title} detailHref={projectHref(taskHref(id), project || 'all')} />
}

function BlockerGroup({ group, project }) {
  const count = group.affected_count
  return <article className="blocker-group">
    <h2><Ticket id={group.blocker_id} title={group.title} project={project} /></h2>
    <div className="blocker-impact">
      <strong>{group.planned_hold ? 'Planned hold' : 'Waiting'} · {elapsed(group.current_wait_seconds)}</strong>
      <span>Next · {group.next_actor || 'Unassigned'}</span>
      {group.overdue_review_count > 0 && <strong className="blocker-overdue">
        {group.overdue_review_count} overdue {group.overdue_review_count === 1 ? 'review' : 'reviews'}
      </strong>}
    </div>
    <details>
      <summary>{count} affected {count === 1 ? 'ticket' : 'tickets'}</summary>
      <ul role="list">
        {group.tickets.map(ticket => <li key={ticket.id}>
          <Ticket {...ticket} project={project} />
          {ticket.planned_hold && <span>Planned hold</span>}
          <dl>{Object.entries(metrics).map(([field, label]) => <div key={field}>
            <dt>{label}</dt>
            <dd>{ticket.partial_history && '≥ '}{elapsed(ticket[field])}</dd>
          </div>)}</dl>
          {ticket.partial_history && <small>Partial history · durations are lower bounds</small>}
        </li>)}
      </ul>
    </details>
  </article>
}

export default function Blockers({ project, revision }) {
  const resource = useResource(queryPath('/reports/blockers', projectFilters(project)), revision)
  const { heading, retry } = useSectionRetry(resource)
  const [sort, setSort] = useState('attention')
  const groups = resource.data?.groups
  return <section className="reports report-blockers" aria-labelledby="reports">
    <h1 ref={heading} className="visually-hidden" id="reports" tabIndex={-1}>Blockers</h1>
    <ResourceStatus resource={{ ...resource, retry }} label="blockers" />
    {groups?.length === 0 && <p role="status">No blocked tickets in this view.</p>}
    {groups?.length > 0 && <>
      <label>Sort by <select value={sort} onChange={event => setSort(event.target.value)}>
        <option value="attention">Attention</option>
        {Object.entries(metrics).map(([field, label]) => <option key={field} value={field}>{label}</option>)}
      </select></label>
      <p>{sort === 'attention'
        ? 'Most affected tickets first, then overdue reviews and longest current wait. This order does not change ticket priority.'
        : 'Groups with the longest individual duration come first. Total waiting includes time waiting or assigned to a human.'} Planned holds appear last.</p>
      {orderedBlockers(groups, sort).map(group => <BlockerGroup key={group.blocker_id} group={group} project={project} />)}
    </>}
  </section>
}
