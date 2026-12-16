import React, { useRef, useState } from 'react'
import { queryPath, request, useResource } from './data.js'
import { projectFilters } from './projectScope.js'
import { profileName } from './shared.jsx'

export function useReportingLines(project, revision, enabled = true) {
  return useResource(enabled ? queryPath('/reporting-lines', projectFilters(project)) : null, revision)
}

export function ReportingLines({ resource }) {
  const dialog = useRef(null)
  const trigger = useRef(null)
  const projects = resource.data?.editable_projects || []
  const [selected, setSelected] = useState('')
  const project = projects.includes(selected) ? selected : projects[0]
  if (!project) return null
  return <>
    <button type="button" ref={trigger} onClick={() => dialog.current.showModal()}>Reporting lines</button>
    <dialog className="reporting-lines" ref={dialog} onClose={() => trigger.current?.focus()} aria-labelledby="reporting-title">
      <h2 id="reporting-title">Reporting lines</h2>
      <p>Groups include direct reports only. Changing a reporting line leaves ticket owners and permissions unchanged.</p>
      <label>Project<select value={project} onChange={event => setSelected(event.target.value)}>
        {projects.map(prefix => <option key={prefix}>{prefix}</option>)}
      </select></label>
      <LineEditor key={project} project={project} rows={resource.data.items.filter(row => row.project === project)}
        refresh={resource.retry} />
      <button type="button" onClick={() => dialog.current.close()}>Close</button>
    </dialog>
  </>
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
