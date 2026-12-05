import React, { useState } from 'react'
import { useLoadedPages } from './data.js'
import { LoadMore, ResourceStatus } from './shared.jsx'
import TransitionFeedback, { useTransitionRequest } from './TransitionFeedback.jsx'

const labels = { unassign: 'Unassign', reassign: 'Reassign', reopen: 'Reopen' }

export function useOwnershipOptions(enabled, project, revision, currentOwner) {
  const assignees = useLoadedPages(enabled ? '/assignees' : null, { project }, revision)
  const people = (assignees.data?.items || []).flatMap(person => {
    if (!person.id || person.id === currentOwner) return []
    const name = [person.name, person.username].find(value => value && !value.startsWith('raft:'))
    return name ? [{ id: person.id, name, kind: person.kind }] : []
  })
  return { assignees, people }
}

export function OwnershipOwnerPicker({ options, owner, onOwnerChange, disabled, emptyLabel = 'Choose a person or DRI',
  optional = false }) {
  const { assignees, people } = options
  return <>
    <label>
      {optional ? 'New owner (optional)' : 'New owner'}
      <select value={owner} onChange={event => onOwnerChange(event.target.value)}
        disabled={disabled || !people.length} required={!optional}>
        <option value="">{emptyLabel}</option>
        {people.map(person => (
          <option key={person.id} value={person.id}>
            {person.name} ({person.kind === 'human' ? 'Person' : 'DRI'})
          </option>
        ))}
      </select>
    </label>
    <ResourceStatus resource={assignees} label="eligible owners" />
    {assignees.data && !people.length && assignees.data.next_cursor == null && (
      <p className="section-message">No eligible owners are available.</p>
    )}
    <LoadMore page={assignees} label="eligible owners" />
  </>
}

export default function TaskOwnership({ task, actions, project, revision, canAssignOnReopen = true, reassignAdvisory, onChanged }) {
  const advisoryId = `reassign-advisory-${task.key || task.id}`
  const [open, setOpen] = useState(false)
  const [selection, setSelection] = useState('')
  const [owner, setOwner] = useState('')
  const [reason, setReason] = useState('')
  const mutation = useTransitionRequest(() => {
    setSelection('')
    setOwner('')
    setReason('')
    onChanged()
  }, 'Ownership updated.')

  const allowed = Object.keys(labels).filter(action => actions?.includes(action))
  const action = allowed.includes(selection) ? selection : allowed.length === 1 ? allowed[0] : ''
  const advisory = action === 'reassign' && reassignAdvisory
  const reopening = action === 'reopen'
  const canChooseOwner = action === 'reassign' || (reopening && canAssignOnReopen)
  const options = useOwnershipOptions(open && canChooseOwner, project, revision, task.dri)
  if (!allowed.length) return null

  const selectedOwner = canChooseOwner && owner
  const validOwner = selectedOwner ? options.people.some(person => person.id === selectedOwner) : action !== 'reassign'
  const canSave = Boolean(action && reason.trim() && validOwner)

  function submit(event) {
    event.preventDefault()
    if (!canSave) return
    return mutation.submit(`/tasks/${encodeURIComponent(task.key || task.id)}/ownership`, {
      action, reason: reason.trim(), ...(selectedOwner && { owner: selectedOwner }),
    })
  }

  return (
    <details className="task-ownership" onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>{reopening ? 'Reopen ticket' : 'Change ownership'}</summary>
      <form className="ownership-form" onSubmit={submit}
        data-reload-blocked={Boolean(mutation.blocked || selection || owner || reason)}>
        {!reopening && <label>
          Action
          <select value={action} onChange={event => {
            setSelection(event.target.value)
            setOwner('')
            mutation.clear()
          }} disabled={mutation.blocked} required>
            {allowed.length > 1 && <option value="">Choose an action</option>}
            {allowed.map(option => <option key={option} value={option}>{labels[option]}</option>)}
          </select>
        </label>}
        {action && (reopening || task.state === 'in_progress') && <p>This returns the task to Ready.</p>}
        {advisory && <p id={advisoryId} role="note">{advisory}</p>}
        {canChooseOwner && <OwnershipOwnerPicker options={options} owner={owner} onOwnerChange={setOwner}
          disabled={mutation.blocked} optional={reopening}
          emptyLabel={reopening ? (task.dri ? 'Keep current owner' : 'Keep unassigned') : undefined} />}
        <label>
          Reason for the change
          <textarea value={reason} rows={3} onChange={event => setReason(event.target.value)}
            disabled={mutation.blocked} required />
        </label>
        <p>The reason is recorded in the task’s activity.</p>
        <button type="submit" disabled={mutation.blocked || !canSave} aria-describedby={advisory ? advisoryId : undefined}>
          {mutation.saving ? 'Saving…' : reopening ? 'Reopen ticket' : 'Save ownership change'}
        </button>
        <TransitionFeedback mutation={mutation} />
      </form>
    </details>
  )
}
