import React, { useRef, useState } from 'react'
import { request } from './data.js'
import { EvidenceLinks } from './shared.jsx'
import './ticketSources.css'

function SourceEditor({ ticket, source, number, onChanged }) {
  const opener = useRef(null)
  const [label, setLabel] = useState(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [receipt, setReceipt] = useState('')
  const open = label !== null

  function close() {
    setError('')
    setLabel(null)
    opener.current?.focus()
  }

  async function submit(event) {
    event.preventDefault()
    if (saving || !label.trim()) return
    setSaving(true)
    setError('')
    try {
      await request(`/tasks/${ticket}/references`, { body: { label: label.trim(), url: source.url } })
      setReceipt('Source saved.')
      close()
      onChanged()
    } catch (failure) {
      setError(failure.message)
    } finally {
      setSaving(false)
    }
  }

  return <>
    <button type="button" className="source-label-edit" ref={opener} aria-expanded={open}
      aria-label={`Edit source ${number}`} onClick={() => {
        if (!open) { setReceipt(''); setLabel(source.label || '') }
      }}>Edit</button>
    {receipt && <p role="status">{receipt}</p>}
    {open && <form className="ticket-source-form" onSubmit={submit} data-reload-blocked="true">
      <label>Label<input autoFocus required disabled={saving} value={label}
        onChange={event => setLabel(event.target.value)} /></label>
      {error && <p role="alert">{error}</p>}
      <div>
        <button type="submit" disabled={saving || !label.trim()}>Save label</button>
        <button type="button" disabled={saving} onClick={close}>Cancel</button>
      </div>
    </form>}
  </>
}

export default function TicketSources({ record, onChanged }) {
  const sources = record.sources || []
  if (!sources.length) return null
  return <details open>
    <summary>Sources · {sources.length}</summary>
    <EvidenceLinks links={sources} label="Sources" ticketSources renderActions={source =>
      onChanged && source.row_key && !source.unavailable && /^(https?|slack):/i.test(source.url)
        ? <SourceEditor ticket={record.task.id} source={source} number={sources.indexOf(source) + 1} onChanged={onChanged} />
        : null} />
  </details>
}
