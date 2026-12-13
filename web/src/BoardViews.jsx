import React, { useEffect, useRef } from 'react'
import { NavigationLabel, NavigationLink, useBoardLocation } from './BoardNavigation.jsx'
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
}

const briefingLinks = [
  ['home', 'Progress', '#reports?view=home'],
  ['tasks', 'All tasks', '#reports?view=tasks'],
  ['goals', 'All goals', '#reports?view=goals', 'board-read'],
  ['summary', 'Team'],
]

const sectionNames = { board: 'Tasks', reports: 'Reports' }
const defaultChildren = { board: 'queue', reports: 'summary' }

export function BoardSectionViews({ briefing, current, child, reportsHref, projectScope, defaultProject, project,
  sharedProjectViewsAvailable, goalsAvailable = sharedProjectViewsAvailable }) {
  const navigation = useRef(null)
  const board = useBoardLocation()
  const tasks = current === 'board'
  useEffect(() => {
    if (!tasks) return
    const row = navigation.current
    const active = row?.querySelector('[aria-current]')
    if (active) revealLink(row, active)
  }, [tasks, child, sharedProjectViewsAvailable])
  const items = briefing && current === 'reports' ? briefingLinks : sectionChildren[current]
  const links = items?.filter(([id, , , access]) => !access || (id === 'goals' ? goalsAvailable : sharedProjectViewsAvailable))
  if (!links) return null
  return (
    <nav ref={navigation} data-report-tabs={items === briefingLinks || undefined} className={`board-section-views${tasks ? ' tasks-section-views' : ''}`} aria-label={`${sectionNames[current]} views`}
      onFocus={tasks ? event => {
        const link = event.target.closest('a')
        if (link) revealLink(event.currentTarget, link)
      } : undefined}>
      {links.map(([id, label, route, access]) => {
        const scope = access === 'project'
          ? (projectScope === 'all' ? defaultProject : projectScope || project)
          : projectScope
        return (
          <NavigationLink key={id} href={route ? projectHref(route, scope) : reportsHref}
            state={board && items === briefingLinks ? { reportTab: true } : undefined}
            aria-current={id === child ? 'page' : undefined}><NavigationLabel>{label}</NavigationLabel></NavigationLink>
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

export default function BoardViews({ current, child, reportsHref, projectScope, showNotifications, preview = false }) {
  const navigation = useRef(null)
  useEffect(() => {
    const row = navigation.current
    const active = row?.querySelector('[aria-current]')
    if (active) revealLink(row, active)
  }, [current, showNotifications])

  const links = [
    ['reports', 'Reports'],
    ['board', 'Tasks'],
    ['activity', 'Activity'],
    ['knowledge', 'Brain'],
    ['stats', 'Stats'],
    ...(showNotifications ? [['notifications', 'Inbox', 'inbox']] : []),
  ]
  return (
    <nav ref={navigation} className="board-views" aria-label="Taskboard views"
      onFocus={event => {
        const link = event.target.closest('a')
        if (link) revealLink(event.currentTarget, link)
      }}>
      {links.map(([id, label, route = id]) => (
        preview && id !== current ? <DemoUnavailable key={id} className="offline-view navigation-link">
          <NavigationLabel>{label}</NavigationLabel>
        </DemoUnavailable>
          : <NavigationLink key={id} href={id === 'reports' ? reportsHref : projectHref(`#${route}`, projectScope)}
            aria-current={current === id ? (child && child !== defaultChildren[id] ? 'location' : 'page') : undefined}>
            <NavigationLabel>{label}</NavigationLabel>
          </NavigationLink>
      ))}
    </nav>
  )
}
