import React, { useState } from 'react'
import { queryPath, useLoadedPages, useResource } from './data.js'
import { goalsHref, goalTicketHref, projectFilters, projectHref } from './projectScope.js'
import { Info } from 'lucide-react'
import ButtonTooltip from './ButtonTooltip.jsx'
import Dropdown from './Dropdown.jsx'
import { Assignee, InlineProfile, profileName, ResourceStatus, Status, TaskLink, eventHref, scheduleDetailHref, taskHref, taskState } from './shared.jsx'
import { relativeAge, useReportNow } from './ReportTime.jsx'
import { useTimeZone } from './timeZone.js'
import { timeline, timelinePair, visibleTimeline } from './reportStatus.js'

function TimelineRow({ row, project, now }) {
  const { formatCompactTimestamp, formatTimestamp } = useTimeZone()
  const { item, kind, at, time, label, next } = row
  const history = kind === 'history'
  const task = kind === 'task'
  const active = task && item.state === 'in_progress'
  const reference = history ? item.task_key : task ? item.key : item.ticket || item.goal_id || item.id
  const href = history ? eventHref(item.id) : task ? projectHref(taskHref(item.id, item.key), project || 'all')
    : kind === 'schedule' ? scheduleDetailHref(item, item.project || project, !project)
      : item.ticket ? goalTicketHref(item.ticket, project) : goalsHref(project, item.goal_id)
  const owner = history ? { dri: item.actor, dri_profile: item.actor_profile }
    : task ? item : { key: item.ticket, dri: item.owner, dri_profile: item.owner_profile }
  return <li className="timeline-row" data-state={task ? item.state : kind}>
    <div className="timeline-time">
      {active && Number.isFinite(time) && <span className="timeline-age">
        <span className="visually-hidden">{label} </span>{relativeAge(at, now)}
        <span aria-hidden="true"> · </span>
      </span>}
      {task && item.state === 'ready' ? 'Now' : Number.isFinite(time) && at
        ? <time dateTime={at} title={active ? label + ' ' + formatTimestamp(at) : formatTimestamp(at)}>{formatCompactTimestamp(at, now)}</time>
        : task && item.state === 'waiting' ? 'No recheck' : 'No time'}
      {time < now && !active && !history && <small>Due</small>}
    </div>
    <div className="timeline-info">
      <Assignee task={owner} compact />
      {task ? <Status state={taskState(item)} /> : <span className="timeline-action">{label}</span>}
      {next && <span className="timeline-next">Next scheduled</span>}
    </div>
    <div className="task-row-heading">
      <TaskLink reference={reference} title={history ? item.task_title : item.title} detailHref={href} />
    </div>
  </li>
}

// Keep the newest history that fits above the first actionable row.
function fitHistory(list) {
  const history = list.querySelectorAll('[data-state="history"]')
  for (const row of history) row.hidden = false
  const anchor = list.querySelector('[data-state="in_progress"], [data-state="human_review"]')
    || list.querySelector('.timeline-row:not([data-state="history"])')
  if (!anchor) return
  let top = anchor.getBoundingClientRect().top + window.scrollY
  const target = window.innerHeight * 0.58
  for (const row of history) {
    if (top <= target || row.offsetTop >= anchor.offsetTop) break
    if (row.contains(document.activeElement)) continue
    top -= row.offsetHeight
    row.hidden = true
  }
}

function rowPositions(list) {
  const rows = list.querySelectorAll('.timeline-row:not([hidden])')
  return new Map(Array.from(rows, row => [row, row.offsetTop]))
}

function visibleTop() {
  return document.querySelector('[data-report-tabs]')?.getBoundingClientRect().bottom ?? 0
}

// Snapshot before React moves nodes: the browser can scroll when it restores
// focus, so the previous viewport cannot be inferred from the new layout.
class TimelineList extends React.Component {
  list = React.createRef()
  fit = () => fitHistory(this.list.current)

  componentDidMount() {
    this.fit()
    window.addEventListener('resize', this.fit)
  }

  componentWillUnmount() {
    window.removeEventListener('resize', this.fit)
  }

  getSnapshotBeforeUpdate() {
    const list = this.list.current
    const focus = document.activeElement
    const rect = list.contains(focus) && focus.getBoundingClientRect()
    const visible = rect && rect.bottom > visibleTop() && rect.top < window.innerHeight
    return { positions: rowPositions(list), focus: visible ? focus : null }
  }

