import React, { useRef, useState } from 'react'
import { askPriorities as priorities } from './askUrgency.js'
import { queryPath, request, useResource } from './data.js'
import { ResourceStatus } from './shared.jsx'
import './askUrgencySettings.css'

const required = new Set(['low', 'normal', 'high'])
const path = '/ask-policy'

function policyFor(data, project) {
  const levels = data?.urgency_levels
  return data?.project === project && typeof data.can_edit === 'boolean' && Array.isArray(levels)
    && levels.length === priorities.length && levels.every((level, index) =>
      level?.priority === priorities[index] && typeof level.label === 'string' && typeof level.enabled === 'boolean'
      && (level.enabled || !required.has(level.priority))) ? data : null
}

export default function AskUrgencySettings({ project, projects, revision, active, onProjectChange }) {
  const resource = useResource(active && project ? queryPath(path, { project }) : null, revision)
  return <AskUrgencyPanel project={project} projects={projects} resource={resource} onProjectChange={onProjectChange} />
}

export function AskUrgencyPanel({ project, projects, resource, onProjectChange }) {
  const [draft, setDraft] = useState(null)
  const [saving, setSaving] = useState(false)
  const [result, setResult] = useState(null)
  const projectPicker = useRef(null)
  const policy = policyFor(resource.data, project)
  const editing = Boolean(policy?.can_edit && draft)
  const levels = editing ? draft : (policy?.can_edit && resource.pending ? result?.saved : null) ?? policy?.urgency_levels
  const canSave = editing && !saving && !resource.pending && !resource.error

  function change(priority, update) {
    setDraft(levels.map(level => level.priority === priority ? { ...level, ...update } : level))
    setResult(null)
  }

  async function save(event) {
    event.preventDefault()
    if (!canSave) return
    setSaving(true)
    setResult(null)
    try {
      const saved = await request(path, { method: 'PUT', body: { project, urgency_levels: draft } })
      if (!policyFor(saved, project) || typeof saved.receipt !== 'string' || !saved.receipt) {
        throw new Error('The server did not confirm the new urgency levels.')
      }
      setResult({ saved: saved.urgency_levels })
      setDraft(null)
      resource.retry()
    } catch (error) {
      setResult({ error: error.message })
      if ([401, 403, 404].includes(error.status)) resource.retry()
    } finally {
      setSaving(false)
    }
  }

  return <section className="panel settings-panel ask-urgency-settings" aria-labelledby="ask-urgency-heading"
    data-reload-blocked={Boolean(draft || saving)}>
    <h2 id="ask-urgency-heading" tabIndex={-1}>Ask urgency</h2>
    <label className="settings-preference">Project for Ask urgency
      <select ref={projectPicker} value={project} disabled={saving || editing} onChange={event => onProjectChange(event.target.value)}>
        {!project && <option value="" disabled>Choose a project</option>}
        {projects.map(item => <option key={item.prefix} value={item.prefix}>{item.title}</option>)}
      </select>
    </label>
    <ResourceStatus resource={resource} label="Ask urgency" />
    {resource.data && !policy && <p role="alert">Ask urgency settings are unavailable for this project.</p>}
    {policy && <>
      <p>{levels.filter(level => level.enabled).length} levels, from least to most urgent.
        Urgency changes the order of Asks. Effort and capacity stay the same.</p>
      {policy.can_edit ? <form onSubmit={save}>
        <div className="ask-level-row" aria-hidden="true"><strong>Level</strong><strong>Display label</strong></div>
        {levels.map(({ priority, enabled, label }) => {
          const name = priority[0].toUpperCase() + priority.slice(1)
          return <div className="ask-level-row" key={priority}>
            <label><input type="checkbox" checked={enabled} disabled={saving || required.has(priority)}
              onChange={event => change(priority, { enabled: event.target.checked })} />{name}</label>
            <input type="text" aria-label={name + ' display label'} value={label} required maxLength={80}
              pattern=".*\S.*" title="Enter a label with at least one non-space character." disabled={saving}
              onChange={event => change(priority, { label: event.target.value })} />
          </div>
        })}
        <p>Low, Normal and High are always available. You can rename any level.</p>
        <div className="ask-level-actions">
          <button type="submit" disabled={!canSave}>
            {saving ? 'Saving…' : 'Save urgency levels'}
          </button>
          {draft && <button type="button" disabled={saving} onClick={() => {
            setDraft(null)
            setResult(null)
            requestAnimationFrame(() => projectPicker.current?.focus())
          }}>Discard changes</button>}
        </div>
        {result?.saved && <p role="status">Urgency levels saved.</p>}
        {result?.error && <p role="alert">{result.error}</p>}
      </form> : <ol>{policy.urgency_levels.filter(level => level.enabled).map(level =>
        <li key={level.priority}>{level.label}</li>)}</ol>}
    </>}
  </section>
}
