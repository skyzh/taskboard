import React, { useContext, useLayoutEffect, useRef, useState } from 'react'
import { LoaderCircle, MailCheck } from 'lucide-react'
import { BoardLink } from './BoardNavigation.jsx'
import { request, useLoadedPages, useResource } from './data.js'
import { EvidenceLinks, LoadMore, ResourceStatus, TaskLink, eventHref, profileName, taskLabel } from './shared.jsx'
import { Markdown } from './Markdown.jsx'
import ReminderDate from './ReminderDate.jsx'
import { WaitAge } from './WaitAge.jsx'
import { ReportTime } from './ReportTime.jsx'
import RequestKind from './RequestKind.jsx'
import { BoardOutageContext } from './BoardOutage.jsx'
import { isBackendError } from './boardAvailability.js'
import { projectFilters } from './projectScope.js'
import InboxReceiptActions, { InboxReply, actionableInboxPath, attentionTicketHref } from './InboxReceiptActions.jsx'
import MarkReadButton from './MarkReadButton.jsx'
import DecisionAnswerFields, { answerIsIncomplete, emptyAnswer } from './DecisionAnswerFields.jsx'

function requestKind(item) {
  return item.intent || (item.unblocks || item.rollout_check ? 'ask' : 'request')
}

function AskReplyForm({ id, choices = [], pending, disabled, onAnswer, actions }) {
  const [answer, setAnswer] = useState(emptyAnswer)
  const [savingDefer, setSavingDefer] = useState(false)
  const incomplete = answerIsIncomplete(choices, answer)
  const edit = changes => setAnswer(current => ({ ...current, ...changes }))
  const formId = `attention-reply-${id}`
  return (
    <>
      <form id={formId} className="ownership-form ask-reply-form" data-reload-blocked={Boolean(pending || answer.choice || answer.other || answer.note)}
        onSubmit={event => {
          event.preventDefault()
          if (disabled || savingDefer || incomplete) return
          const note = answer.note.trim()
          onAnswer(answer.other ? { other: true, answer: note }
            : answer.choice ? { choice: answer.choice, ...(note && { answer: note }) } : { answer: note })
        }}>
        {choices.length > 0 ? <DecisionAnswerFields id={`ask-${id}`} choices={choices} answer={answer}
          disabled={pending} onEdit={edit} includeDetails={false} maxLength={4000} /> : <label>Reply
          <textarea name="answer" value={answer.note} rows={3} maxLength={4000} required disabled={pending}
            onChange={event => edit({ note: event.target.value })} />
        </label>}
        {!actions && <button type="submit" disabled={disabled || incomplete} aria-busy={pending || undefined}>Send reply</button>}
      </form>
      {actions && <InboxReceiptActions project={actions.project} revision={actions.revision}
        after={{ kind: 'request', id }} showNext={actions.showNext} disabled={disabled || savingDefer}
        actionBar={{
          primary: navigating => <InboxReply form={formId} busy={pending}
            disabled={disabled || savingDefer || incomplete || navigating}>{pending ? 'Recording…' : 'Reply'}</InboxReply>,
          defer: actions.defer && { ...actions.defer, disabled, onSaving: setSavingDefer },
        }} />}
    </>
  )
}

export function AttentionReceipt({ receipt, read = false }) {
  const headline = receipt.canceled_at ? `Request ${receipt.id} canceled by sender`
    : read ? `Message ${receipt.id} marked read`
      : receipt.answer ? `Ask ${receipt.id} answered` : `Request ${receipt.id} handled`
  return (
    <p className="section-message">
      <span role="status">{headline}</span> · <ReportTime at={receipt.canceled_at || receipt.handled_at} />
      {receipt.unblocked_task_id && (
        <> · Moved <TaskLink reference={receipt.unblocked_task_key} id={receipt.unblocked_task_id}
          title={receipt.unblocked_task_title} /> to Ready
          {receipt.ready_event_id && <> · <BoardLink href={eventHref(receipt.ready_event_id)}>View Ready event</BoardLink></>}
        </>
      )}
    </p>
  )
}

