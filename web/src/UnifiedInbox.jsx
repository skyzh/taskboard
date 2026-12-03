import React, { useEffect, useRef, useState } from 'react'
import { Reply } from 'lucide-react'
import { BoardLink, useBoardNavigation } from './BoardNavigation.jsx'
import AcknowledgmentProgress from './AcknowledgmentProgress.jsx'
import { queryPath, useLoadedPages, useResource } from './data.js'
import { EvidenceLinks, InlineProfile, LoadMore, ResourceStatus, TaskLink, eventHref, profileName } from './shared.jsx'
import { AttentionImpact } from './AttentionRequests.jsx'
import { SelectedChoices } from './DecisionAnswerFields.jsx'
import { QuestionPrompt } from './DecisionForm.jsx'
import InboxReceiptActions, { attentionTicketHref, decisionTicketHref } from './InboxReceiptActions.jsx'
import MarkReadButton from './MarkReadButton.jsx'
import { Markdown, MarkdownInline } from './Markdown.jsx'
import ReminderDate from './ReminderDate.jsx'
import { deferralLabel } from './inboxDeferrals.js'
import { useTimeZone } from './timeZone.js'
import { ReportTime } from './ReportTime.jsx'
import SegmentedControl from './SegmentedControl.jsx'
import TransitionFeedback, { useTransitionRequest } from './TransitionFeedback.jsx'
import { projectFilters, projectHref } from './projectScope.js'
import { activityExtraText, activityHeadline, briefSourceText } from './workCopy.js'
import './inbox.css'

const inboxPath = '/notifications/inbox'
const types = { '': 'All types', question: 'Questions', fyi: 'FYI', watched: 'Watched tickets' }
const states = { open: 'Open', deferred: 'Deferred', history: 'History' }
const modes = [{ value: 'compact', label: 'Compact' }, { value: 'verbose', label: 'Verbose' }]
const receiptLabels = { answered: 'Answered', canceled: 'Canceled', handled: 'Handled', read: 'Read' }
const emptyItems = { open: 'No open Inbox items.', deferred: 'No deferred Inbox items.', history: 'No Inbox history yet.' }

function dispositionMessage(receipt, deferred, formatTimestamp) {
  if (deferred) return receipt.remind_on ? `Deferred until ${deferralLabel(receipt.remind_on, formatTimestamp)}.` : 'Returned to Inbox.'
  return receipt.status === 'canceled' ? 'Message canceled by sender.' : 'Message marked read.'
}

function inboxItemType(row) {
  if (row.type === 'watched') return 'Watched ticket'
  if (row.type === 'fyi') return 'FYI'
  return row.kind === 'decision' || row.item.choices?.length > 0 ? 'Question' : 'Ask'
}

function inboxSender({ item, kind }) {
  const [identity, profile] = kind === 'request' ? [item.sender, item.sender_profile]
    : item.requester ? [item.requester, item.requester_profile] : [item.actor, item.actor_profile]
  return { name: profileName(identity, profile), avatarUrl: profile?.avatar_url }
}

function itemLink(row, project) {
  const { kind, id, item } = row
  if (kind === 'decision') {
    return decisionTicketHref({ id: item.task_id ?? item.id, key: item.task_key ?? item.key, decision_request_id: id }, project)
  }
  if (kind === 'request') return attentionTicketHref(item.task_id, item.task_key, id, project || 'all')
  return projectHref(`#inbox?inbox-event=${id}`, project || 'all')
}

function reminderPath(row) {
  const { id, item, kind } = row
  if (kind === 'decision') return `/notifications/decisions/${encodeURIComponent(item.key || item.task_key || item.id)}/${id}/reminder`
  const category = kind === 'watched' ? 'watched' : 'requests'
  return `/notifications/${category}/${id}/reminder`
}

