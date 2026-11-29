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
  teammate: 'Verified agent',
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

export default function TaskTransition({ task, actions, ownsTicket, revision, onChanged, unblockPrompt }) {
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
    setPrerequisite('')
    setStepPosition(null)
    onChanged()
  }
  const mutation = useTransitionRequest(resetDraft, 'Ticket updated.')
  const [stepPosition, setStepPosition] = useState(null)
  const [escalated, setEscalated] = useState(false)
  const [prerequisite, setPrerequisite] = useState('')

  const available = Object.keys(transitions).filter(action => actions?.includes(action))
  const action = available.includes(selection) ? selection : available.length === 1 ? available[0] : ''
  const [label, noteLabel] = transitions[action] || []
  const waiting = action === 'wait'
  const cycle = waiting ? mutation.feedback?.waitCycle : null
  const blocked = mutation.blocked || Boolean(cycle?.escalation)
  const ticket = task.key || task.id
  const allowedWaitKinds = Object.entries(waitKinds).filter(([kind]) => ownsTicket || kind !== 'teammate')
  const external = waiting && waitKind === 'external'
  const teammate = waiting && waitKind === 'teammate'
  const checklist = waiting && waitKind === 'checklist'
  const sourceId = dependency.trim()
  const source = useResource(checklist && /^[a-z][a-z0-9-]*-\d+$/i.test(sourceId)
    ? `/tasks/${encodeURIComponent(sourceId)}` : null, revision)
  const steps = source.data?.checklist ?? []
  const step = steps.find(item => item.position === stepPosition?.position && item.label === stepPosition.label)
  const ready = Boolean(action && note.trim() && (!waiting || dependency.trim())
    && (!checklist || (step && !source.pending && !source.error))
    && (!external || (recheck && forceReason.trim())))
  if (!available.length) return null

  function submit(event) {
    event.preventDefault()
    if (!ready || blocked) return
    setEscalated(false)
    const body = { transition: action, note: note.trim() }
    if (waiting) {
      if (waitKind === 'ticket' || checklist) {
        body.blocked_by = sourceId
        if (checklist) Object.assign(body, { blocked_by_step: step.position, blocked_by_step_label: step.label })
      }
      else {
        body.on = dependency.trim()
        if (teammate && prerequisite.trim()) body.prerequisite_ticket = prerequisite.trim()
        if (external) Object.assign(body, {
          force: true, force_reason: forceReason.trim(), recheck_local: recheck, recheck_time_zone: timeZone,
        })
      }
    }
    return mutation.submit(`/tasks/${encodeURIComponent(ticket)}/transition`, body)
  }

  return (
    <details className="task-ownership">
      <summary>{available.length === 1 ? label : 'Update ticket status'}</summary>
      <form className="ownership-form" onSubmit={submit}
        data-reload-blocked={Boolean(mutation.blocked || selection || note || dependency || recheck || forceReason || prerequisite)}>
        {available.length > 1 && <label>Action
          <select value={action} onChange={event => {
            setSelection(event.target.value)
            setEscalated(false)
            setNote('')
            setDependency('')
            setRecheck('')
            setForceReason('')
            setPrerequisite('')
            setStepPosition(null)
            mutation.clear()
          }} required disabled={blocked}>
            <option value="">Choose an action</option>
            {available.map(option => <option key={option} value={option}>{transitions[option][0]}</option>)}
          </select>
        </label>}
        {waiting && <>
          {unblockPrompt && <p>{unblockPrompt}</p>}
          <label>Waiting on
            <select value={waitKind} onChange={event => {
              setWaitKind(event.target.value)
              setDependency('')
              setPrerequisite('')
              setStepPosition(null)
            }} disabled={blocked}>
              {allowedWaitKinds.map(([kind, name]) => <option key={kind} value={kind}>{name}</option>)}
            </select>
          </label>
          <label>{checklist ? 'Blocking ticket' : waitKinds[waitKind]}
            <input value={dependency} onChange={event => {
              setDependency(event.target.value)
              setStepPosition(null)
            }} maxLength={waitKind === 'ticket' || checklist ? 28 : 160} required disabled={blocked} />
          </label>
          {teammate && <label>Prerequisite ticket (optional)
            <input value={prerequisite} onChange={event => setPrerequisite(event.target.value)}
              maxLength={28} disabled={blocked} />
          </label>}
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
          <p>Use a Question when a human needs to answer.</p>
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
        {action && <label>{noteLabel}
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
