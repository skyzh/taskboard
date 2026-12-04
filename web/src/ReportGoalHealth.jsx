import React from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { eventHref, goalHealthLabels, pendingDoneExplanation } from './shared.jsx'
import { useTimeZone } from './timeZone.js'

export default function ReportGoalHealth({ status, assessment, review = assessment, showAssessment = true,
  showPreviousAssessment = false, showReview = true, showReviewTime = false, label, children }) {
  const { formatDate, formatTimestamp } = useTimeZone()
  const statusLabel = Object.hasOwn(goalHealthLabels, status) ? goalHealthLabels[status] : null
  const separateAssessment = assessment?.source === 'on_demand'
    || (showPreviousAssessment && assessment?.event_id !== review?.event_id)
  const assessed = showAssessment && separateAssessment && assessment?.at
    ? <>Assessed <time dateTime={assessment.at}>{formatDate(assessment.at)}</time></>
    : null
  const reviewText = showReview && review?.source !== 'on_demand' && review?.at
    ? <>Reviewed <time dateTime={review.at} title={showReviewTime ? formatTimestamp(review.at) : undefined}>{formatDate(review.at)}</time></>
    : null
  const reviewed = reviewText && (review.event_id != null
    ? <BoardLink href={eventHref(review.event_id)}>{reviewText}</BoardLink>
    : <span>{reviewText}</span>)
  if (!statusLabel && !children && !reviewed && !assessed) return null
  return <div className="report-goal-health">
    {label && <span>{label}</span>}
    {statusLabel && <strong data-status={status}>{statusLabel}</strong>}
    {children}
    {assessed && <BoardLink href={eventHref(assessment.event_id)}>{assessed}</BoardLink>}
    {reviewed}
    {status === 'pending_done' && <span>{pendingDoneExplanation}</span>}
    {status === 'overdue' && !assessment && <span>No review assessment</span>}
  </div>
}
