import React, { useEffect, useRef, useState } from 'react'
import { BoardLink, useBoardNavigation } from './BoardNavigation.jsx'
import { queryPath, request, useResource } from './data.js'
import { projectFilters, projectHref } from './projectScope.js'
import { taskHref } from './shared.jsx'

export function decisionTicketHref(task, project) {
  const context = new URLSearchParams({ 'decision-scope': project || 'all' })
  if (task.decision_request_id) context.set('decision-request', task.decision_request_id)
  return `${taskHref(task.id, task.key)}?${context}`
}

export function decisionsHref(project) {
  return projectHref('#notifications-needs-me', project)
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
  if (row.kind === 'watched') return projectHref(`#notifications?inbox-event=${row.id}`, project || 'all')
  return null
}

export function actionableInboxPath(project, eventId) {
  return queryPath('/notifications/inbox', { ...projectFilters(project), view: 'actionable', limit: 1, event_id: eventId })
}

export default function InboxReceiptActions({ project, revision, showReturn = true }) {
  const path = actionableInboxPath(project)
  const queue = useResource(path, revision)
  const navigate = useBoardNavigation()
  const pending = useRef(null)
  const [checking, setChecking] = useState(false)
  const [message, setMessage] = useState(null)
  const next = !queue.pending && !queue.error ? queue.data?.items?.[0] : null

  useEffect(() => () => {
    pending.current?.abort()
    pending.current = null
  }, [path])

  function cancelNavigation() {
    pending.current?.abort()
    pending.current = null
    setChecking(false)
  }

  async function openNext() {
    if (!navigate || pending.current) return
    const active = new AbortController()
    pending.current = active
    setChecking(true)
    setMessage(null)
    try {
      const current = await request(path, { signal: active.signal, cache: 'no-store' })
      if (active.signal.aborted) return
      const item = current.items?.[0]
      const href = item && inboxItemHref(item, project)
      if (href) navigate(href)
      else {
        setMessage('No open Inbox items remain.')
        queue.retry()
      }
    } catch {
      if (active.signal.aborted) return
      setMessage('Could not refresh your Inbox. Open it or try again.')
      queue.retry()
    } finally {
      if (pending.current === active) {
        pending.current = null
        setChecking(false)
      }
    }
  }

  return (
    <>
      {next && <button className="decision-return" type="button" disabled={checking} onClick={openNext}>
        Next inbox item ({queue.data.actionable_count} remaining)
      </button>}
      {showReturn && <> <BoardLink className="decision-return" href={projectHref('#notifications', project || 'all')} onClick={cancelNavigation}>Return to Inbox</BoardLink></>}
      {message && <p className="section-message" role="status">{message}</p>}
      {!message && !queue.pending && queue.data?.actionable_count === 0 && <p className="section-message" role="status">No open Inbox items remain.</p>}
      {!message && queue.error && <p className="section-message" role="status">Could not refresh your Inbox. <button type="button" onClick={queue.retry}>Retry</button></p>}
    </>
  )
}
