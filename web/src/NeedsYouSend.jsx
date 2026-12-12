import React, { useRef, useState } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { useLoadedPages } from './data.js'
import { attentionTicketHref } from './InboxReceiptActions.jsx'
import { LoadMore, ResourceStatus, TaskLink, profileName } from './shared.jsx'
import TransitionFeedback, { useTransitionRequest } from './TransitionFeedback.jsx'

const labels = { ask: 'Ask', attention: 'Question', decision: 'Decision', fyi: 'FYI' }
const emptyDraft = { audience: '', recipient: '', message: '', choices: '', selectionMode: null, priority: '', query: '', title: '' }

export default function NeedsYouSend({ ticket, actions, replacement, project, revision, onChanged, agentAuthor, oidcAuthor,
  canAskAgent, teamAskCompose, actor }) {
  const [open, setOpen] = useState(false)
  const [selection, setSelection] = useState('')
  const [drafts, setDrafts] = useState({})
  const [receipt, setReceipt] = useState(null)
  const requestKeys = useRef({})
  const typePicker = useRef(null)
  const sendButton = useRef(null)

  const available = Object.keys(labels).filter(kind => kind === 'ask' ? canAskAgent || teamAskCompose
    : actions?.includes(kind === 'fyi' ? 'attention' : kind))
  const replacing = Boolean(replacement)
  const kind = replacing ? 'replace-attention'
    : available.includes(selection) ? selection : available.length === 1 ? available[0] : ''
  const ask = kind === 'ask'
  const canSendTeam = teamAskCompose && (ask || kind === 'attention')
  const canSendPerson = !ask || canAskAgent
  const { audience, recipient, message, choices, selectionMode, priority, query, title } = {
    ...emptyDraft, ...drafts[kind],
  }
  const team = canSendTeam && (audience === 'team' || !canSendPerson)
  const peer = ask && !team
  const oidcAttention = oidcAuthor && (kind === 'attention' || kind === 'fyi')
  const assignees = useLoadedPages(open && !replacing && kind && !team ? '/assignees' : null,
    { project, ...(peer && { query: query.trim() }), ...(oidcAttention && { attention: true }) }, revision)
  const mutation = useTransitionRequest(result => {
    delete requestKeys.current[kind]
    setDrafts(current => ({ ...current, [kind]: emptyDraft }))
    const agentTicket = peer && result?.receipt?.split(' · ')[0]
    setReceipt(team ? { text: 'Team request sent.', href: attentionTicketHref(null, ticket, result.id, project) }
      : agentTicket && agentTicket !== result.receipt ? { agentTicket } : { text: peer ? 'Ask sent.' : 'Request sent.' })
    if (kind === 'decision' && document.activeElement === sendButton.current) typePicker.current?.focus()
    onChanged()
  })
  if (!replacing && !available.length) return null

  const people = (assignees.data?.items || []).filter(person => person.id && (peer
    ? person.kind === 'agent' && person.accepts_agent_asks === true
    : person.kind === 'human'))
  const recipientLabel = peer ? 'agents' : 'recipients'
  const decision = kind === 'decision' || replacing
  const requiresChoices = decision || kind === 'attention'
  const mode = selectionMode ?? (agentAuthor ? 'multiple' : 'single')
  const options = choices.split('\n').map(choice => choice.trim()).filter(Boolean)
  const validChoices = options.length > 0 && options.length <= 10 && options.length === new Set(options).size
    && options.every(option => option.length <= 120 && option.toLowerCase() !== 'other')
  const text = message.trim()
  const ready = kind && text && (!requiresChoices || validChoices)
    && (replacing || team || people.some(person => person.id === recipient))
  const hasDraft = Object.values(drafts).some(draft => Object.values(draft).some(Boolean))

  function editDraft(changes) {
    setDrafts(current => ({ ...current, [kind]: { ...current[kind], ...changes } }))
    mutation.clear()
  }

  function submit(event) {
    event.preventDefault()
    if (!ready || mutation.blocked) return
    setReceipt(null)
    const taskPath = `/tasks/${encodeURIComponent(ticket)}`
    if (peer) {
      const shortTitle = title.trim()
      return mutation.submit(`${taskPath}/peer-ask`, {
        recipient, ...(shortTitle && { title: shortTitle }), note: text,
      })
    }
    const askFields = requiresChoices && { options, selection_mode: mode, ...(priority && { priority }) }
    if (replacing) {
      const { request_id, wait_event, recipient } = replacement
      return mutation.submit(`${taskPath}/request-question`, { note: text, ...askFields, request_id, wait_event, recipient })
    }
    const payload = JSON.stringify([kind, team ? ['team', project] : ['person', recipient], text, askFields])
    if (requestKeys.current[kind]?.payload !== payload) {
      requestKeys.current[kind] = { payload, key: crypto.randomUUID() }
    }
    const request_key = requestKeys.current[kind].key
    const path = `${taskPath}/needs-you`
    if (team) {
      return mutation.submit(path, { kind, audience: 'team', reason: text, request_key, ...askFields })
    }
    if (decision) {
      return mutation.submit(path, { kind, note: text, on: recipient, request_key, ...askFields })
    }
    return mutation.submit(path, { kind, reason: text, recipient, request_key, ...askFields })
  }

  return (
    <details className="task-ownership needs-you-send" onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>{replacing ? 'Replace request with a Question' : 'Send…'}</summary>
      <form className="ownership-form" onSubmit={submit}
        data-reload-blocked={mutation.blocked || hasDraft}>
        {!replacing && <label>Type
          <select ref={typePicker} name="type" required value={kind} aria-disabled={mutation.blocked || undefined}
            onChange={event => {
              if (mutation.blocked) return
              setSelection(event.target.value)
              mutation.clear()
            }}>
            <option value="" disabled>Choose a type</option>
            {available.map(option => <option key={option} value={option}>{labels[option]}</option>)}
          </select>
        </label>}
        {replacing ? <>
          <p>The new question goes to {replacement.recipient_name} and closes this attention request.</p>
          <blockquote>{replacement.reason}</blockquote>
        </> : kind && <>
          {canSendTeam && <label>Audience
            <select name="audience" value={team ? 'team' : 'person'} disabled={mutation.blocked}
              onChange={event => editDraft({ audience: event.target.value })}>
              {canSendPerson && <option value="person">Person</option>}
              <option value="team">Team</option>
            </select>
          </label>}
          <p>{team ? `People with access to project ${project} can see and answer this request.` : decision
            ? 'The ticket waits for the recipient’s answer.'
            : kind === 'fyi' ? 'The recipient can acknowledge the update.'
              : peer ? 'The agent receives a linked ticket and can reply with the result.'
                : 'The recipient can answer while work on the ticket continues.'}</p>
          {!team && <>
            {peer && <label>Find an agent
              <input type="search" maxLength={100} value={query} disabled={mutation.blocked}
                onChange={event => editDraft({ query: event.target.value, recipient: '' })} />
            </label>}
            <label>{peer ? 'Agent' : 'Recipient'}
              <select name="recipient" required value={recipient} onChange={event => editDraft({ recipient: event.target.value })}
                disabled={mutation.blocked || !people.length}>
                <option value="">{peer ? 'Choose an agent' : 'Choose a person'}</option>
                {people.map(person => <option key={person.id} value={person.id}>
                  {profileName(person.id, person)}
                  {peer && person.id === actor && ' (you)'}
                  {oidcAttention && ` · ${person.id.startsWith('account:') ? person.id.slice(-8) : person.id}`}
                </option>)}
              </select>
            </label>
            <ResourceStatus resource={assignees} label={recipientLabel} />
            {assignees.data && !people.length && assignees.data.next_cursor == null &&
              <p className="section-message">{peer ? 'No eligible agents found.' : 'No people who have signed in are available.'}</p>}
            <LoadMore page={assignees} label={recipientLabel} />
          </>}
        </>}
        {peer && <label>Title (optional)
          <input maxLength={120} value={title} disabled={mutation.blocked}
            onChange={event => editDraft({ title: event.target.value })} />
        </label>}
        {requiresChoices && <label>Priority
          <select name="priority" value={priority} disabled={mutation.blocked}
            onChange={event => editDraft({ priority: event.target.value })}>
            <option value="">Use ticket priority</option>
            <option value="high">High</option>
            <option value="normal">Normal</option>
            <option value="low">Low</option>
          </select>
        </label>}
        {kind && <label>{requiresChoices ? 'Question' : peer ? 'What should the agent do?' : ask ? 'Ask' : 'Message'}
          <textarea name="message" required rows={3} value={message} disabled={mutation.blocked}
            onChange={event => editDraft({ message: event.target.value })} />
        </label>}
        {requiresChoices && <label>Choices (one per line)
          <textarea name="choices" rows={2} value={choices} required disabled={mutation.blocked}
            onChange={event => editDraft({ choices: event.target.value })} />
          <span className="field-guidance-help">Use up to ten distinct choices of 120 characters. Other is added automatically.</span>
        </label>}
        {requiresChoices && <label className="question-multiple-toggle">
          <input type="checkbox" checked={mode === 'multiple'} disabled={mutation.blocked}
            onChange={event => editDraft({ selectionMode: event.target.checked ? 'multiple' : 'single' })} />
          <span>Allow multiple selections</span>
        </label>}
        {kind && <button ref={sendButton} type="submit" aria-disabled={mutation.blocked || !ready}>
          {mutation.saving ? 'Sending…' : replacing ? 'Replace request and send Question'
            : decision ? 'Request decision' : kind === 'fyi' ? 'Send FYI' : ask ? 'Send ask' : 'Send Question'}
        </button>}
        <TransitionFeedback mutation={mutation} />
        {receipt && <p role="status">{receipt.agentTicket
          ? <>Agent ask <TaskLink reference={receipt.agentTicket} /> is in the agent’s Inbox.</>
          : receipt.text}{receipt.href && <> <BoardLink href={receipt.href}>View Team request</BoardLink></>}</p>}
      </form>
    </details>
  )
}
