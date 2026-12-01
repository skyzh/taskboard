import React from 'react'
import { useLoadedPages } from './data.js'
import { LoadMore, ResourceStatus } from './shared.jsx'
import { TaskRows } from './WorkRow.jsx'
import { projectFilters } from './projectScope.js'

const stateOrder = { ready: 'priority', done: 'completed' }

export const ownerWorkSections = [
  { state: 'human_review', id: 'human_review-title', title: 'Needs a decision', label: 'tasks needing a decision' },
  { state: 'waiting', id: 'waiting-title', title: 'Waiting', label: 'waiting tasks' },
  { state: 'in_progress', id: 'now-title', title: 'In progress', label: 'tasks in progress' },
  { state: 'ready', id: 'ready-title', title: 'Ready', label: 'ready tasks' },
]

const teamAnchorOverrides = { in_progress: 'in-progress-title', human_review: 'decisions-title' }
export const teamTicketSections = [
  ...[...ownerWorkSections].reverse().map(section => ({
    ...section, id: teamAnchorOverrides[section.state] || section.id,
  })),
  { state: 'done', id: 'recent-done-title', title: 'Recent Done', label: 'recently completed tickets' },
]

export function TeamTicketSections({ revision, project, allProjects, projects, enabled }) {
  const scope = projectFilters(allProjects ? undefined : project)
  const projectNames = allProjects ? new Map(projects?.map(item => [item.prefix, item.title])) : undefined
  return teamTicketSections.map(section => <TicketStateSection key={section.id} {...section}
    revision={revision} scope={scope} projectNames={projectNames} enabled={enabled} />)
}

export default function TicketStateSection({ owner, state, id, title, label, revision, scope, projectNames, enabled = true }) {
  const page = useLoadedPages('/tasks', { dri: owner, state, ...scope, order: stateOrder[state] }, revision, { enabled })
  const profileReady = Boolean(owner) && state === 'ready'
  return (
    <section className="feed-section" aria-labelledby={id}>
      <h2 id={id} tabIndex={-1}>{title}</h2>
      <ResourceStatus resource={page} label={label} />
      <TaskRows items={page.data?.items} owner={!owner} label={title} report={Boolean(owner)} revision={revision}
        projectNames={projectNames} profileReady={profileReady} />
      {page.data?.items.length === 0 && <p className="section-message">No {label}.</p>}
      <LoadMore page={page} label={label} />
    </section>
  )
}
