import React, { useRef, useState } from 'react'
import { useLoadedPages } from './data.js'
import { LoadMore, ResourceStatus, profileName } from './shared.jsx'
import TransitionFeedback, { useTransitionRequest } from './TransitionFeedback.jsx'

const labels = { decision: 'Decision', attention: 'Question', fyi: 'FYI' }

export default function NeedsYouSend({ ticket, actions, replacement, project, revision, onChanged, agentAuthor, oidcAuthor }) {
  const [open, setOpen] = useState(false)
  const [selection, setSelection] = useState('')
  const [recipient, setRecipient] = useState('')
  const [message, setMessage] = useState('')
  const [choices, setChoices] = useState('')
  const [selectionMode, setSelectionMode] = useState(null)
  const [priority, setPriority] = useState('')
  const pendingRequest = useRef(null)
  const mutation = useTransitionRequest(() => {
    pendingRequest.current = null
    setSelection('')
    setRecipient('')
    setMessage('')
    setChoices('')
    setSelectionMode(null)
    setPriority('')
    onChanged()
  }, 'Needs You ask sent.')

  const available = Object.keys(labels).filter(kind => actions?.includes(kind === 'fyi' ? 'attention' : kind))
  const replacing = Boolean(replacement)
  const kind = replacing ? 'replace-attention'
    : available.includes(selection) ? selection : available.length === 1 ? available[0] : ''
  const canLoadRecipients = open && !replacing && available.length && (!oidcAuthor || kind)
  const oidcAttention = oidcAuthor && (kind === 'attention' || kind === 'fyi')
  const assignees = useLoadedPages(canLoadRecipients ? '/assignees' : null,
    { project, ...(oidcAttention && { attention: true }) }, revision)
  if (!replacing && !available.length) return null

  const people = (assignees.data?.items || []).filter(person => person.id && person.kind === 'human')
  const decision = kind === 'decision' || replacing
  const requiresChoices = decision || kind === 'attention'
  const mode = selectionMode ?? (agentAuthor ? 'multiple' : 'single')
  const options = choices.split('\n').map(choice => choice.trim()).filter(Boolean)
  const validChoices = options.length > 0 && options.length <= 10 && options.length === new Set(options).size
    && options.every(option => option.length <= 120 && option.toLowerCase() !== 'other')
  const text = message.trim()
  const ready = kind && text && (!requiresChoices || validChoices)
    && (replacing || people.some(person => person.id === recipient))

  function submit(event) {
    event.preventDefault()
    if (!ready) return
    const taskPath = `/tasks/${encodeURIComponent(ticket)}`
    const path = `${taskPath}/needs-you`
    const askFields = requiresChoices && { options, selection_mode: mode, ...(priority && { priority }) }
    if (replacing) {
      const { request_id, wait_event, recipient } = replacement
      return mutation.submit(`${taskPath}/request-question`, { note: text, ...askFields, request_id, wait_event, recipient })
    }
    const payload = JSON.stringify([kind, recipient, text, askFields])
    if (pendingRequest.current?.payload !== payload) {
      pendingRequest.current = { payload, key: crypto.randomUUID() }
    }
    const request_key = pendingRequest.current.key
    if (decision) {
      return mutation.submit(path, { kind, note: text, on: recipient, request_key, ...askFields })
    }
    return mutation.submit(path, { kind, reason: text, recipient, request_key, ...askFields })
  }

  return (
    <details className="task-ownership needs-you-send" onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>{replacing ? 'Replace request with a Question' : 'Send Needs You ask'}</summary>
      <form className="ownership-form" onSubmit={submit}
        data-reload-blocked={Boolean(open && (mutation.blocked || selection || recipient || message || choices || selectionMode || priority))}>
        {available.length > 1 && <label>Ask type
          <select required value={kind} onChange={event => {
            setSelection(event.target.value)
            setSelectionMode(null)
            setPriority('')
            mutation.clear()
          }} disabled={mutation.blocked}>
            <option value="">Choose an ask type</option>
            {available.map(option => <option key={option} value={option}>{labels[option]}</option>)}
          </select>
        </label>}
        {replacing ? <>
          <p>The new question goes to {replacement.recipient_name} and closes this attention request.</p>
          <blockquote>{replacement.reason}</blockquote>
        </> : <>
          {kind && <p>{decision
            ? 'The ticket waits for the recipient’s answer.'
            : kind === 'fyi' ? 'The recipient can acknowledge the update.'
              : 'The recipient can answer while work on the ticket continues.'}</p>}
          <label>Recipient
            <select required value={recipient} onChange={event => {
              setRecipient(event.target.value)
              mutation.clear()
            }} disabled={mutation.blocked || !people.length}>
              <option value="">Choose a person</option>
              {people.map(person => <option key={person.id} value={person.id}>
                {profileName(person.id, person)}
                {oidcAttention && ` · ${person.id.startsWith('account:') ? person.id.slice(-8) : person.id}`}
              </option>)}
            </select>
          </label>
          <ResourceStatus resource={assignees} label="recipients" />
          {assignees.data && !people.length && assignees.data.next_cursor == null &&
            <p className="section-message">No people who have signed in are available.</p>}
          <LoadMore page={assignees} label="recipients" />
        </>}
        {requiresChoices && <label>Priority
          <select name="priority" value={priority} disabled={mutation.blocked}
            onChange={event => { setPriority(event.target.value); mutation.clear() }}>
            <option value="">Use ticket priority</option>
            <option value="high">High</option>
            <option value="normal">Normal</option>
            <option value="low">Low</option>
          </select>
        </label>}
        <label>{requiresChoices ? 'Question' : 'Message'}
          <textarea required rows={3} value={message} disabled={mutation.blocked}
            onChange={event => { setMessage(event.target.value); mutation.clear() }} />
        </label>
        {requiresChoices && <label>Choices (one per line)
          <textarea rows={2} value={choices} required disabled={mutation.blocked}
            onChange={event => { setChoices(event.target.value); mutation.clear() }} />
          <span className="field-guidance-help">Use up to ten distinct choices of 120 characters. Other is added automatically.</span>
        </label>}
        {requiresChoices && <label className="question-multiple-toggle">
          <input type="checkbox" checked={mode === 'multiple'} disabled={mutation.blocked}
            onChange={event => { setSelectionMode(event.target.checked ? 'multiple' : 'single'); mutation.clear() }} />
          <span>Allow multiple selections</span>
        </label>}
        <button type="submit" disabled={mutation.blocked || !ready}>
          {mutation.saving ? 'Sending…' : replacing ? 'Replace request and send Question'
            : decision ? 'Request decision' : kind === 'fyi' ? 'Send FYI' : kind ? 'Send Question' : 'Send ask'}
        </button>
        <TransitionFeedback mutation={mutation} />
      </form>
    </details>
  )
}
