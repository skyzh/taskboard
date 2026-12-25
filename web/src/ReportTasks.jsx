import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useTrackPageRefresh } from './readFeedback.js'
import { createOngoingTrace } from './ongoingTrace.js'
import { queryPath, useResource } from './data.js'
import { goalsHref, goalTicketHref, projectFilters, projectHref } from './projectScope.js'
import { ChevronRight, Info } from 'lucide-react'
import { BoardLink } from './BoardNavigation.jsx'
import ButtonTooltip from './ButtonTooltip.jsx'
import { groupOptions } from './AgentFilter.jsx'
import { useReportingLines } from './ReportingLines.jsx'
import OwnerPicker from './OwnerPicker.jsx'
import PriorityCue from './PriorityCue.jsx'
import { TaskWaitAge } from './WaitAge.jsx'
import { ActivityMark, Assignee, profileName, ResourceStatus, Status, TaskLink, eventHref, scheduleDetailHref, taskHref, taskLabel, taskState } from './shared.jsx'
import { relativeAge, useReportNow } from './ReportTime.jsx'
import { scheduleCadence } from './Schedules.jsx'
import { formatCalendarDate, useTimeZone } from './timeZone.js'
import { activitySlots, advanceProgress, groupTimelineRows, timeline, timelinePair, visibleTimeline } from './reportStatus.js'

function useFreshProgress(report) {
  const latest = useRef(advanceProgress(null, report))
  const [freshId, setFreshId] = useState(null)
  useEffect(() => {
    const next = advanceProgress(latest.current, report)
    if (next === latest.current) {
      if (report?.id !== next?.id) setFreshId(null)
      return
    }
    latest.current = next
    setFreshId(next.id)
  }, [report])
  useEffect(() => {
    if (freshId == null) return
    const timeout = setTimeout(() => setFreshId(null), 3000)
    return () => clearTimeout(timeout)
  }, [freshId])
  return freshId != null && report?.id === freshId
}

function timelineAction({ kind, label, schedule }) {
  // Moving a single occurrence does not change its recurrence.
  const hours = schedule?.cadence_hours
  const cadence = schedule?.cadence === 'daily' ? 'Daily'
    : Number.isInteger(hours) && hours > 0 ? scheduleCadence(hours) : null
  if (!cadence) return label
  return kind === 'schedule' ? 'Runs ' + cadence.toLowerCase() : label + ' · ' + cadence
}

function highlightBlocker(list) {
  const link = list.querySelector('.timeline-blocker a:hover') || list.querySelector('.timeline-blocker a:focus-visible')
  const current = list.querySelector('[data-blocker-highlight]')
  const target = link && list.querySelector(`[data-ticket-key="${CSS.escape(link.dataset.blocker)}"]:not([hidden], [inert])`)
  if (target === current) return
  current?.removeAttribute('data-blocker-highlight')
  target?.setAttribute('data-blocker-highlight', '')
}

function syncBlocker(event) {
  const list = event.currentTarget.closest('.timeline')
  requestAnimationFrame(() => highlightBlocker(list))
}

function waitTarget(task) {
  if (task.wait_trigger?.kind === 'unavailable') return 'Prerequisite unavailable'
  const ticket = task.blockers?.tickets?.[0] ?? task.wait_trigger?.source
  if (ticket) return <span className="timeline-blocker">Blocked by{' '}
    <BoardLink href={taskHref(ticket.id, ticket.key)} data-blocker={taskLabel(ticket.id, ticket.key)}
      onMouseEnter={syncBlocker} onMouseLeave={syncBlocker} onFocus={syncBlocker} onBlur={syncBlocker}>{taskLabel(ticket.id, ticket.key)}</BoardLink>
  </span>
  return task.waiting_on ? 'Waiting on ' + profileName(task.waiting_on, task.waiting_profile) : 'Waiting'
}

const ActivityPage = React.createContext(0)

