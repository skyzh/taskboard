import React, { useState } from 'react'
import './fyiSuggestion.css'

export function useFyiDrafts(viewer) {
  const [drafts, setDrafts] = useState({})
  return item => {
    const key = JSON.stringify([viewer, item.task_id, item.id])
    const draft = drafts[key]
    const text = draft?.text || ''
    const enabled = Boolean(item.fyi_target && item.ticket_event && item.revision != null)
    const target = [item.fyi_target, item.revision, item.ticket_event].join(':')
    const suggesting = Boolean(text.trim())
    const stale = suggesting && draft.target !== target
    function update(value, reviewed = false) {
      setDrafts(previous => {
        const next = { ...previous }
        if (!value) delete next[key]
        else next[key] = {
          text: value, target: reviewed || !previous[key]?.text.trim() ? target : previous[key].target,
        }
        return next
      })
    }
    const body = item.revision == null ? {} : { expected_revision: item.revision }
    if (enabled) body.fyi_target = item.fyi_target
    if (suggesting) Object.assign(body, { suggestion: text.trim(), ticket_event: item.ticket_event })
    return { enabled, text, stale, update, body, suggesting,
      label: suggesting ? 'Suggest' : enabled ? 'Read' : 'Mark read' }
  }
}

export function FyiSuggestion({ draft, disabled }) {
  if (!draft.enabled) return null
  return <div className="fyi-suggestion" data-reload-blocked={draft.suggesting || undefined}>
    <label>Suggestion for the ticket owner (optional)
      <textarea rows={2} maxLength={4000} value={draft.text} disabled={disabled}
        onChange={event => draft.update(event.target.value)} />
    </label>
    {draft.stale ? <p role="alert">The FYI or ticket changed. Review the update before sending.{' '}
      <button type="button" disabled={disabled} onClick={() => draft.update(draft.text, true)}>Use updated version</button>
    </p> : draft.suggesting && <p>Suggest marks this FYI read and returns the ticket to Ready.</p>}
  </div>
}

export function FyiHistory({ text }) {
  return text && <p className="fyi-comment"><strong>Your suggestion</strong>{'\n'}{text}</p>
}
