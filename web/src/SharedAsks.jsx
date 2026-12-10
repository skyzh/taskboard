import React from 'react'
import { useLoadedPages } from './data.js'
import { projectFilters } from './projectScope.js'
import { LoadMore, ResourceStatus, TaskLink } from './shared.jsx'
import { ReportTime } from './ReportTime.jsx'
import RequestKind from './RequestKind.jsx'
import { RequestParticipant } from './RequestMetadata.jsx'

const labels = { open: 'Open', answered: 'Answered', closed: 'Closed' }

export default function SharedAsks({ project, revision }) {
  const page = useLoadedPages('/notifications/asks', projectFilters(project), revision)
  const items = page.data?.items
  return (
    <section className="shared-asks" aria-label="Shared asks">
      <p className="section-message">Read-only questions and decisions from tickets you can access.</p>
      <ResourceStatus resource={page} label="asks" />
      {items?.length === 0 && !page.error && <p className="section-message">No asks in this view.</p>}
      {items?.length > 0 && (
        <ul className="event-list" aria-label="Asks" role="list">
          {items.map(item => (
            <li className="event-row" key={`${item.kind}:${item.id}`}>
              <p className="event-ticket"><TaskLink reference={item.ticket} title={item.ticket_title} /></p>
              <p className="shared-ask-question">{item.question}</p>
              <p className="event-meta">
                <RequestKind kind={item.kind} />
                <span>{labels[item.state]}</span>
                {item.sender && <span>From <RequestParticipant identity={item.sender} profile={item.sender_profile} /></span>}
                {item.recipient && <span>To <RequestParticipant identity={item.recipient} profile={item.recipient_profile} /></span>}
                <ReportTime at={item.at} linked />
              </p>
            </li>
          ))}
        </ul>
      )}
      <LoadMore page={page} label="asks" />
    </section>
  )
}