function InboxReceipt({ row }) {
  const { item, receipt = {} } = row
  const answer = receipt?.answer
  const note = answer?.note || item.answer
  const choice = answer?.choice || item.answer_choice
  const selectedChoices = answer?.selected_choices || item.selected_choices
  return <>
    {choice && choice !== note && <p><MarkdownInline text={choice} /></p>}
    <SelectedChoices choices={selectedChoices} />
    {note && note !== selectedChoices?.join(', ') && <Markdown text={note} />}
    {answer?.details && <Markdown text={answer.details} />}
    {answer?.event_id && <BoardLink href={eventHref(answer.event_id)}>Recorded answer</BoardLink>}
  </>
}

function InboxMessage({ row }) {
  const { item, kind } = row
  const watched = kind === 'watched'
  const headline = watched ? activityHeadline(item) : kind === 'request' ? item.reason : item.note
  const author = inboxSender(row).name || profileName(item.dri, item.dri_profile)
  const extra = watched ? activityExtraText({ note: '', ...item }, headline) : item.context?.activity_details
  const choices = kind === 'request' ? item.choices : item.context?.choices
  return (
    <div className="unified-inbox-message">
      {author && <p className="event-meta">{author}</p>}
      {kind === 'decision' ? <QuestionPrompt task={item} />
        : headline && <Markdown text={headline} relatedTasks={item.related_tasks} />}
      {extra && <Markdown text={extra} relatedTasks={item.related_tasks} />}
      {row.state !== 'history' && row.type === 'question' && choices?.length > 0 && (
        <p>Answer options · {choices.includes('Other') ? choices.join(' · ') : [...choices, 'Other'].join(' · ')}</p>
      )}
      {kind === 'request' && <AttentionImpact item={item} />}
      {kind !== 'decision' && <EvidenceLinks links={item.links} />}
      {watched && <BoardLink href={eventHref(row.id)}>View activity</BoardLink>}
      {row.state === 'history' && <InboxReceipt row={row} />}
    </div>
  )
}