// One local clock for all visible strips. Changing the page never refetches the timeline.
function ActivityRotation({ enabled, children }) {
  const [page, setPage] = useState(0)
  useEffect(() => {
    if (!enabled) return
    const motion = window.matchMedia('(width > 55rem) and (prefers-reduced-motion: no-preference)')
    let timer
    function sync() {
      window.clearInterval(timer)
      setPage(0)
      if (motion.matches && !document.hidden) timer = window.setInterval(() => setPage(n => n + 1), 3000)
    }
    sync()
    motion.addEventListener('change', sync)
    document.addEventListener('visibilitychange', sync)
    return () => {
      window.clearInterval(timer)
      motion.removeEventListener('change', sync)
      document.removeEventListener('visibilitychange', sync)
    }
  }, [enabled])
  return <ActivityPage.Provider value={enabled ? page : 0}>{children}</ActivityPage.Provider>
}

function RecentActivity({ marks, now }) {
  const page = React.useContext(ActivityPage)
  const visible = activitySlots(marks, now, page)
  return visible.length > 0 && <span className="timeline-activity" role="group" aria-label="Recent activity, oldest first">
    {visible.map((event, index) => <ActivityMark key={index} event={event} />)}
  </span>
}

function TimelineRow({ row, project, now }) {
  const { formatCompactTimestamp, formatDay, formatTimestamp } = useTimeZone()
  const { item, kind, at, time, label } = row
  const history = kind === 'history'
  const task = kind === 'task'
  const active = task && item.state === 'in_progress'
  const ready = task && item.state === 'ready'
  const waiting = row.waitStart != null
  const recheck = !waiting && task && ['waiting', 'parked'].includes(item.state)
  const dateOnly = recheck && /^\d{4}-\d{2}-\d{2}$/.test(at)
  const fresh = useFreshProgress(active && label === 'Reported' ? item.reported_progress : null)
  const action = history ? item.action : item.state === 'human_review' ? 'assign-human' : item.state === 'parked' ? 'park' : 'wait'
  const reference = history ? item.task_key : task ? item.key : item.ticket || item.goal_id || item.id
  const href = history ? eventHref(item.id) : task ? projectHref(taskHref(item.id, item.key), project || 'all')
    : kind === 'schedule' ? scheduleDetailHref(item, item.project || project, !project)
      : item.ticket ? goalTicketHref(item.ticket, project) : goalsHref(project, item.goal_id)
  const owner = history ? { dri: item.actor, dri_profile: item.actor_profile }
    : task ? item : { key: item.ticket, dri: item.owner, dri_profile: item.owner_profile }
  return <li className="timeline-row" data-ticket-key={task ? item.key : undefined} data-state={task ? item.state : kind} data-wait={waiting && !row.staleWait || undefined}>
    {active || ready
      ? <span className="activity-mark timeline-dot" role="img" aria-label={active ? 'In progress' : 'Ready'} />
      : <ActivityMark event={{ action, label }} />}
    <div className="timeline-time" data-fresh={fresh || undefined}>
      {fresh && <span className="visually-hidden">New progress. </span>}
      {(ready || active) && Number.isFinite(Date.parse(at)) && <span className="timeline-age" title={formatTimestamp(at)}>
        {active && item.activity_marks && <RecentActivity marks={item.activity_marks} now={now} />}
        <span className={active && formatDay(at) !== formatDay(now) ? 'visually-hidden' : 'timeline-source'}>{label} </span>
        <span className="timeline-relative">{relativeAge(at, now)}</span>
        <span aria-hidden="true"> · </span>
      </span>}
      {waiting ? (Number.isFinite(row.waitStart) ? <TaskWaitAge task={item} now={now} /> : 'Start unknown')
        : row.dueReview ? <time dateTime={at}>Due {relativeAge(at, now)}</time>
        : ready ? 'Now' : dateOnly && Number.isFinite(time) ? <time dateTime={at}>{formatCalendarDate(at)}</time>
        : Number.isFinite(time) && at
        ? <time dateTime={at} title={active ? label + ' ' + formatTimestamp(at) : formatTimestamp(at)}>{formatCompactTimestamp(at, now)}</time>
        : recheck ? label : 'No time'}
      {time < now && !active && !history && item.state !== 'human_review' && <small>Due</small>}
    </div>
    <div className="timeline-info">
      <Assignee task={owner} compact />
      {waiting ? <span>{waitTarget(item)}</span>
        : task ? <Status state={taskState(item)} stage={item.stage} /> : <span className="timeline-action" data-done={history && action === 'done' || undefined}>{timelineAction(row)}</span>}
      {row.scheduledParent ? <span className="timeline-action">
        {row.scheduledParent} run · {item.state === 'parked' ? 'Review after done' : 'Waiting for completion'}
      </span> : recheck && Number.isFinite(time) && <span className="timeline-action">{label}</span>}
      {row.recheckAt && <span>Separate recheck <time dateTime={row.recheckAt}>
        {row.recheckAt.length === 10 ? formatCalendarDate(row.recheckAt) : formatTimestamp(row.recheckAt)}
      </time></span>}
    </div>
    <div className="task-row-heading">
      <TaskLink reference={reference} title={history ? item.task_title : item.title} detailHref={href} />
      <PriorityCue priority={item.priority} />
    </div>
  </li>
}

