import React, { useState } from 'react'
import { request } from './data.js'

const mechanismLabels = {
  raft_app: 'Raft app',
  off: 'Off',
}

export function DeliveryEnrollment({ agent, unavailable, onChanged }) {
  const [draft, setDraft] = useState(null)
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState(null)
  const editable = agent.can_edit === true
  const choice = draft && draft.revision === agent.revision ? draft.mechanism : agent.mechanism
  const disabled = saving || unavailable
  const canSave = editable && !disabled && Object.hasOwn(mechanismLabels, choice) && choice !== agent.mechanism

  async function save(event) {
    event.preventDefault()
    if (!canSave) return
    setSaving(true)
    setNotice(null)
    try {
      const saved = await request(`/agent-delivery/${encodeURIComponent(agent.agent_id)}`, {
        method: 'PUT',
        body: { mechanism: choice, revision: agent.revision },
      })
      setDraft(null)
      setNotice({ message: `Saved ${mechanismLabels[saved.mechanism]} as the delivery choice.` })
    } catch (error) {
      setNotice({ error: true, message: error.message })
    } finally {
      onChanged()
      setSaving(false)
    }
  }

  return <>
    {editable ? <form className="ownership-form" onSubmit={save}>
      <label>
        Saved delivery choice
        <select aria-label={`Delivery mechanism for ${agent.name}`} disabled={disabled}
          value={Object.hasOwn(mechanismLabels, choice) ? choice : ''}
          onChange={event => {
            setDraft({ mechanism: event.target.value, revision: agent.revision })
            setNotice(null)
          }}>
          {!Object.hasOwn(mechanismLabels, choice) && <option value="" disabled>Unknown</option>}
          {Object.entries(mechanismLabels).map(([value, label]) => <option value={value} key={value}>{label}</option>)}
        </select>
      </label>
      <button type="submit" disabled={!canSave}>{saving ? 'Saving…' : 'Save mechanism'}</button>
    </form> : <p className="event-meta">
      <strong>Saved delivery choice</strong> <span>{mechanismLabels[agent.mechanism] || 'Unknown'}</span>
    </p>}
    {notice && <p role={notice.error ? 'alert' : 'status'}>{notice.message}</p>}
  </>
}
