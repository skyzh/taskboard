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

export default function TaskTransition({ task, actions, ownsTicket, revision, onChanged }) {
  const [selection, setSelection] = useState('')
  const [note, setNote] = useState('')
  const [waitKind, setWaitKind] = useState('ticket')
  const [dependency, setDependency] = useState('')
  const [recheck, setRecheck] = useState('')
  const [forceReason, setForceReason] = useState('')
  const { timeZone } = useTimeZone()
  const mutation = useTransitionRequest(() => {
    setSelection('')
    setNote('')
    setDependency('')
    setRecheck('')
    setForceReason('')
    setStepPosition(null)
    onChanged()
  }, 'Ticket updated.')
  const [stepPosition, setStepPosition] = useState(null)

  const available = Object.keys(transitions).filter(action => actions?.includes(action))
  const action = available.includes(selection) ? selection : available.length === 1 ? available[0] : ''
  const [label, noteLabel] = transitions[action] || []
  const waiting = action === 'wait'
  const allowedWaitKinds = Object.entries(waitKinds).filter(([kind]) => ownsTicket || kind !== 'teammate')
  const external = waiting && waitKind === 'external'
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
    if (!ready) return
    const body = { transition: action, note: note.trim() }
    if (waiting) {
      if (waitKind === 'ticket' || checklist) {
        body.blocked_by = sourceId
        if (checklist) Object.assign(body, { blocked_by_step: step.position, blocked_by_step_label: step.label })
      }
      else {
        body.on = dependency.trim()
        if (external) Object.assign(body, {
          force: true, force_reason: forceReason.trim(), recheck_local: recheck, recheck_time_zone: timeZone,
        })
      }
    }
    return mutation.submit(`/tasks/${encodeURIComponent(task.key || task.id)}/transition`, body)
  }

  return (
    <details className="task-ownership">
      <summary>{available.length === 1 ? label : 'Update ticket status'}</summary>
      <form className="ownership-form" onSubmit={submit}
        data-reload-blocked={Boolean(mutation.blocked || selection || note || dependency || recheck || forceReason)}>
        {available.length > 1 && <label>Action
          <select value={action} onChange={event => {
            setSelection(event.target.value)
            setNote('')
            setDependency('')
            setRecheck('')
            setForceReason('')
            setStepPosition(null)
            mutation.clear()
          }} required disabled={mutation.blocked}>
            <option value="">Choose an action</option>
            {available.map(option => <option key={option} value={option}>{transitions[option][0]}</option>)}
          </select>
        </label>}
        {waiting && <>
          <label>Waiting on
            <select value={waitKind} onChange={event => {
              setWaitKind(event.target.value)
              setDependency('')
              setStepPosition(null)
            }} disabled={mutation.blocked}>
              {allowedWaitKinds.map(([kind, name]) => <option key={kind} value={kind}>{name}</option>)}
            </select>
          </label>
          <label>{checklist ? 'Blocking ticket' : waitKinds[waitKind]}
            <input value={dependency} onChange={event => {
              setDependency(event.target.value)
              setStepPosition(null)
            }} maxLength={waitKind === 'ticket' || checklist ? 28 : 160} required disabled={mutation.blocked} />
          </label>
          {checklist && <>
            <ResourceStatus resource={source} label="checklist" />
            {source.data && (steps.length > 0 ? <label>Checklist step
              <select value={step?.position ?? ''} required disabled={mutation.blocked || source.pending}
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
                required disabled={mutation.blocked} />
            </label>
            <label>Recheck at ({timeZone})
              <input type="datetime-local" value={recheck} onChange={event => setRecheck(event.target.value)}
                required disabled={mutation.blocked} />
            </label>
          </>}
        </>}
        {action && <label>{noteLabel}
          <textarea value={note} onChange={event => setNote(event.target.value)}
            rows={2} required disabled={mutation.blocked} />
        </label>}
        <button type="submit" disabled={mutation.blocked || !ready}>{mutation.saving ? 'Saving…' : label || 'Save'}</button>
        <TransitionFeedback mutation={mutation} />
      </form>
    </details>
  )
}
