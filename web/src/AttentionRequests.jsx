import { FyiHistory, FyiSuggestion, useFyiDrafts } from './FyiSuggestion.jsx'
import OriginalQuestion from './OriginalQuestion.jsx'
import React, { useContext, useEffect, useLayoutEffect, useRef, useState } from 'react'
import AcknowledgmentProgress from './AcknowledgmentProgress.jsx'
import { useAnswerCelebrations } from './AnswerCelebrations.jsx'
import { BackLink, BoardLink } from './BoardNavigation.jsx'
import { request, useLoadedPages, useResource } from './data.js'
import { EvidenceLinks, LoadMore, ResourceStatus, TaskLink, eventHref, profileName, taskHref, taskLabel, useSignInHref } from './shared.jsx'
import { Markdown, MarkdownInline } from './Markdown.jsx'
import ReminderDate from './ReminderDate.jsx'
import { deferralDeadline, deferralLabel } from './inboxDeferrals.js'
import { useTimeZone } from './timeZone.js'
import { WaitAge } from './WaitAge.jsx'
import { ReportTime } from './ReportTime.jsx'
import { RequestMetadata, RequestParticipant, TicketAskMetadata } from './RequestMetadata.jsx'
import { BoardOutageContext } from './BoardOutage.jsx'
import { isBackendError } from './boardAvailability.js'
import { projectFilters, projectHref } from './projectScope.js'
import InboxReceiptActions, { InboxReply, actionableInboxPath, attentionTicketHref, useInboxAdvance } from './InboxReceiptActions.jsx'
import MarkReadButton from './MarkReadButton.jsx'
import DecisionAnswerFields, { SelectedChoices, answerIsIncomplete, answerSelection, emptyAnswer } from './DecisionAnswerFields.jsx'
import { textLengthWarning } from './TransitionFeedback.jsx'

function requestKind(item) {
  if (item.audience === 'team') return 'ask'
  return item.intent || (item.unblocks || item.rollout_check ? 'ask' : 'request')
}

function recipientAsk(item) {
  return requestKind(item) === 'ask' && item.assigned_to_viewer !== false && !item.rollout_check
    && !item.handled_at && !item.canceled_at
}

export function AskReplyForm({ id, choices = [], multiple, pending, disabled, onAnswer, onEdit, actions,
  resetKey }) {
  const form = useRef(null)
  const [answer, setAnswer] = useState(emptyAnswer)
  const [savingDefer, setSavingDefer] = useState(false)
  useEffect(() => {
    if (!resetKey) return
    form.current?.reset()
    setAnswer(emptyAnswer)
  }, [resetKey])
  const incomplete = answerIsIncomplete(choices, answer, multiple)
  const edit = changes => {
    onEdit()
    setAnswer(current => ({ ...current, ...changes }))
  }
  const formId = `attention-reply-${id}`
  return (
    <>
      <form id={formId} ref={form} className="ownership-form ask-reply-form"
        data-reload-blocked={Boolean(pending || answer.choice || answer.selectedChoices.length || answer.other || answer.note)}
        onSubmit={event => {
          event.preventDefault()
          if (pending || disabled || savingDefer || incomplete) return
          const note = answer.note
          const body = { ...answerSelection(choices, answer, multiple),
            ...((answer.other || !choices.length || note.trim()) && { answer: note }) }
          onAnswer(body, event.nativeEvent.submitter?.dataset.inboxAdvance === 'true')
        }}>
        {choices.length > 0 ? <DecisionAnswerFields id={`ask-${id}`} choices={choices} multiple={multiple} answer={answer}
          disabled={pending} onEdit={edit} includeDetails={false} /> : <label>Reply
          <textarea name="answer" value={answer.note} rows={3} required disabled={pending}
            onChange={event => edit({ note: event.target.value })} />
        </label>}
        {!actions && <InboxReply disabled={incomplete || disabled} busy={pending}>Send reply</InboxReply>}
      </form>
      {actions && <InboxReceiptActions project={actions.project} revision={actions.revision}
        after={{ kind: 'request', id }} pass={actions.inboxPass} showNext={actions.showNext} disabled={disabled || savingDefer}
        actionBar={{
          primary: navigating => <InboxReply form={formId} busy={pending}
            disabled={disabled || savingDefer || incomplete || navigating}>{pending ? 'Recording…' : 'Reply'}</InboxReply>,
          advance: { label: 'Reply and next', form: formId, disabled: disabled || savingDefer || incomplete },
          defer: actions.defer && { ...actions.defer, disabled, onSaving: setSavingDefer },
        }} />}
    </>
  )
}

