import { askPriorities } from './askUrgency.js'
import { InboxPreview, InboxPreviewEnabled } from './InboxPreview.jsx'
import { driFilter } from './driGroups.js'
import React, { useCallback, useEffect, useRef, useState } from 'react'
import { ArrowRight, MailCheck, Reply } from 'lucide-react'
import { BackLink, useBoardNavigation } from './BoardNavigation.jsx'
import { queryPath, request, useLoadedPages, useResource } from './data.js'
import { projectFilters, projectHref } from './projectScope.js'
import { taskHref } from './shared.jsx'
import { requestOrder } from './RequestFilters.jsx'
import ReminderDate from './ReminderDate.jsx'

export function decisionTicketHref(task, project) {
  const context = new URLSearchParams({ 'decision-scope': project || 'all' })
  if (task.decision_request_id) context.set('decision-request', task.decision_request_id)
  return `${taskHref(task.id, task.key)}?${context}`
}

export function decisionsHref(project) {
  return projectHref('#inbox?type=question', project)
}

export function readAskInboxPass(params) {
  const selection = {
    agent: params.get('inbox-agent'), tag: params.get('inbox-tag'), sort: requestOrder(params.get('inbox-sort')),
  }
  const at = params.get('inbox-at')
  if (!at && (selection.tag || params.get('inbox-type') === 'fyi' || params.has('inbox-preview'))) {
    return { ...selection, fyi: params.get('inbox-type') === 'fyi', ...(params.has('inbox-preview') && { preview: true }) }
  }
  if (!at || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/.test(at)) return
  const priority = params.get('inbox-priority')
  const due = params.get('inbox-needed-by')
  return {
    ...selection, at, questions: params.get('inbox-type') === 'question',
    ...(/^\d{4}-\d{2}-\d{2}$/.test(due) && { due }),
    priority: askPriorities.includes(priority) ? priority : undefined,
  }
}

export function askInboxReturnHref(project, pass) {
  const href = queryPath('#inbox', { type: pass?.questions ? 'question' : pass?.fyi ? 'fyi' : undefined,
    agent: pass?.agent, tag: pass?.tag, sort: pass?.sort })
  return projectHref(href, project || 'all')
}

export function attentionTicketHref(taskId, reference, requestId, project) {
  const params = new URLSearchParams({ 'attention-request': requestId })
  if (project) params.set('decision-scope', project)
  return `${taskHref(taskId, reference)}?${params}`
}

export function inboxItemHref(row, project, pass) {
  const { kind, id, item } = row
  if (kind === 'watched') return projectHref(`#inbox?inbox-event=${id}`, project || 'all')
  if (kind !== 'decision' && kind !== 'request') return null
  const href = kind === 'decision'
    ? decisionTicketHref({ id: item.task_id ?? item.id, key: item.task_key ?? item.key, decision_request_id: id }, project)
    : attentionTicketHref(item.task_id, item.task_key, id, project || 'all')
  if (!pass || !row.at || (row.type !== 'question' && !pass.tag && !pass.fyi && !pass.preview)) return href
  const context = new URLSearchParams()
  // Questions keep their sorted cursor. FYIs use the existing request ID anchor.
  if (row.type === 'question') context.set('inbox-at', row.asked_at || row.at)
  if (row.type === 'fyi' && pass.preview) context.set('inbox-preview', '1')
  if (pass.fyi) context.set('inbox-type', 'fyi')
  if (pass.agent) context.set('inbox-agent', pass.agent)
  if (pass.tag) context.set('inbox-tag', pass.tag)
  if (pass.sort) context.set('inbox-sort', pass.sort)
  if (pass.questions) context.set('inbox-type', 'question')
  if (row.needed_by) context.set('inbox-needed-by', row.needed_by)
  if (row.effective_priority) context.set('inbox-priority', row.effective_priority)
  return `${href}&${context}`
}

export function actionableInboxPath(project, { eventId, after, pass, type, limit = 1 } = {}) {
  // Keep the position even if the anchor was answered, deferred, or removed.
  const position = pass?.at && after && [pass.at, after.kind, Number(after.id)]
  if (position && pass.priority && (!pass.sort || pass.sort === 'priority')) {
    position.push(pass.priority)
    if (pass.due) position.push(pass.due)
  }
  const before = position && JSON.stringify(position)
  return queryPath('/notifications/inbox', {
    ...projectFilters(project), view: 'unified', limit, event_id: eventId, count: 'true',
    before, type: pass?.at ? 'question' : pass?.fyi ? 'fyi' : type,
    ...driFilter(pass?.agent), tag: pass?.tag, sort: pass?.sort,
    after_kind: before ? undefined : after?.kind, after_id: before ? undefined : after?.id,
  })
}

