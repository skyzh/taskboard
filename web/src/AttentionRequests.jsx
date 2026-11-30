import React, { useContext, useLayoutEffect, useRef, useState } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { request, useLoadedPages } from './data.js'
import { EvidenceLinks, LoadMore, ResourceStatus, TaskLink, Timestamp, eventHref, profileName, taskLabel } from './shared.jsx'
import { Markdown } from './Markdown.jsx'
import ReminderDate from './ReminderDate.jsx'
import { WaitAge } from './WaitAge.jsx'
import { ReportTime } from './ReportTime.jsx'
import RequestKind from './RequestKind.jsx'
import { BoardOutageContext } from './BoardOutage.jsx'
import { isBackendError } from './boardAvailability.js'
import { projectFilters } from './projectScope.js'
import InboxReceiptActions, { attentionTicketHref } from './InboxReceiptActions.jsx'
import MarkReadButton from './MarkReadButton.jsx'

function requestKind(item) {
  return item.intent || (item.unblocks || item.rollout_check ? 'ask' : 'request')
}

function AskReplyForm({ pending, disabled, onAnswer }) {
  const [answer, setAnswer] = useState('')
  return (
    <form className="ownership-form ask-reply-form" data-reload-blocked={pending || answer !== ''}
      onSubmit={event => {
        event.preventDefault()
        if (!disabled && answer.trim()) onAnswer(answer.trim())
      }}>
      <label>Reply
        <textarea name="answer" value={answer} rows={3} maxLength={4000} required disabled={pending}
          onChange={event => setAnswer(event.target.value)} />
      </label>
      <button type="submit" disabled={disabled || !answer.trim()} aria-busy={pending || undefined}>Send reply</button>
    </form>
  )
}

