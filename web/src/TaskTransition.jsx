import React, { useState } from 'react'
import { useResource } from './data.js'
import { ResourceStatus } from './shared.jsx'
import { useTimeZone } from './timeZone.js'
import TransitionFeedback, { useTransitionRequest } from './TransitionFeedback.jsx'

const transitions = {
  start: ['Start work', 'Current step'],
  update: ['Update progress', 'Current step'],
  wait: ['Record a wait', 'Unblock condition'],
  resume: ['Resume work', 'Current step'],
  done: ['Complete ticket', 'Outcome'],
  park: ['Park as deferred', 'Reason for parking'],
  unpark: ['Return to Ready', 'Next step'],
}

const waitKinds = {
  ticket: 'Blocking ticket',
  checklist: 'Checklist step on a blocking ticket',
  external: 'External dependency',
}

function WaitCycleEscalation({ ticket, escalation, onSent, onCancel }) {
  const [note, setNote] = useState(escalation.note)
  const mutation = useTransitionRequest(onSent)

  function submit(event) {
    event.preventDefault()
    if (!note.trim()) return
    return mutation.submit(`/tasks/${encodeURIComponent(ticket)}/wait-cycle-escalation`, {
      prerequisite_ticket: escalation.prerequisite_ticket,
      source_event: escalation.source_event,
      note: note.trim(),
    })
  }

  return (
    <form className="ownership-form" onSubmit={submit} data-reload-blocked="true">
      <p>Ask the project owner{escalation.recipient?.name && ` (${escalation.recipient.name})`}.</p>
      <p style={{ whiteSpace: 'pre-wrap' }}>{escalation.prompt}</p>
      <label>Question for the project owner
        <textarea rows={4} value={note} onChange={event => setNote(event.target.value)} required disabled={mutation.blocked} />
      </label>
      <button type="submit" disabled={mutation.blocked || !note.trim()}>
        {mutation.saving ? 'Sending…' : 'Send question'}
      </button>
      <button type="button" onClick={onCancel} disabled={mutation.saving}>Back to wait draft</button>
      <TransitionFeedback mutation={mutation} />
    </form>
  )
}