  componentDidUpdate(_props, _state, { positions, focus }) {
    this.fit()
    if (focus && focus === document.activeElement) {
      const { top, bottom } = focus.getBoundingClientRect()
      const edge = visibleTop()
      if (bottom <= edge || top >= window.innerHeight) {
        window.scrollBy(0, (top + bottom - edge - window.innerHeight) / 2)
        return
      }
    }
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
    for (const [row, top] of rowPositions(this.list.current)) {
      const before = positions.get(row)
      if (before == null || before === top) continue
      row.animate([{ transform: `translateY(${before - top}px)` }, { transform: 'none' }],
        { duration: 240, easing: 'ease-out' })
    }
  }

  render() {
    return <ol ref={this.list} className="report-list timeline" role="list">{this.props.children}</ol>
  }
}

function TimelineFilters({ rows, filters, setFilters }) {
  const people = new Map()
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
        <ButtonTooltip content="Stale tickets have been Ready for 3 hours or more, or are In progress with the latest report at least 1 hour old. Unknown times stay visible.">
          <button type="button" aria-label="What counts as stale?"><Info size={16} aria-hidden="true" /></button>
        </ButtonTooltip>
      </div>
    </div>
    <Dropdown label="People and agents" summary={owners.length || 'All'}>
      <button type="button" aria-pressed={!owners.length} onClick={() => select([])}>All</button>
      {[...people].sort((a, b) => a[1].name.localeCompare(b[1].name)).map(([id, { name, profile }]) =>
        <label key={id}>
          <input type="checkbox" checked={owners.includes(id)}
            onChange={event => select(event.target.checked ? [...owners, id] : owners.filter(value => value !== id))} />
          <InlineProfile name={name} kind={profile?.kind} avatarUrl={profile?.avatar_url} />
        </label>)}
    </Dropdown>
    <button type="button" className="jump-to-now" onClick={() => {
      const marker = document.getElementById('timeline-now')
      marker?.focus({ preventScroll: true })
      marker?.scrollIntoView({ block: 'center', behavior: 'instant' })
    }}>Jump to now</button>
  </div>
}

export default function ReportTasks({ project, revision }) {
  const now = useReportNow()
  const scope = projectFilters(project)
  const open = useLoadedPages('/tasks', { ...scope, exclude_goals: 'true', unfinished: 'true' }, revision,
    { loadAll: true, limit: 100 })
  const goals = useResource(queryPath('/goals', scope), revision)
  const schedules = useResource(queryPath('/schedules', { ...scope, view: 'team' }), revision)
  const { timeZone } = useTimeZone()
  const history = useLoadedPages('/outcomes', { ...scope, order: 'newest', time_zone: timeZone }, revision, { limit: 10 })
  // The two responses can arrive in either order. Never unmount a focused
  // ticket between its removal from open work and its appearance in history.
  const [pair, setPair] = useState(() => timelinePair(open.data, history.data))
  const refreshing = (open.pending || history.pending) && open.data && history.data && pair.open && pair.history
  if (!refreshing && (pair.open !== open.data || pair.history !== history.data)) {
    setPair(timelinePair(open.data, history.data, pair))
  }
  const [filters, setFilters] = useState({ history: true, stale: false, owners: [] })
  const allRows = timeline(pair.open?.items || [], goals.data?.items || [], schedules.data || {}, now, pair.history?.items)
  const rows = visibleTimeline(allRows, now, filters)
  const rowKey = ({ kind, item, label }) => kind === 'task' ? pair.tasks.get(item.key)
    : kind === 'history' ? pair.events.get(item.id) : [kind, item.id ?? item.goal_id, label].join(':')
  const pivot = rows.findIndex(row => row.time >= now)
  const marker = <li className="timeline-now" id="timeline-now" tabIndex={-1}>Now</li>
  return <section className="reports ongoing" aria-labelledby="reports">
    <h1 className="visually-hidden" id="reports" tabIndex={-1}>Ongoing</h1>
    <TimelineFilters rows={allRows} filters={filters} setFilters={setFilters} />
    <ResourceStatus resource={open} label="open tasks" />
    <ResourceStatus resource={goals} label="goals" />
    <ResourceStatus resource={schedules} label="schedules" />
    <ResourceStatus resource={history} label="outcomes" />
    {open.data && goals.data && schedules.data && !rows.length && <p role="status">{allRows.length ? 'No work matches these filters.' : 'No ongoing or scheduled work.'}</p>}
    {rows.length > 0 && <TimelineList>
      {rows.map((row, index) => <React.Fragment key={rowKey(row)}>
        {index === pivot && marker}
        <TimelineRow row={row} project={project} now={now} />
      </React.Fragment>)}
      {pivot === -1 && marker}
    </TimelineList>}
  </section>
}
