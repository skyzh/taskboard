import React, { useCallback, useEffect, useRef, useState } from 'react'
import { ArrowRight, MailCheck, Reply } from 'lucide-react'
import { BoardLink, useBoardNavigation } from './BoardNavigation.jsx'
import { queryPath, request, useResource } from './data.js'
import { projectFilters, projectHref } from './projectScope.js'
import { taskHref } from './shared.jsx'
import ReminderDate from './ReminderDate.jsx'

export function decisionTicketHref(task, project) {
  const context = new URLSearchParams({ 'decision-scope': project || 'all' })
  if (task.decision_request_id) context.set('decision-request', task.decision_request_id)
  return `${taskHref(task.id, task.key)}?${context}`
}

export function decisionsHref(project) {
  return projectHref('#inbox?type=question', project)
}

export function attentionTicketHref(taskId, reference, requestId, project) {
  const params = new URLSearchParams({ 'attention-request': requestId })
  if (project) params.set('decision-scope', project)
  return `${taskHref(taskId, reference)}?${params}`
}

function inboxItemHref(row, project) {
  if (row.kind === 'decision') {
    return decisionTicketHref({ ...row.item, decision_request_id: row.id }, project)
  }
  if (row.kind === 'request') {
    return attentionTicketHref(row.item.task_id, row.item.task_key, row.id, project || 'all')
  }
  if (row.kind === 'watched') return projectHref(`#inbox?inbox-event=${row.id}`, project || 'all')
  return null
}

export function actionableInboxPath(project, { eventId, after } = {}) {
  return queryPath('/notifications/inbox', {
    ...projectFilters(project), view: 'unified', limit: 1, event_id: eventId, count: 'true',
    after_kind: after?.kind, after_id: after?.id,
  })
}

function nextInboxItem(data, after) {
  const item = data?.items?.[0]
  if (item && (!after || item.kind !== after.kind || String(item.id) !== String(after.id))) return item
  return null
}

async function nextInboxHref(project, after, signal) {
  const data = await request(actionableInboxPath(project, { after }), { signal, cache: 'no-store' })
  const item = nextInboxItem(data, after)
  return item && inboxItemHref(item, project)
}

export function useInboxAdvance(project, scope) {
  const navigate = useBoardNavigation()
  const view = useRef(null)
  useEffect(() => {
    const active = new AbortController()
    view.current = active
    return () => active.abort()
  }, [project, scope])
  return useCallback(async after => {
    const signal = view.current?.signal
    if (!navigate || !signal || signal.aborted) return
    try {
      const href = await nextInboxHref(project, after, signal)
      if (!signal.aborted && href) navigate(href)
    } catch {
      // The saved receipt keeps the usual Next and Inbox actions available.
    }
  }, [navigate, project])
}

export function InboxReply({ form, disabled, busy, children = 'Reply' }) {
  return <button className="acknowledgment-action acknowledgment-reply" type="submit" form={form} aria-disabled={disabled || undefined}
    aria-busy={busy || undefined} onClick={disabled ? event => event.preventDefault() : undefined}>
    <Reply size={19} aria-hidden="true" />
    <span>{children}</span>
  </button>
}

export default function InboxReceiptActions({
  project, revision, after, showReturn = !after, showNext = true, disabled, actionBar, actionableCount,
}) {
  const path = actionableInboxPath(project, { after })
  const queue = useResource(showNext ? path : null, revision)
  const navigate = useBoardNavigation()
  const pending = useRef(null)
  const [checkingPath, setCheckingPath] = useState(null)
  const [feedback, setFeedback] = useState(null)
  const checking = checkingPath === path && pending.current !== null
  const clickedHere = feedback?.path === path
  const message = clickedHere && queue.pending && !queue.lastError && feedback.data === queue.data
    ? feedback.message : null
  // A revision refresh keeps the last result for this scope. The click
  // still reads the current signed queue before choosing a destination.
  const next = !message && !queue.lastError && nextInboxItem(queue.data, after)
  const empty = after ? 'No further Inbox items.' : 'No open Inbox items remain.'

  useEffect(() => () => {
    pending.current?.abort()
    pending.current = null
  }, [path])

  function cancelNavigation() {
    pending.current?.abort()
    pending.current = null
    setCheckingPath(null)
  }

  async function openNext() {
    if (!navigate || pending.current || disabled) return
    const active = new AbortController()
    pending.current = active
    setCheckingPath(path)
    setFeedback(null)
    try {
      const href = await nextInboxHref(project, after, active.signal)
      if (active.signal.aborted) return
      if (href) navigate(href)
      else {
        setFeedback({ path, data: queue.data, message: empty })
        queue.retry()
      }
    } catch {
      if (active.signal.aborted) return
      setFeedback({ path, data: queue.data, message: 'Checking your Inbox again…' })
      queue.retry()
    } finally {
      if (pending.current === active) {
        pending.current = null
        setCheckingPath(null)
      }
    }
  }

  const inboxStatus = <>
    {message && <p className="section-message" role="status">{message}</p>}
    {(!after || clickedHere) && !message && !queue.lastError && queue.data?.actionable_count === 0 && <p className="section-message" role="status">{empty}</p>}
    {queue.lastError && <p className="section-message" role="status">Could not refresh your Inbox. <button type="button" disabled={queue.pending} onClick={queue.retry}>Retry</button></p>}
  </>

  if (actionBar) {
    const { primary, defer, advance } = actionBar
    const tooltip = queue.data && !next && !queue.lastError && !queue.pending ? empty : undefined
    const advanceDisabled = Boolean(advance?.disabled || checking || disabled)
    const AdvanceIcon = advance?.form ? Reply : MailCheck
    return <footer className="acknowledgment-footer">
      <div className="acknowledgment-actions" role="group" aria-label="Inbox actions">
        {primary?.(checking)}
        {defer && <ReminderDate key={defer.path} {...defer} deferAsk acknowledgment disabled={defer.disabled || checking} />}
        {showNext && <button className="acknowledgment-action acknowledgment-next" type="button" aria-label="Next inbox item"
          data-tooltip={tooltip} aria-disabled={!next || checking || disabled ? true : undefined}
          aria-busy={checking || undefined} onClick={next ? openNext : undefined}>
          <ArrowRight size={19} aria-hidden="true" />
          <span>Next</span>
        </button>}
        {showNext && advance && <button className="acknowledgment-action acknowledgment-advance" type={advance.form ? 'submit' : 'button'}
          form={advance.form} data-inbox-advance="true" aria-disabled={advanceDisabled || undefined}
          onClick={advanceDisabled ? event => event.preventDefault() : advance.onClick}>
          <AdvanceIcon size={19} aria-hidden="true" />
          <span>{advance.label}</span>
        </button>}
      </div>
      {actionableCount !== undefined && <p className="event-meta acknowledgment-count" aria-live="polite">
        {actionableCount != null ? `${actionableCount} in inbox` : ''}
      </p>}
      {showReturn && <BoardLink className="decision-return" href={projectHref('#inbox', project || 'all')}
        onClick={cancelNavigation}>Return to Inbox</BoardLink>}
      {showNext && inboxStatus}
    </footer>
  }
  return (
    <>
      {next && <button className="decision-return" type="button" disabled={checking || disabled} onClick={openNext}>
        Next inbox item ({queue.data.actionable_count} remaining)
      </button>}
      {showReturn && <> <BoardLink className="decision-return" href={projectHref('#inbox', project || 'all')} onClick={cancelNavigation}>Return to Inbox</BoardLink></>}
      {inboxStatus}
    </>
  )
}
