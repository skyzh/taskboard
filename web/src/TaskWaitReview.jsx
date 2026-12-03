import React, { useRef, useState } from 'react'
import { queryPath, useLoadedPages, useResource } from './data.js'
import { LoadMore, ResourceStatus } from './shared.jsx'
import TransitionFeedback, { useTransitionRequest } from './TransitionFeedback.jsx'

const kinds = {
  ticket: 'Blocking ticket',
  checklist: 'Checklist step on a blocking ticket',
  ticket_change: 'Watched ticket change',
  github: 'GitHub pull request',
  external: 'External event',
}

const triggerLabels = {
  event: 'Expected event',
  actor: 'Who can make it happen',
  evidence: 'Evidence for the review',
  work_now: 'Work that can proceed now',
}

export default function TaskWaitReview({ task, project, revision, onChanged }) {
  const ticket = task.key
  const [open, setOpen] = useState(false)
  const [kind, setKind] = useState('ticket')
  const [draft, setDraft] = useState({})
  const [prepare, setPrepare] = useState(false)
  const lastRequest = useRef(null)
  const review = useResource(open ? queryPath('/raft/wait-verification', { id: ticket }) : null, revision)
  const saved = review.data
  const editing = open && (!saved || prepare)
  const people = useLoadedPages(editing ? '/assignees' : null, { project }, revision)
  const reviewers = (people.data?.items || []).filter(person =>
    person.kind === 'agent' && person.id?.startsWith('raft:agent:') && person.id !== task.dri)
  const target = draft.target?.trim()
  const checklist = useResource(editing && kind === 'checklist' && /^[a-z][a-z0-9-]*-\d+$/i.test(target)
    ? `/tasks/${encodeURIComponent(target)}` : null, revision)
  const steps = (checklist.data?.checklist || []).filter(step => !step.checked)
  const step = steps.find(item => item.position === Number(draft.step))
  const trigger = Object.fromEntries(Object.keys(triggerLabels).map(field => [field, draft[field]?.trim()]))
  const ready = target && draft.note?.trim() && reviewers.some(person => person.id === draft.reviewer)
    && Object.values(trigger).every(Boolean) && (kind !== 'checklist' || step && !checklist.pending && !checklist.error)
  const mutation = useTransitionRequest(() => {
    lastRequest.current = null
    setDraft({})
    setPrepare(false)
    review.retry()
    onChanged()
  })

  function set(field, value) {
    setDraft(values => ({ ...values, [field]: value }))
  }

  function propose(event) {
    event.preventDefault()
    if (!ready || mutation.blocked) return
    const wait = { note: draft.note.trim(), trigger }
    if (kind === 'github') wait.github = { pull: target, event: draft.githubEvent || 'merged' }
    else if (kind === 'ticket_change') wait.ticket_change = { ticket: target, condition: trigger.event }
    else if (kind === 'external') wait.external_actor = target
    else {
      wait.blocked_by = target
      if (step) Object.assign(wait, { blocked_by_step: step.position, blocked_by_step_label: step.label })
    }
    const body = { id: ticket, reviewer: draft.reviewer, wait }
    const fingerprint = JSON.stringify(body)
    if (lastRequest.current?.fingerprint !== fingerprint) {
      lastRequest.current = { fingerprint, key: crypto.randomUUID() }
    }
    return mutation.submit('/raft/propose-wait', { ...body, attempt_key: lastRequest.current.key })
  }

  function apply() {
    return mutation.submit(`/tasks/${encodeURIComponent(ticket)}/transition`, {
      transition: 'wait', wait_attempt_id: saved.attempt_id, note: saved.attempt.wait.note,
    })
  }

  return (
    <details className="task-ownership" onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>Review a wait</summary>
      {open && <>
        {review.error?.status !== 404 && <ResourceStatus resource={review} label="wait review" />}
        {saved && !prepare && <div className="ownership-form">
          <p>{saved.attempt.wait.note}</p>
          {saved.attempt.wait.force_reason && <p>Override reason · {saved.attempt.wait.force_reason}</p>}
          <p>{saved.committed ? 'Wait recorded.' : saved.verdict?.verdict === 'pass'
            ? 'The proposed wait passed review.' : saved.verdict?.note || 'Waiting for the reviewer’s verdict.'}</p>
          {!saved.committed && saved.verdict?.verdict === 'pass' &&
            <button type="button" disabled={mutation.blocked || review.pending} onClick={apply}>Apply reviewed wait</button>}
          <button type="button" disabled={mutation.blocked} onClick={() => setPrepare(true)}>Propose a new wait</button>
        </div>}
        {editing && <form className="ownership-form" onSubmit={propose}
          data-reload-blocked={mutation.blocked || Object.values(draft).some(Boolean)}>
          <label>Wait for
            <select value={kind} disabled={mutation.blocked} onChange={event => {
              setKind(event.target.value)
              setDraft(values => ({ ...values, target: '', step: '' }))
            }}>
              {Object.entries(kinds).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </label>
          <label>{kind === 'checklist' ? kinds.ticket : kinds[kind]}
            <input value={draft.target || ''} onChange={event =>
              setDraft(values => ({ ...values, target: event.target.value, step: '' }))}
              maxLength={kind === 'github' ? 400 : 160} required disabled={mutation.blocked} />
          </label>
          {kind === 'checklist' && <>
            <ResourceStatus resource={checklist} label="checklist" />
            <label>Checklist step
              <select value={step?.position || ''} onChange={event => set('step', event.target.value)}
                required disabled={mutation.blocked || checklist.pending}>
                <option value="">Choose a step</option>
                {steps.map(item => <option key={item.position} value={item.position}>{item.label}</option>)}
              </select>
            </label>
          </>}
          {kind === 'github' && <label>Pull request event
            <select value={draft.githubEvent || 'merged'} disabled={mutation.blocked}
              onChange={event => set('githubEvent', event.target.value)}>
              <option value="merged">Merged</option>
              <option value="next-event">Next recorded event</option>
            </select>
          </label>}
          <label>Independent reviewer
            <select value={draft.reviewer || ''} onChange={event => set('reviewer', event.target.value)}
              required disabled={mutation.blocked || !reviewers.length}>
              <option value="">Choose an agent</option>
              {reviewers.map(person => <option key={person.id} value={person.id}>{person.name}</option>)}
            </select>
          </label>
          <ResourceStatus resource={people} label="eligible reviewers" />
          <LoadMore page={people} label="eligible reviewers" />
          {Object.entries(triggerLabels).map(([field, label]) => (
            <label key={field}>{kind === 'ticket_change' && field === 'event' ? 'Condition to check after the change' : label}
              <input value={draft[field] || ''} onChange={event => set(field, event.target.value)}
                maxLength={1000} required disabled={mutation.blocked} />
            </label>
          ))}
          <label>Unblock condition
            <textarea value={draft.note || ''} onChange={event => set('note', event.target.value)}
              rows={2} required disabled={mutation.blocked} />
          </label>
          <button type="submit" disabled={!ready || mutation.blocked || review.pending}>Request wait review</button>
        </form>}
        <TransitionFeedback mutation={mutation} />
      </>}
    </details>
  )
}