function InboxItem({ row, project, verbose, onChanged, onRead, focused, revision, refreshing }) {
  const { formatTimestamp } = useTimeZone()
  const { item, kind, id, type, state } = row
  const href = itemLink(row, project)
  const [savingDate, setSavingDate] = useState(false)
  const [readReceipt, setReadReceipt] = useState(null)
  const [retryFeedback, setRetryFeedback] = useState(null)
  const readButton = useRef(null)
  const finishingRead = readReceipt != null && refreshing
  const history = state === 'history' || (readReceipt != null && !finishingRead)
  const mutation = useTransitionRequest(receipt => {
    setReadReceipt(receipt)
    onRead(row, receipt, { restoreFocus: document.activeElement === readButton.current })
    onChanged()
  })
  const reading = mutation.saving || finishingRead
  function markRead(event) {
    readButton.current = event.currentTarget
    setRetryFeedback(mutation.feedback?.error ? mutation.feedback.text : null)
    return mutation.submit(kind === 'watched'
      ? `/notifications/watched/${id}/acknowledge?view=unified`
      : `/notifications/requests/${id}/handled`, item.revision != null ? { expected_revision: item.revision } : {})
  }
  const primary = navigating => type === 'question'
    ? <BoardLink className="acknowledgment-action" href={href}>
      <Reply size={19} aria-hidden="true" />
      <span>Answer</span>
    </BoardLink>
    : <MarkReadButton className={history ? 'acknowledgment-action acknowledgment-read' : 'acknowledgment-action'}
      label={history ? 'Read' : 'Mark read'} showLabel busy={reading}
      disabled={history || reading || savingDate || navigating} onClick={markRead} />
  const defer = {
    path: reminderPath(row), saved: state === 'deferred' ? row.remind_on : undefined, disabled: reading, onSaving: setSavingDate,
    onChanged(receipt, { restoreFocus } = {}) {
      onChanged()
      onRead(row, receipt, { defer: true, restoreFocus })
    },
  }
  const actions = !history && <>
    {primary(false)}
    <ReminderDate key={row.remind_on || ''} {...defer} deferAsk acknowledgment />
  </>
  const label = receiptLabels[row.receipt?.status || readReceipt?.status] || (readReceipt ? 'Read' : 'Resolved')
  const title = item.task_title || item.title || item.label
  const compactRequest = !verbose && !focused && kind !== 'watched'
  const sender = compactRequest ? inboxSender(row) : null
  const compactUpdate = kind === 'watched' && !verbose && !focused ? briefSourceText(activityHeadline(item)) : ''
  return (
    <li className="unified-inbox-item" data-inbox-key={row.key}>
      <AcknowledgmentProgress label={finishingRead ? 'Refreshing Inbox…' : mutation.saving ? 'Marking message read…' : undefined} />
      <div className={`unified-inbox-line${compactRequest ? ' unified-inbox-line--compact' : ''}`}>
        <div className="unified-inbox-title">
          {!compactRequest && <span className="unified-inbox-type">{inboxItemType(row)}</span>}
          <TaskLink reference={item.task_key ?? item.key} id={item.task_id ?? item.id} title={title}
            publicHref={focused ? undefined : href} />
          {compactUpdate && <span className="unified-inbox-update"><MarkdownInline text={compactUpdate} links={false} /></span>}
          <span className="event-meta unified-inbox-meta">
            {compactRequest && <span>{kind === 'decision' ? 'Decision' : inboxItemType(row)}</span>}
            {history && <span>{label}</span>}
            <span className="unified-inbox-age"><ReportTime at={row.at} /></span>
            {sender?.name && <span className="unified-inbox-sender">from <InlineProfile
              name={sender.name} avatarUrl={sender.avatarUrl} /></span>}
            {state === 'deferred' && row.remind_on && <span>Deferred until <time dateTime={row.remind_on}>{deferralLabel(row.remind_on, formatTimestamp)}</time></span>}
          </span>
        </div>
        {!focused && actions && <div className="inbox-item-actions unified-inbox-actions" role="group" aria-label="Inbox actions">{actions}</div>}
      </div>
      {(verbose || focused) && <InboxMessage row={row} />}
      {focused && <InboxReceiptActions project={project} revision={revision} after={{ kind, id }}
        disabled={reading || savingDate} actionBar={history ? { primary: readReceipt ? primary : undefined } : { primary, defer }} />}
      {reading && retryFeedback && !mutation.feedback ? <p style={{ visibility: 'hidden' }}>{retryFeedback}</p>
        : <TransitionFeedback mutation={mutation} />}
    </li>
  )
}

export function FocusedInboxMessage({ eventId, project, revision, onChanged }) {
  const { formatTimestamp } = useTimeZone()
  const page = useResource(queryPath(inboxPath, { ...projectFilters(project), view: 'unified', event_id: eventId }), revision)
  const region = useRef(null)
  const [notice, setNotice] = useState(null)
  const row = page.data?.items?.[0]
  useEffect(() => {
    region.current?.focus({ preventScroll: true })
    region.current?.scrollIntoView({ block: 'start' })
  }, [eventId])

  return (
    <section className="feed-section unified-inbox" ref={region} tabIndex={-1} aria-label="Inbox message">
      <h2>Inbox message</h2>
      <ResourceStatus resource={page} label="this Inbox message" />
      {row && <ol className="unified-inbox-list" role="list">
        <InboxItem key={row.key} row={row} project={project} revision={revision} focused refreshing={page.pending} onChanged={onChanged}
          onRead={(_, receipt, { defer } = {}) => setNotice(dispositionMessage(receipt, defer, formatTimestamp))} />
      </ol>}
      {notice && <p className="section-message" role="status">{notice}</p>}
      {!row && page.data && <p className="section-message" role="status">This Inbox message is unavailable.</p>}
      <BoardLink href={projectHref('#inbox', project || 'all')}>Return to Inbox</BoardLink>
    </section>
  )
}