export function AttentionAnswer({ item }) {
  return <>
    {item.answer_choice && item.answer_choice !== item.answer && <p><MarkdownInline text={item.answer_choice} links={false} /></p>}
    <SelectedChoices choices={item.selected_choices} />
    {item.answer && item.answer !== item.selected_choices?.join(', ') && <Markdown text={item.answer} />}
  </>
}

export function AttentionReceipt({ receipt, read = false }) {
  const headline = receipt.canceled_at ? `Request ${receipt.id} canceled by sender`
    : receipt.suggestion ? 'Suggestion sent'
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

function AcknowledgmentFooter({ item, draft, closed, readReceipt, readFyi, busy, writing, deferring, project, revision,
  actionableCount, inboxPass, onRead, onReadNext, onDefer, onSaving }) {
  const disabled = Boolean(closed || item.receiptOnly || writing)
  const label = item.canceled_at || readReceipt?.canceled_at ? 'Message canceled'
    : readFyi ? 'Read' : closed ? 'Already read' : draft.label
  return <InboxReceiptActions project={project} revision={revision} after={{ kind: 'request', id: item.id }}
    pass={inboxPass} actionableCount={actionableCount ?? null} disabled={busy || deferring} actionBar={{
      keepReadSlot: readFyi,
      primary(navigating) {
        const cannotRead = draft.stale || disabled || deferring || navigating
        return <MarkReadButton className={readFyi ? 'acknowledgment-action acknowledgment-read' : 'acknowledgment-action'}
          label={label} showLabel disabled={cannotRead} busy={busy} onClick={onRead} />
      },
      defer: !readFyi && {
        path: `/notifications/requests/${item.id}/reminder`, saved: closed ? undefined : item.remind_on,
        disabled, onSaving, onChanged: onDefer,
      },
      advance: !closed && !item.receiptOnly && requestKind(item) === 'fyi' && {
        label: draft.suggesting ? 'Suggest and next' : 'Read and next', disabled: draft.stale || disabled || deferring, onClick: onReadNext,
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

function AttentionRow({ summary, status, children }) {
  return <li className="event-row attention-row">
    {summary ? <details className="past-ask">
      <summary>
        <span className="past-ask-title"><MarkdownInline text={summary} links={false} /></span>
        <span className="event-meta">{status}</span>
      </summary>
      {children}
    </details> : children}
  </li>
}

export function AttentionRequestRows({ revision, onChanged, taskId, project, requestId, onlyOpen = false, askState,
  ticketAsks, viewer, page, state, setState, inboxPass }) {
  const { formatTimestamp } = useTimeZone()
  const signIn = useSignInHref(requestId ? attentionTicketHref(taskId, null, requestId, project)
    : taskId != null ? taskHref(taskId) : '#inbox')
  const { celebrate } = useAnswerCelebrations()
  const onTicket = taskId != null
  const [pending, setPending] = useState(null)
  const [notice, setNotice] = useState(null)
  const [handledIds, setHandledIds] = useState([])
  const [invalidatedPage, setInvalidatedPage] = useState(null)
  const [deferred, setDeferred] = useState(null)
  const [savingDefer, setSavingDefer] = useState(null)
  const [deadlineTick, refreshDeadline] = useState(0)
  const fyiDraft = useFyiDrafts(viewer?.id)
  const pendingWrite = useRef(false)
  const advanceInbox = useInboxAdvance(project, requestId ?? taskId, inboxPass)
  const latestPage = useRef(page.data)
  const requestFocused = useRef(false)
  const focusedSection = useRef(null)
  const retryFocus = useRef(null)
  const advanceFocus = useRef(null)
  const sharedAsks = (ticketAsks || []).filter(item => !requestId || String(item.id) === String(requestId))
  useLayoutEffect(() => {
    latestPage.current = page.data
  }, [page.data])
  useLayoutEffect(() => {
    const origin = advanceFocus.current
    if (!origin || page.pending || pending !== null || notice?.receipt?.id !== origin.id) return
    advanceFocus.current = null
    if (!origin.button.isConnected && document.activeElement === document.body) {
      origin.row?.querySelector('button.acknowledgment-read')?.focus({ preventScroll: true })
    }
  }, [notice, page.pending, pending])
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
  async function handle(item, answer, advance = false) {
    if (pendingWrite.current) return
    pendingWrite.current = true
    const { id } = item
    const kind = requestKind(item)
    const ticketFyi = onTicket && kind === 'fyi'
    const replyFocus = kind === 'ask' ? document.activeElement : null
    setPending(id)
    if (!ticketFyi) setNotice(null)
    try {
      const action = answer !== undefined ? 'answer' : 'handled'
      const receiptQuery = action === 'handled' && kind === 'fyi' ? '?include=read_receipt' : ''
      const path = answer !== undefined && item.can_resolve
        ? `/tasks/${encodeURIComponent(taskId)}/requests/${id}/resolve`
        : `/notifications/requests/${id}/${action}${receiptQuery}`
      const body = answer !== undefined ? answer
        : kind === 'fyi' && item.revision != null ? fyiDraft(item).body
          : undefined
      const receipt = await request(path, {
        method: 'POST', body,
      })
      if (kind === 'fyi') fyiDraft(item).update('')
      if (kind === 'fyi' && receipt.newly_acknowledged === true) celebrate()
      if (replyFocus && document.activeElement === replyFocus) replyFocus.closest('#ticket-ask')?.focus({ preventScroll: true })
      setHandledIds(previous => [...previous, id])
      setNotice({ receipt, kind, advance, personal: item.assigned_to_viewer !== false,
        ...(ticketFyi && notice?.id === id && notice.error && { previousError: notice.error }) })
      // The exact receipt hides the acknowledged item. Keep other cached rows while they refresh.
      if (onTicket) onChanged()
      else requestsChanged()
      if (advance && receipt.handled_at && !receipt.canceled_at) await advanceInbox({ kind: 'request', id })
    } catch (error) {
      const conflict = error.status === 409
      advanceFocus.current = null
      const needsReason = error.reasonedOverride?.flag === 'force_text'
      const warning = answer && (needsReason ? textLengthWarning(error) || error.message
        : !answer.force_text && textLengthWarning(error))
      setNotice({ error: warning || error.message, id, ...(ticketFyi && { kind, conflict }),
        ...(warning && { confirmation: { answer, advance, needsReason, reason: '' } }) })
      if (conflict) {
        if (ticketFyi) onChanged()
        else requestsChanged()
      }
    } finally {
      pendingWrite.current = false
      setPending(null)
    }
  }
  const invalidated = onTicket && page.data != null && page.data === invalidatedPage
  const ticketError = page.error ?? (invalidated ? page.moreError : null)
  const outage = useContext(BoardOutageContext)
  const keepTicketRows = outage && page.data != null && (!ticketError || isBackendError(ticketError))
  const hideTicketRows = onTicket && !keepTicketRows && (ticketError || (invalidated && page.pending))
  const acknowledgmentReceipt = notice?.kind !== 'ask' ? notice?.receipt : null
  const fyiRefreshing = onTicket && page.pending && notice?.kind === 'fyi'
    && (acknowledgmentReceipt || notice.conflict)
  const items = hideTicketRows ? [] : (page.data?.items ?? []).filter(item =>
    item.handled_at || item.canceled_at || !handledIds.includes(item.id)
    // Leave the old row in place until refresh. An exact link also includes read history.
    || ((fyiRefreshing || requestId) && notice?.kind === 'fyi' && acknowledgmentReceipt?.id === item.id))
  const asks = new Map(items.filter(item => requestKind(item) === 'ask').map(item => [item.id, item]))
  for (const item of sharedAsks) {
    asks.delete(item.id)
    const settled = item.audience === 'team' && notice?.receipt?.id === item.id ? notice.receipt : null
    if (settled || item.handled_at || !handledIds.includes(item.id)) asks.set(item.id, settled ? { ...item, ...settled } : item)
  }
  const now = Date.now()
  const visibleAsks = [...asks.values()].filter(item => recipientAsk(item) && item.remind_on)
  const deferredAsks = new Map(visibleAsks.map(item => [item.id, deferralDeadline(item.remind_on)])
    .filter(([, deadline]) => deadline > now))
  const nextDeadline = Math.min(...deferredAsks.values())
  useEffect(() => {
    if (!Number.isFinite(nextDeadline)) return
    const timer = window.setTimeout(() => refreshDeadline(tick => tick + 1),
      Math.min(nextDeadline - Date.now(), 2_147_483_647))
    return () => window.clearTimeout(timer)
  }, [nextDeadline, deadlineTick])
  const fyiBusy = fyiRefreshing || (pending !== null
    && items.some(item => item.id === pending && requestKind(item) === 'fyi'))
  const askWriting = pending !== null && asks.has(pending)
  const fyiError = notice?.kind === 'fyi' && (notice.error || (fyiRefreshing && notice.previousError))
  const hasAcknowledgments = onTicket && (acknowledgmentReceipt || deferred || items.some(item => requestKind(item) !== 'ask'))
  const acknowledgmentQueue = useResource(hasAcknowledgments ? actionableInboxPath(project, { pass: inboxPass }) : null, revision)
  const actionableCount = acknowledgmentQueue.lastError ? undefined : acknowledgmentQueue.data?.actionable_count
  if (onTicket && items.length === 0 && !asks.size && !notice && !deferred && !hideTicketRows && !requestId) return null

  if (onlyOpen && page.data && !page.error && items.length === 0 && !notice) return null

  function renderMessage(item, kind, closedAt, children) {
    const team = item.audience === 'team'
    const answered = kind === 'ask' && item.answer
    const waitingQuestion = onTicket && !team && !closedAt && kind === 'ask' && item.can_resolve && item.choices?.length > 0
    return <div>
      {!onTicket && <p className="event-ticket"><TaskLink reference={item.task_key} id={item.task_id} title={item.task_title}
        publicHref={attentionTicketHref(item.task_id, item.task_key, item.id, project || 'all')} /></p>}
      <p className="event-meta">
        <RequestMetadata kind={kind} hasChoices={item.choices?.length > 0}
          time={!waitingQuestion && (closedAt || (onTicket && kind !== 'ask') ? <ReportTime at={item.raised_at} />
            : kind !== 'ask' || requestId ? <ReportTime at={item.raised_at} linked />
            : <WaitAge since={item.raised_at} label="Unanswered" />)}>
          {item.rollout_check ? <span>Rollout check</span>
            : <RequestParticipant identity={item.sender} profile={item.sender_profile} />}
          {team && <span>Team{item.project && ` · ${item.project}`}</span>}
          {item.edited && <span>Edited</span>}
        </RequestMetadata>
      </p>
      {onTicket && kind === 'ask' && !closedAt && <TicketAskMetadata row={item} />}
      {deferredAsks.has(item.id) && recipientAsk(item) && <p className="attention-deferral" role="status">
        <strong>Deferred until</strong> <time dateTime={item.remind_on}>{deferralLabel(item.remind_on, formatTimestamp)}</time>
      </p>}
      {answered
        ? <OriginalQuestion question={item} />
        : <Markdown text={item.reason} />}
      <FyiHistory text={item.suggestion} />
      <AttentionImpact item={item} />
      {item.remind_on && !item.canceled_at && !recipientAsk(item) && <p className="event-meta">
        Reminder <time dateTime={item.remind_on}>{item.remind_on.length === 10 ? item.remind_on
          : deferralLabel(item.remind_on, formatTimestamp)}</time>{askState && item.remind_on.length === 10 && ' (Pacific time)'}
      </p>}
      {!answered && <EvidenceLinks links={item.links} />}
      {children}
    </div>
  }

  function renderRows(rows) {
    return rows.length > 0 && <ol className="event-list" role="list">
      {rows.map((item, index) => {
        const kind = requestKind(item)
        const readsMessage = kind !== 'ask'
        const closedAt = item.canceled_at || item.handled_at
        const team = item.audience === 'team'
        const personal = !team && item.assigned_to_viewer !== false
        const isDeferred = recipientAsk(item) && deferredAsks.has(item.id)
        const saved = !recipientAsk(item) || isDeferred ? item.remind_on : undefined
        const canReply = !closedAt && !readsMessage && !item.rollout_check && item.can_resolve !== false
        const questionActions = !team && canReply && item.choices?.length > 0 && {
          project, revision, inboxPass, showNext: onTicket && personal,
          defer: personal && { path: `/notifications/requests/${item.id}/reminder`, saved, onChanged: requestsChanged },
        }
        const resolver = item.resolver_profile || (viewer?.id === item.resolved_by ? viewer : null)
        const closedLabel = item.resolved_by ? `Resolved by ${profileName(item.resolved_by, resolver)}`
          : item.canceled_at ? 'Canceled by sender' : readsMessage ? 'Read' : item.answer ? 'Answered' : 'Handled'
        return (
          <AttentionRow key={item.id} summary={onTicket && kind === 'ask' && index > 0 && closedAt && !item.answer ? item.reason : null}
            status={closedLabel}>
            {renderMessage(item, kind, closedAt, <>
              {!team && item.can_resolve && !isDeferred && <p className="event-meta">
                Waiting on {profileName(item.recipient, item.recipient_profile)}
                {onTicket && !closedAt && item.choices?.length > 0 && <> · <ReportTime at={item.raised_at} /></>}
                {!personal && '. You can also resolve it.'}
              </p>}
              {team && !closedAt && viewer?.kind === 'portal' && <p><a href={signIn}>Sign in to answer</a></p>}
              {notice?.receipt?.id !== item.id && <AttentionAnswer item={item} />}
              {canReply && <AskReplyForm
                id={item.id} choices={item.choices} multiple={item.selection_mode === 'multiple'} pending={pending === item.id}
                disabled={pending !== null || (notice?.id === item.id && Boolean(notice.confirmation))}
                onEdit={() => {
                  if (notice?.id === item.id && notice.confirmation) setNotice(null)
                }}
                onAnswer={(answer, advance) => handle(item, answer, advance)} actions={questionActions} />}
              {personal && !closedAt && kind === 'fyi' && <FyiSuggestion draft={fyiDraft(item)} disabled={pending !== null} />}
              {notice?.id === item.id && <p role="alert" className="section-message">{notice.error}</p>}
              {canReply && notice?.id === item.id && notice.confirmation && <>
                {notice.confirmation.needsReason && <label>Reason for keeping the full text
                  <textarea rows={2} value={notice.confirmation.reason} onChange={event => {
                    const reason = event.target.value
                    setNotice(previous => ({ ...previous, confirmation: { ...previous.confirmation, reason } }))
                  }} />
                </label>}
                <button type="button" disabled={pending !== null
                  || (notice.confirmation.needsReason && !notice.confirmation.reason.trim())} onClick={() =>
                  handle(item, { ...notice.confirmation.answer, force_text: true,
                    ...(notice.confirmation.needsReason && { force_text_reason: notice.confirmation.reason.trim() }),
                  }, notice.confirmation.advance)}>
                  Keep full text
                </button>
                <button type="button" disabled={pending !== null} onClick={event => {
                  event.currentTarget.closest('.attention-row')?.querySelector('.ask-reply-form textarea')?.focus()
                  setNotice(null)
                }}>Edit text</button>
              </>}
            </>)}
            {closedAt
              ? <span className="event-meta">{closedLabel} <ReportTime at={closedAt} /></span>
              : personal && !item.rollout_check && !questionActions && (
                <div className="inbox-item-actions attention-row-actions" role="group" aria-label="Inbox actions">
                  {readsMessage && <MarkReadButton busy={pending === item.id}
                    label={fyiDraft(item).label} showLabel={fyiDraft(item).enabled}
                    disabled={pending !== null || fyiDraft(item).stale} onClick={() => handle(item)} />}
                  <ReminderDate key={saved || ''} path={`/notifications/requests/${item.id}/reminder`}
                    saved={saved} deferAsk onChanged={requestsChanged} />
                  {onTicket && <InboxReceiptActions project={project} revision={revision} after={{ kind: 'request', id: item.id }}
                    pass={inboxPass} disabled={pending === item.id} />}
                </div>
              )}
          </AttentionRow>
        )
      })}
    </ol>
  }

  const receipt = notice?.receipt && <>
    <AttentionReceipt receipt={notice.receipt} read={notice.kind !== 'ask'} />
    {notice.receipt.resolved_by && !asks.has(notice.receipt.id) && <p className="event-meta">
      Resolved by {profileName(notice.receipt.resolved_by, viewer?.id === notice.receipt.resolved_by ? viewer : null)}
    </p>}
    <AttentionAnswer item={notice.receipt} />
  </>
  const returnToInbox = !inboxPass && notice?.advance && pending === null && <BackLink className="decision-return"
    href={projectHref('#inbox', project || 'all')}>Return to Inbox</BackLink>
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
      {(!onTicket || ticketError) && (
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
    const refreshingThisItem = fyiRefreshing && acknowledgmentReceipt?.id === item.id
    const readReceipt = acknowledgmentReceipt?.id === item.id && !refreshingThisItem ? acknowledgmentReceipt : item.handled_at && item
    const closedAt = item.canceled_at || item.handled_at || readReceipt?.handled_at
    const readFyi = Boolean(readReceipt?.handled_at
      && (requestKind(item) === 'fyi' || (item.receiptOnly && notice?.kind === 'fyi')))
    const deferReceipt = item.receiptOnly && !readReceipt && deferred?.id === item.id ? deferred : null
    return <li className="event-row acknowledgment-row" key={item.id}>
      {!item.receiptOnly && renderMessage(item, requestKind(item), closedAt)}
      {deferReceipt && <p role="status" className="section-message">
        {deferReceipt.date ? <>Deferred until <time dateTime={deferReceipt.date}>{deferralLabel(deferReceipt.date, formatTimestamp)}</time>.</> : 'Returned to Inbox.'}
      </p>}
      {item.canceled_at && !readReceipt && <span className="event-meta">
        Canceled by sender <ReportTime at={closedAt} />
      </span>}
      {notice?.id === item.id && notice.kind !== 'fyi' && <p role="alert" className="section-message">{notice.error}</p>}
      {!closedAt && !item.receiptOnly && requestKind(item) === 'fyi' &&
        <FyiSuggestion draft={fyiDraft(item)} disabled={pending !== null || savingDefer !== null || refreshingThisItem} />}
      <AcknowledgmentFooter item={item} draft={fyiDraft(item)} closed={Boolean(closedAt || readReceipt)} readReceipt={readReceipt} readFyi={readFyi}
        project={project} revision={revision} inboxPass={inboxPass} actionableCount={actionableCount} busy={pending === item.id}
        writing={pending !== null || refreshingThisItem || (fyiRefreshing && notice.conflict && notice.id === item.id)
          || (savingDefer !== null && savingDefer !== item.id)}
        deferring={savingDefer === item.id} onRead={() => handle(item)}
        onReadNext={event => {
          const button = event.currentTarget
          if (button === document.activeElement) advanceFocus.current = { id: item.id, button, row: button.closest('li') }
          return handle(item, undefined, true)
        }}
        onSaving={saving => setSavingDefer(saving ? item.id : null)}
        onDefer={receipt => {
          setDeferred({ id: item.id, date: receipt.remind_on })
          requestsChanged()
        }} />
      {readReceipt && <AttentionReceipt receipt={readReceipt} read />}
      {readReceipt && notice?.receipt?.id === item.id && returnToInbox}
    </li>
  }
  const focusedAsk = Boolean(requestId && (asks.size || notice?.kind === 'ask'))
  const showAcknowledgment = messages.length > 0 || (!focusedAsk && (requestId || hideTicketRows))
    || (notice?.kind === 'fyi' && notice.error)
  const loadingRequests = page.pending && !asks.size && !items.length && (page.data == null || hideTicketRows)
  return <>
    {(asks.size > 0 || notice?.kind === 'ask') && (
      <section className="ticket-focus ticket-attention" aria-label="Ask"
        id="ticket-ask" ref={focusedAsk ? focusedSection : null} tabIndex={-1}>
        <h2>Ask</h2>
        <AcknowledgmentProgress label={askWriting ? 'Sending reply…'
          : loadingRequests && !fyiBusy && (focusedAsk || !showAcknowledgment) ? 'Refreshing attention requests…' : undefined} />
        {focusedAsk && context}
        {notice?.kind === 'ask' && receipt}
        {renderRows(askRows)}
        {(notice?.kind === 'ask' && receipt && notice.personal
          || focusedAsk && askRows.some(item => item.assigned_to_viewer !== false && (item.handled_at || item.canceled_at)))
          && <InboxReceiptActions project={project} revision={revision} actionBar={{}} pass={inboxPass}
            after={inboxPass && { kind: 'request', id: requestId }} showAskCount />}
      </section>
    )}
    {showAcknowledgment && (
      <section className="ticket-focus ticket-attention ticket-acknowledgment" aria-label="Acknowledgment"
        id="ticket-acknowledgment" ref={requestId && !focusedAsk ? focusedSection : null}
        tabIndex={requestId && !focusedAsk ? -1 : undefined}>
        <h2>Acknowledgment</h2>
        <AcknowledgmentProgress label={fyiBusy ? (fyiRefreshing ? 'Refreshing FYI messages…' : 'Marking FYI read…')
          : loadingRequests && !focusedAsk && !askWriting ? 'Refreshing attention requests…' : undefined} />
        {context}
        {messages.length > 0 && <ol className="event-list" role="list">{messages.map(renderAcknowledgment)}</ol>}
        {fyiError && <p role="alert" className="section-message" style={!notice.error ? { visibility: 'hidden' } : undefined}>{fyiError}</p>}
      </section>
    )}
    {continuation}
  </>
}
