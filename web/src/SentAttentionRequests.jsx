import React, { useEffect, useId, useState } from 'react'
import { ReportTime } from './ReportTime.jsx'
import { AttentionAnswer, AttentionReceipt } from './AttentionRequests.jsx'
import { request, useLoadedPages } from './data.js'
import { Markdown } from './Markdown.jsx'
import RequestKind from './RequestKind.jsx'
import { EvidenceLinks, LoadMore, profileName, ResourceStatus } from './shared.jsx'
import TransitionFeedback, { useTransitionRequest } from './TransitionFeedback.jsx'

function EditFyi({ item, path, onSaved, onClose }) {
  const [reason, setReason] = useState(item.reason)
  const [expectedRevision] = useState(item.revision)
  const [url, setUrl] = useState('')
  const [label, setLabel] = useState('')
  const mutation = useTransitionRequest(onSaved)
  const changed = reason.trim() !== item.reason || url.trim()

  return (
    <form className="ownership-form" data-reload-blocked onSubmit={event => {
      event.preventDefault()
      if (!changed || !reason.trim() || mutation.blocked) return
      mutation.submit(`${path}/requests/${item.id}/edit`, {
        reason: reason.trim(), expected_revision: expectedRevision,
        ...(url.trim() && { url: url.trim(), ...(label.trim() && { label: label.trim() }) }),
      })
    }}>
      <label>FYI report
        <textarea autoFocus rows={5} required value={reason} disabled={mutation.blocked}
          onChange={event => setReason(event.target.value)} />
      </label>
      <label>Additional evidence URL
        <input type="url" value={url} disabled={mutation.blocked} onChange={event => setUrl(event.target.value)} />
      </label>
      {url.trim() && <label>Evidence label
        <input value={label} disabled={mutation.blocked} onChange={event => setLabel(event.target.value)} />
      </label>}
      <div className="inbox-item-actions">
        <button type="submit" disabled={mutation.blocked || !changed || !reason.trim()}>
          {mutation.saving ? 'Saving…' : 'Save FYI'}
        </button>
        <button type="button" disabled={mutation.saving} onClick={onClose}>Close editor</button>
      </div>
      <TransitionFeedback mutation={mutation} />
    </form>
  )
}

export default function SentAttentionRequests({ ticket, revision, readOnly = false, onChanged }) {
  const heading = useId()
  const [pending, setPending] = useState(null)
  const [retired, setRetired] = useState([])
  const [receipt, setReceipt] = useState(null)
  const [error, setError] = useState('')
  const [editing, setEditing] = useState(null)
  const [updated, setUpdated] = useState(false)
  useEffect(() => {
    if (readOnly) setEditing(null)
  }, [readOnly])
  const path = `/tasks/${encodeURIComponent(ticket)}`
  const page = useLoadedPages(`${path}/sent-requests`, { include_answered: true }, revision)
  const items = (page.error ? [] : page.data?.items || []).filter(item => !retired.includes(item.id))
  const hasError = page.error && page.error.status !== 404
  const hasMore = !page.error && page.data?.next_cursor != null
  if (!items.length && !hasMore && !receipt && !error && !hasError && !updated) return null

  async function cancel(id) {
    setPending(id)
    setError('')
    setReceipt(null)
    setUpdated(false)
    try {
      const result = await request(`${path}/requests/${id}/cancel`, { method: 'POST' })
      setRetired(previous => [...previous, id])
      setReceipt(result)
      onChanged()
    } catch (failure) {
      setError(failure.message)
      if (failure.status === 409) onChanged()
    } finally {
      setPending(null)
    }
  }

  return (
    <section className="ticket-focus ticket-attention" aria-labelledby={heading}>
      <h2 id={heading}>Sent requests</h2>
      {receipt?.canceled_at && <AttentionReceipt receipt={receipt} />}
      {receipt?.status === 'handled' && <p role="status" className="section-message">
        Request {receipt.id} was already handled.
      </p>}
      {updated && <p role="status" className="section-message">FYI updated.</p>}
      {error && <p role="alert" className="section-message">{error}</p>}
      {hasError && <ResourceStatus resource={page} label="sent requests" />}
      {items.length > 0 && <ol className="event-list" role="list">
        {items.map(item => <li className="event-row attention-row" key={item.id}>
          <div>
            <p className="event-meta">
              <RequestKind kind={item.intent || 'request'} />
              <span>To {profileName(item.recipient, item.recipient_profile)}</span>
              <ReportTime at={item.raised_at} />
            </p>
            {!readOnly && editing === item.id ? <EditFyi item={item} path={path} onSaved={() => {
              setEditing(null)
              setUpdated(true)
              onChanged()
            }} onClose={() => {
              setEditing(null)
              onChanged()
            }} /> : <Markdown text={item.reason} />}
            {item.intent === 'fyi' && <EvidenceLinks links={item.links} />}
            {(item.answer || item.selected_choices?.length > 0) && <>
              <p className="event-meta">Answered <ReportTime at={item.handled_at} /></p>
              <AttentionAnswer item={item} />
            </>}
            {!readOnly && editing !== item.id && item.intent === 'fyi' && item.can_edit && item.revision != null &&
              <button type="button" disabled={pending !== null || editing !== null} onClick={() => {
                setUpdated(false)
                setEditing(item.id)
              }}>Edit FYI</button>}
          </div>
          {editing !== item.id && !item.answer && !item.selected_choices?.length && <button type="button" aria-label={`Cancel request ${item.id}`}
            aria-busy={pending === item.id || undefined} disabled={pending !== null}
            onClick={() => cancel(item.id)}>Cancel request</button>}
        </li>)}
      </ol>}
      {!page.error && <LoadMore page={page} label="sent requests" />}
    </section>
  )
}