export function AttentionReceipt({ receipt, read = false }) {
  const headline = receipt.canceled_at ? `Request ${receipt.id} canceled by sender`
    : read ? `Message ${receipt.id} marked read`
      : receipt.answer ? `Ask ${receipt.id} answered` : `Request ${receipt.id} handled`
  return (
    <p role="status" className="section-message">
      {headline} · <Timestamp at={receipt.canceled_at || receipt.handled_at} />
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

export default function AttentionRequests({ revision, onChanged, taskId, project, requestId, onlyOpen = false, askState, decision, readRequests = true }) {
  const onTicket = taskId != null
  const [selectedState, setState] = useState('open')
  const state = askState || selectedState
  const [pending, setPending] = useState(null)
  const [notice, setNotice] = useState(null)
  const [handledIds, setHandledIds] = useState([])
  const [invalidatedPage, setInvalidatedPage] = useState(null)
  const page = useLoadedPages(readRequests ? '/notifications/requests' : null, {
    state: onTicket || onlyOpen ? 'open' : state,
    task_id: taskId,
    ...(requestId && { request_id: requestId }),
    ...projectFilters(onTicket ? undefined : project),
  }, revision)
  const latestPage = useRef(page.data)
  const requestFocused = useRef(false)
  const focusedSection = useRef(null)
  useLayoutEffect(() => {
    latestPage.current = page.data
  }, [page.data])
  useLayoutEffect(() => {
    if (requestFocused.current || !requestId || !focusedSection.current || page.pending || (!page.data && !page.error)) return
    requestFocused.current = true
    focusedSection.current.focus({ preventScroll: true })
    focusedSection.current.scrollIntoView({ block: 'start' })
  }, [requestId, page.data, page.error, page.pending])
  function requestsChanged() {
    // A reminder can finish after a background refresh replaced the old page.
    if (onTicket) setInvalidatedPage(latestPage.current)
    onChanged()
  }
  function retryRequests() {
    if (onTicket) setInvalidatedPage(page.data)
    page.retry()
  }
  async function handle(item, answer) {
    const { id } = item
    setPending(id)
    setNotice(null)
    try {
      const action = answer === undefined ? 'handled' : 'answer'
      const receipt = await request(`/notifications/requests/${id}/${action}`, {
        method: 'POST', ...(answer !== undefined && { body: { answer } }),
      })
      setHandledIds(previous => [...previous, id])
      setNotice({ receipt, kind: requestKind(item) })
      requestsChanged()
    } catch (error) {
      setNotice({ error: error.message, id })
      if (error.status === 409) requestsChanged()
    } finally {
      setPending(null)
    }
  }
  const invalidated = onTicket && page.data != null && page.data === invalidatedPage
  const ticketError = page.error ?? (invalidated ? page.moreError : null)
  const outage = useContext(BoardOutageContext)
  const keepTicketRows = outage && page.data != null && (!ticketError || isBackendError(ticketError))
  const hideTicketRows = onTicket && !keepTicketRows && (ticketError || (invalidated && page.pending))
  const items = hideTicketRows ? [] : (page.data?.items ?? []).filter(item => item.handled_at || item.canceled_at || !handledIds.includes(item.id))
  if (onTicket && !decision && items.length === 0 && !notice && !hideTicketRows && !requestId) return null

  if (onlyOpen && page.data && !page.error && items.length === 0 && !notice) return null

  function renderRows(rows) {
    return rows.length > 0 && <ol className="event-list" role="list">
      {rows.map(item => {
        const kind = requestKind(item)
        const readsMessage = kind !== 'ask'
        const closedAt = item.canceled_at || item.handled_at
        const closedLabel = item.canceled_at ? 'Canceled by sender' : readsMessage ? 'Read' : item.answer ? 'Answered' : 'Handled'
        return (
          <li className="event-row attention-row" key={item.id}>
            <div>
              {!onTicket && <p className="event-ticket"><TaskLink reference={item.task_key} id={item.task_id} title={item.task_title}
                publicHref={attentionTicketHref(item.task_id, item.task_key, item.id, project || 'all')} /></p>}
              <p className="event-meta">
                <RequestKind kind={kind} />
                {closedAt ? <Timestamp at={item.raised_at} /> : kind !== 'ask' || requestId
                  ? <ReportTime at={item.raised_at} linked /> : <WaitAge since={item.raised_at} label="Unanswered" />}
                <span>{item.rollout_check ? 'Rollout check' : profileName(item.sender, item.sender_profile)}</span>
              </p>
              <Markdown text={item.reason} />
              <AttentionImpact item={item} />
              {item.remind_on && !item.canceled_at && <p className="event-meta">Reminder <time dateTime={item.remind_on}>{item.remind_on}</time>{askState && ' (Pacific time)'}</p>}
              <EvidenceLinks links={item.links} />
              {item.answer && notice?.receipt?.id !== item.id && <Markdown text={item.answer} />}
              {!closedAt && !readsMessage && !item.rollout_check && <AskReplyForm
                pending={pending === item.id} disabled={pending !== null} onAnswer={answer => handle(item, answer)} />}
            </div>
            {closedAt
              ? <span className="event-meta">{closedLabel} <Timestamp at={closedAt} /></span>
              : !item.rollout_check && (
                <div className="inbox-item-actions attention-row-actions" role="group" aria-label="Inbox actions">
                  {notice?.id === item.id && <p role="alert" className="section-message">{notice.error}</p>}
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
    {notice.receipt.answer && <Markdown text={notice.receipt.answer} />}
    <InboxReceiptActions project={project} revision={revision} />
  </>
  const openedClosedRequest = requestId && !notice && items.some(item => item.handled_at || item.canceled_at)
    && <InboxReceiptActions project={project} revision={revision} />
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
      {(!onTicket || hideTicketRows || requestId) && (
        <ResourceStatus resource={onTicket ? { ...page, data: undefined, error: ticketError, retry: retryRequests } : page}
          label="attention requests" />
      )}
      {requestId && !page.pending && !ticketError && items.length === 0 && !notice && (
        <p className="section-message">This request is unavailable.</p>
      )}
      {!onTicket && !onlyOpen && !page.error && page.data?.items.length === 0 && <p className="section-message">No {state} requests.</p>}
    </>
  )
  const continuation = !hideTicketRows && (
    <LoadMore page={page} label={onTicket ? `attention requests for ${taskLabel(taskId)}` : `${state} attention requests`} />
  )

  if (!onTicket) return <>{context}{receipt}{renderRows(items)}{continuation}</>

  const asks = items.filter(item => requestKind(item) === 'ask')
  const messages = items.filter(item => requestKind(item) !== 'ask')
  const focusedAsk = Boolean(requestId && (asks.length > 0 || notice?.kind === 'ask'))
  return <>
    {(decision || asks.length > 0 || notice?.kind === 'ask') && (
      <section className="ticket-focus ticket-attention" aria-label="Ask"
        id="ticket-ask" ref={focusedAsk ? focusedSection : null} tabIndex={focusedAsk ? -1 : undefined}>
        <h2>Ask</h2>
        {decision}
        {focusedAsk && context}
        {notice?.kind === 'ask' && receipt}
        {renderRows(asks)}
        {focusedAsk && openedClosedRequest}
      </section>
    )}
    {(messages.length > 0 || (receipt && notice.kind !== 'ask') || (requestId && !focusedAsk) || hideTicketRows) && (
      <section className="ticket-focus ticket-attention" aria-label="Acknowledgment"
        id="ticket-acknowledgment" ref={requestId && !focusedAsk ? focusedSection : null}
        tabIndex={requestId && !focusedAsk ? -1 : undefined}>
        <h2>Acknowledgment</h2>
        {context}
        {notice?.kind !== 'ask' && receipt}
        {renderRows(messages)}
        {!focusedAsk && openedClosedRequest}
      </section>
    )}
    {continuation}
  </>
}
