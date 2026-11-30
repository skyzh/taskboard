import React, { useId, useState } from 'react'
import { AttentionReceipt } from './AttentionRequests.jsx'
import { request, useLoadedPages } from './data.js'
import { Markdown } from './Markdown.jsx'
import RequestKind from './RequestKind.jsx'
import { LoadMore, profileName, ResourceStatus, Timestamp } from './shared.jsx'

export default function SentAttentionRequests({ ticket, revision, onChanged }) {
  const heading = useId()
  const [pending, setPending] = useState(null)
  const [retired, setRetired] = useState([])
  const [receipt, setReceipt] = useState(null)
  const [error, setError] = useState('')
  const path = `/tasks/${encodeURIComponent(ticket)}`
  const page = useLoadedPages(`${path}/sent-requests`, { include_answered: true }, revision)
  const items = (page.error ? [] : page.data?.items || []).filter(item => !retired.includes(item.id))
  const hasError = page.error && page.error.status !== 404
  const hasMore = !page.error && page.data?.next_cursor != null
  if (!items.length && !hasMore && !receipt && !error && !hasError) return null

  async function cancel(id) {
    setPending(id)
    setError('')
    setReceipt(null)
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
      {error && <p role="alert" className="section-message">{error}</p>}
      {hasError && <ResourceStatus resource={page} label="sent requests" />}
      {items.length > 0 && <ol className="event-list" role="list">
        {items.map(item => <li className="event-row attention-row" key={item.id}>
          <div>
            <p className="event-meta">
              <RequestKind kind={item.intent || 'request'} />
              <span>To {profileName(item.recipient, item.recipient_profile)}</span>
              <Timestamp at={item.raised_at} />
            </p>
            <Markdown text={item.reason} />
            {item.answer && <>
              <p className="event-meta">Answered <Timestamp at={item.handled_at} /></p>
              <Markdown text={item.answer} />
            </>}
          </div>
          {!item.answer && <button type="button" aria-label={`Cancel request ${item.id}`}
            aria-busy={pending === item.id || undefined} disabled={pending !== null}
            onClick={() => cancel(item.id)}>Cancel request</button>}
        </li>)}
      </ol>}
      {hasMore && <LoadMore page={page} label="sent requests" />}
    </section>
  )
}