const QuestionReads = React.createContext(null)

// The ticket URL already identifies the signed queue position. Start these
// reads alongside detail, but only consume them in a matching receipt.
export function QuestionInboxReads({ project, revision, pass, after, children }) {
  const path = actionableInboxPath(project, { after, pass })
  const queue = useResource(path, revision)
  const preview = React.useContext(InboxPreviewEnabled)
  const page = usePreviewPage(project, pass, revision, preview, path)
  return <QuestionReads.Provider value={{ path, queue, page }}>{children}</QuestionReads.Provider>
}

function usePreviewPage(project, pass, revision, enabled, cacheScope) {
  const filters = {
    ...projectFilters(project), view: 'unified', state: 'open',
    type: pass?.at ? 'question' : pass?.fyi ? 'fyi' : undefined,
    ...driFilter(pass?.agent), tag: pass?.tag, sort: pass?.sort,
  }
  const page = useLoadedPages(enabled ? '/notifications/inbox' : null, filters, revision,
    { limit: 100, loadAll: true, cacheScope })
  return { ...page, filters }
}

function QueuePreview({ project, pass, revision, after, next, open, disabled, returnHref, shared }) {
  const local = usePreviewPage(project, pass, revision, !shared)
  const page = shared || local
  const { filters } = page
  if (page.error) return <button type="button" onClick={page.retry}>Retry Inbox preview</button>
  if (!page.data) return null
  async function findSelected(row, signal) {
    let before
    do {
      const url = queryPath('/notifications/inbox', { ...filters, limit: 100, before })
      const fresh = await request(url, { signal, cache: 'no-store' })
      const target = fresh.items.find(item => item.key === row.key)
      if (target) return target
      before = fresh.next_cursor
    } while (before)
    page.retry()
  }
  return <InboxPreview rows={page.data.items} current={after} next={next} disabled={disabled}
    returnHref={returnHref} open={row => open(row && (signal => findSelected(row, signal)))} />
}

function nextInboxItem(data, after) {
  const item = data?.items?.[0]
  if (item && (!after || item.kind !== after.kind || String(item.id) !== String(after.id))) return item
  return null
}

async function nextInboxHref(project, after, signal, pass) {
  const data = await request(actionableInboxPath(project, { after, pass }), { signal, cache: 'no-store' })
  const item = nextInboxItem(data, after)
  return item && inboxItemHref(item, project, pass)
}

export function useInboxAdvance(project, scope, pass) {
  const navigate = useBoardNavigation()
  const view = useRef(null)
  useEffect(() => {
    const active = new AbortController()
    view.current = active
    return () => active.abort()
  }, [project, scope, pass])
  return useCallback(async after => {
    const signal = view.current?.signal
    if (!navigate || !signal || signal.aborted) return
    try {
      const href = await nextInboxHref(project, after, signal, pass)
      if (!signal.aborted && href) navigate(href)
    } catch {
      // The saved receipt keeps the usual Next and Inbox actions available.
    }
  }, [navigate, project, pass])
}

export function InboxReply({ form, disabled, busy, children = 'Reply' }) {
  // Keep the footer and an in-flight reply focusable. An incomplete inline form skips its submit in the tab order.
  const blocked = disabled || busy
  return <button className="acknowledgment-action acknowledgment-reply" type="submit" form={form}
    disabled={!form && disabled && !busy} aria-disabled={blocked || undefined}
    aria-busy={busy || undefined} onClick={blocked ? event => event.preventDefault() : undefined}>
    <Reply size={19} aria-hidden="true" />
    <span>{children}</span>
  </button>
}

