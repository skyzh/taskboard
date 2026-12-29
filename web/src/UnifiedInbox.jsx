import { FyiHistory, FyiSuggestion, useFyiDrafts } from './FyiSuggestion.jsx'
import { AskCapacity, AskMetadata, OverflowToggle, splitCapacity, useAskOverflow } from './AskCapacity.jsx'
import OriginalQuestion from './OriginalQuestion.jsx'
import { InboxPreviewEnabled } from './InboxPreview.jsx'
import { useReportingLines } from './ReportingLines.jsx'
import { driFilter } from './driGroups.js'
import React, { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ArrowRight, Check, CircleX, MailCheck, Reply } from 'lucide-react'
import { BackLink, BoardLink, useBoardNavigation } from './BoardNavigation.jsx'
import AcknowledgmentProgress from './AcknowledgmentProgress.jsx'
import { useAnswerCelebrations } from './AnswerCelebrations.jsx'
import CompactWorkLine from './CompactWorkLine.jsx'
import { queryPath, useLoadedPages, useResource } from './data.js'
import { EvidenceLinks, LoadMore, ResourceStatus, TaskLink, eventHref } from './shared.jsx'
import { AskReplyForm, AttentionImpact } from './AttentionRequests.jsx'
import { SelectedChoices } from './DecisionAnswerFields.jsx'
import { QuestionPrompt } from './DecisionForm.jsx'
import InboxReceiptActions, { inboxItemHref, useInboxAdvance } from './InboxReceiptActions.jsx'
import InlineMedia from './InlineMedia.jsx'
import MarkReadButton from './MarkReadButton.jsx'
import { Markdown, MarkdownInline } from './Markdown.jsx'
import ReminderDate from './ReminderDate.jsx'
import RequestFilters, { RequestTags, requestOrder } from './RequestFilters.jsx'
import RequestKind, { usesRequestSummary } from './RequestKind.jsx'
import RequestSummary from './RequestSummary.jsx'
import { RequestParticipant } from './RequestMetadata.jsx'
import { deferralLabel } from './inboxDeferrals.js'
import { useTimeZone } from './timeZone.js'
import { ReportTime } from './ReportTime.jsx'
import SegmentedControl from './SegmentedControl.jsx'
import StableActionStatus from './StableActionStatus.jsx'
import TransitionFeedback, { useTransitionRequest } from './TransitionFeedback.jsx'
import { projectFilters, projectHref } from './projectScope.js'
import { activityExtraText, activityHeadline } from './workCopy.js'
import './inbox.css'

const inboxPath = '/notifications/inbox'
const teamAsksPath = '/notifications/team-asks'
const types = { '': 'All types', question: 'Questions', fyi: 'FYI', watched: 'Watched work' }
const states = { open: 'Open', deferred: 'Deferred', history: 'History' }
const modes = [{ value: 'compact', label: 'Compact' }, { value: 'verbose', label: 'Verbose' }]
const audiences = [{ value: 'all', label: 'All' }, { value: 'own', label: 'Own' }, { value: 'team', label: 'Team' }]
const receiptDisplay = new Map([
  ['answered', [Reply, 'Answered']],
  ['canceled', [CircleX, 'Canceled']],
  ['handled', [Check, 'Handled']],
  ['read', [MailCheck, 'Read']],
  ['resolved', [Check, 'Resolved']],
])
const emptyItems = { open: 'No open Inbox items.', deferred: 'No deferred Inbox items.', history: 'No Inbox history yet.' }

function InboxPageStatus({ page, label, heading }) {
  const retryButton = useRef(null)
  useLayoutEffect(() => {
    if (page.pending || !retryButton.current) return
    if (!retryButton.current.isConnected && document.activeElement === document.body) {
      heading.current?.focus({ preventScroll: true })
    }
    retryButton.current = null
  }, [heading, page.pending])

  function retry(event) {
    if (document.activeElement === event.currentTarget) retryButton.current = event.currentTarget
    page.retry()
  }

  return (page.error || page.retryError) && <ResourceStatus resource={{ ...page, retry }} label={label} />
}

function readActivePage(page) {
  if (page.deferral_refresh_ms == null) return page
  return { ...page, deferralRefreshAt: performance.now() + page.deferral_refresh_ms }
}