export function AttentionImpact({ item }) {
  const task = item.unblocks
  if (!task || item.canceled_at) return null
  if (item.handled_at && !task.ready_event_id) return null
  const link = <TaskLink reference={task.key} id={task.id} title={task.title} />
  return (
    <p className="event-meta">
      {item.handled_at
        ? <>Moved {link} to Ready · <BoardLink href={eventHref(task.ready_event_id)}>View Ready event</BoardLink></>
        : <>Unblocks {link}</>}
    </p>
  )
}

function AcknowledgmentFooter({ item, closed, readReceipt, readFyi, busy, writing, deferring, project, revision, actionableCount, onRead, onDefer, onSaving }) {
  const disabled = Boolean(closed || item.receiptOnly || writing)
  const label = item.canceled_at || readReceipt?.canceled_at ? 'Message canceled'
    : readFyi ? 'Read' : closed ? 'Already read' : 'Mark read'
  return <InboxReceiptActions project={project} revision={revision} after={{ kind: 'request', id: item.id }}
    actionableCount={actionableCount ?? null} disabled={busy || deferring} actionBar={{
      primary(navigating) {
        const cannotRead = disabled || deferring || navigating
        return <button className={readFyi ? 'acknowledgment-action acknowledgment-read' : 'acknowledgment-action'}
          type="button" aria-label={label} aria-disabled={cannotRead || undefined}
          aria-busy={busy || undefined} onClick={cannotRead ? undefined : onRead}>
          <MailCheck size={19} aria-hidden="true" />
          <span>{label}</span>
        </button>
      },
      defer: !readFyi && {
        path: `/notifications/requests/${item.id}/reminder`, saved: closed ? undefined : item.remind_on,
        disabled, onSaving, onChanged: onDefer,
      },
    }} />
}

export function useAttentionRequestsPage({ taskId, project, requestId, onlyOpen, state = 'open', readRequests = true,
  viewer }, revision) {
  return useLoadedPages(readRequests ? '/notifications/requests' : null, {
    state: taskId != null || onlyOpen ? 'open' : state,
    task_id: taskId,
    ...(requestId && { request_id: requestId }),
    ...projectFilters(taskId != null ? undefined : project),
  }, revision, { keepErrorWhilePending: taskId != null, cacheScope: viewer?.id })
}

export default function AttentionRequests(props) {
  const [selectedState, setState] = useState('open')
  const state = props.askState || selectedState
  const page = useAttentionRequestsPage({ ...props, state }, props.revision)
  return <AttentionRequestRows {...props} page={page} state={state} setState={setState} />
}

