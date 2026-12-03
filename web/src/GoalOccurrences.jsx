import React, { useEffect, useId, useRef, useState } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { Markdown } from './Markdown.jsx'
import { ReportTime } from './ReportTime.jsx'
import { eventHref, taskHref, Timestamp } from './shared.jsx'
import TransitionFeedback, { useTransitionRequest } from './TransitionFeedback.jsx'

function occurrenceLabel(kind) {
  return kind === 'review' ? 'Scheduled Review' : 'Explore'
}

const assessmentFields = [
  ['status', 'Goal status'],
  ['reason', 'Reason'],
  ['next_action', 'Next action'],
]

function GoalOccurrenceForm({ occurrence, onCompleted }) {
  const [note, setNote] = useState('')
  const [url, setUrl] = useState('')
  const [assessment, setAssessment] = useState({ status: '', reason: '', next_action: '' })
  const [confirming, setConfirming] = useState(false)
  const confirmationId = useId()
  const cancelButton = useRef(null)
  const submitting = useRef(false)
  const review = occurrence.kind === 'review'
  const label = occurrenceLabel(occurrence.kind)
  const prompt = occurrence.goal_explore_prompt ?? occurrence.goal_review_prompt
  const mutation = useTransitionRequest(receipt => onCompleted(receipt, occurrence))
  const missingFields = assessmentFields.filter(([name]) => !assessment[name].trim())
  const hasAssessmentDraft = missingFields.length < assessmentFields.length

  useEffect(() => {
    if (confirming) cancelButton.current?.focus()
  }, [confirming])

  function changeAssessment(event) {
    const { name, value } = event.target
    setAssessment(previous => ({ ...previous, [name]: value }))
    setConfirming(false)
  }

  async function complete(withoutAssessment = false) {
    if (submitting.current || mutation.blocked || !note.trim()) return
    submitting.current = true
    setConfirming(false)
    try {
      await mutation.submit(`/tasks/${encodeURIComponent(occurrence.ticket)}/goal-occurrences/complete`, {
        occurrence_key: occurrence.key, note: note.trim(), ...(url.trim() && { url: url.trim() }),
        ...(review && (withoutAssessment ? { force_without_assessment: true } : { assessment: {
          status: assessment.status, reason: assessment.reason.trim(), next_action: assessment.next_action.trim(),
        } })),
      })
    } finally {
      submitting.current = false
    }
  }

  function recordOutcome(event) {
    event.preventDefault()
    if (mutation.blocked || !note.trim()) return
    if (review && missingFields.length) {
      setConfirming(true)
      if (confirming) cancelButton.current?.focus()
    } else complete()
  }

  function cancelConfirmation(event) {
    setConfirming(false)
    event.currentTarget.form.elements.namedItem(missingFields[0][0])?.focus()
  }

  return (
    <details>
      <summary>{label}</summary>
      {occurrence.due_at && <p className="event-meta">Due <ReportTime at={occurrence.due_at} /></p>}
      {occurrence.watcher_pause && <p className="event-meta">
        Automatic goal notices paused until <Timestamp at={occurrence.watcher_pause.until} /> · {occurrence.watcher_pause.reason}
      </p>}
      {prompt?.prompt && <Markdown text={prompt.prompt} />}
      <form className="profile-form" onSubmit={recordOutcome}
        data-reload-blocked={Boolean(note || url || hasAssessmentDraft || confirming || mutation.saving)}>
        <label>{review ? 'Review outcome' : 'Outcome and next action'}
          <textarea rows={3} value={note} onChange={event => setNote(event.target.value)}
            disabled={mutation.saving} required />
        </label>
        <label>Evidence link (optional)
          <input name="evidence_url" type="url" value={url} onChange={event => setUrl(event.target.value)}
            disabled={mutation.saving} />
        </label>
        {review && <>
          <label>Goal status
            <select name="status" value={assessment.status} onChange={changeAssessment} disabled={mutation.saving}>
              <option value="">Choose a status</option>
              <option value="on_track">On track</option>
              <option value="at_risk">At risk</option>
            </select>
          </label>
          <label>Reason
            <textarea name="reason" rows={2} value={assessment.reason} onChange={changeAssessment}
              disabled={mutation.saving} />
          </label>
          <label>Next action
            <textarea name="next_action" rows={2} value={assessment.next_action} onChange={changeAssessment}
              disabled={mutation.saving} />
          </label>
        </>}
        <button type="submit" disabled={mutation.blocked || !note.trim()}>
          {mutation.saving ? 'Recording…' : `Record ${label}`}
        </button>
        {review && <div hidden={!confirming} className="goal-review-confirmation">
          <section id={confirmationId}>
            <p>Review assessment is incomplete. Fill in the missing fields or confirm the outcome without an assessment.</p>
            <ul aria-label="Missing assessment fields">
              {missingFields.map(([name, fieldLabel]) => <li key={name}>{fieldLabel}</li>)}
            </ul>
          </section>
          <div>
            <button type="button" aria-describedby={confirmationId} disabled={mutation.blocked || !note.trim()}
              onClick={event => {
                if (confirming && event.currentTarget.form.elements.evidence_url.reportValidity()) complete(true)
              }}>Confirm completion without assessment</button>
            <button ref={cancelButton} type="button" aria-describedby={confirmationId} onClick={cancelConfirmation}>
              Cancel
            </button>
          </div>
        </div>}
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
