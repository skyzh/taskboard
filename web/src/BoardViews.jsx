import React, { useEffect, useRef, useState } from 'react'
import { NavigationLabel, NavigationLink, useBoardLocation } from './BoardNavigation.jsx'
import { DemoUnavailable } from './DemoControl.jsx'
import { revealLink } from './sectionIndex.js'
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

const reportLinks = [
  ['summary', 'Team', '#reports'],
  ['team-overview', 'Tasks', '#team-overview'],
  ['goals', 'Goals', '#reports?view=goals', 'board-read'],
  ['home', 'Ongoing', '#reports?view=home'],
  ['blockers', 'Blockers', '#reports?view=blockers'],
  ['watching', 'Watching', '#reports?view=watching'],
]
const orderKey = 'tasks-board.report-tab-order'

export function useReportTabs(signed) {
  const [tabs, setTabs] = useState(() => {
    try {
      const ids = window.localStorage.getItem(orderKey)?.split(',') || []
      const saved = [...new Set(ids)].map(id => reportLinks.find(tab => tab[0] === id)).filter(Boolean)
      return [...saved, ...reportLinks.filter(tab => !saved.includes(tab))]
    } catch {
      return reportLinks
    }
  })
  function move(id, target) {
    if (!target || id === target) return
    const next = tabs.filter(tab => tab[0] !== id)
    next.splice(tabs.findIndex(tab => tab[0] === target), 0, tabs.find(tab => tab[0] === id))
    setTabs(next)
    try {
      window.localStorage.setItem(orderKey, next.map(tab => tab[0]).join(','))
    } catch {
      // The order still works for this session.
    }
  }
  return { tabs: tabs.filter(([id]) => signed || id !== 'watching'), move }
}

function useTabDrag(move) {
  const drag = useRef(null)
  const suppressClick = useRef(false)
  function clear() {
    drag.current?.target?.removeAttribute('data-drop-target')
    drag.current = null
  }
  return (id, links, index) => ({
    'data-report-tab': id,
    'aria-keyshortcuts': 'Alt+ArrowLeft Alt+ArrowRight',
    title: 'Drag or use Alt + Left or Right to reorder. The first tab opens by default.',
    draggable: false,
    onPointerDown(event) {
      if (!event.isPrimary || event.button !== 0) return
      suppressClick.current = false
      const row = event.currentTarget.parentElement
      if (event.pointerType === 'touch' && row.scrollWidth > row.clientWidth) return
      drag.current = { x: event.clientX, id }
      event.currentTarget.setPointerCapture(event.pointerId)
    },
    onPointerMove(event) {
      const active = drag.current
      if (!active || !event.isPrimary || Math.abs(event.clientX - active.x) < 6 && !active.target) return
      const target = document.elementFromPoint(event.clientX, event.clientY)?.closest('[data-report-tab]')
      active.target?.removeAttribute('data-drop-target')
      active.target = target
      target?.setAttribute('data-drop-target', '')
      suppressClick.current = true
    },
    onPointerUp() {
      if (drag.current) move(drag.current.id, drag.current.target?.dataset.reportTab)
      clear()
    },
    onLostPointerCapture: clear,
    onClick(event) {
      if (suppressClick.current && event.detail) event.preventDefault()
      suppressClick.current = false
    },
    onKeyDown(event) {
      if (!event.altKey || !['ArrowLeft', 'ArrowRight'].includes(event.key)) return
      event.preventDefault()
      move(id, links[index + (event.key === 'ArrowLeft' ? -1 : 1)]?.[0])
      requestAnimationFrame(() => document.querySelector('[data-report-tab="' + id + '"]')?.focus())
    },
  })
}

const sectionNames = { board: 'Tasks', reports: 'Reports' }
const defaultChildren = { board: 'queue', reports: 'summary' }

export function BoardSectionViews({ reportTabs, current, child, reportsHref, projectScope, defaultProject, project,
  sharedProjectViewsAvailable, goalsAvailable = sharedProjectViewsAvailable }) {
  const navigation = useRef(null)
  const board = useBoardLocation()
  const drag = useTabDrag(reportTabs?.move)
  const tasks = current === 'board'
  const resourcesLink = useRef(null)
  const resourcesOrigin = useRef(null)
  useEffect(() => {
    const link = resourcesLink.current
    const origin = resourcesOrigin.current
    resourcesOrigin.current = child === 'resources' ? link?.href : null
    // Back to Tasks unmounts the focused link. Leave other keyboard choices intact.
    if (child === 'queue' && link && link.href === origin && document.activeElement === document.body) {
      link.focus({ preventScroll: true })
    }
  }, [child, projectScope, project, defaultProject, sharedProjectViewsAvailable])
  useEffect(() => {
    const row = navigation.current
    if (!row) return
    function reveal() {
      const active = row.querySelector('a:focus') || row.querySelector('[aria-current]')
      if (active) revealLink(row, active)
    }
    reveal()
    const resize = new ResizeObserver(reveal)
    resize.observe(row)
    return () => resize.disconnect()
  }, [tasks, child, sharedProjectViewsAvailable])
  const sortable = Boolean(reportTabs) && current === 'reports'
  const items = sortable ? reportTabs.tabs : sectionChildren[current]
  const links = items?.filter(([id, , , access]) => !access || (id === 'goals' ? goalsAvailable : sharedProjectViewsAvailable))
  if (!links) return null
  return (
    <nav ref={navigation} data-report-tabs={sortable || undefined} className={`board-section-views${tasks ? ' tasks-section-views' : ''}`} aria-label={`${sectionNames[current]} views`}
      onFocus={event => {
        const link = event.target.closest('a')
        if (link) revealLink(event.currentTarget, link)
      }}>
      {links.map(([id, label, route, access], index) => {
        const scope = access === 'project'
          ? (projectScope === 'all' ? defaultProject : projectScope || project)
          : projectScope
        return (
          <NavigationLink key={id} ref={id === 'resources' ? resourcesLink : undefined}
            {...(sortable && drag(id, links, index))} href={route ? projectHref(route, scope) : reportsHref}
            state={board && sortable ? { reportTab: true } : undefined}
            aria-current={id === child ? 'page' : undefined}><NavigationLabel>{label}</NavigationLabel></NavigationLink>
        )
      })}
    </nav>
  )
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
