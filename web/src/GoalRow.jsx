import React, { useLayoutEffect, useRef } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { GoalDueDate } from './DriGoal.jsx'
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

function rowEvidence(goal, showAssessmentNote) {
  const review = goal.latest_review
  const assessment = goal.assessment
  const outcome = goal.lifecycle_evidence
  const firstReview = { at: goal.first_review_at }
  const updated = { at: goal.last_activity_at || goal.last_completed_at }
  if (review?.at) return [review, 'Reviewed', review.note]
  if (assessment?.at) return [assessment, 'Assessed', showAssessmentNote ? assessment.reason : null]
  if (outcome?.at && goalStates[goal.state]) return [outcome, goalStates[goal.state]]
  if (firstReview.at && (goal.health_status === 'pending_done' || !updated.at)) {
    return [firstReview, 'First Review due']
  }
  return [updated, 'Updated']
}

function GoalRowEvidence({ evidence, label, note, pendingDone, reviewed, fallbackHref }) {
  if (!evidence.at && !pendingDone) return null
  const explanation = note || (pendingDone ? pendingDoneExplanation : null)
  return <p className="goal-row-evidence" data-reviewed={reviewed || undefined}>
    <GoalEvidenceDate evidence={evidence} label={label} fallbackHref={fallbackHref} />
    {explanation && <>{' '}
      <span className="goal-row-evidence-note"><MarkdownInline text={explanation} links={false} /></span>
    </>}
  </p>
}

function shortenTitle(title, length) {
  const text = document.createTreeWalker(title, NodeFilter.SHOW_TEXT)
  for (let node = text.nextNode(); node; node = text.nextNode()) {
    if (length <= node.length) {
      const hiddenTail = document.createRange()
      hiddenTail.setStart(node, length)
      hiddenTail.setEnd(title, title.childNodes.length)
      hiddenTail.deleteContents()
      break
    }
    length -= node.length
  }
  title.append('…')
}

function observePriorityTitle(heading) {
  const preview = heading.querySelector('.goal-row-title-preview')
  let previousSize

  function fitTitle() {
    const style = getComputedStyle(heading)
    const width = heading.getBoundingClientRect().width
    const lineHeight = parseFloat(style.lineHeight)
    const maximumHeight = lineHeight * Number(style.getPropertyValue('--goal-title-lines'))
    const size = `${width}/${lineHeight}/${maximumHeight}`
    if (size === previousSize || !width) return
    previousSize = size

    // Keep the real link and its full text in place. Fit a copy using the same
    // markup and inline typography so the pill can follow the actual last line.
    const sample = heading.cloneNode(true)
    sample.classList.add('goal-row-heading-measure')
    sample.removeAttribute('data-shortened')
    sample.querySelector('.goal-row-title-preview').remove()
    sample.inert = true
    sample.style.inlineSize = `${width}px`
    heading.after(sample)
    try {
      const fullTitle = sample.querySelector('.goal-row-title-full')
      const priority = sample.querySelector('.priority-cue')
      function pillFollowsTitle(title) {
        const lastLine = Array.from(title.getClientRects()).at(-1)
        return lastLine && lastLine.bottom > priority.getBoundingClientRect().top
      }
      const fitsHeight = () => sample.getBoundingClientRect().height <= maximumHeight + 1
      if (fitsHeight() && pillFollowsTitle(fullTitle)) {
        heading.removeAttribute('data-shortened')
        preview.replaceChildren()
        return
      }
      const text = fullTitle.textContent
      const segmenter = new Intl.Segmenter(undefined, { granularity: 'grapheme' })
      const offsets = Array.from(segmenter.segment(text), ({ index }) => index)
      function measurePrefix(index, check) {
        const candidate = fullTitle.cloneNode(true)
        shortenTitle(candidate, text.slice(0, offsets[index]).trimEnd().length)
        fullTitle.replaceWith(candidate)
        const accepted = check(candidate)
        candidate.replaceWith(fullTitle)
        return accepted ? candidate : null
      }
      let end = offsets.length - 1
      for (let start = 0; start <= end;) {
        const middle = Math.floor((start + end) / 2)
        if (measurePrefix(middle, fitsHeight)) start = middle + 1
        else end = middle - 1
      }
      let fitted = null
      while (end >= 0 && !fitted) {
        fitted = measurePrefix(end, pillFollowsTitle)
        end -= 1
      }
      heading.toggleAttribute('data-shortened', fitted !== null)
      preview.replaceChildren(...(fitted?.childNodes ?? []))
    } finally {
      sample.remove()
    }
  }

  fitTitle()
  const observer = new ResizeObserver(fitTitle)
  observer.observe(heading)
  return () => observer.disconnect()
}

