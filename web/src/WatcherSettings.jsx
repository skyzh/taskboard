import React, { useRef, useState } from 'react'
import { request, useResource } from './data.js'
import { ResourceStatus } from './shared.jsx'

const ciModes = { individual: 'Individual checks', summary: 'CI summary' }

function configForProject(data, project) {
  return data && data.project === project && Number.isSafeInteger(data.revision) && data.settings ? data : null
}

function restricted(status) {
  return [401, 403, 404].includes(status)
}

function SavedSettings({ settings: { report_conflicts, batch_window_seconds, ci_mode, pending_threshold_seconds } }) {
  return <dl className="permission-list">
    <div className="permission-row"><dt>Report pull request conflicts</dt><dd>{report_conflicts ? 'On' : 'Off'}</dd></div>
    <div className="permission-row"><dt>Batching window</dt><dd>{batch_window_seconds ? `${batch_window_seconds} s` : 'Immediate'}</dd></div>
    <div className="permission-row"><dt>CI reporting</dt><dd>{ciModes[ci_mode]}</dd></div>
    <div className="permission-row"><dt>Pending CI alert threshold</dt><dd>{pending_threshold_seconds} s</dd></div>
  </dl>
}

export default function WatcherSettings({ project, projects, revision, active, onProjectChange }) {
  const selected = projects?.find(item => item.prefix === project)
  const path = selected ? `/projects/${encodeURIComponent(project)}/watcher-config` : null
  const resource = useResource(active ? path : null, revision)
  const [draft, setDraft] = useState(null)
  const [receipt, setReceipt] = useState(null)
  const [result, setResult] = useState(null)
  const [saving, setSaving] = useState(false)
  const saveButton = useRef(null)

  const fetched = configForProject(resource.data, project)
  const accessDenied = restricted(resource.lastError?.status)
  const config = accessDenied ? null : receipt && (!fetched || receipt.revision > fetched.revision) ? receipt : fetched
  const values = { ...config?.settings, ...draft?.changes }
  const stale = draft && config && (draft.revision !== config.revision || result?.stale)
  const canSave = config?.editable === true && draft && !stale && !saving && !resource.pending && !resource.error

  function change(name, value) {
    const changes = { ...draft?.changes, [name]: value }
    if (String(value) === String(config.settings[name])) delete changes[name]
    const next = Object.keys(changes).length ? { revision: draft?.revision ?? config.revision, changes } : null
    setDraft(next)
    if (!next || !result?.stale) setResult(null)
  }

  async function save(event) {
    event.preventDefault()
    if (!canSave) return
    setSaving(true)
    setResult(null)
    try {
      const saved = await request(path, { method: 'PUT', body: {
        expected_revision: draft.revision,
        settings: {
          ...values,
          batch_window_seconds: Number(values.batch_window_seconds),
          pending_threshold_seconds: Number(values.pending_threshold_seconds),
        },
      } })
      if (!configForProject(saved, project)) throw new Error('The server returned invalid watcher settings.')
      setReceipt(saved)
      setDraft(null)
      setResult({ message: 'Watcher settings saved.' })
      resource.retry()
    } catch (error) {
      if (error.status === 409) {
        setResult({ stale: true })
        resource.retry()
      } else {
        setResult({ error: restricted(error.status) ? 'Your access to these settings may have changed.' : error.message })
        if (restricted(error.status)) resource.retry()
      }
    } finally {
      setSaving(false)
    }
  }

  function discard() {
    setDraft(null)
    setResult(null)
    saveButton.current?.focus()
  }

  return <section className="panel settings-panel watcher-settings" aria-labelledby="watcher-settings"
    data-reload-blocked={Boolean(draft || saving)}>
    <h2 id="watcher-settings" tabIndex={-1}>Watcher settings</h2>
    {selected && <label className="settings-preference">Project for watcher settings
      <select value={project} disabled={saving || Boolean(draft)} onChange={event => onProjectChange(event.target.value)}>
        {projects.map(item => <option key={item.prefix} value={item.prefix}>{item.title}</option>)}
      </select>
    </label>}
    {projects && !selected && <p role="status">Watcher settings are unavailable for this project.</p>}
    {accessDenied ? <p role="status">Watcher settings are unavailable for this project.</p>
      : <ResourceStatus resource={resource} label="watcher settings" />}
    {resource.data && !config && !accessDenied && <p role="alert">The server returned invalid watcher settings.</p>}
    {config && <>
      <p className="report-note">Saved revision {config.revision}</p>
      {config.editable === true ? <form className="ownership-form" onSubmit={save}>
        <label className="settings-welcome-banner"><input type="checkbox" checked={values.report_conflicts}
          onChange={event => change('report_conflicts', event.currentTarget.checked)} disabled={saving} />
          Report pull request conflicts
        </label>
        <label>Batching window (seconds)
          <input type="number" min="0" max="3600" required value={values.batch_window_seconds}
            aria-describedby="watcher-batch-help" disabled={saving}
            onChange={event => change('batch_window_seconds', event.currentTarget.value)} />
        </label>
        <p className="report-note" id="watcher-batch-help">Use 0 for immediate delivery or 60 for one-minute batches.</p>
        <label>CI reporting
          <select value={values.ci_mode} onChange={event => change('ci_mode', event.currentTarget.value)} disabled={saving}>
            {Object.entries(ciModes).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        <label>Pending CI alert threshold (seconds)
          <input type="number" min="60" max="604800" required value={values.pending_threshold_seconds}
            aria-describedby="watcher-pending-help" disabled={saving}
            onChange={event => change('pending_threshold_seconds', event.currentTarget.value)} />
        </label>
        <p className="report-note" id="watcher-pending-help">Applies in CI summary mode. 3,600 seconds is one hour.</p>
        {stale && <div className="watcher-stale">
          <p role="status">{resource.pending ? 'Settings changed. Loading the latest revision…'
            : 'Settings changed. Review the saved values before using your edits.'}</p>
          {!resource.pending && !resource.error && <>
            <SavedSettings settings={config.settings} />
            <button type="button" onClick={() => {
              setDraft({ ...draft, revision: config.revision })
              setResult(null)
              saveButton.current?.focus()
            }}>Keep my edits</button>
          </>}
        </div>}
        <div className="watcher-actions">
          <button ref={saveButton} type="submit" aria-disabled={!canSave}
            onClick={canSave ? undefined : event => event.preventDefault()}>
            {saving ? 'Saving…' : 'Save watcher settings'}
          </button>
          {draft && <button type="button" onClick={discard} disabled={saving}>Discard changes</button>}
        </div>
      </form> : <>
        <p className="report-note">Project managers can edit these settings.</p>
        <SavedSettings settings={config.settings} />
      </>}
    </>}
    {draft && config?.editable !== true && <button type="button" onClick={discard}>Discard changes</button>}
    {result?.error && <p className="section-message" role="alert">{result.error}</p>}
    {result?.message && <p className="section-message" role="status">{result.message}</p>}
  </section>
}