function rowPositions(list) {
  const rows = list.querySelectorAll(':scope > :not([hidden], [inert])')
  return new Map(Array.from(rows, row => [row, row.offsetTop]))
}

function visibleTop() {
  return document.querySelector('[data-report-tabs]')?.getBoundingClientRect().bottom ?? 0
}

// Snapshot before React moves nodes: the browser can scroll when it restores
// focus, so the previous viewport cannot be inferred from the new layout.
class TimelineList extends React.Component {
  list = React.createRef()
  getSnapshotBeforeUpdate() {
    const list = this.list.current
    const focus = document.activeElement
    const rect = list.contains(focus) && focus.getBoundingClientRect()
    const visible = rect && rect.bottom > visibleTop() && rect.top < window.innerHeight
    const key = list.contains(focus) && focus.closest('[data-ticket-key]')?.dataset.ticketKey
    const hidden = key && Array.from(this.props.hidden).find(row => row.item.key === key)
    return {
      hiddenGroup: hidden && hidden.item.state,
      positions: rowPositions(list), focus: visible ? focus : null,
      toggle: list.contains(focus) && focus.dataset.timelineGroup,
    }
  }

  componentDidUpdate(_previous, _state, { positions, focus, toggle, hiddenGroup }) {
    highlightBlocker(this.list.current)
    // A state change can put the focused link beyond another group's preview.
    if (hiddenGroup) this.list.current.querySelector(`[data-timeline-group=${hiddenGroup}]`).focus()
    // When a refresh removes the disclosure, keep the keyboard at the group.
    if (toggle && !this.list.current.querySelector(`[data-timeline-group=${toggle}]`)) {
      const list = this.list.current
      const group = toggle === 'ready' ? '[data-state=ready]' : '[data-wait]'
      const target = list.querySelector(group + ':not([inert]) .task-row-heading a') || list.querySelector('#timeline-now')
      target.focus()
    }
    if (focus && focus === document.activeElement) {
      const { top, bottom } = focus.getBoundingClientRect()
      const edge = visibleTop()
      if (bottom <= edge || top >= window.innerHeight) {
        window.scrollBy(0, (top + bottom - edge - window.innerHeight) / 2)
        return
      }
    }
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
    const list = this.list.current
    const current = rowPositions(list)
    // Departing rows are already detached. Fade them in their old slots
    // without bringing their links back into the keyboard or VoiceOver order.
    let delay = 0
    for (const [row, top] of positions) {
      if (row.isConnected) continue
      row.inert = true
      row.style.top = top + 'px'
      list.append(row)
      delay = 140
      const fade = row.animate([{ opacity: 1 }, { opacity: 0 }], delay)
      fade.onfinish = fade.oncancel = () => row.remove()
    }
    const entering = []
    let moved = false
    for (const [row, top] of current) {
      const before = positions.get(row)
      if (before == null) entering.push(row)
      else if (before !== top) {
        moved = true
        row.animate([{ transform: `translateY(${before - top}px)` }, { transform: 'none' }],
          { delay, duration: 240, easing: 'ease-out', fill: 'backwards' })
      }
    }
    for (const row of entering) {
      row.animate([{ opacity: 0 }, { opacity: 1 }],
        { delay: delay + (moved ? 240 : 0), duration: 140, fill: 'backwards' })
    }
  }

