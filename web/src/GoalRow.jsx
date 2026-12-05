import React from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { MarkdownInline } from './Markdown.jsx'
import PriorityCue from './PriorityCue.jsx'
import { ReportTime } from './ReportTime.jsx'
import { eventHref, goalHealthLabels, InlineProfile, pendingDoneExplanation, profileName, taskHref } from './shared.jsx'
import { markdownHref } from './sourceLinks.js'
import { useTimeZone } from './timeZone.js'

const goalStates = { completed: 'Completed', stopped: 'Stopped' }
const advanceModes = {
  idle: 'Advance when idle', with_review: 'Advance with Review', daily: 'Advance daily', interval: 'Advance at an interval',
}

export function GoalEvidenceDate({ evidence, label, detail = false, fallbackHref }) {
  const { formatDate, formatTimestamp } = useTimeZone()
  if (!evidence?.at) return null
  const href = markdownHref(evidence.url) || (evidence.event_id != null ? eventHref(evidence.event_id) : fallbackHref)
  const text = <>{label} <time dateTime={evidence.at} title={formatTimestamp(evidence.at)}>
    {detail ? formatTimestamp(evidence.at) : formatDate(evidence.at)}
  </time></>
  return href ? <BoardLink className="goal-evidence-date" href={href}>{text}</BoardLink>
    : <span className="goal-evidence-date">{text}</span>
}

function rowEvidence(goal) {
  const review = goal.latest_review
  const assessment = goal.assessment
  const outcome = goal.lifecycle_evidence
  const firstReview = { at: goal.first_review_at }
  const updated = { at: goal.last_activity_at || goal.last_completed_at }
  if (review?.at) return [review, 'Reviewed', review.note]
  if (assessment?.at) return [assessment, 'Assessed', assessment.reason]
  if (outcome?.at && goalStates[goal.state]) return [outcome, goalStates[goal.state]]
  if (firstReview.at && (goal.health_status === 'pending_done' || !updated.at)) {
    return [firstReview, 'First Review due']
  }
  return [updated, 'Updated']
}

function GoalRowEvidence({ evidence, label, note, pendingDone, reviewed, fallbackHref }) {
  if (!evidence.at && !pendingDone) return null
  const Evidence = reviewed ? 'p' : 'div'
  return <Evidence className="goal-row-evidence" data-reviewed={reviewed || undefined}>
    <GoalEvidenceDate evidence={evidence} label={label} fallbackHref={fallbackHref} />{' '}
    {note ? <span className="goal-row-evidence-note"><MarkdownInline text={note} links={false} /></span>
      : pendingDone && <span className="goal-row-evidence-note">{pendingDoneExplanation}</span>}
  </Evidence>
}

export default function GoalRow({ goal, href, projectName, showCreated, summary = false, heading: Heading = 'h2' }) {
  const title = <MarkdownInline text={goal.title || goal.summary} links={false} />
  const ticket = goal.ticket || goal.key || goal.legacy_ticket
  const state = goalStates[goal.state] ? goal.state : goal.health_status
  const statusLabel = goalStates[state] || goalHealthLabels[state] || (goal.deadline_missed ? 'Deadline missed' : null)
  const mode = goal.advance_mode === 'idle' && ticket ? 'Keep exploring' : advanceModes[goal.advance_mode]
  const profile = goal.owner_profile || goal.profile
  const [evidence, label, note] = rowEvidence(goal)
  const evidenceHref = label === 'Updated' ? href : undefined
  return <li className="goal-summary-row">
    <Heading className="goal-row-heading">
      <span className={summary ? 'goal-row-heading-text report-outcome-title' : 'goal-row-heading-text'}>
        {ticket && <><BoardLink className="goal-row-ticket ticket-id" href={taskHref(ticket)}
          aria-label={`Open goal ticket ${ticket}`}>{ticket}</BoardLink>{' '}</>}
        {href ? <BoardLink className="goal-row-title" href={href}>{title}</BoardLink> : title}
      </span>
      <PriorityCue priority={goal.priority} />
    </Heading>
    <div className="goal-list-meta goal-row-meta">
      {statusLabel && <strong data-status={state}>{statusLabel}</strong>}
      {!summary && goal.owner && <InlineProfile name={profileName(goal.owner, profile)} avatarUrl={profile?.avatar_url} />}
      {goal.deadline ? <span>Deadline <time dateTime={goal.deadline}>{goal.deadline}</time></span>
        : <span>Standing goal</span>}
      {mode && <span>{mode}</span>}
      {projectName && <span>{projectName}</span>}
      {showCreated && goal.created_at && <span>Created <ReportTime at={goal.created_at} /></span>}
      {summary && <GoalEvidenceDate evidence={evidence} label={label} fallbackHref={evidenceHref} />}
    </div>
    {!summary && <GoalRowEvidence evidence={evidence} label={label} note={note}
      pendingDone={goal.health_status === 'pending_done'} reviewed={Boolean(goal.latest_review?.at)} fallbackHref={evidenceHref} />}
  </li>
}
