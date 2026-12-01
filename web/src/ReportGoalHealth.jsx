import React from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { eventHref, goalHealthLabels } from './shared.jsx'
import { useTimeZone } from './timeZone.js'

export default function ReportGoalHealth({ status, assessment, review = assessment, showReview = true, label }) {
  const { formatDate } = useTimeZone()
  const statusLabel = Object.hasOwn(goalHealthLabels, status) ? goalHealthLabels[status] : null
  const assessed = assessment?.source === 'on_demand' && assessment?.at
    ? <>Assessed <time dateTime={assessment.at}>{formatDate(assessment.at)}</time></>
    : null
  const reviewed = showReview && review?.source !== 'on_demand' && review?.at
    ? <>Reviewed <time dateTime={review.at}>{formatDate(review.at)}</time></>
    : null
  if (!statusLabel && !reviewed && !assessed) return null
  return <div className="report-goal-health">
    {label && <span>{label}</span>}
    {statusLabel && <strong data-status={status}>{statusLabel}</strong>}
    {assessed && <BoardLink href={eventHref(assessment.event_id)}>{assessed}</BoardLink>}
    {reviewed && (review.event_id != null
      ? <BoardLink href={eventHref(review.event_id)}>{reviewed}</BoardLink>
      : <span>{reviewed}</span>)}
    {status === 'overdue' && !assessment && <span>No Review assessment</span>}
  </div>
}