  render() {
    return <ol ref={this.list} className="report-list timeline" role="list">{this.props.children}</ol>
  }
}

function TimelineFilters({ rows, filters, setFilters, lines, onOpen }) {
  // Historical actors may fall outside the latest ten or the current selection.
  const people = new Map((lines || []).map(({ key, profile }) =>
    [key, { name: profileName(key, profile), profile }]))
  for (const { owner, item, kind } of rows) {
    const profile = kind === 'task' ? item.dri_profile : kind === 'history' ? item.actor_profile : item.owner_profile
    if (!owner) continue
    const previous = people.get(owner)
    if (!previous || (profile && !previous.profile?.avatar_url)) {
      people.set(owner, { name: profileName(owner, profile), profile })
    }
  }
  const { owners } = filters
  function select(owners) {
    setFilters({ ...filters, owners })
  }
  return <div className="timeline-filters">
    <div className="timeline-toggles">
      <label><input type="checkbox" checked={filters.history}
        onChange={event => setFilters({ ...filters, history: event.target.checked })} /> Show history</label>
      <div className="timeline-stale">
        <label><input type="checkbox" checked={filters.stale}
          onChange={event => setFilters({ ...filters, stale: event.target.checked })} /> Show stale</label>
        <ButtonTooltip content="After 3 hours, Ready tickets, untimed waits and In progress tickets without a new report are stale. Stale waits appear at the end. Scheduled rechecks and unknown times stay visible.">
          <button type="button" aria-label="What counts as stale?"><Info size={16} aria-hidden="true" /></button>
        </ButtonTooltip>
      </div>
    </div>
    <OwnerPicker onOpen={onOpen} groups={groupOptions(lines, owners)} people={people} owners={owners} select={select} />
    <button type="button" className="jump-to-now" onClick={() => {
      const marker = document.getElementById('timeline-now')
      marker?.focus({ preventScroll: true })
      marker?.scrollIntoView({ block: 'center', behavior: 'instant' })
    }}>Jump to now</button>
  </div>
}

function useTimelineExpansion(group) {
  const key = `taskboard.ongoing.${group}.expanded`
  const [expanded, setExpanded] = useState(() => {
    try {
      return window.localStorage.getItem(key) === 'true'
    } catch {
      return false
    }
  })
  function toggle() {
    setExpanded(!expanded)
    try {
      window.localStorage.setItem(key, String(!expanded))
    } catch {
      // The disclosure still works when browser storage is unavailable.
    }
  }
  return [expanded, toggle]
}