export function AttentionRequestRows({ revision, onChanged, taskId, project, requestId, onlyOpen = false, askState,
  ticketAsks, viewer, page, state, setState }) {
  const onTicket = taskId != null
  const [pending, setPending] = useState(null)
  const [notice, setNotice] = useState(null)
  const [handledIds, setHandledIds] = useState([])
  const [invalidatedPage, setInvalidatedPage] = useState(null)
  const [deferred, setDeferred] = useState(null)
  const [savingDefer, setSavingDefer] = useState(null)
  const latestPage = useRef(page.data)
  const requestFocused = useRef(false)
  const focusedSection = useRef(null)
  const retryFocus = useRef(null)
  const sharedAsks = (ticketAsks || []).filter(item => !requestId || String(item.id) === String(requestId))
  useLayoutEffect(() => {
    latestPage.current = page.data
  }, [page.data])
  useLayoutEffect(() => {
    if (retryFocus.current && !page.pending) {
      const { button, ticket } = retryFocus.current
      retryFocus.current = null
      if (!page.error && !button.isConnected && document.activeElement === document.body) {
        const target = focusedSection.current || ticket
        target?.focus({ preventScroll: true })
      }
    }
    if (requestFocused.current || !requestId || !focusedSection.current
      || (!sharedAsks.length && (page.pending || (!page.data && !page.error)))) return
    requestFocused.current = true
    focusedSection.current.focus({ preventScroll: true })
    focusedSection.current.scrollIntoView({ block: 'start' })
  }, [requestId, page.data, page.error, page.pending, sharedAsks.length])
  function requestsChanged() {
    // A reminder can finish after a background refresh replaced the old page.
    if (onTicket) setInvalidatedPage(latestPage.current)
    onChanged()
  }
  function retryRequests(event) {
    const button = event.currentTarget
    if (button === document.activeElement) retryFocus.current = { button, ticket: button.closest('.task-detail') }
    if (onTicket) setInvalidatedPage(page.data)
    page.retry()
  }
  async function handle(item, answer) {
    const { id } = item
    const kind = requestKind(item)
    const ticketFyi = onTicket && kind === 'fyi'
    setPending(id)
    if (!ticketFyi) setNotice(null)
    try {
      const action = answer === undefined ? 'handled' : 'answer'
      const path = answer !== undefined && item.can_resolve
        ? `/tasks/${encodeURIComponent(taskId)}/requests/${id}/resolve`
        : `/notifications/requests/${id}/${action}`
      const body = answer !== undefined ? answer
        : requestKind(item) === 'fyi' && item.revision != null ? { expected_revision: item.revision }
          : undefined
      const receipt = await request(path, {
        method: 'POST', body,
      })
      setHandledIds(previous => [...previous, id])
      setNotice({ receipt, kind, personal: item.assigned_to_viewer !== false })
      // The exact receipt hides the acknowledged item. Keep other cached rows while they refresh.
      if (ticketFyi) onChanged()
      else requestsChanged()
    } catch (error) {
      const conflict = error.status === 409
      setNotice({ error: error.message, id, ...(ticketFyi && { kind, conflict }) })
      if (conflict) {
        if (ticketFyi) onChanged()
        else requestsChanged()
      }
    } finally {
      setPending(null)
    }
  }
  const invalidated = onTicket && page.data != null && page.data === invalidatedPage
  const ticketError = page.error ?? (invalidated ? page.moreError : null)
  const outage = useContext(BoardOutageContext)
  const keepTicketRows = outage && page.data != null && (!ticketError || isBackendError(ticketError))
  const hideTicketRows = onTicket && !keepTicketRows && (ticketError || (invalidated && page.pending))
  const items = hideTicketRows ? [] : (page.data?.items ?? []).filter(item =>
    item.handled_at || item.canceled_at || !handledIds.includes(item.id)
    // An exact FYI link also returns the acknowledged message in its history.
    || (requestId && notice?.kind === 'fyi' && notice.receipt?.id === item.id))
  const asks = new Map(items.filter(item => requestKind(item) === 'ask').map(item => [item.id, item]))
  for (const item of sharedAsks) {
    asks.delete(item.id)
    if (item.handled_at || !handledIds.includes(item.id)) asks.set(item.id, item)
  }
  const acknowledgmentReceipt = notice?.kind !== 'ask' ? notice?.receipt : null
  const fyiRefreshing = onTicket && page.pending && notice?.kind === 'fyi'
    && (acknowledgmentReceipt || notice.conflict)
  const fyiBusy = fyiRefreshing || (pending !== null
    && items.some(item => item.id === pending && requestKind(item) === 'fyi'))
  const hasAcknowledgments = onTicket && (acknowledgmentReceipt || deferred || items.some(item => requestKind(item) !== 'ask'))
  const acknowledgmentQueue = useResource(hasAcknowledgments ? actionableInboxPath(project) : null, revision)
  const actionableCount = acknowledgmentQueue.lastError ? undefined : acknowledgmentQueue.data?.actionable_count
  if (onTicket && items.length === 0 && !asks.size && !notice && !deferred && !hideTicketRows && !requestId) return null

  if (onlyOpen && page.data && !page.error && items.length === 0 && !notice) return null

  function renderMessage(item, kind, closedAt, children) {
    return <div>
      {!onTicket && <p className="event-ticket"><TaskLink reference={item.task_key} id={item.task_id} title={item.task_title}
        publicHref={attentionTicketHref(item.task_id, item.task_key, item.id, project || 'all')} /></p>}
      <p className="event-meta">
        <RequestKind kind={kind} />
        {closedAt ? <ReportTime at={item.raised_at} /> : kind !== 'ask' || requestId
          ? <ReportTime at={item.raised_at} linked /> : <WaitAge since={item.raised_at} label="Unanswered" />}
        <span>{item.rollout_check ? 'Rollout check' : profileName(item.sender, item.sender_profile)}</span>
      </p>
      <Markdown text={item.reason} />
      <AttentionImpact item={item} />
      {item.remind_on && !item.canceled_at && <p className="event-meta">Reminder <time dateTime={item.remind_on}>{item.remind_on}</time>{askState && ' (Pacific time)'}</p>}
      <EvidenceLinks links={item.links} />
      {children}
    </div>
  }

  function renderRows(rows) {
    return rows.length > 0 && <ol className="event-list" role="list">
      {rows.map(item => {
        const kind = requestKind(item)
        const readsMessage = kind !== 'ask'
        const closedAt = item.canceled_at || item.handled_at
        const personal = item.assigned_to_viewer !== false
        const canReply = !closedAt && !readsMessage && !item.rollout_check && item.can_resolve !== false
        const questionActions = canReply && item.choices?.length > 0 && {
          project, revision, showNext: onTicket && personal,
          defer: personal && { path: `/notifications/requests/${item.id}/reminder`, saved: item.remind_on, onChanged: requestsChanged },
        }
        const closedLabel = item.resolved_by ? `Resolved by ${profileName(item.resolved_by, item.resolver_profile)}`
          : item.canceled_at ? 'Canceled by sender' : readsMessage ? 'Read' : item.answer ? 'Answered' : 'Handled'
        return (
          <li className="event-row attention-row" key={item.id}>
            {renderMessage(item, kind, closedAt, <>
              {item.can_resolve && <p className="event-meta">
                Waiting on {profileName(item.recipient, item.recipient_profile)}.{!personal && ' You can also resolve it.'}
              </p>}
              {item.answer && notice?.receipt?.id !== item.id && <Markdown text={item.answer} />}
              {canReply && <AskReplyForm
                id={item.id} choices={item.choices} pending={pending === item.id} disabled={pending !== null}
                onAnswer={answer => handle(item, answer)} actions={questionActions} />}
              {notice?.id === item.id && <p role="alert" className="section-message">{notice.error}</p>}
            </>)}
            {closedAt
              ? <span className="event-meta">{closedLabel} <ReportTime at={closedAt} /></span>
              : personal && !item.rollout_check && !questionActions && (
                <div className="inbox-item-actions attention-row-actions" role="group" aria-label="Inbox actions">
                  {readsMessage && <MarkReadButton busy={pending === item.id}
                    disabled={pending !== null} onClick={() => handle(item)} />}
                  <ReminderDate key={item.remind_on || ''} path={`/notifications/requests/${item.id}/reminder`}
                    saved={item.remind_on} deferAsk onChanged={requestsChanged} />
                  {onTicket && <InboxReceiptActions project={project} revision={revision} after={{ kind: 'request', id: item.id }}
                    disabled={pending === item.id} />}
                </div>
              )}
          </li>
        )
      })}
    </ol>
  }

  const receipt = notice?.receipt && <>
    <AttentionReceipt receipt={notice.receipt} read={notice.kind !== 'ask'} />
    {notice.receipt.resolved_by && !asks.has(notice.receipt.id) && <p className="event-meta">
      Resolved by {profileName(notice.receipt.resolved_by, viewer?.id === notice.receipt.resolved_by ? viewer : null)}
    </p>}
    {notice.receipt.answer && <Markdown text={notice.receipt.answer} />}
  </>
  const context = (
    <>
      {!onTicket && (
        <div className="request-heading">
          <h3>{askState === 'deferred' ? 'Deferred attention requests' : 'Requests'}</h3>
          {!onlyOpen && !askState && <label>Show <select value={state} onChange={event => setState(event.target.value)}>
            <option value="open">Open</option>
            <option value="deferred">Deferred</option>
            <option value="handled">Handled</option>
          </select></label>}
        </div>
      )}
      {(!onTicket || hideTicketRows || (requestId && !fyiRefreshing)) && (
        <ResourceStatus resource={onTicket ? { ...page, data: undefined, error: ticketError, retry: retryRequests } : page}
          label="attention requests" />
      )}
      {requestId && !page.pending && !ticketError && items.length === 0 && !asks.size && !notice && !deferred && (
        <p className="section-message">This request is unavailable.</p>
      )}
      {!onTicket && !onlyOpen && !page.error && page.data?.items.length === 0 && <p className="section-message">No {state} requests.</p>}
    </>
  )
  const continuation = !hideTicketRows && (
    <LoadMore page={page} label={onTicket ? `attention requests for ${taskLabel(taskId)}` : `${state} attention requests`} />
  )

  if (!onTicket) return <>{context}{receipt}{receipt && <InboxReceiptActions project={project} revision={revision} />}
    {renderRows(items)}{continuation}</>

  const askRows = [...asks.values()].sort((a, b) => b.id - a.id)
  const messages = items.filter(item => requestKind(item) !== 'ask')
  for (const id of new Set([acknowledgmentReceipt?.id, deferred?.id])) {
    if (id != null && !messages.some(item => item.id === id)) messages.push({ id, receiptOnly: true })
  }
  messages.sort((a, b) => b.id - a.id)
  function renderAcknowledgment(item) {
    const readReceipt = acknowledgmentReceipt?.id === item.id ? acknowledgmentReceipt : item.handled_at && item
    const closedAt = item.canceled_at || item.handled_at || readReceipt?.handled_at
    const readFyi = Boolean(readReceipt?.handled_at
      && (requestKind(item) === 'fyi' || (item.receiptOnly && notice?.kind === 'fyi')))
    const deferReceipt = item.receiptOnly && !readReceipt && deferred?.id === item.id ? deferred : null
    return <li className="event-row acknowledgment-row" key={item.id}>
      {!item.receiptOnly && renderMessage(item, requestKind(item), closedAt)}
      {readReceipt && <AttentionReceipt receipt={readReceipt} read />}
      {deferReceipt && <p role="status" className="section-message">
        {deferReceipt.date ? <>Deferred until <time dateTime={deferReceipt.date}>{deferReceipt.date}</time>.</> : 'Defer date cleared.'}
      </p>}
      {item.canceled_at && !readReceipt && <span className="event-meta">
        Canceled by sender <ReportTime at={closedAt} />
      </span>}
      {notice?.id === item.id && notice.kind !== 'fyi' && <p role="alert" className="section-message">{notice.error}</p>}
      <AcknowledgmentFooter item={item} closed={Boolean(closedAt || readReceipt)} readReceipt={readReceipt} readFyi={readFyi}
        project={project} revision={revision} actionableCount={actionableCount} busy={pending === item.id}
        writing={pending !== null || (fyiRefreshing && notice.conflict && notice.id === item.id)
          || (savingDefer !== null && savingDefer !== item.id)}
        deferring={savingDefer === item.id} onRead={() => handle(item)}
        onSaving={saving => setSavingDefer(saving ? item.id : null)}
        onDefer={receipt => {
          setDeferred({ id: item.id, date: receipt.remind_on })
          requestsChanged()
        }} />
    </li>
  }
  const focusedAsk = Boolean(requestId && (asks.size || notice?.kind === 'ask'))
  return <>
    {(asks.size > 0 || notice?.kind === 'ask') && (
      <section className="ticket-focus ticket-attention" aria-label="Ask"
        id="ticket-ask" ref={focusedAsk ? focusedSection : null} tabIndex={focusedAsk ? -1 : undefined}>
        <h2>Ask</h2>
        {focusedAsk && context}
        {notice?.kind === 'ask' && receipt}
        {renderRows(askRows)}
        {(notice?.kind === 'ask' && receipt && notice.personal
          || focusedAsk && askRows.some(item => item.assigned_to_viewer !== false && (item.handled_at || item.canceled_at)))
          && <InboxReceiptActions project={project} revision={revision} />}
      </section>
    )}
    {(messages.length > 0 || (requestId && !focusedAsk) || hideTicketRows || (notice?.kind === 'fyi' && notice.error)) && (
      <section className="ticket-focus ticket-attention ticket-acknowledgment" aria-label="Acknowledgment"
        id="ticket-acknowledgment" ref={requestId && !focusedAsk ? focusedSection : null}
        tabIndex={requestId && !focusedAsk ? -1 : undefined}>
        <h2>Acknowledgment</h2>
        <span className="acknowledgment-status" role="status">
          {fyiBusy && <>
            <LoaderCircle size={16} aria-hidden="true" />
            <span className="visually-hidden">{fyiRefreshing ? 'Refreshing FYI messages…' : 'Marking FYI read…'}</span>
          </>}
        </span>
        {context}
        {messages.length > 0 && <ol className="event-list" role="list">{messages.map(renderAcknowledgment)}</ol>}
        {notice?.kind === 'fyi' && notice.error && <p role="alert" className="section-message">{notice.error}</p>}
      </section>
    )}
    {continuation}
  </>
}
