import React, { useEffect, useRef, useState } from 'react'
import { ArrowRight, Reply } from 'lucide-react'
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

export function InboxReply({ form, disabled, busy, children = 'Reply' }) {
  return <button className="decision-submit" type="submit" form={form} disabled={disabled} aria-busy={busy || undefined}>
    <Reply size={16} aria-hidden="true" />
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
      const current = await request(path, { signal: active.signal, cache: 'no-store' })
      if (active.signal.aborted) return
      const item = nextInboxItem(current, after)
      const href = item && inboxItemHref(item, project)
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
    const { primary, defer } = actionBar
    const tooltip = queue.data && !next && !queue.lastError && !queue.pending ? empty : undefined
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
      </div>
      {actionableCount !== undefined && <p className="event-meta acknowledgment-count" aria-live="polite">
        {actionableCount != null ? `${actionableCount} in inbox` : ''}
      </p>}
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
