import React, { useState } from 'react'
import { queryPath, useResource } from './data.js'
import { projectFilters, projectHref } from './projectScope.js'
import { InlineProfile, ResourceStatus, TaskLink, taskHref, useSectionRetry } from './shared.jsx'
import { blockerImpact, elapsed, movesOnDone, orderedBlockers, waitScale } from './blockerOrder.js'
import { groupOptions } from './AgentFilter.jsx'
import { groupValue, matchesDri } from './driGroups.js'
import { useReportingLines } from './ReportingLines.jsx'
import OwnerPicker from './OwnerPicker.jsx'
import './blockers.css'

const metrics = {
  age_seconds: 'Age',
  wait_seconds: 'Total waiting',
  in_progress_seconds: 'In progress',
}

function Person({ profile, name = profile?.name }) {
  return name ? <InlineProfile name={name} kind={profile?.kind} avatarUrl={profile?.avatar_url} /> : 'Unassigned'
}

function Ticket({ id, title, project }) {
  return <TaskLink id={id} title={title} detailHref={projectHref(taskHref(id), project || 'all')} />
}

function WaitBar({ ticket, scale }) {
  const wait = ticket.current_wait_seconds
  const last = ticket.last_activity_seconds
  return <div className="wait-chart">
    <div className="wait-labels">
      <strong>{wait == null ? 'Wait unknown' : elapsed(wait) + ' waiting'}</strong>
      <span>{last == null ? 'Last activity unknown' : 'Last active ' + elapsed(last) + ' ago'}</span>
    </div>
    <div className="wait-track" aria-hidden="true">
      {scale.ticks.map(tick => <b key={tick} style={{ right: scale.position(tick) }} />)}
      {wait > 0 && <span style={{ width: scale.position(wait) }} />}
      {last != null && <i style={{ right: scale.position(last) }} />}
    </div>
  </div>
}

function History({ ticket }) {
  return <div className="blocker-history">
    <dl>
      {Object.entries(metrics).map(([field, label]) => <div key={field}>
        <dt>{label}</dt>
        <dd>{ticket.partial_history && ticket[field] != null && '≥ '}{elapsed(ticket[field])}</dd>
      </div>)}
    </dl>
    {ticket.partial_history && <small>Partial history · ≥ marks lower bounds</small>}
  </div>
}

function BlockerGroup({ group, visible, project, impact, scale, attention }) {
  const count = group.affected_count
  const { prerequisites } = impact
  const released = group.tickets.filter(ticket => movesOnDone(ticket, prerequisites)).length
  return <article className="blocker-group">
    <div className="blocker-heading">
      <h2><Ticket id={group.blocker_id} title={group.title} project={project} /></h2>
      <strong>Attention score <span data-score={group.tone}>{group.score}</span></strong>
    </div>
    <div className="blocker-impact">
      <span>Next · <Person profile={group.next_actor_profile} name={group.next_actor} /></span>
      {group.planned_hold && <span>Planned hold · ranked last</span>}
      <span>{visible.length < count && visible.length + ' of '}{count} affected {count === 1 ? 'ticket' : 'tickets'}</span>
      {released > 0 && group.tickets.every(ticket => ticket.release_on_done != null) &&
        <strong>{released} ready on completion</strong>}
      {(group.overdue_review_count > 0 || attention) && <span className={group.overdue_review_count ? 'blocker-overdue' : undefined}>
        {group.overdue_review_count} overdue {group.overdue_review_count === 1 ? 'review' : 'reviews'}
      </span>}
      {attention && <span>{group.current_wait_seconds == null ? 'Current wait unknown' : 'Longest current wait ' + elapsed(group.current_wait_seconds)}</span>}
    </div>
    {impact.range > 0 && <div className="wait-axis" aria-hidden="true"><div>
      <span>{elapsed(impact.range)}</span>
      {scale.ticks.map(tick => <span key={tick} style={{ right: scale.position(tick) }}>{elapsed(tick)}</span>)}
      <span>Now</span>
    </div></div>}
    <ul role="list">
      {visible.map(ticket => {
        const remaining = [...prerequisites.get(ticket.id)].filter(id => id !== group.blocker_id)
        return <li key={ticket.id}>
          <div className="blocker-ticket">
            {ticket.id !== group.blocker_id && <Ticket {...ticket} project={project} />}
            <div>
              <Person profile={ticket.owner} /> · {ticket.planned_hold && !group.planned_hold && 'Planned hold · '}
              {remaining.length ? 'Still needs ' + remaining.join(', ') : movesOnDone(ticket, prerequisites)
                ? 'Ready when ' + group.blocker_id + ' is done' : ticket.prerequisite_label || 'Release condition unknown'}
            </div>
          </div>
          <History ticket={ticket} />
          <WaitBar ticket={ticket} scale={scale} />
        </li>
      })}
    </ul>
  </article>
}

