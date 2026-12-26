import { AskCapacity, AskMetadata } from './AskCapacity.jsx'
import OriginalQuestion from './OriginalQuestion.jsx'
import React, { useId } from 'react'
import { ReportTime } from './ReportTime.jsx'
import { AttentionAnswer } from './AttentionRequests.jsx'
import { BoardLink } from './BoardNavigation.jsx'
import { useLoadedPages } from './data.js'
import { Markdown } from './Markdown.jsx'
import RequestKind from './RequestKind.jsx'
import { eventHref, EvidenceLinks, LoadMore, profileName, ResourceStatus } from './shared.jsx'

export default function SentAttentionRequests({ ticket, revision }) {
  const heading = useId()
  const path = `/tasks/${encodeURIComponent(ticket)}/sent-requests`
  const page = useLoadedPages(path, { include_answered: true }, revision)
  const items = page.error ? [] : page.data?.items || []
  const hasError = page.error && page.error.status !== 404
  const hasMore = !page.error && page.data?.next_cursor != null
  if (!items.length && !hasMore && !hasError) return null

  return (
    <section className="ticket-focus ticket-attention" aria-labelledby={heading}>
      <h2 id={heading}>Sent requests</h2>
      {hasError && <ResourceStatus resource={page} label="sent requests" />}
      {items.length > 0 && <ol className="event-list" role="list">
        {items.map(item => <li className="event-row attention-row" key={`${item.intent}:${item.id}`}>
          <div>
            <p className="event-meta">
              <RequestKind kind={item.intent || 'request'} />
              <span>To {profileName(item.recipient, item.recipient_profile)}</span>
              {item.intent === 'ask' && <AskMetadata row={item} capacity={item.capacity} />}
              <ReportTime at={item.raised_at} />
            </p>
            {item.intent === 'ask' && !item.handled_at && !item.canceled_at &&
              <AskCapacity capacity={item.capacity} sender />}
            {item.answer || item.selected_choices?.length
              ? <OriginalQuestion question={item} />
              : <Markdown text={item.reason} />}
            {item.intent === 'fyi' && <EvidenceLinks links={item.links} />}
            {(item.answer || item.selected_choices?.length > 0) && <>
              <p className="event-meta">
                Answered <ReportTime at={item.handled_at} />
                {item.answer_event_id && <BoardLink href={eventHref(item.answer_event_id)}>View answer event</BoardLink>}
                {item.acknowledged_at && <>Acknowledged <ReportTime at={item.acknowledged_at} /></>}
              </p>
              <AttentionAnswer item={item} />
              {item.answer_details && <Markdown text={item.answer_details} />}
            </>}
          </div>
        </li>)}
      </ol>}
      {!page.error && <LoadMore page={page} label="sent requests" />}
    </section>
  )
}
