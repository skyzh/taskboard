import React, { useEffect, useRef, useState } from 'react'
import { useLoadedPages } from './data.js'
import { projectFilters, projectHref } from './projectScope.js'
import { Assignee, LoadMore, ResourceStatus, Status, TaskLink, profileName, taskHref, taskState } from './shared.jsx'
import { ReportTime } from './ReportTime.jsx'
import ReportSearch from './ReportSearch.jsx'

const states = new Map([['', 'All states'], ['ready', 'Ready'], ['in_progress', 'In progress'],
  ['human_review', 'Assigned to human'], ['waiting', 'Waiting'], ['parked', 'Parked'], ['done', 'Done'], ['closed', 'Closed']])

export default function ReportTasks({ overview, project, revision, params, onFilter, navigation }) {
  const state = states.has(params.get('state')) ? params.get('state') : ''
  const query = params.get('q') || ''
  const owner = params.get('dri') || ''
  const owners = new Set([...(overview?.owners || []), owner].filter(Boolean))
  const [text, setText] = useState(query)
  const timer = useRef(null)
  useEffect(() => {
    setText(query)
    return () => clearTimeout(timer.current)
  }, [query, project])
  function update(value, field, selection) {
    clearTimeout(timer.current)
    const next = new URLSearchParams(params)
    if (value.trim()) next.set('q', value.trim())
    else next.delete('q')
    if (field) {
      if (selection) next.set(field, selection)
      else next.delete(field)
    }
    onFilter((project ? 'reports?' : 'reports-all?') + next, !field)
  }
  const page = useLoadedPages('/tasks', { ...projectFilters(project), exclude_goals: 'true', q: query || undefined,
    dri: owner || undefined, state: state || undefined, order: state === 'done' ? 'completed' : undefined },
  revision, { rememberedNavigation: navigation })
  return <section className="reports task-history" aria-labelledby="reports">
    <div className="page-heading"><h1 id="reports" tabIndex={-1}>Find a task</h1></div>
    <form role="search" onSubmit={event => { event.preventDefault(); update(text) }}>
      <ReportSearch label="Search tasks by title or ID" query={text} count={[owner, state].filter(Boolean).length}
        change={value => {
          setText(value)
          clearTimeout(timer.current)
          timer.current = setTimeout(() => update(value), 300)
        }}>
        <select aria-label="Owner" value={owner} onChange={event => update(text, 'dri', event.target.value)}>
          <option value="">All owners</option>
          {[...owners].map(id => <option key={id} value={id}>{profileName(id, overview?.owner_profiles?.[id])}</option>)}
        </select>
        <select aria-label="State" value={state} onChange={event => update(text, 'state', event.target.value)}>
          {[...states].map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </select>
      </ReportSearch>
    </form>
    <ResourceStatus resource={page} label="tasks" />
    {page.data?.items.map(task => <article className="history-row" key={task.key}>
      <TaskLink reference={task.key} title={task.title} detailHref={projectHref(taskHref(task.id, task.key), project || 'all')} />
      <div className="report-line"><Status state={taskState(task)} /><Assignee task={task} compact />
        {task.completed_at && <ReportTime at={task.completed_at} />}
      </div>
    </article>)}
    {!page.error && page.data?.items.length === 0 && <p role="status">No matching tasks. Try another title or change filters.</p>}
    <LoadMore page={page} label="tasks" />
  </section>
}