export default function GoalRow({ goal, href, projectName, showCreated, showState, showAssessmentNote, summary = false,
  heading: Heading = 'h2', headingId, onOpen, children }) {
  const heading = useRef(null)
  const titleText = goal.title || goal.summary
  const hasPriority = goal.priority === 'high' || goal.priority === 'low'
  const ticket = goal.ticket || goal.key || goal.legacy_ticket
  useLayoutEffect(() => {
    if (hasPriority) return observePriorityTitle(heading.current)
    heading.current.removeAttribute('data-shortened')
  }, [hasPriority, titleText, ticket, goal.priority, summary])

  const title = <MarkdownInline text={titleText} links={false} />
  const titleContent = hasPriority ? <>
    <span className="goal-row-title-full">{title}</span>
    <span className="goal-row-title-preview" aria-hidden="true" />
  </> : title
  const state = goalStates[goal.state] ? goal.state : goal.health_status
  const statusLabel = goalStates[state] || goalHealthLabels[state] || (goal.deadline_missed ? 'Deadline missed' : null)
  const legacyIdle = goal.advance_mode === undefined && goal.state === 'open' && goal.idle_advance?.enabled
  const advanceMode = legacyIdle ? 'idle' : goal.advance_mode
  const mode = advanceMode === 'idle' && ticket ? 'Keep exploring' : advanceModes[advanceMode]
  const profile = goal.owner_profile || goal.profile
  const [evidence, label, note] = rowEvidence(goal, showAssessmentNote)
  const evidenceHref = label === 'Updated' ? href : undefined
  const separateAssessment = goal.latest_review?.at && goal.assessment?.source === 'on_demand'
    && goal.assessment.event_id !== goal.latest_review.event_id
  return <li className="goal-summary-row">
    <Heading ref={heading} id={headingId} tabIndex={headingId ? -1 : undefined} className="goal-row-heading">
      <span className="goal-row-heading-text">
        {ticket && <><BoardLink className="goal-row-ticket ticket-id" href={taskHref(ticket)}
          aria-label={`Open goal ticket ${ticket}`}>{ticket}</BoardLink>{' '}</>}
        {href ? <BoardLink className="goal-row-title" href={href} onClick={onOpen}>{titleContent}</BoardLink> : titleContent}
      </span>
      <PriorityCue priority={goal.priority} />
    </Heading>
    <div className="goal-list-meta goal-row-meta">
      {statusLabel && <strong data-status={state}>{statusLabel}</strong>}
      {showState && goal.state === 'open' && <strong>Open</strong>}
      {!summary && goal.owner && <InlineProfile name={profileName(goal.owner, profile)} kind={profile?.kind} avatarUrl={profile?.avatar_url} />}
      {goal.deadline ? <span>{summary ? <GoalDueDate deadline={goal.deadline} />
        : <>Deadline <time dateTime={goal.deadline}>{goal.deadline}</time> Pacific</>}</span>
        : <span>Standing goal</span>}
      {mode && <span>{mode}</span>}
      {projectName && <span>{projectName}</span>}
      {showCreated && goal.created_at && <span>Created <ReportTime at={goal.created_at} /></span>}
      {summary && <GoalEvidenceDate evidence={evidence} label={label} fallbackHref={evidenceHref} />}
      {!summary && separateAssessment && <GoalEvidenceDate evidence={goal.assessment} label="Assessed" />}
    </div>
    {!summary && <GoalRowEvidence evidence={evidence} label={label} note={note}
      pendingDone={goal.health_status === 'pending_done'} reviewed={Boolean(goal.latest_review?.at)} fallbackHref={evidenceHref} />}
    {children}
  </li>
}