function dispositionMessage(receipt, deferred, formatTimestamp) {
  if (deferred) return receipt.remind_on ? `Deferred until ${deferralLabel(receipt.remind_on, formatTimestamp)}.` : 'Returned to Inbox.'
  if (receipt.suggestion) return 'Suggestion sent. The ticket is Ready.'
  if (receipt.status === 'answered') return 'Question answered.'
  return receipt.status === 'canceled' ? 'Message canceled by sender.' : 'Message marked read.'
}

function InboxHistoryStatus({ status, justRead }) {
  const [Icon, label] = receiptDisplay.get(status) || receiptDisplay.get(justRead ? 'read' : 'resolved')
  return <span className="unified-inbox-status"><InlineMedia><Icon size={14} aria-hidden="true" focusable="false" /></InlineMedia>{label}</span>
}

function InboxSender({ row: { item, kind } }) {
  const [identity, profile] = kind === 'request' ? [item.sender, item.sender_profile]
    : item.requester ? [item.requester, item.requester_profile]
    : item.actor || item.actor_profile ? [item.actor, item.actor_profile] : [item.dri, item.dri_profile]
  return <RequestParticipant className="unified-inbox-sender" nameClassName="unified-inbox-sender-name"
    identity={identity} profile={profile} />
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

function InboxMessage({ row, showAnswerOptions = true }) {
  const { item, kind } = row
  const watched = kind === 'watched'
  const headline = watched ? activityHeadline(item) : kind === 'request' ? item.reason : item.note
  const extra = watched ? activityExtraText({ note: '', ...item }, headline) : item.context?.activity_details
  const choices = kind === 'request' ? item.choices : item.context?.choices
  return (
    <div className="unified-inbox-message">
      {kind === 'decision' ? <QuestionPrompt task={item} />
        : headline && <Markdown text={headline} relatedTasks={item.related_tasks} />}
      {extra && <Markdown text={extra} relatedTasks={item.related_tasks} />}
      {showAnswerOptions && row.state !== 'history' && row.type === 'question' && choices?.length > 0 && (
        <p>Answer options · {choices.includes('Other') ? choices.join(' · ') : [...choices, 'Other'].join(' · ')}</p>
      )}
      {kind === 'request' && <AttentionImpact item={item} />}
      {kind !== 'decision' && <EvidenceLinks links={item.links} />}
      {watched && <BoardLink href={item.goal_outcome_href || eventHref(row.id)}>
        {item.goal_outcome_href ? 'View Goal outcome' : 'View activity'}
      </BoardLink>}
      {row.state === 'history' && <InboxReceipt row={row} />}
    </div>
  )
}

function InboxRows({ viewer, project, view, label, rows, groupOverflow, renderItem }) {
  const option = useAskOverflow(viewer, project, view)
  const [regular, overflow] = groupOverflow ? splitCapacity(rows) : [rows, []]
  // Keep one keyed list so refreshes across the capacity boundary retain draft answers.
  const items = regular.map(row => renderItem(row, false))
  if (overflow.length) {
    items.push(<li key="overflow" className="ask-overflow">
      <OverflowToggle count={overflow.length} option={option} />
    </li>)
    for (const row of overflow) items.push(renderItem(row, !option.enabled))
  }
  return <ol className="unified-inbox-list" aria-label={label + ' Inbox items'} role="list">{items}</ol>
}

export function InboxItem({ draft = {}, hidden, row, capacity, project, verbose, onChanged, onRead, focused, revision, refreshing, showActions, allowQuestionReply,
  inboxType, selection }) {
  const { formatTimestamp } = useTimeZone()
  const { celebrate } = useAnswerCelebrations()
  const { item, kind, id, type, state } = row
  const team = row.audience === 'team'
  const preview = React.useContext(InboxPreviewEnabled) === true
  const href = inboxItemHref(row, project, !team && !focused && state !== 'history' && { ...selection, fyi: selection.fyi && (preview || Boolean(selection.tag)), preview, questions: inboxType === 'question' })
  const fyi = kind === 'request' && type === 'fyi' && !team
  const [savingDate, setSavingDate] = useState(false)
  const [readReceipt, setReadReceipt] = useState(null)
  const [retryFeedback, setRetryFeedback] = useState(null)
  const [replyOpen, setReplyOpen] = useState(false)
  const actionFocus = useRef(null)
  const advanceAfterRead = useRef(false)
  const advanceInbox = useInboxAdvance(project, row.key, selection)
  const answered = state === 'history' && type === 'question' && row.receipt?.status === 'answered'
  const compact = !verbose && !focused && !row.demoExample
  const verboseQuestion = verbose && !focused && kind === 'request' && type === 'question'
    && item.choices?.length > 0 && !item.rollout_check
  const finishingRead = readReceipt != null && refreshing
  const history = state === 'history' || (readReceipt != null && !finishingRead)
  const mutation = useTransitionRequest(receipt => {
    const advance = advanceAfterRead.current
    advanceAfterRead.current = false
    if (type !== 'question' && receipt.newly_acknowledged === true) celebrate()
    const disposition = type === 'question' ? { ...receipt, status: 'answered' } : receipt
    if (fyi) draft.update?.('')
    setReadReceipt(disposition)
    onRead(row, disposition, { restoreFocus: document.activeElement === actionFocus.current })
    onChanged()
    if (advance) advanceInbox({ kind, id })
  }, undefined, () => { advanceAfterRead.current = false })
  const reading = mutation.saving || finishingRead
  function markRead(event, advance = false) {
    if (mutation.blocked || draft.stale) return
    advanceAfterRead.current = advance
    actionFocus.current = event.currentTarget
    setRetryFeedback(mutation.feedback?.error ? mutation.feedback.text : null)
    return mutation.submit(kind === 'watched'
      ? `/notifications/watched/${id}/acknowledge?view=unified&include=read_receipt`
      : `/notifications/requests/${id}/handled?include=read_receipt`, fyi ? draft.body : {})
  }
  function answerQuestion(body) {
    actionFocus.current = document.activeElement
    return mutation.submit(`/notifications/requests/${id}/answer`, body)
  }
  const primary = navigating => type === 'question'
    ? <BoardLink className="acknowledgment-action" href={href}>
      {verboseQuestion ? <ArrowRight size={19} aria-hidden="true" /> : <Reply size={19} aria-hidden="true" />}
      <span>{verboseQuestion ? 'Go to Ticket' : 'Answer'}</span>
    </BoardLink>
    : <MarkReadButton className={history ? 'acknowledgment-action acknowledgment-read' : 'acknowledgment-action'}
      label={history ? 'Read' : fyi ? draft.label : 'Mark read'} showLabel busy={reading}
      disabled={history || draft.stale || reading || savingDate || navigating} onClick={markRead} />
  const defer = {
    path: reminderPath(row), saved: state === 'deferred' ? row.remind_on : undefined, disabled: reading, onSaving: setSavingDate,
    onChanged(receipt, { restoreFocus } = {}) {
      onChanged()
      onRead(row, receipt, { defer: true, restoreFocus })
    },
  }
  const activeActions = showActions && !history
  const inlineReply = !team && activeActions && allowQuestionReply && verboseQuestion && state === 'open'
  const replyRegion = `inbox-question-reply-${id}`
  const actions = activeActions && <>
    {inlineReply && <button className="acknowledgment-action unified-inbox-reply-toggle" type="button"
      aria-expanded={replyOpen} aria-controls={replyRegion} disabled={reading || savingDate}
      onClick={() => setReplyOpen(open => !open)}>
      {replyOpen ? <CircleX size={19} aria-hidden="true" /> : <Reply size={19} aria-hidden="true" />}
      <span>{replyOpen ? 'Close' : 'Answer'}</span>
    </button>}
    {primary(false)}
    {!team && <ReminderDate key={row.remind_on || ''} {...defer} deferAsk acknowledgment />}
  </>
  const requestKind = kind === 'request' ? (type === 'fyi' ? 'fyi' : 'ask') : kind
  const focusedWatched = focused && kind === 'watched'
  const receipt = history && <InboxHistoryStatus status={row.receipt?.status || readReceipt?.status} justRead={Boolean(readReceipt)} />
  const time = <span className="unified-inbox-age"><ReportTime at={focusedWatched ? item.at || row.at : row.at} /></span>
  const goalOutcomeHref = compact && kind === 'watched' ? item.goal_outcome_href : null
  const ticketTitle = item.task_title || item.title || item.label
  const concise = compact && !history && (kind === 'request' || kind === 'decision')
  const update = kind === 'watched' ? activityHeadline(item) || item.label : kind === 'decision' ? item.note : item.reason
  const title = <div className="unified-inbox-title">
    {concise ? <BoardLink href={href}>
      <RequestSummary ticket={item.task_key ?? item.key} title={ticketTitle} detail={update} />
    </BoardLink> : <TaskLink reference={item.task_key ?? item.key} id={item.task_id ?? item.id}
      title={ticketTitle} publicHref={focused ? undefined : goalOutcomeHref || href} />}
  </div>
  const focusActions = activeActions ? {
    primary, defer,
    advance: type !== 'question' && {
      label: draft.suggesting ? 'Suggest and next' : 'Read and next', disabled: draft.stale || reading || savingDate, onClick: event => markRead(event, true),
    },
  } : showActions && history && type !== 'question' ? { primary, keepReadSlot: true } : {}
  const deferred = state === 'deferred' && row.remind_on && <span className="unified-inbox-deferral">
    Deferred until <time dateTime={row.remind_on}>{deferralLabel(row.remind_on, formatTimestamp)}</time>
  </span>
  const iconOnly = concise && usesRequestSummary(requestKind, row)
  const metadata = <div className="unified-inbox-meta">
    <RequestKind iconOnly={iconOnly} kind={requestKind} hasChoices={item.choices?.length > 0} />
    {team && <span className="unified-inbox-status">Team</span>}
    {item.edited && <span className="unified-inbox-status">Edited</span>}
    <AskMetadata row={row} capacity={capacity} />
    <RequestTags tags={row.tags} />
    <span className="unified-inbox-sender-time"><InboxSender row={row} />{time}</span>
    {!focusedWatched && <>{deferred}{receipt}</>}
  </div>
  const rowActions = row.demoExample ? <a href="../#decision">Try an answer on the homepage →</a> : !focused && actions && <div className="inbox-item-actions unified-inbox-actions" role="group" aria-label="Inbox actions">{actions}</div>
  return (
    <li className={`unified-inbox-item${compact ? ' unified-inbox-item--compact' : ''}${concise ? ' concise-request' : ''}`} data-inbox-key={row.key} hidden={hidden}>
      {type !== 'question' && <AcknowledgmentProgress label={finishingRead ? 'Refreshing Inbox…'
        : mutation.saving ? (draft.suggesting ? 'Sending suggestion…' : 'Marking message read…') : undefined} />}
      {compact ? <CompactWorkLine title={title} metadata={metadata} actions={fyi && draft.enabled ? null : rowActions}
        detail={!answered && !concise && update && <p className="compact-work-excerpt">
          <MarkdownInline text={update} links={false} />
        </p>} /> : <>
        {title}
        {metadata}
        {!answered && <InboxMessage row={row} showAnswerOptions={!inlineReply || !replyOpen} />}
        {(!fyi || !draft.enabled) && rowActions}
      </>}
      {fyi && activeActions && draft.enabled && <>
        <FyiSuggestion draft={draft} disabled={reading || savingDate} />
        {rowActions}
      </>}
      {fyi && history && <FyiHistory text={item.suggestion || readReceipt?.suggestion} />}
      {answered && <div className="unified-inbox-message">
        <InboxReceipt row={row} />
        <OriginalQuestion question={item} />
        {kind === 'request' && <AttentionImpact item={item} />}
      </div>}
      {inlineReply && <>
        <div id={replyRegion} hidden={!replyOpen}>
          <AskReplyForm id={id} choices={item.choices} multiple={item.selection_mode === 'multiple'}
            pending={reading} disabled={reading || savingDate || mutation.blocked}
            onAnswer={answerQuestion} onEdit={() => {
              if (mutation.feedback?.pendingRequest) mutation.clear()
            }} />
          <TransitionFeedback mutation={mutation} />
        </div>
      </>}
      {focused && <InboxReceiptActions project={project} revision={revision} after={{ kind, id }}
        disabled={reading || savingDate} actionBar={focusActions} />}
      {focusedWatched && (receipt || deferred) && <div className="unified-inbox-meta">
        {receipt || deferred}
        {row.receipt?.at && <ReportTime at={row.receipt.at} />}
      </div>}
      {type !== 'question' && (reading && retryFeedback && !mutation.feedback ? <p style={{ visibility: 'hidden' }}>{retryFeedback}</p>
        : <TransitionFeedback mutation={mutation} />)}
    </li>
  )
}

export function FocusedInboxMessage({ viewer, eventId, project, revision, onChanged }) {
  const { formatTimestamp } = useTimeZone()
  const page = useResource(queryPath(inboxPath, { ...projectFilters(project), view: 'unified', event_id: eventId }), revision)
  const region = useRef(null)
  const [notice, setNotice] = useState(null)
  const fyiDraft = useFyiDrafts(viewer)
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
        <InboxItem draft={fyiDraft(row.item)} capacity={page.data?.capacity} key={row.key} row={row} project={project} revision={revision} focused showActions refreshing={page.pending} onChanged={onChanged}
          onRead={(_, receipt, { defer } = {}) => setNotice({ message: dispositionMessage(receipt, defer, formatTimestamp) })} />
      </ol>}
      <StableActionStatus message={notice?.message} receiptKey={notice} />
      {!row && page.data && <p className="section-message" role="status">This Inbox message is unavailable.</p>}
      <BackLink href={projectHref('#inbox', project || 'all')}>Return to Inbox</BackLink>
    </section>
  )
}

