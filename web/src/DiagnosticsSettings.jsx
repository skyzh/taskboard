import IdentitySelect from './IdentitySelect.jsx'
import React, { useState } from 'react'
import { queryPath, request, useResource } from './data.js'
import { ResourceStatus } from './shared.jsx'

const limits = [
  ['daily_limit', 'Tickets per day', 100],
  ['open_limit', 'Open tickets at a time', 100],
  ['ready_minutes', 'Minutes in Ready', 1440],
  ['in_progress_minutes', 'Minutes in progress', 1440],
]

export default function DiagnosticsSettings({ project, projects, revision, onProjectChange }) {
  const path = `/projects/${encodeURIComponent(project)}/self-diagnostics`
  const resource = useResource(path, revision)
  const [draft, setDraft] = useState(null)
  const [search, setSearch] = useState('')
  const [saving, setSaving] = useState(false)
  const [result, setResult] = useState(null)
  // Keep the confirmed PUT result visible until the next settings read arrives.
  const config = result?.saved && result.previous === resource.data ? result.saved : resource.data
  const values = draft || config
  const destinations = projects.filter(item => item.can_manage_lifecycle)
  const destination = destinations.find(item => item.prefix === values?.destination_project)
  const editable = config?.can_edit === true
  const selectedOnly = values?.agent_scope === 'selected'
  const monitored = values?.selected_agents || []
  const source = useResource(editable && selectedOnly
    ? queryPath('/reports/agent-inbox', { project }) : null, revision)
  const matches = source.data?.agents.filter(agent =>
    agent.name.toLowerCase().includes(search.trim().toLowerCase()))
  const roster = useResource(editable && destination
    ? queryPath('/reports/agent-inbox', { project: destination.prefix }) : null, revision)
  const agents = roster.data?.agents || []
  const selected = agents.find(agent => agent.id === values?.investigator)
  const canSave = editable && draft && !saving && destination && (selected || (!values.enabled && !values.investigator))

  function change(fields) {
    setResult(null)
    setDraft({ ...values, ...fields })
  }

  async function save(event) {
    event.preventDefault()
    if (!canSave) return
    setSaving(true)
    setResult(null)
    try {
      const { enabled, destination_project, investigator } = draft
      const body = { enabled, destination_project, investigator,
        resume_investigations: Boolean(draft.resume_investigations),
        agent_scope: draft.agent_scope, selected_agents: selectedOnly ? monitored : [] }
      for (const [key] of limits) body[key] = Number(draft[key])
      const saved = await request(path, { method: 'PUT', body })
      setSearch('')
      setDraft(null)
      setResult({ saved, previous: resource.data })
      resource.retry()
    } catch (error) {
      setResult({ error: error.message })
    } finally {
      setSaving(false)
    }
  }

  return <section className="panel settings-panel watcher-settings" aria-labelledby="diagnostics-heading"
    data-reload-blocked={Boolean(draft || saving)}>
    <h2 id="diagnostics-heading" tabIndex={-1}>Self-diagnostics</h2>
    <label className="settings-preference">Project to monitor
      <select value={project} disabled={saving || Boolean(draft)} onChange={event => onProjectChange(event.target.value)}>
        {projects.map(item => <option key={item.prefix} value={item.prefix}>{item.title}</option>)}
      </select>
    </label>
    <p>Open an investigation ticket when work stays in Ready or In progress past the limits below.</p>
    <ResourceStatus resource={resource} label="self-diagnostics" />
    {config && !editable && <p>Self-diagnostics is {config.enabled ? 'on' : 'off'}. Only project managers can change these settings.</p>}
    {editable && <form className="ownership-form" onSubmit={save}>
      <label className="settings-welcome-banner"><input type="checkbox" role="switch" checked={values.enabled} disabled={saving}
        onChange={event => change({ enabled: event.target.checked })} /> Enable self-diagnostics</label>
      <label>Agents to monitor
        <select value={values.agent_scope} disabled={saving}
          onChange={event => { setSearch(''); change({ agent_scope: event.target.value }) }}>
          <option value="all">All eligible managed agents</option>
          <option value="selected">Selected agents only</option>
        </select>
      </label>
      <p>For projects with a mix of agents, choose Selected agents only. Human and watcher-only accounts are never monitored.</p>
      {selectedOnly && <fieldset disabled={saving}>
        <legend>Agents in {project}</legend>
        <ResourceStatus resource={source} label="agents to monitor" />
        <label>Search agents
          <input type="search" value={search} onChange={event => setSearch(event.target.value)} />
        </label>
        <p role="status">{monitored.length} selected</p>
        {matches?.length === 0 && <p>{search.trim() ? 'No matching agents.' : 'No agents in this project.'}</p>}
        {matches?.map(agent => <label className="settings-welcome-banner" key={agent.id}>
          <input type="checkbox" checked={monitored.includes(agent.id)}
            onChange={event => change({ selected_agents: event.target.checked
              ? [...monitored, agent.id] : monitored.filter(id => id !== agent.id) })} />
          {agent.name}
        </label>)}
        {!monitored.length && <p>No agents selected. Nobody will be monitored.</p>}
      </fieldset>}
      <label>Destination project
        <select required value={destination?.prefix || ''} disabled={saving}
          onChange={event => change({ destination_project: event.target.value, investigator: null })}>
          {!destination && <option value="">Choose a project</option>}
          {destinations.map(item => <option key={item.prefix} value={item.prefix}>{item.title}</option>)}
        </select>
      </label>
      <ResourceStatus resource={roster} label="investigators" />
      <IdentitySelect key={destination?.prefix} label="Investigator" searchLabel="Search investigators" people={agents} describe={agent => agent.name}
        required={values.enabled} value={selected?.id || ''} disabled={saving || !roster.data}
        onChange={id => change({ investigator: id || null })}>
        <option value="">Choose an agent</option>
      </IdentitySelect>
      {roster.data && !agents.length && <p>No agents can access the destination project.</p>}
      <label className="settings-welcome-banner"><input type="checkbox" role="switch"
        checked={Boolean(values.resume_investigations)} disabled={saving}
        onChange={event => change({ resume_investigations: event.target.checked })} />
        Return stalled investigations to Ready when the investigator is active again</label>
      <p>Applies to existing and new automatic escalations. The owner can still answer the question.
        Decisions requested by people or agents keep blocking work.</p>
      {limits.map(([key, label, max]) => <label key={key}>{label}
        <input type="number" min="1" max={max} required value={values[key]} disabled={saving}
          onChange={event => change({ [key]: event.target.value })} />
      </label>)}
      <button type="submit" disabled={!canSave}>{saving ? 'Saving…' : 'Save self-diagnostics'}</button>
      {draft && <button type="button" disabled={saving} onClick={() => { setDraft(null); setSearch(''); setResult(null) }}>Discard changes</button>}
      {result?.error && <p role="alert">{result.error}</p>}
      {result?.saved && <p role="status">Self-diagnostics saved.</p>}
    </form>}
  </section>
}
