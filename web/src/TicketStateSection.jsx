import React from 'react'
import { useLoadedPages } from './data.js'
import { BoardLink } from './BoardNavigation.jsx'
import { ResourceStatus } from './shared.jsx'
import { TaskRows } from './WorkRow.jsx'
import { projectFilters } from './projectScope.js'

const stateOrder = { ready: 'priority', done: 'completed' }

const decision = { state: 'human_review', id: 'human_review-title', title: 'Needs a decision', label: 'tasks needing a decision' }
const waiting = { state: 'waiting', id: 'waiting-title', title: 'Waiting', label: 'waiting tasks' }
const parked = { state: 'parked', id: 'parked-title', title: 'Parked', label: 'parked tasks' }
const inProgress = { state: 'in_progress', id: 'now-title', title: 'In progress', label: 'tasks in progress' }
const ready = { state: 'ready', id: 'ready-title', title: 'Ready', label: 'ready tasks' }

const done = { state: 'done', id: 'done-title', title: 'Done', label: 'completed tasks' }
const closed = { state: 'closed', id: 'closed-title', title: 'Closed', label: 'closed tasks' }

export const ownerWorkSections = [inProgress, ready, waiting, parked, decision, done, closed]
export const teamTicketSections = [
  { ...inProgress, id: 'in-progress-title' },
  ready,
  waiting,
  parked,
  { ...decision, id: 'decisions-title' },
  { ...done, id: 'recent-done-title', title: 'Recent Done', label: 'recently completed tickets' },
  closed,
]

export function TeamTicketSections({ revision, project, allProjects, projects, enabled }) {
  const scope = projectFilters(allProjects ? undefined : project)
  const projectNames = allProjects ? new Map(projects?.map(item => [item.prefix, item.title])) : undefined
  return teamTicketSections.map(section => <TicketStateSection key={section.id} {...section}
    revision={revision} scope={scope} projectNames={projectNames} enabled={enabled} />)
}

export default function TicketStateSection({ owner, agentReport, state, id, title, label, revision, scope, projectNames, enabled = true }) {
  const order = stateOrder[state]
  const page = useLoadedPages('/tasks', { dri: owner, state, ...scope, order }, revision, {
    enabled, limit: 100, loadAll: state === 'waiting' || state === 'parked',
  })
  const queue = new URLSearchParams({ ...scope, section: 'queue-heading', ...(owner && { owner }), state, ...(order && { order }) })
  const profileReady = Boolean(owner) && state === 'ready'
  return (
    <section className="feed-section" aria-labelledby={id}>
      <h2 id={id} tabIndex={-1}>{title}</h2>
      <ResourceStatus resource={page} label={label} />
      <TaskRows items={page.data?.items} owner={!owner} label={title} report={agentReport ? 'agent' : Boolean(owner)} revision={revision}
        projectNames={projectNames} profileReady={profileReady} />
      {page.data?.items.length === 0 && <p className="section-message">No {label}.</p>}
      {page.data?.next_cursor != null && <BoardLink href={`#board?${queue}`}>
        View all {state === 'done' ? 'Done tasks' : state === 'closed' ? 'Closed tasks' : label}
      </BoardLink>}
    </section>
  )
}
