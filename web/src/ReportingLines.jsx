import IdentitySelect from './IdentitySelect.jsx'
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
    <h2 id="reporting-title">Reports to</h2>
    <p>Each agent reports to one person across all projects. Changes update direct-report groups without changing ticket owners or permissions.</p>
    <ResourceStatus resource={resource} label="reporting lines" />
    {resource.data && !resource.error && ((resource.data.editable || resource.data.upgrade_pending)
      ? <LineEditor memberships={resource.data.items} assignments={resource.data.assignments} refresh={resource.retry}
        paused={resource.data.upgrade_pending} />
      : <p>You can’t edit reporting lines.</p>)}
  </section>
}

function LineEditor({ memberships, assignments, refresh, paused }) {
  // Project rows can hide a manager who only belongs to another project.
  const rows = [...new Map(memberships.map(row => [row.key, row])).values()]
  const [agent, setAgent] = useState('')
  const [parent, setParent] = useState(null)
  const [pending, setPending] = useState(false)
  const [notice, setNotice] = useState('')
  const agents = rows.filter(row => row.kind !== 'human')
  const current = agents.find(row => row.key === agent) || agents[0]
  if (!current) return <p>No agents available.</p>
  const saved = assignments[current.key] || ''
  const value = parent ?? saved
  function identity(row) {
    const name = profileName(row.key, row.profile)
    return { id: row.key, name: row.kind === 'team_dri' ? `${name} · Team DRI` : name }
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
    <IdentitySelect label="Agent" searchLabel="Search agents" people={agents.map(identity)} describe={person => person.name}
      disabled={pending} value={current.key} onChange={id => {
        setAgent(id)
        setParent(null)
        setNotice('')
      }} />
    <IdentitySelect key={current.key} label="Reports to" searchLabel="Search managers" people={rows.filter(row => row.kind === 'human').map(identity)}
      describe={person => person.name} disabled={pending || paused} value={value} onChange={id => {
        setParent(id)
        setNotice('')
      }}>
      <option value="">Unassigned</option>
    </IdentitySelect>
    {paused ? <p>Manager edits are paused during the upgrade.</p>
      : <button type="submit" disabled={pending || value === saved}>Save reporting line</button>}
    <p role="status">{notice}</p>
  </form>
}
