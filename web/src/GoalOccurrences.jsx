import React, { useId, useRef, useState } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { Markdown } from './Markdown.jsx'
import { ReportTime } from './ReportTime.jsx'
import { eventHref, taskHref, Timestamp } from './shared.jsx'
import TransitionFeedback, { useTransitionRequest } from './TransitionFeedback.jsx'

function occurrenceLabel(kind) {
  return kind === 'review' ? 'Scheduled Review' : 'Explore'
}

function GoalOccurrenceForm({ occurrence, onCompleted }) {
  const [note, setNote] = useState('')
  const [url, setUrl] = useState('')
  const [assessment, setAssessment] = useState({ status: '', reason: '', next_action: '' })
  const [confirming, setConfirming] = useState(false)
  const confirmationId = useId()
  const bypassButton = useRef(null)
  const review = occurrence.kind === 'review'
  const label = occurrenceLabel(occurrence.kind)
  const prompt = occurrence.goal_explore_prompt ?? occurrence.goal_review_prompt
  const mutation = useTransitionRequest(receipt => onCompleted(receipt, occurrence))
  const hasAssessment = review && Boolean(assessment.status)
  const assessmentComplete = hasAssessment && Boolean(assessment.reason.trim() && assessment.next_action.trim())

  function changeAssessment(event) {
    const { name, value } = event.target
    setAssessment(previous => ({ ...previous, [name]: value }))
    setConfirming(false)
  }

  function complete(withoutAssessment = false) {
    if (mutation.blocked || !note.trim() || (review && !withoutAssessment && !assessmentComplete)) return
    mutation.submit(`/tasks/${encodeURIComponent(occurrence.ticket)}/goal-occurrences/complete`, {
      occurrence_key: occurrence.key, note: note.trim(), ...(url.trim() && { url: url.trim() }),
      ...(review && (withoutAssessment ? { force_without_assessment: true } : { assessment: {
        status: assessment.status, reason: assessment.reason.trim(), next_action: assessment.next_action.trim(),
      } })),
    })
  }

  function cancelConfirmation() {
    setConfirming(false)
    bypassButton.current?.focus()
  }

  return (
    <details>
      <summary>{label}</summary>
      {occurrence.due_at && <p className="event-meta">Due <ReportTime at={occurrence.due_at} /></p>}
      {occurrence.watcher_pause && <p className="event-meta">
        Automatic goal notices paused until <Timestamp at={occurrence.watcher_pause.until} /> · {occurrence.watcher_pause.reason}
      </p>}
      {prompt?.prompt && <Markdown text={prompt.prompt} />}
      <form className="profile-form" onSubmit={event => { event.preventDefault(); complete() }}
        data-reload-blocked={Boolean(note || url || hasAssessment || confirming || mutation.saving)}>
        <label>{review ? 'Review outcome' : 'Outcome and next action'}
          <textarea rows={3} value={note} onChange={event => setNote(event.target.value)}
            disabled={mutation.saving} required />
        </label>
        <label>Evidence link (optional)
          <input name="evidence_url" type="url" value={url} onChange={event => setUrl(event.target.value)}
            disabled={mutation.saving} />
        </label>
        {review && <label>Goal status
          <select name="status" value={assessment.status} onChange={changeAssessment}
            disabled={mutation.saving} required>
            <option value="">Choose a status</option>
            <option value="on_track">On track</option>
            <option value="at_risk">At risk</option>
          </select>
        </label>}
        {hasAssessment && <>
          <label>Reason
            <textarea name="reason" rows={2} value={assessment.reason} onChange={changeAssessment}
              required disabled={mutation.saving} />
          </label>
          <label>Next action
            <textarea name="next_action" rows={2} value={assessment.next_action} onChange={changeAssessment}
              required disabled={mutation.saving} />
          </label>
        </>}
        <button type="submit" disabled={mutation.blocked || !note.trim() || (review && !assessmentComplete)}>
          {mutation.saving ? 'Recording…' : `Record ${label}`}
        </button>
        {review && <>
          <button ref={bypassButton} type="button" aria-expanded={confirming} aria-controls={confirmationId}
            disabled={mutation.blocked} onClick={() => setConfirming(!confirming)}>
            Complete without assessment
          </button>
          <div id={confirmationId} hidden={!confirming} className="goal-review-confirmation">
            <p className="section-message">This records your Review outcome and leaves the goal assessment unchanged.</p>
            <div>
              <button type="button" disabled={mutation.blocked || !note.trim()} onClick={event => {
                if (confirming && event.currentTarget.form.elements.evidence_url.reportValidity()) complete(true)
              }}>Confirm completion without assessment</button>
              <button type="button" disabled={mutation.saving} onClick={cancelConfirmation}>Cancel</button>
            </div>
          </div>
        </>}
        <TransitionFeedback mutation={mutation} />
      </form>
    </details>
  )
}

export default function GoalOccurrences({ items = [], onChanged, showTicket = false }) {
  const [completed, setCompleted] = useState({})
  const available = items.filter(occurrence => !Object.hasOwn(completed, occurrence.key))
  const receipts = Object.values(completed)
  if (!available.length && !receipts.length) return null

  function record(receipt, occurrence) {
    setCompleted(previous => ({ ...previous, [occurrence.key]: { ...occurrence, eventId: receipt.event_id } }))
    onChanged()
  }

  return (
    <section aria-label="Goal work">
      <h3>Goal work</h3>
      <ul className="event-list">
        {available.map(item => (
          <li className="event-row" key={item.key}>
            {showTicket && <BoardLink href={taskHref(item.ticket)}>{item.ticket}</BoardLink>}
            <GoalOccurrenceForm occurrence={item} onCompleted={record} />
          </li>
        ))}
        {receipts.map(item => (
          <li className="event-row" key={item.key} role="status">
            {showTicket && <BoardLink href={taskHref(item.ticket)}>{item.ticket}</BoardLink>}
            <BoardLink href={eventHref(item.eventId)}>{occurrenceLabel(item.kind)} recorded</BoardLink>
          </li>
        ))}
      </ul>
    </section>
  )
}
