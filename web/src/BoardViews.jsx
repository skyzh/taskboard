import React from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { DemoUnavailable } from './DemoControl.jsx'
import { projectHref } from './projectScope.js'

const sectionChildren = {
  board: [
    ['queue', 'Queue', '#board'],
    ['dependencies', 'Dependencies', '#reports?view=dependencies', 'project'],
    ['schedules', 'Schedules', '#schedules', 'signed'],
    ['resources', 'Resources', '#resources', 'project'],
  ],
  reports: [
    ['summary', 'Summary'],
    ['team-overview', 'Team overview', '#team-overview'],
    ['agent-management', 'Agent management', '#reports?view=agent-management', 'project'],
  ],
  activity: [
    ['project-activity', 'Project activity', '#activity'],
    ['goal-activity', 'Goal activity', '#reports?view=goal-activity'],
    ['my-activity', 'My activity', '#my-activity', 'agent'],
  ],
}

const sectionNames = { board: 'Tasks', reports: 'Reports', activity: 'Activity' }
const defaultChildren = { board: 'queue', reports: 'summary', activity: 'project-activity' }

export function BoardSectionViews({ current, child, reportsHref, projectScope, defaultProject, project, signed, isAgent }) {
  const links = sectionChildren[current]?.filter(([, , , access]) =>
    !access || (access === 'agent' ? isAgent : signed))
  if (!links) return null
  return (
    <nav className="board-section-views" aria-label={`${sectionNames[current]} views`}>
      {links.map(([id, label, route, access]) => {
        const scope = access === 'project'
          ? (projectScope === 'all' ? defaultProject : projectScope || project)
          : projectScope
        return (
          <BoardLink key={id} href={route ? projectHref(route, scope) : reportsHref}
            aria-current={id === child ? 'page' : undefined}>{label}</BoardLink>
        )
      })}
    </nav>
  )
}

export default function BoardViews({ current, child, reportsHref, projectScope, showNotifications, showKnowledge, preview = false }) {
  const links = [
    ['reports', 'Reports'],
    ['board', 'Tasks'],
    ['activity', 'Activity'],
    ...(showKnowledge ? [['knowledge', 'Knowledge']] : []),
    ['stats', 'Stats'],
    ...(showNotifications ? [['notifications', 'Notifications']] : []),
  ]
  return (
    <nav className="board-views" aria-label="Taskboard views">
      {links.map(([id, label, route = id]) => (
        preview && id !== current ? <DemoUnavailable key={id} className="offline-view">{label}</DemoUnavailable>
          : <BoardLink key={id} href={id === 'reports' ? reportsHref : projectHref(`#${route}`, projectScope)}
            aria-current={current === id ? (child && child !== defaultChildren[id] ? 'location' : 'page') : undefined}>{label}</BoardLink>
      ))}
    </nav>
  )
}
