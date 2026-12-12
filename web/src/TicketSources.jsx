import React, { useRef, useState } from 'react'
import { request } from './data.js'
import { EvidenceLinks } from './shared.jsx'
import './ticketSources.css'

function SourceEditor({ ticket, sources, onChanged }) {
  const opener = useRef(null)
  const labelInput = useRef(null)
  const [open, setOpen] = useState(false)
  const [label, setLabel] = useState('')
  const [url, setUrl] = useState('')
  const [matchingKeys, setMatchingKeys] = useState(null)
  const [editing, setEditing] = useState(null)
  const [reason, setReason] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [receipt, setReceipt] = useState('')
  const matches = sources.filter(source => source.url && !source.unavailable && matchingKeys?.includes(source.row_key))
  const existing = matches.find(source => source.row_key === editing?.key)
  const override = matchingKeys && !editing

  const nextLabel = editing ? editing.label : label
  const canSave = !saving && nextLabel.trim() && (editing ? existing : url.trim()) && (!override || reason.trim())

  function resetWarning() {
    setMatchingKeys(null)
    setEditing(null)
    setReason('')
    setError('')
  }

  function close() {
    resetWarning()
    setLabel('')
    setUrl('')
    setOpen(false)
    opener.current?.focus()
  }

  async function submit(event) {
    event.preventDefault()
    if (!canSave) return
    setSaving(true)
    setError('')
    try {
      await request(`/tasks/${ticket}/references`, { body: {
        label: nextLabel.trim(), url: existing ? existing.url : url.trim(),
        ...(override && { duplicate_reason: reason.trim() }),
      } })
      setReceipt('Source saved.')
      close()
      onChanged()
    } catch (failure) {
      if (failure.matchingKeys) {
        setMatchingKeys(failure.matchingKeys)
        setEditing(null)
      } else {
        setError(failure.message)
      }
    } finally {
      setSaving(false)
    }
  }

  return <>
    <button type="button" ref={opener} aria-expanded={open}
      onClick={() => { setOpen(true); setReceipt(''); labelInput.current?.focus() }}>Add source</button>
    {receipt && <p role="status">{receipt}</p>}
    {open && <form className="ticket-source-form" onSubmit={submit} data-reload-blocked={saving || Boolean(label || url)}>
      <label>Label<input ref={labelInput} autoFocus required disabled={saving} key={editing?.key || 'draft'} value={nextLabel}
        onChange={event => editing ? setEditing({ ...editing, label: event.target.value }) : setLabel(event.target.value)} /></label>
      {!editing && <label>URL<input type="url" required disabled={saving} value={url}
        onChange={event => { setUrl(event.target.value); resetWarning() }} /></label>}
      {override && <>
        <p role="alert">This ticket already has a source at this address. Edit an existing label or explain why another link is needed.</p>
        {matches.map(source => <button key={source.row_key} type="button" disabled={saving}
          onClick={() => { setEditing({ key: source.row_key, label: source.label || label }); setError('') }}>
          Edit existing source {sources.indexOf(source) + 1}
        </button>)}
        <label>Reason for another source<textarea required rows={2} disabled={saving} value={reason}
          onChange={event => setReason(event.target.value)} /></label>
      </>}
      {editing && <>
        <p role="status">{existing
          ? `Update the label of source ${sources.indexOf(existing) + 1}. Its URL will stay the same.`
          : 'This source is no longer available.'}</p>
        <button type="button" disabled={saving} onClick={() => { setEditing(null); setError('') }}>Back to draft</button>
      </>}
      {error && <p role="alert">{error}</p>}
      <div>
        <button type="submit" disabled={!canSave}>
          {editing ? 'Save label' : override ? 'Add another source' : 'Save source'}
        </button>
        <button type="button" disabled={saving} onClick={close}>Cancel</button>
      </div>
    </form>}
  </>
}

export default function TicketSources({ record, onChanged }) {
  const sources = record.sources || []
  const editable = Boolean(onChanged)
  if (!sources.length && !editable) return null
  return <details open>
    <summary>Sources · {sources.length}</summary>
    <EvidenceLinks links={sources} label="Sources" ticketSources />
    {editable && <SourceEditor ticket={record.task.id} sources={sources} onChanged={onChanged} />}
  </details>
}