export default function UnifiedInbox({ viewer, params, legacyQuestions, revision, project, onChanged, allowQuestionReply,
  teamAsks, portalTeam = false }) {
  const { formatTimestamp } = useTimeZone()
  const defaultType = legacyQuestions ? 'question' : ''
  const selectedType = params.get('type')
  const type = portalTeam ? 'question' : Object.hasOwn(types, selectedType) ? selectedType : defaultType
  const requestedAudience = params.get('audience')
  const hasAudience = teamAsks && type === 'question'
  const audience = portalTeam ? 'team' : hasAudience && (audiences.some(option => option.value === requestedAudience)
    ? requestedAudience : 'all')
  const teamOnly = audience === 'team'
  const path = teamOnly ? teamAsksPath : inboxPath
  const agent = params.get('agent') || ''
  const tag = params.get('tag') || ''
  const sort = requestOrder(params.get('sort'))
  const selection = React.useMemo(() => ({ agent, sort, tag, fyi: type === 'fyi' }), [agent, sort, tag, type])
  const lines = useReportingLines(project, revision)
  const filters = { ...projectFilters(project), agent_options: 'true', ...driFilter(agent), ...(sort && { sort }), ...(tag && { tag }), ...(!teamOnly && {
    view: 'unified', type: type || undefined, ...(audience === 'all' && { audience }),
  }) }
  const active = useLoadedPages(path, { ...filters, ...(teamOnly ? { state: 'open' }
    : { state: 'active', track_deadline: 'true' }) }, revision,
    { limit: 100, loadAll: true, keepErrorWhilePending: true, readPage: readActivePage })
  const history = useLoadedPages(path, { ...filters, state: 'history' }, revision,
    { keepErrorWhilePending: true })
  const { data, pending, error, retry } = active
  const retryActive = useRef(retry)
  retryActive.current = retry
  useEffect(() => {
    if (pending || error || data?.deferralRefreshAt == null) return
    const delay = Math.max(0, data.deferralRefreshAt - performance.now())
    const timer = window.setTimeout(() => retryActive.current(), Math.min(delay, 2_147_483_647))
    return () => window.clearTimeout(timer)
  }, [data, pending, error])
  const navigate = useBoardNavigation()
  const [mode, setMode] = useState('compact')
  const [notice, setNotice] = useState(null)
  const [readKeys, setReadKeys] = useState([])
  // Keep drafts above the open and deferred lists when a reminder moves a row.
  const fyiDraft = useFyiDrafts(viewer)
  const openHeading = useRef(null)
  const deferredHeading = useRef(null)
  const historyHeading = useRef(null)
  const activeLabel = teamOnly ? 'team asks' : 'your inbox'
  const activeItems = (active.data?.items || []).filter(row => (active.pending && !active.error) || !readKeys.includes(row.key))
  const visibleNotice = notice && !notice.awaitingRefresh ? notice : null
  useEffect(() => {
    if (notice?.awaitingRefresh && !active.pending && !history.pending) {
      setNotice({ ...notice, awaitingRefresh: false })
    }
  }, [notice, active.pending, history.pending])
  useEffect(() => {
    if (visibleNotice?.restoreFocus && document.activeElement === document.body) {
      const heading = visibleNotice.state === 'deferred' ? deferredHeading : openHeading
      heading.current?.focus({ preventScroll: true })
    }
  }, [visibleNotice])

  function openFilter(next) {
    next.delete('before')
    const href = projectHref(`#inbox?${next}`, project || 'all')
    setNotice(null)
    if (navigate) navigate(href, { reveal: false })
    else window.location.hash = href
  }

  function changeRequestFilter(key, value) {
    const next = new URLSearchParams(params)
    if (legacyQuestions && !next.has('type')) next.set('type', type)
    if (value) next.set(key, value)
    else next.delete(key)
    openFilter(next)
  }

  function changeType(value) {
    const next = new URLSearchParams(params)
    next.delete('view')
    next.delete('state')
    next.delete('audience')
    if (value) next.set('type', value)
    else next.delete('type')
    openFilter(next)
  }

  function changeAudience(value) {
    const next = new URLSearchParams(params)
    next.set('type', 'question')
    next.set('audience', value)
    openFilter(next)
  }

  function recordDisposition(row, receipt, { defer, restoreFocus } = {}) {
    if (!defer) setReadKeys(keys => [...keys, row.key])
    setNotice({ message: dispositionMessage(receipt, defer, formatTimestamp), awaitingRefresh: true, restoreFocus, state: row.state })
  }

  return (
    <section className="unified-inbox" aria-label="Inbox items">
      <div className="unified-inbox-controls">
        <div className="unified-inbox-filters">
          {!portalTeam && <label>Inbox type <select value={type} onChange={event => changeType(event.target.value)}>
            {Object.entries(types).map(([value, label]) => <option value={value} key={value}>{label}</option>)}
          </select></label>}
          <RequestFilters lines={lines.data?.items} agent={agent} sort={sort} onChange={changeRequestFilter}
            tag={tag} tags={[...active.data?.tag_options || [], ...history.data?.tag_options || []]}
            sources={[...active.data?.agent_options || [], ...history.data?.agent_options || []]} />
        </div>
        {hasAudience && !portalTeam && <SegmentedControl label="Question audience" value={audience}
          options={audiences} onChange={changeAudience} />}
        <SegmentedControl label="Inbox presentation" value={mode} options={modes} onChange={setMode} />
      </div>
      {!teamOnly && !error && (!type || type === 'question') && <AskCapacity capacity={data?.capacity} />}
      <StableActionStatus message={visibleNotice?.message} receiptKey={visibleNotice} />
      {Object.entries(states).filter(([state]) => !teamOnly || state !== 'deferred').map(([state, label]) => {
        const historical = state === 'history'
        const page = historical ? history : active
        const rows = historical ? history.data?.items || [] : activeItems.filter(row => row.state === state)
        const heading = historical ? historyHeading : state === 'open' ? openHeading : deferredHeading
        const initialRead = (historical || state === 'open') && !page.data && !page.error && !page.retryError
        return (
          <section className="unified-inbox-section" data-state={state} aria-label={label} key={state}>
            <h2 ref={heading} tabIndex={-1}>{label}</h2>
            {initialRead && <ResourceStatus resource={page} label={historical ? 'inbox history' : activeLabel} />}
            {page.data && (!page.error || page.data.items.length > 0) && rows.length === 0 && <p className="section-message">{tag ? 'No matching items.' : teamOnly
              ? historical ? 'No answered Team requests yet.' : 'No open Team requests.' : emptyItems[state]}</p>}
            {rows.length > 0 && <InboxRows key={JSON.stringify([project, type, audience, selection])}
              viewer={viewer} project={project} view={['inbox', state, type, audience]}
              label={label} rows={rows} groupOverflow={!historical && !teamOnly}
              renderItem={(row, hidden) => <InboxItem draft={fyiDraft(row.item)} hidden={hidden} capacity={page.data?.capacity} key={row.key}
                row={row} project={project} verbose={mode === 'verbose'} inboxType={type} selection={selection}
                showActions={!historical && !portalTeam} onRead={recordDisposition} onChanged={onChanged}
                refreshing={page.pending} allowQuestionReply={allowQuestionReply} />} />}
            {historical && <LoadMore page={history} label="history items" />}
          </section>
        )
      })}
      <InboxPageStatus page={active} heading={openHeading} label={activeLabel} />
      <InboxPageStatus page={history} heading={historyHeading} label="inbox history" />
    </section>
  )
}
