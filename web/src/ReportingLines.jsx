import React, { useState } from 'react'
import { queryPath, request, useResource } from './data.js'
import { projectFilters, projectTitle } from './projectScope.js'
import { profileName, ResourceStatus } from './shared.jsx'

export function useReportingLines(project, revision, enabled = true) {
  return useResource(enabled ? queryPath('/reporting-lines', projectFilters(project)) : null, revision)
}

export function ReportingLines({ projects, selected, revision, onChange }) {
  const project = projects?.some(item => item.prefix === selected) ? selected : ''
  const resource = useReportingLines(project, revision, Boolean(project))
  return <section className="panel settings-panel reporting-lines" aria-labelledby="reporting-title">
    <h2 id="reporting-title">Reporting lines</h2>
    <p>Choose who each agent reports to. This changes direct-report groups without changing ticket owners or permissions.</p>
    <label>Project<select value={project} onChange={event => onChange(event.target.value)}>
      <option value="">Choose a project</option>
      {projects?.map(({ prefix }) => <option key={prefix} value={prefix}>{projectTitle(projects, prefix)} ({prefix})</option>)}
    </select></label>
    {project && <ResourceStatus resource={resource} label="reporting lines" />}
    {project && resource.data && !resource.error && (resource.data.editable_projects?.includes(project)
      ? <LineEditor key={project} project={project} rows={resource.data.items.filter(row => row.project === project)}
          refresh={resource.retry} />
      : <p>You can’t edit reporting lines in this project.</p>)}
  </section>
}

function LineEditor({ project, rows, refresh }) {
  const [agent, setAgent] = useState('')
  const [parent, setParent] = useState(null)
  const [pending, setPending] = useState(false)
  const [notice, setNotice] = useState('')
  const agents = rows.filter(row => row.kind !== 'human')
  const current = agents.find(row => row.key === agent) || agents[0]
  if (!current) return <p>No agents in this project.</p>
  const legacy = agents.find(row => row.key === current.reports_to)
  const value = parent ?? current.reports_to ?? ''
  function option(row) {
    return <option key={row.key} value={row.key}>{profileName(row.key, row.profile)}{row.kind === 'team_dri' ? ' · Team DRI' : ''}</option>
  }
  async function save(event) {
    event.preventDefault()
    setPending(true)
    setNotice('')
    try {
      await request('/projects/' + encodeURIComponent(project) + '/reporting-lines', {
        method: 'PUT', body: { agent: current.key, reports_to: value || null },
      })
      refresh()
      setNotice('Reporting line saved.')
    } catch (error) {
      setNotice(error.message)
    } finally {
      setPending(false)
    }
  }
  return <form onSubmit={save}>
    <label>Agent<select disabled={pending} value={current.key} onChange={event => {
      setAgent(event.target.value)
      setParent(null)
      setNotice('')
    }}>{agents.map(option)}</select></label>
    <label>Reports to<select disabled={pending} value={value} onChange={event => {
      setParent(event.target.value)
      setNotice('')
    }}>
      <option value="">Unassigned</option>
      {legacy && <option value={legacy.key} disabled>{profileName(legacy.key, legacy.profile)} · Previous manager</option>}
      {rows.filter(row => row.kind === 'human').map(option)}
    </select></label>
    <button type="submit" disabled={pending || value === (current.reports_to || '')}>Save reporting line</button>
    <p role="status">{notice}</p>
  </form>
}
