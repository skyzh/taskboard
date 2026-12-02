import React, { useRef, useState } from 'react'
import { request, useResource } from './data.js'
import { ResourceStatus } from './shared.jsx'

const path = '/board-watcher-config'
const unavailable = error => [401, 403, 404].includes(error?.status)

function DeclaredField({ field, value, onChange, saving }) {
  if (field.type === 'boolean') {
    return <label className="settings-welcome-banner">
      <input type="checkbox" checked={value} disabled={saving}
        onChange={event => onChange(event.currentTarget.checked)} />
      {field.label}
    </label>
  }
  if (field.type === 'choice') {
    return <label>{field.label}
      <select value={value} disabled={saving} onChange={event => onChange(event.currentTarget.value)}>
        {field.choices.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
      </select>
    </label>
  }
  return <label>{field.label}
    {field.type === 'integer'
      ? <input type="number" required min={field.min} max={field.max} step="1" value={value} disabled={saving}
          onChange={event => onChange(event.currentTarget.value)} />
      : <input type="text" maxLength={2048} value={value} disabled={saving}
          onChange={event => onChange(event.currentTarget.value)} />}
  </label>
}

export default function BoardWatcherSettings({ active, revision }) {
  const resource = useResource(active ? path : null, revision)
  const [draft, setDraft] = useState(null)
  const [saved, setSaved] = useState(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState(null)
  const saveButton = useRef(null)
  if (!active || unavailable(resource.lastError)) return null

  const config = saved && (!resource.data || saved.revision > resource.data.revision) ? saved : resource.data
  const stale = draft && config && draft.revision !== config.revision
  const values = { ...config?.settings, ...draft?.changes }
  const canSave = config?.editable && draft && !stale && !resource.pending && !resource.error && !saving

  function change(key, value) {
    const changes = { ...draft?.changes, [key]: value }
    if (String(value) === String(config.settings[key])) delete changes[key]
    setDraft(Object.keys(changes).length ? { revision: draft?.revision ?? config.revision, changes } : null)
  }

  async function save(event) {
    event.preventDefault()
    if (!canSave) return
    setSaving(true)
    setError(null)
    try {
      const settings = Object.fromEntries(config.fields.map(({ key, type }) => [
        key, type === 'integer' ? Number(values[key]) : values[key],
      ]))
      setSaved(await request(path, { method: 'PUT', body: { expected_revision: draft.revision, settings } }))
      setDraft(null)
      resource.retry()
    } catch (error) {
      setError(error.status === 409 ? 'Settings changed. Review the current revision before saving.' : error.message)
      if (error.status === 409 || unavailable(error)) resource.retry()
    } finally {
      setSaving(false)
    }
  }

  return <section className="panel settings-panel watcher-settings" aria-labelledby="board-watcher-heading"
    data-reload-blocked={Boolean(draft || saving)}>
    <h2 id="board-watcher-heading">Board watcher</h2>
    <ResourceStatus resource={resource} label="board watcher settings" />
    {config && (config.watcher ? <>
      <p>{config.watcher}</p>
      <p className="report-note">Saved revision {config.revision}
        {config.applied_revision === config.revision && ' · Applied by watcher'}
      </p>
      {config.fields.length ? <form className="ownership-form" onSubmit={save}>
        {config.fields.map(field => <DeclaredField key={field.key} field={field} value={values[field.key]}
          saving={saving} onChange={value => change(field.key, value)} />)}
        {stale && <p role="status">Settings changed. Discard your edits to use the current revision.</p>}
        <div className="watcher-actions">
          <button ref={saveButton} type="submit" aria-disabled={!canSave}
            onClick={canSave ? undefined : event => event.preventDefault()}>
            {saving ? 'Saving…' : 'Save board watcher settings'}
          </button>
          {draft && <button type="button" onClick={() => {
            setDraft(null)
            setError(null)
            saveButton.current?.focus()
          }}
            disabled={saving}>Discard changes</button>}
        </div>
      </form> : <p>The enrolled watcher has yet to declare its settings.</p>}
    </> : <p>No board watcher enrolled.</p>)}
    {error && <p className="section-message" role="alert">{error}</p>}
  </section>
}
