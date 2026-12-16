import React, { useState } from 'react'
import { queryPath, request, useResource } from './data.js'
import { projectFilters } from './projectScope.js'
import { profileName, ResourceStatus } from './shared.jsx'

export function useReportingLines(project, revision, enabled = true) {
  return useResource(enabled ? queryPath('/reporting-lines', projectFilters(project)) : null, revision)
}

export function ReportingLines({ revision }) {
  const resource = useReportingLines(undefined, revision)
  return <section className="panel settings-panel reporting-lines" aria-labelledby="reporting-title">
    <h2 id="reporting-title">Reporting lines</h2>
    <p>Each agent reports to one person across all projects. Changes update direct-report groups without changing ticket owners or permissions.</p>
    <ResourceStatus resource={resource} label="reporting lines" />
    {resource.data && !resource.error && (resource.data.editable
      ? <LineEditor memberships={resource.data.items} refresh={resource.retry} />
      : <p>You can’t edit reporting lines.</p>)}
  </section>
}

function LineEditor({ memberships, refresh }) {
  // A project can hide a manager visible in another membership.
  const people = new Map()
  for (const row of memberships) {
    if (!people.has(row.key) || row.reports_to) people.set(row.key, row)
  }
  const rows = [...people.values()]
  const [agent, setAgent] = useState('')
  const [parent, setParent] = useState(null)
  const [pending, setPending] = useState(false)
  const [notice, setNotice] = useState('')
  const agents = rows.filter(row => row.kind !== 'human')
  const current = agents.find(row => row.key === agent) || agents[0]
  if (!current) return <p>No agents available.</p>
  const value = parent ?? current.reports_to ?? ''
  function option(row) {
    return <option key={row.key} value={row.key}>{profileName(row.key, row.profile)}{row.kind === 'team_dri' ? ' · Team DRI' : ''}</option>
  }
  async function save(event) {
    event.preventDefault()
    setPending(true)
    setNotice('')
    try {
      await request('/reporting-lines', {
        method: 'PUT', body: { agent: current.key, reports_to: value || null },
      })
      setParent(null)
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
      {rows.filter(row => row.kind === 'human').map(option)}
    </select></label>
    <button type="submit" disabled={pending || value === (current.reports_to || '')}>Save reporting line</button>
    <p role="status">{notice}</p>
  </form>
}