export default function UnifiedInbox({ params, legacyQuestions, revision, project, onChanged }) {
  const { formatTimestamp } = useTimeZone()
  const defaultType = legacyQuestions ? 'question' : ''
  const selectedType = params.get('type')
  const type = Object.hasOwn(types, selectedType) ? selectedType : defaultType
  const selectedState = params.get('state')
  const state = Object.hasOwn(states, selectedState) ? selectedState : 'open'
  const page = useLoadedPages(inboxPath, { ...projectFilters(project), view: 'unified', type: type || undefined, state, track_deadline: state !== 'history' ? 'true' : undefined }, revision,
    { keepErrorWhilePending: true })
  const { data, pending, error, retry } = page
  const retryPage = useRef(retry)
  retryPage.current = retry
  useEffect(() => {
    if (pending || error || !data?.deferral_refresh_ms) return
    const timer = window.setTimeout(() => retryPage.current(), Math.min(data.deferral_refresh_ms, 2_147_483_647))
    return () => window.clearTimeout(timer)
  }, [data, pending, error])
  const navigate = useBoardNavigation()
  const [mode, setMode] = useState('compact')
  const [notice, setNotice] = useState(null)
  const [readKeys, setReadKeys] = useState([])
  const receipt = useRef(null)
  const items = (page.data?.items || []).filter(row =>
    state === 'history' || (page.pending && !page.error) || !readKeys.includes(row.key))
  const visibleNotice = notice && !notice.awaitingRefresh ? notice : null
  useEffect(() => {
    if (notice?.awaitingRefresh && !page.pending) {
      setNotice({ ...notice, awaitingRefresh: false })
    }
  }, [notice, page.pending])
  useEffect(() => {
    if (visibleNotice?.restoreFocus && document.activeElement === document.body) {
      receipt.current?.focus({ preventScroll: true })
    }
  }, [visibleNotice])

  function changeFilter(key, value) {
    const next = new URLSearchParams(params)
    next.delete('view')
    if (value && !(key === 'state' && value === 'open')) next.set(key, value)
    else next.delete(key)
    if (key === 'state' && type) next.set('type', type)
    const href = projectHref(`#inbox?${next}`, project || 'all')
    setNotice(null)
    if (navigate) navigate(href, { reveal: false })
    else window.location.hash = href
  }

  function recordDisposition(row, receipt, { defer, restoreFocus } = {}) {
    if (!defer) setReadKeys(keys => [...keys, row.key])
    setNotice({ message: dispositionMessage(receipt, defer, formatTimestamp), awaitingRefresh: true, restoreFocus })
  }

  return (
    <section className="unified-inbox" aria-label="Inbox items">
      <div className="unified-inbox-controls">
        <div className="unified-inbox-filters">
          <label>Inbox type <select value={type} onChange={event => changeFilter('type', event.target.value)}>
            {Object.entries(types).map(([value, label]) => <option value={value} key={value}>{label}</option>)}
          </select></label>
          <label>Inbox state <select value={state} onChange={event => changeFilter('state', event.target.value)}>
            {Object.entries(states).map(([value, label]) => <option value={value} key={value}>{label}</option>)}
          </select></label>
        </div>
        <SegmentedControl label="Inbox presentation" value={mode} options={modes} onChange={setMode} />
      </div>
      {visibleNotice && <p className="section-message" role="status" ref={receipt} tabIndex={-1}>{visibleNotice.message}</p>}
      <ResourceStatus resource={page} label="your inbox" />
      {page.data && !page.error && items.length === 0 && <p className="section-message">{emptyItems[state]}</p>}
      {items.length > 0 && <ol className="unified-inbox-list" aria-label={`${states[state]} Inbox items`} role="list">
        {items.map(row => <InboxItem key={row.key} row={row} project={project} verbose={mode === 'verbose'}
          onRead={recordDisposition} onChanged={onChanged} refreshing={page.pending} />)}
      </ol>}
      <LoadMore page={page} label="inbox items" />
    </section>
  )
}