export default function TaskTransition({ task, actions, revision, onChanged, unblockPrompt }) {
  const [selection, setSelection] = useState('')
  const [note, setNote] = useState('')
  const [waitKind, setWaitKind] = useState('ticket')
  const [dependency, setDependency] = useState('')
  const [recheck, setRecheck] = useState('')
  const [forceReason, setForceReason] = useState('')
  const { timeZone } = useTimeZone()
  function resetDraft() {
    setSelection('')
    setNote('')
    setDependency('')
    setRecheck('')
    setForceReason('')
    setStepPosition(null)
    setEvidence(null)
    onChanged()
  }
  const mutation = useTransitionRequest(resetDraft, 'Ticket updated.')
  const [stepPosition, setStepPosition] = useState(null)
  const [escalated, setEscalated] = useState(false)

  const available = Object.keys(transitions).filter(action => actions?.includes(action))
  const action = available.includes(selection) ? selection : available.length === 1 ? available[0] : ''
  const [label, noteLabel] = action === 'update' && task.state === 'parked'
    ? ['Update parking reason', 'Reason for parking'] : transitions[action] || []
  const waiting = action === 'wait'
  const cycle = waiting ? mutation.feedback?.waitCycle : null
  const blocked = mutation.blocked || Boolean(cycle?.escalation)
  const ticket = task.key || task.id
  const external = waiting && waitKind === 'external'
  const checklist = waiting && waitKind === 'checklist'
  const sourceId = dependency.trim()
  const [evidence, setEvidence] = useState(null)
  const needsEvidence = waiting && !external && Boolean(task.wait_prompt)
  const source = useResource((checklist || needsEvidence) && /^[a-z][a-z0-9-]*-\d+$/i.test(sourceId)
    ? `/tasks/${encodeURIComponent(sourceId)}` : null, revision)
  const blocker = source.data?.task
  const eventId = blocker?.key === sourceId.toUpperCase() ? blocker.event_id : null
  const blockedAction = evidence && evidence.eventId === eventId ? evidence.action : ''
  const steps = source.data?.checklist ?? []
  const step = steps.find(item => item.position === stepPosition?.position && item.label === stepPosition.label)
  const ready = Boolean(action && note.trim() && (!waiting || dependency.trim())
    && (!needsEvidence || (eventId && blockedAction.trim() && !source.pending && !source.error))
    && (!checklist || (step && !source.pending && !source.error))
    && (!external || (recheck && forceReason.trim())))
  if (!available.length) return null

  function submit(event) {
    event.preventDefault()
    if (!ready || blocked) return
    setEscalated(false)
    const body = { transition: action, note: note.trim() }
    if (waiting) {
      if (external) {
        Object.assign(body, {
          on: sourceId, force: true, force_reason: forceReason.trim(),
          recheck_local: recheck, recheck_time_zone: timeZone,
        })
      } else {
        body.blocked_by = sourceId
        if (needsEvidence) Object.assign(body, { blocker_event: eventId, blocked_action: blockedAction.trim() })
        if (checklist) Object.assign(body, { blocked_by_step: step.position, blocked_by_step_label: step.label })
      }
    }
    return mutation.submit(`/tasks/${encodeURIComponent(ticket)}/transition`, body)
  }

  return (
    <details className="task-ownership">
      <summary>{available.length === 1 ? label : 'Update ticket status'}</summary>
      <form className="ownership-form" onSubmit={submit}
        data-reload-blocked={Boolean(mutation.blocked || selection || note || dependency || recheck || forceReason)}>
        {available.length > 1 && <label>Action
          <select value={action} onChange={event => {
            setSelection(event.target.value)
            setEscalated(false)
            setNote('')
            setDependency('')
            setRecheck('')
            setForceReason('')
            setStepPosition(null)
            mutation.clear()
          }} required disabled={blocked}>
            <option value="">Choose an action</option>
            {available.map(option => <option key={option} value={option}>{transitions[option][0]}</option>)}
          </select>
        </label>}
        {waiting && <>
          {(task.wait_prompt || unblockPrompt) && <p>{task.wait_prompt || unblockPrompt}</p>}
          <label>Waiting on
            <select value={waitKind} onChange={event => {
              setWaitKind(event.target.value)
              setDependency('')
              setStepPosition(null)
            }} disabled={blocked}>
              {Object.entries(waitKinds).map(([kind, name]) => <option key={kind} value={kind}>{name}</option>)}
            </select>
          </label>
          <label>{checklist ? 'Blocking ticket' : waitKinds[waitKind]}
            <input value={dependency} onChange={event => {
              setDependency(event.target.value)
              setStepPosition(null)
            }} maxLength={waitKind === 'ticket' || checklist ? 28 : 160} required disabled={blocked} />
          </label>
          {needsEvidence && <>
            {!checklist && <ResourceStatus resource={source} label="blocking ticket" />}
            {eventId && <p>{blocker.key} · {blocker.title} · {blocker.note}</p>}
            <label>Which action cannot proceed?
              <input value={blockedAction} maxLength={400} required disabled={blocked || !eventId || source.pending}
                onChange={event => setEvidence({ eventId, action: event.target.value })} />
            </label>
          </>}
          {checklist && <>
            <ResourceStatus resource={source} label="checklist" />
            {source.data && (steps.length > 0 ? <label>Checklist step
              <select value={step?.position ?? ''} required disabled={blocked || source.pending}
                onChange={event => setStepPosition(steps.find(item => item.position === Number(event.target.value)) ?? null)}>
                <option value="">Choose the exact step</option>
                {steps.map(item => <option key={item.position} value={item.position}>
                  {item.position}. {item.label}{item.checked ? ' (Complete)' : ''}
                </option>)}
              </select>
            </label> : <p>This ticket has no checklist steps.</p>)}
          </>}
          <p>Link or create a blocking ticket for work someone owes. Use a question for a human decision.</p>
          {external && <>
            <label>Why is an override needed?
              <input value={forceReason} onChange={event => setForceReason(event.target.value)}
                required disabled={blocked} />
            </label>
            <label>Recheck at ({timeZone})
              <input type="datetime-local" value={recheck} onChange={event => setRecheck(event.target.value)}
                required disabled={blocked} />
            </label>
          </>}
        </>}
        {action && <label>{needsEvidence ? 'Why does this dependency block the action, and what clears it?' : noteLabel}
          <textarea value={note} onChange={event => setNote(event.target.value)}
            rows={2} required disabled={blocked} />
        </label>}
        <button type="submit" disabled={blocked || !ready}>{mutation.saving ? 'Saving…' : label || 'Save'}</button>
        <TransitionFeedback mutation={mutation} />
        {cycle?.path?.length > 0 && <p>Wait cycle {cycle.path.join(' → ')}</p>}
      </form>
      {cycle?.escalation && <WaitCycleEscalation ticket={ticket} escalation={cycle.escalation}
        onCancel={mutation.clear} onSent={() => {
          mutation.clear()
          resetDraft()
          setEscalated(true)
        }} />}
      {escalated && <p role="status">Question sent to the project owner.</p>}
    </details>
  )
}