export default function Blockers({ project, revision }) {
  const resource = useResource(queryPath('/reports/blockers', projectFilters(project)), revision)
  const { heading, retry } = useSectionRetry(resource)
  const [sort, setSort] = useState('attention')
  const [owners, setOwners] = useState([])
  const [opened, setOpened] = useState(false)
  const lines = useReportingLines(project, revision, opened)
  const groups = resource.data?.groups
  const people = new Map()
  const matches = new Set()
  for (const group of groups ?? []) {
    for (const ticket of group.tickets) {
      const id = ticket.owner?.id ?? ''
      people.set(id, { name: ticket.owner?.name || 'Unassigned', profile: ticket.owner })
      const scope = ticket.id.split('-')[0]
      if (!owners.length || owners.some(value => groupValue(value)
        ? matchesDri(value, lines.data?.items, id, scope) : value === id)) matches.add(ticket.id)
    }
  }
  for (const id of owners) {
    if (!groupValue(id) && !people.has(id)) people.set(id, { name: 'No current tickets' })
  }
  const impact = blockerImpact(groups ?? [])
  const scale = waitScale(impact.range)
  return <section className="reports report-blockers" aria-labelledby="reports">
    <h1 ref={heading} className="visually-hidden" id="reports" tabIndex={-1}>Blockers</h1>
    <ResourceStatus resource={{ ...resource, retry }} label="blockers" />
    {opened && <ResourceStatus resource={lines} label="reporting lines" />}
    {groups?.length === 0 && <p role="status">No blocked tickets in this view.</p>}
    {groups?.length > 0 && <>
      <div className="blocker-controls">
        <strong>Wait time · {owners.length > 0 && matches.size + ' of '}{impact.prerequisites.size} blocked</strong>
        <div className="blocker-selectors">
          <OwnerPicker groups={groupOptions(lines.data?.items, owners)} onOpen={() => setOpened(true)}
            people={people} owners={owners} select={setOwners} />
          <label>Sort by <select value={sort} onChange={event => setSort(event.target.value)}>
            <option value="attention">Attention</option>
            {Object.entries(metrics).map(([field, label]) => <option key={field} value={field}>{label}</option>)}
          </select></label>
        </div>
      </div>
      <p className="wait-key">
        <span>Current wait</span><span>Last activity</span>
        Log scale · Short waits get more space.
      </p>
      {!matches.size && <p role="status">No blocked tickets match these owners.</p>}
      {orderedBlockers(groups, sort).map(group => {
        const visible = group.tickets.filter(ticket => matches.has(ticket.id))
        return visible.length > 0 && <BlockerGroup visible={visible} key={group.blocker_id} group={group} project={project} impact={impact} scale={scale} attention={sort === 'attention'} />
      })}
      <footer className="blocker-sort">
        <p>Attention ranks blockers by affected tickets, overdue reviews, then longest current wait. Planned holds always rank last.</p>
        <p>Scores start at 1 and add a point per lower-ranked blocker. Ties share a score. Duration sorts use the longest individual time. Sorting keeps scores and priorities unchanged.</p>
        <p>Total waiting includes time assigned to a human.</p>
      </footer>
    </>}
  </section>
}
