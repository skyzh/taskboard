import React from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { eventHref, goalHealthLabels } from './shared.jsx'
import { useTimeZone } from './timeZone.js'

export default function ReportGoalHealth({ status, assessment, showReview = true }) {
  const { formatDate } = useTimeZone()
  const label = Object.hasOwn(goalHealthLabels, status) ? goalHealthLabels[status] : null
  const reviewed = showReview && assessment?.at && assessment.event_id
  if (!label && !reviewed) return null
  return <div className="report-goal-health">
    {label && <strong data-status={status}>{label}</strong>}
    {reviewed ? <BoardLink href={eventHref(assessment.event_id)}>
      Reviewed <time dateTime={assessment.at}>{formatDate(assessment.at)}</time>
    </BoardLink> : null}
    {status === 'overdue' && !assessment && <span>No Review assessment</span>}
  </div>
}
