import React, { useLayoutEffect, useRef } from 'react'
import { queryPath, useLoadedPages, useResource } from './data.js'
import { goalsHref, goalTicketHref, projectFilters, projectHref } from './projectScope.js'
import { Assignee, ResourceStatus, Status, TaskLink, eventHref, scheduleDetailHref, taskHref, taskState } from './shared.jsx'
import { relativeAge, useReportNow } from './ReportTime.jsx'
import { useTimeZone } from './timeZone.js'
import { timeline } from './reportStatus.js'

function TimelineRow({ row, project, now }) {
  const { formatCompactTimestamp, formatTimestamp } = useTimeZone()
  const { item, kind, at, time, label, next } = row
  const history = kind === 'history'
  const task = kind === 'task'
  const active = item.state === 'in_progress'
  const reference = history ? item.task_key : task ? item.key : item.ticket || item.goal_id || item.id
  const href = history ? eventHref(item.id) : task ? projectHref(taskHref(item.id, item.key), project || 'all')
    : kind === 'schedule' ? scheduleDetailHref(item, item.project || project, !project)
      : item.ticket ? goalTicketHref(item.ticket, project) : goalsHref(project, item.goal_id)
  const owner = history ? { dri: item.actor, dri_profile: item.actor_profile }
    : task ? item : { key: item.ticket, dri: item.owner, dri_profile: item.owner_profile }
  return <li className="timeline-row" data-state={task ? item.state : kind}>
    <div className="timeline-time">
      {item.state === 'ready' ? 'Now' : Number.isFinite(time)
        ? <time dateTime={at} title={formatTimestamp(at)}>{formatCompactTimestamp(at, now)}</time>
        : 'No time'}
      {active && Number.isFinite(time) && <small>{label} {relativeAge(at, now)}</small>}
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
    top -= row.offsetHeight
    row.hidden = true
  }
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
  const list = useRef(null)
  useLayoutEffect(() => {
    if (!list.current) return
    const fit = () => fitHistory(list.current)
    fit()
    window.addEventListener('resize', fit)
    return () => window.removeEventListener('resize', fit)
  })
  const rows = timeline(open.data?.items || [], goals.data?.items || [], schedules.data || {}, now, history.data?.items)
  const pivot = rows.findIndex(row => row.time >= now)
  return <section className="reports ongoing" aria-labelledby="reports">
    <h1 className="visually-hidden" id="reports" tabIndex={-1}>Ongoing</h1>
    <ResourceStatus resource={open} label="open tasks" />
    <ResourceStatus resource={goals} label="goals" />
    <ResourceStatus resource={schedules} label="schedules" />
    <ResourceStatus resource={history} label="outcomes" />
    {open.data && goals.data && schedules.data && !rows.length && <p role="status">No ongoing or scheduled work.</p>}
    {rows.length > 0 && <ol ref={list} className="report-list timeline" role="list">
      {rows.map((row, index) => <React.Fragment key={[row.kind, row.item.id || row.item.goal_id, row.label].join(':')}>
        {index === pivot && <li className="timeline-now">Now</li>}
        <TimelineRow row={row} project={project} now={now} />
      </React.Fragment>)}
      {pivot === -1 && <li className="timeline-now">Now</li>}
    </ol>}
  </section>
}
