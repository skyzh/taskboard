import React from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { projectHref } from './projectScope.js'
import { eventHref } from './shared.jsx'

export default function InboxWorkDetails({ item, project, fallback, children }) {
  const event = item.kind === 'ready' && item.feedback_event
  const reason = event && item.feedback_previous_park_reason
  return (
    <>
      <p className="event-meta">
        {event
          ? <BoardLink href={projectHref(eventHref(event), project)}>Feedback received</BoardLink>
          : fallback}
        {children}
      </p>
      {reason && <p className="feedback-park-reason">Previously Parked · {reason}</p>}
    </>
  )
}
