import React, { useId, useRef, useState } from 'react'
import { request, useResource } from './data.js'
import { ResourceStatus } from './shared.jsx'

const groups = [
  {
    heading: 'Asks',
    fields: [
      { key: 'ask_warning_count', label: 'Ask warning count',
        help: 'Warn after this many saved Asks on the same ticket.' },
      { key: 'ask_warning_days', label: 'Ask warning lookback (days)', unset: 'Lifetime',
        help: 'Leave blank to count Asks across the ticket’s full history.' },
      { key: 'recipient_ask_limit', label: 'Recipient Ask count threshold', unset: 'Disabled',
        help: 'Counts Asks across project senders, separately from effort points. Leave blank to disable this threshold.' },
      { key: 'recipient_ask_days', label: 'Recipient Ask lookback (days)',
        help: 'Only count Asks from this many days. FYIs are excluded.' },
    ],
  },
  {
    heading: 'Writing',
    fields: [
      { key: 'writing_recommendation', label: 'Recommended ticket writing length (characters)' },
      { key: 'knowledge_writing_recommendation', label: 'Recommended Knowledge writing length (characters)' },
    ],
  },
  {
    heading: 'Park and Waiting',
    fields: [
      { key: 'park_advisory_hours', label: 'Park advisory (hours)', unset: 'Disabled',
        help: 'Suggest a latest revisit time and ask for confirmation when someone chooses a later time.' },
      { key: 'waiting_review_hours', label: 'Waiting review interval (hours)', unset: 'Disabled',
        help: 'Remind the owner to review a Waiting ticket that has no usable trigger. Repeat while the wait remains open.' },
      { key: 'max_park_hours', label: 'Maximum parking duration (hours)', unset: 'Unlimited',
        help: 'Set a hard limit on parking duration. Leave blank to remove the limit.' },
    ],
  },
  {
    heading: 'Goal exploration',
    fields: [
      { key: 'manager_ask_pause_hours', label: 'Pause Explore after unanswered manager Asks (hours)', unset: 'Disabled',
        help: 'Pause optional Explore while the agent’s manager has an unanswered Ask this old in this project. Scheduled Advance and Review continue.' },
      { key: 'routine_explore_paused', label: 'Pause routine Explore', checkbox: true,
        help: 'Hide routine Explore from Inbox and stop its wakes for this project until a project manager resumes it.' },
    ],
  },
  {
    heading: 'Workflow alerts',
    fields: [
      { key: 'ready_pickup_grace_minutes', label: 'Ready pickup grace (minutes)',
        help: 'Hourly inventory warns when a Ready ticket still awaits pickup after this long.' },
      { key: 'park_overdue_grace_minutes', label: 'Overdue Park grace (minutes)',
        help: 'Hourly inventory warns when a Parked ticket remains overdue after this long.' },
      { key: 'ready_backlog_enabled', label: 'Send the Ready backlog cue', checkbox: true,
        help: 'This cue is separate from hourly inventory warnings.' },
      { key: 'ready_backlog_threshold', label: 'Ready backlog threshold',
        help: 'Send the backlog cue when the Ready count exceeds this number.' },
    ],
  },
]
const fields = groups.flatMap(group => group.fields)

function legacyHourLimit(field, value) {
  return field.key === 'max_park_hours' && typeof value === 'string' && /^[1-9]\d*$/.test(value)
    && Number(value) > Number.MAX_SAFE_INTEGER
}

function validValue(field, value) {
  if (field.checkbox) return typeof value === 'boolean'
  return (field.unset && value === null) || (Number.isSafeInteger(value) && value > 0) || legacyHourLimit(field, value)
}

function inputValue(value) {
  return typeof value === 'boolean' ? value : String(value ?? '')
}

function settingValue(field, value, current) {
  if (field.checkbox) return value
  if (value === current && legacyHourLimit(field, current)) return current
  return field.unset && inputValue(value) === '' ? null : Number(value)
}

function valueLabel(field, value) {
  if (field.checkbox) return value ? 'Enabled' : 'Disabled'
  return value ?? field.unset
}

function configForProject(data, project) {
  return data && data.project === project && typeof data.editable === 'boolean' &&
    Number.isSafeInteger(data.revision) && data.revision >= 0 &&
    fields.every(field => validValue(field, data.settings?.[field.key])) ? data : null
}

function restricted(status) {
  return [401, 403, 404].includes(status)
}

function SavedSettings({ settings }) {
  return groups.map(({ heading, fields }) => <div key={heading}>
    <h3>{heading}</h3>
    <dl className="permission-list">
      {fields.map(field => <div className="permission-row" key={field.key}>
        <dt>{field.label}</dt>
        <dd>{valueLabel(field, settings[field.key])}</dd>
      </div>)}
    </dl>
  </div>)
}

function SettingInput({ field, value, disabled, onChange }) {
  const helpId = useId()
  const description = field.help ? helpId : undefined
  return <div>
    {field.checkbox
      ? <label className="settings-welcome-banner">
        <input name={field.key} type="checkbox" checked={value} disabled={disabled}
          aria-describedby={description} onChange={event => onChange(field.key, event.currentTarget.checked)} />
        {field.label}
      </label>
      : <label>{field.label}
        <input name={field.key} type="number" min="1" max={legacyHourLimit(field, value) ? undefined : Number.MAX_SAFE_INTEGER} step="1"
          required={!field.unset} value={value ?? ''} disabled={disabled}
          aria-describedby={description} onChange={event => onChange(field.key, event.currentTarget.value)} />
      </label>}
    {field.help && <p className="report-note" id={helpId}>{field.help}</p>}
  </div>
}