export default function InboxReceiptActions({
  project, revision, after, pass, showReturn = !after || Boolean(pass), showNext = true, disabled, actionBar,
  actionableCount, showAskCount = false,
}) {
  const preview = React.useContext(InboxPreviewEnabled) === true && showNext && Boolean(after && actionBar)
  const path = actionableInboxPath(project, { after, pass })
  const reads = React.useContext(QuestionReads)
  const shared = showNext && reads?.path === path ? reads : null
  const local = useResource(showNext && !shared ? path : null, revision)
  const queue = shared?.queue || local
  const askCount = useResource(showAskCount && pass ? actionableInboxPath(project, { type: 'question', pass }) : null, revision)
  const passCount = askCount.lastError ? null : askCount.data?.actionable_count ?? null
  const count = showAskCount && pass ? passCount : actionableCount
  const returnHref = askInboxReturnHref(project, pass)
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
  const empty = pass?.at ? 'No further Questions in this pass.'
    : after ? 'No further Inbox items.' : 'No open Inbox items remain.'

  useEffect(() => () => {
    pending.current?.abort()
    pending.current = null
  }, [path])

  function cancelNavigation() {
    pending.current?.abort()
    pending.current = null
    setCheckingPath(null)
  }

  async function openNext(findSelected) {
    if (!navigate || pending.current || disabled) return
    const active = new AbortController()
    pending.current = active
    setCheckingPath(path)
    setFeedback(null)
    try {
      let href
      if (!findSelected) href = await nextInboxHref(project, after, active.signal, pass)
      else {
        const target = await findSelected(active.signal)
        if (target) href = inboxItemHref(target, project, pass)
        else {
          setFeedback({ path, data: queue.data, message: 'The Inbox changed. Refreshing…' })
          queue.retry()
          return
        }
      }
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

  const endPreview = preview && queue.data && !next && !queue.lastError && !message
  const inboxStatus = <>
    {message && <p className="section-message" role="status">{message}</p>}
    {!endPreview && (pass || !after || clickedHere) && !message && !queue.lastError && queue.data?.actionable_count === 0 && <p className="section-message" role="status">{empty}</p>}
    {queue.lastError && <p className="section-message" role="status">Could not refresh your Inbox. <button type="button" disabled={queue.pending} onClick={queue.retry}>Retry</button></p>}
  </>

  if (actionBar) {
    const { primary, defer, advance, keepReadSlot } = actionBar
    const groupedActions = showNext && Boolean(advance)
    const offerNext = showNext && (!groupedActions || Boolean(next))
    const tooltip = queue.data && !next && !queue.lastError && !queue.pending ? empty : undefined
    const advanceDisabled = Boolean(advance?.disabled || checking || disabled
      || (pass && queue.data?.actionable_count === 0))
    const AdvanceIcon = advance?.form ? Reply : MailCheck
    const advanceButton = offerNext && advance && (
      <button className="acknowledgment-action acknowledgment-advance" type={advance.form ? 'submit' : 'button'}
        form={advance.form} data-inbox-advance="true" aria-disabled={advanceDisabled || undefined}
        onClick={advanceDisabled ? event => event.preventDefault() : advance.onClick}>
        <AdvanceIcon size={19} aria-hidden="true" />
        <span>{advance.label}</span>
      </button>
    )
    return <footer className="acknowledgment-footer">
      {preview && queue.data && !queue.lastError && !message && <QueuePreview key={path} shared={shared?.page}
        {...{ project, pass, revision, after, next }} open={openNext} disabled={checking || disabled} returnHref={returnHref} />}
      <div className={groupedActions || keepReadSlot ? 'acknowledgment-actions acknowledgment-actions--advance' : 'acknowledgment-actions'}
        role="group" aria-label="Inbox actions"
        data-primary-action={advanceButton ? 'advance' : primary && !keepReadSlot ? 'current' : undefined}>
        {primary?.(checking)}
        {advanceButton}
        {defer && <ReminderDate key={defer.path} {...defer} deferAsk acknowledgment disabled={defer.disabled || checking} />}
        {offerNext && <button className="acknowledgment-action acknowledgment-next" type="button"
          aria-label={groupedActions ? 'Skip to next Inbox item' : 'Next inbox item'}
          data-tooltip={tooltip} aria-disabled={!next || checking || disabled ? true : undefined}
          aria-busy={checking || undefined} onClick={next ? () => openNext() : undefined}>
          <ArrowRight size={19} aria-hidden="true" />
          <span>{groupedActions ? 'Skip' : 'Next'}</span>
        </button>}
      </div>
      {count !== undefined && <p className="event-meta acknowledgment-count" aria-live="polite">
        {count != null ? `${count} in inbox` : ''}
      </p>}
      {showReturn && !endPreview && <BackLink className="decision-return" href={returnHref}
        onClick={cancelNavigation}>Return to Inbox</BackLink>}
      {showNext && inboxStatus}
    </footer>
  }
  return (
    <>
      {next && <button className="decision-return" type="button" disabled={checking || disabled} onClick={() => openNext()}>
        Next inbox item ({queue.data.actionable_count} remaining)
      </button>}
      {showReturn && <> <BackLink className="decision-return" href={returnHref} onClick={cancelNavigation}>Return to Inbox</BackLink></>}
      {inboxStatus}
    </>
  )
}
