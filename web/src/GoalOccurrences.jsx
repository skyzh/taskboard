import React, { useState } from 'react'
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
  const label = occurrenceLabel(occurrence.kind)
  const prompt = occurrence.goal_explore_prompt ?? occurrence.goal_review_prompt
  const mutation = useTransitionRequest(receipt => onCompleted(receipt, occurrence))
  const hasAssessment = occurrence.kind === 'review' && Boolean(assessment.status)
  const assessmentComplete = !hasAssessment || Boolean(assessment.reason.trim() && assessment.next_action.trim())

  function changeAssessment(event) {
    const { name, value } = event.target
    setAssessment(previous => ({ ...previous, [name]: value }))
  }

  function submit(event) {
    event.preventDefault()
    if (!note.trim() || !assessmentComplete) return
    mutation.submit(`/tasks/${encodeURIComponent(occurrence.ticket)}/goal-occurrences/complete`, {
      occurrence_key: occurrence.key, note: note.trim(), ...(url.trim() && { url: url.trim() }),
      ...(hasAssessment && { assessment: {
        status: assessment.status, reason: assessment.reason.trim(), next_action: assessment.next_action.trim(),
      } }),
    })
  }

  return (
    <details>
      <summary>{label}</summary>
      {occurrence.due_at && <p className="event-meta">Due <ReportTime at={occurrence.due_at} /></p>}
      {occurrence.watcher_pause && <p className="event-meta">
        Automatic goal notices paused until <Timestamp at={occurrence.watcher_pause.until} /> · {occurrence.watcher_pause.reason}
      </p>}
      {prompt?.prompt && <Markdown text={prompt.prompt} />}
      <form className="profile-form" onSubmit={submit} data-reload-blocked={Boolean(note || url || hasAssessment || mutation.saving)}>
        <label>{hasAssessment ? 'Review outcome' : 'Outcome and next action'}
          <textarea rows={3} value={note} onChange={event => setNote(event.target.value)}
            disabled={mutation.saving} required />
        </label>
        <label>Evidence link (optional)
          <input type="url" value={url} onChange={event => setUrl(event.target.value)} disabled={mutation.saving} />
        </label>
        {occurrence.kind === 'review' && <label>Goal status (optional)
          <select name="status" value={assessment.status} onChange={changeAssessment} disabled={mutation.saving}>
            <option value="">Leave unchanged</option>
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
        <button type="submit" disabled={mutation.blocked || !note.trim() || !assessmentComplete}>
          {mutation.saving ? 'Recording…' : `Record ${label}`}
        </button>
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