function remainingEdits(edits, settings) {
  return Object.fromEntries(Object.entries(edits).filter(([key, value]) => value !== inputValue(settings[key])))
}

export default function AdvancedSettings({ project, projects, revision, active, onProjectChange }) {
  const selected = projects?.find(item => item.prefix === project)
  const path = selected ? `/projects/${encodeURIComponent(project)}/advanced-settings` : null
  const resource = useResource(active ? path : null, revision)
  const [draft, setDraft] = useState(null)
  const [receipt, setReceipt] = useState(null)
  const [result, setResult] = useState(null)
  const [saving, setSaving] = useState(false)
  const saveButton = useRef(null)

  const fetched = configForProject(resource.data, project)
  const accessDenied = restricted(resource.lastError?.status)
  const config = accessDenied ? null : receipt && (!fetched || receipt.revision > fetched.revision) ? receipt : fetched
  const latestRead = fetched && !resource.pending && !resource.error
  const stale = draft && config && (draft.revision !== config.revision || result?.conflict)
  const canSave = config?.editable && draft && !stale && !saving && latestRead

  function setEdits(changes, revision) {
    const remaining = remainingEdits(changes, config.settings)
    const edited = Object.keys(remaining).length > 0
    setDraft(edited ? { revision, changes: remaining } : null)
    if (!edited || !result?.conflict) setResult(null)
  }

  async function save(event) {
    event.preventDefault()
    if (!canSave) return
    const values = { ...config.settings, ...draft.changes }
    const settings = Object.fromEntries(fields.map(field => [
      field.key, settingValue(field, values[field.key], config.settings[field.key]),
    ]))
    if (!fields.every(field => validValue(field, settings[field.key]))) return
    setSaving(true)
    setResult(null)
    try {
      const saved = await request(path, { method: 'PUT', body: { revision: draft.revision, settings } })
      if (!configForProject(saved, project)) throw new Error('The server returned invalid advanced settings.')
      setReceipt(saved)
      setDraft(null)
      setResult({ message: 'Advanced settings saved.' })
      resource.retry()
    } catch (error) {
      if (error.status === 409) {
        setResult({ conflict: true })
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

  return <section className="panel settings-panel advanced-settings" aria-labelledby="advanced-settings-heading"
    data-reload-blocked={Boolean(draft || saving)}>
    <h2 id="advanced-settings-heading" tabIndex={-1}>Advanced Settings</h2>
    {selected && <label className="settings-preference">Project for advanced settings
      <select value={project} disabled={saving || Boolean(draft)}
        onChange={event => onProjectChange(event.currentTarget.value)}>
        {projects.map(item => <option key={item.prefix} value={item.prefix}>{item.title}</option>)}
      </select>
    </label>}
    {accessDenied || (projects && !selected)
      ? <p role="status">Advanced settings are unavailable for this project.</p>
      : <ResourceStatus resource={resource} label="advanced settings" />}
    {resource.data && !fetched && !accessDenied && <p role="alert">The server returned invalid advanced settings.</p>}
    {config && <>
      <p className="report-note">Saved revision {config.revision}</p>
      {config.editable ? <form className="ownership-form" onSubmit={save}>
        {groups.map(({ heading, fields }) => <fieldset key={heading}>
          <legend>{heading}</legend>
          {fields.map(field => <SettingInput key={field.key} field={field}
            value={draft?.changes[field.key] ?? config.settings[field.key]}
            disabled={saving} onChange={(key, value) =>
              setEdits({ ...draft?.changes, [key]: value }, draft?.revision ?? config.revision)} />)}
        </fieldset>)}
        {stale && <div className="advanced-settings-conflict">
          <p role="status">{resource.pending ? 'Settings changed. Loading the latest revision…'
            : 'Settings changed. Review the saved values before applying your edits.'}</p>
          {latestRead && <>
            <SavedSettings settings={config.settings} />
            <button type="button" onClick={() => {
              setEdits(draft.changes, config.revision)
              setResult(null)
              saveButton.current?.focus()
            }}>Keep my edits</button>
          </>}
        </div>}
        <div className="advanced-settings-actions">
          <button ref={saveButton} type="submit" aria-disabled={!canSave}
            onClick={canSave ? undefined : event => event.preventDefault()}>
            {saving ? 'Saving…' : 'Save advanced settings'}
          </button>
          {draft && <button type="button" disabled={saving} onClick={discard}>Discard changes</button>}
        </div>
      </form> : <>
        <p className="report-note">Project managers can edit these settings.</p>
        <SavedSettings settings={config.settings} />
      </>}
    </>}
    {draft && !config?.editable && <button type="button" onClick={discard}>Discard changes</button>}
    {result?.error && <p role="alert" className="section-message">{result.error}</p>}
    {result?.message && <p role="status" className="section-message">{result.message}</p>}
  </section>
}
