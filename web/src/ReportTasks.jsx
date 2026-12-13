import React from 'react'
import { useLoadedPages } from './data.js'
import { projectFilters, projectHref } from './projectScope.js'
import { Assignee, LoadMore, ResourceStatus, Status, TaskLink, profileName, taskHref, taskState } from './shared.jsx'
import { ReportTime } from './ReportTime.jsx'

const states = new Map([['', 'All states'], ['ready', 'Ready'], ['in_progress', 'In progress'],
  ['human_review', 'Needs a decision'], ['waiting', 'Waiting'], ['parked', 'Parked'], ['done', 'Done'], ['closed', 'Closed']])

export default function ReportTasks({ overview, project, revision, params, onFilter, navigation }) {
  const state = states.has(params.get('state')) ? params.get('state') : ''
  const query = params.get('q') || ''
  const owner = params.get('dri') || ''
  const owners = new Set([...(overview?.owners || []), owner].filter(Boolean))
  const page = useLoadedPages('/tasks', { ...projectFilters(project), q: query || undefined,
    dri: owner || undefined, state: state || undefined, order: state === 'done' ? 'completed' : undefined },
  revision, { rememberedNavigation: navigation })
  return <section className="reports task-history" aria-labelledby="reports">
    <div className="page-heading"><h1 id="reports">All tasks</h1></div>
    <form key={params.toString() + owner} className="history-filters" onSubmit={event => {
      event.preventDefault()
      const next = new URLSearchParams(params)
      for (const [key, value] of new FormData(event.currentTarget)) {
        if (value.trim()) next.set(key, value.trim())
        else next.delete(key)
      }
      onFilter((project ? 'reports?' : 'reports-all?') + next)
    }}>
      <label>Title or ID<input type="search" name="q" defaultValue={query} /></label>
      <label>Owner<select name="dri" defaultValue={owner}>
        <option value="">All owners</option>
        {[...owners].map(id => <option key={id} value={id}>{profileName(id, overview?.owner_profiles?.[id])}</option>)}
      </select></label>
      <label>State<select name="state" defaultValue={state}>
        {[...states].map(([id, label]) => <option key={id} value={id}>{label}</option>)}
      </select></label>
      <button type="submit">Apply</button>
    </form>
    <ResourceStatus resource={page} label="tasks" />
    {page.data?.items.map(task => <div className="history-row" key={task.key}>
      <TaskLink reference={task.key} title={task.title} detailHref={projectHref(taskHref(task.id, task.key), project || 'all')} />
      <Assignee task={task} compact />
      <Status state={taskState(task)} />
      {task.completed_at && <ReportTime at={task.completed_at} />}
    </div>)}
    {!page.error && page.data?.items.length === 0 && <p role="status">No matching tasks.</p>}
    <LoadMore page={page} label="tasks" />
  </section>
}