export default function ReportTasks({ project, revision, traceConfig }) {
  const trace = useMemo(() => createOngoingTrace(traceConfig), [traceConfig])
  useEffect(() => trace?.stop, [trace])
  const localNow = useReportNow()
  const scope = projectFilters(project)
  const { timeZone } = useTimeZone()
  const [filters, setFilters] = useState({ history: true, stale: false, owners: [] })
  const report = useResource(queryPath('/reports/ongoing', {
    ...scope, time_zone: timeZone, history_owner: filters.owners,
  }), revision, { trace: trace?.report, trackRefresh: false })
  // The component is keyed by project. Keep rows mounted during a filter change.
  const [lastReport, setLastReport] = useState(report.data)
  if (report.data && report.data !== lastReport) setLastReport(report.data)
  const snapshot = report.data ?? (report.pending ? lastReport : null)
  const { tasks, outcomes, goals, schedules } = snapshot ?? {}
  // The report clock triggers rerenders. Measure elapsed time independently of browser clock skew.
  const received = useMemo(() => snapshot && performance.now(), [snapshot])
  const serverNow = Date.parse(snapshot?.server_now)
  const now = Number.isFinite(serverNow) ? serverNow + Math.floor(performance.now() - received) : localNow
  // Keep the focused link mounted when an open ticket becomes an outcome.
  const [pair, setPair] = useState(() => timelinePair(tasks, outcomes))
  if (pair.open !== tasks || pair.history !== outcomes) {
    setPair(timelinePair(tasks, outcomes, pair))
  }
  const allRows = timeline(pair.open?.items || [], goals?.items || [], schedules, now, pair.history?.items)
  const [waitsExpanded, toggleWaits] = useTimelineExpansion('waiting')
  const [readyExpanded, toggleReady] = useTimelineExpansion('ready')
  const [opened, setOpened] = useState(false)
  const lines = useReportingLines(project, revision, opened)
  const filtered = visibleTimeline(allRows, now, filters, lines.data?.items, project)
  const { rows, waits, ready, hidden } = groupTimelineRows(filtered, waitsExpanded, readyExpanded)
  const retainingRows = report.pending && report.data === undefined && rows.length > 0
  useTrackPageRefresh(report.pending, retainingRows || report.data !== undefined || report.retryError)
  useLayoutEffect(() => {
    trace?.commit(revision, filters, rows)
  })
  // Keep a focused ticket link mounted when its schedule arrives after the task list.
  const rowKey = ({ kind, item, label, parkedKey }) => parkedKey ? pair.tasks.get(parkedKey)
    : kind === 'task' ? pair.tasks.get(item.key)
    : kind === 'history' ? pair.events.get(item.id) : [kind, item.id ?? item.goal_id, label].join(':')
  const pivot = rows.findIndex(row => row.time > now || (row.time === now && !row.current))
  const entries = rows.map(row => <TimelineRow key={rowKey(row)} row={row} project={project} now={now} />)
  const tail = rows.findIndex(row => row.staleWait)
  if (tail >= 0) {
    entries.splice(tail, 0, <li key="stale-waits" className="timeline-waits">
      <h2>Stale waits · {rows.length - tail}</h2>
    </li>)
  }
  // Keep each ticket at the same list depth so a resolved wait keeps its focused link.
  // Insert from the last group backwards so indices still refer to the rows.
  function insertGroup(id, label, group, expanded, toggle) {
    const extra = group.length - 3
    if (extra <= 0) return
    entries.splice(rows.indexOf(group[0]), 0, <li key={id} className="timeline-waits">
      <h2>
        <button type="button" data-timeline-group={id} aria-expanded={expanded} onClick={toggle}>
          <ChevronRight aria-hidden="true" />
          <span>{label} · {group.length}</span>
          <span className="wait-action">{expanded ? 'Collapse' : `Expand · ${extra} more`}</span>
        </button>
      </h2>
    </li>)
  }
  insertGroup('waiting', 'Up next', waits, waitsExpanded, toggleWaits)
  insertGroup('ready', 'Ready', ready, readyExpanded, toggleReady)
  entries.splice(pivot < 0 ? rows.length : pivot, 0,
    <li key="now" className="timeline-now" id="timeline-now" tabIndex={-1}>Now</li>)
  return <section className="reports ongoing" aria-labelledby="reports">
    <h1 className="visually-hidden" id="reports" tabIndex={-1}>Ongoing</h1>
    <TimelineFilters lines={lines.data?.items} onOpen={() => setOpened(true)} rows={allRows} filters={filters} setFilters={setFilters} />
    {opened && <ResourceStatus resource={lines} label="reporting lines" />}
    {!retainingRows && <ResourceStatus resource={report} label="ongoing work" />}
    {report.data && !rows.length && <p role="status">{allRows.length ? 'No work matches these filters.' : 'No ongoing or scheduled work.'}</p>}
    <ActivityRotation enabled={rows.some(row => row.item.activity_marks?.length > 3)}>
      {rows.length > 0 && <TimelineList hidden={hidden}>{entries}</TimelineList>}
    </ActivityRotation>
  </section>
}
