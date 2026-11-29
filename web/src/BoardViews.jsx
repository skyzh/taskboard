import React, { useEffect, useRef } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { DemoUnavailable } from './DemoControl.jsx'
import { projectHref } from './projectScope.js'

const sectionChildren = {
  board: [
    ['queue', 'Queue', '#board'],
    ['dependencies', 'Dependencies', '#reports?view=dependencies', 'board-read'],
    ['schedules', 'Schedules', '#schedules', 'board-read'],
    ['resources', 'Resources', '#resources', 'project'],
  ],
  reports: [
    ['summary', 'Summary'],
    ['team-overview', 'Team overview', '#team-overview'],
    ['goals', 'Goals', '#reports?view=goals', 'board-read'],
  ],
  activity: [
    ['project-activity', 'Project activity', '#activity'],
    ['goal-activity', 'Goal activity', '#reports?view=goal-activity'],
  ],
}

const sectionNames = { board: 'Tasks', reports: 'Reports', activity: 'Activity' }
const defaultChildren = { board: 'queue', reports: 'summary', activity: 'project-activity' }

export function BoardSectionViews({ current, child, reportsHref, projectScope, defaultProject, project, sharedProjectViewsAvailable }) {
  const links = sectionChildren[current]?.filter(([, , , access]) => !access || sharedProjectViewsAvailable)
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

function revealLink(row, link) {
  const rowBounds = row.getBoundingClientRect()
  const linkBounds = link.getBoundingClientRect()
  if (linkBounds.left < rowBounds.left) row.scrollLeft += linkBounds.left - rowBounds.left
  else if (linkBounds.right > rowBounds.right) row.scrollLeft += linkBounds.right - rowBounds.right
}

export default function BoardViews({ current, child, reportsHref, projectScope, showNotifications, showKnowledge, preview = false }) {
  const navigation = useRef(null)
  useEffect(() => {
    const row = navigation.current
    const active = row?.querySelector('[aria-current]')
    if (active) revealLink(row, active)
  }, [current, showKnowledge, showNotifications])

  const links = [
    ['reports', 'Reports'],
    ['board', 'Tasks'],
    ['activity', 'Activity'],
    ...(showKnowledge ? [['knowledge', 'Knowledge']] : []),
    ['stats', 'Stats'],
    ...(showNotifications ? [['notifications', 'Notifications']] : []),
  ]
  return (
    <nav ref={navigation} className="board-views" aria-label="Taskboard views"
      onFocus={event => {
        const link = event.target.closest('a')
        if (link) revealLink(event.currentTarget, link)
      }}>
      {links.map(([id, label, route = id]) => (
        preview && id !== current ? <DemoUnavailable key={id} className="offline-view">{label}</DemoUnavailable>
          : <BoardLink key={id} href={id === 'reports' ? reportsHref : projectHref(`#${route}`, projectScope)}
            aria-current={current === id ? (child && child !== defaultChildren[id] ? 'location' : 'page') : undefined}>{label}</BoardLink>
      ))}
    </nav>
  )
}
