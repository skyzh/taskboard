import React, { useEffect, useRef, useState } from 'react'
import { Reply } from 'lucide-react'
import { useAnswerCelebrations } from './AnswerCelebrations.jsx'
import { useResource } from './data.js'
import { decisionRequest, isUncertainDecision, watchDecision } from './decisionRecovery.js'
import DecisionAnswerFields, { answerIsIncomplete, decisionAnswerBody, emptyAnswer } from './DecisionAnswerFields.jsx'
import DecisionAnswerReceipt, { decisionReceiptPath } from './DecisionAnswerReceipt.jsx'
import { Markdown } from './Markdown.jsx'
import { EvidenceLinks, ResourceStatus, signInHref, taskHref, useSignInHref } from './shared.jsx'
import InboxReceiptActions from './InboxReceiptActions.jsx'
import ReminderDate from './ReminderDate.jsx'

function recipient(session) {
  const actor = session.data?.actor
  return actor?.kind === 'human' ? actor.id ?? actor.name : null
}

function actionableRequestId(task, viewer) {
  if (!viewer) return null
  if (Object.hasOwn(task, 'decision_request_id')) return task.decision_request_id
  return task.state === 'human_review' && task.waiting_on === viewer ? task.event_id : null
}

export function mayAnswer(task, session) {
  return actionableRequestId(task, recipient(session)) != null
}

function RecordedDecision({ attempt, revision, onChanged, receiptAction }) {
  const path = attempt.request.path && `${attempt.request.path}/${attempt.request.id}`
  const receipt = useResource(path ? decisionReceiptPath(path) : null, revision)
  return <DecisionAnswerReceipt path={path} requestId={attempt.request.id} receipt={receipt} fallback={attempt.answer}
    revision={revision} onChanged={onChanged} receiptAction={receiptAction} />
}

function DecisionResult({ attempt, draft, revision, onChanged, receiptAction }) {
  const status = attempt?.status
  if (status === 'answered' || status === 'saved') {
    return <RecordedDecision key={attempt.request.id} attempt={attempt} revision={revision}
      onChanged={onChanged} receiptAction={receiptAction} />
  }
  if (status !== 'closed' && status !== 'unavailable') return null

  return (
    <>
      <p role="status">{status === 'closed'
        ? 'This decision request was closed elsewhere. Ask the task owner for a new request if a decision is still needed.'
        : 'Could not confirm that your answer was recorded. Check the task’s activity or sign in again.'}</p>
      {draft?.id === attempt.request.id && (
        <details data-reload-blocked="true">
          <summary>Your draft</summary>
          <textarea aria-label="Draft answer" rows={3} readOnly value={[draft.choice, draft.note, draft.details].filter(Boolean).join('\n\n')} />
        </details>
      )}
    </>
  )
}

export function LinkedDecision({ ticket, requestId, task, session, project, revision, onChanged, receiptAction }) {
  const viewer = recipient(session)
  const login = useSignInHref(`${taskHref(ticket)}?decision-request=${requestId}`)
  const path = `/tasks/${encodeURIComponent(ticket)}/decision/${requestId}`
  const receipt = useResource(viewer ? decisionReceiptPath(path) : null, revision)
  if (session.pending || (session.error && session.error.status !== 401)) {
    return <ResourceStatus resource={session} label="your session" />
  }
  if (session.error?.status === 401 || (!viewer && session.data?.actor?.kind !== 'agent')) {
    return <p><a href={login}>Sign in to open this decision</a></p>
  }
  if (!viewer || receipt.error?.status === 404 || receipt.error?.status === 403) {
    return <p role="status">This decision request is unavailable to your account.</p>
  }
  if (receipt.error?.status === 401) return <p><a href={login}>Sign in to open this decision</a></p>
  if (receipt.data?.status === 'answered') {
    return <DecisionAnswerReceipt path={path} requestId={requestId} receipt={receipt} revision={revision}
      onChanged={onChanged} receiptAction={receiptAction} />
  }
  if (!receipt.data || receipt.error) return <ResourceStatus resource={receipt} label="this decision request" />
  if (receipt.data.status === 'closed') return <DecisionResult attempt={{ status: 'closed', request: { id: requestId } }} />
  const current = task && String(actionableRequestId(task, viewer)) === requestId
  return <>
    {current ? <>
      <Markdown text={task.note} />
      <EvidenceLinks links={task.links} />
    </> : <ResourceStatus resource={{ pending: true }} label="this decision request" />}
    <DecisionForm task={current ? task : undefined} session={session} project={project} revision={revision}
      onChanged={onChanged} receiptAction={receiptAction} showNext />
  </>
}

export default function DecisionForm({ task, session, project, revision, onChanged, onAnswerStarted, receiptAction, showNext }) {
  const { celebrate } = useAnswerCelebrations()
  const [draft, setDraft] = useState(null)
  const [attempt, setAttempt] = useState(null)
  const posting = useRef(null)
  const viewer = recipient(session)
  const ownAttempt = viewer && attempt?.recipient === viewer ? attempt : null
  const awaiting = task?.state === 'human_review'
  const currentRequestId = task ? actionableRequestId(task, viewer) : undefined
  const lastKnownRequest = useRef(currentRequestId)
  const observedRequest = task ? currentRequestId : lastKnownRequest.current
  const staleOpen = ownAttempt?.status === 'open' && observedRequest !== undefined && observedRequest !== ownAttempt.request.id
  const checking = ownAttempt?.status === 'checking' || staleOpen ? ownAttempt : null

  useEffect(() => {
    if (currentRequestId !== undefined) lastKnownRequest.current = currentRequestId
  }, [currentRequestId])

  useEffect(() => () => {
    const active = posting.current
    posting.current = null
    active?.abort()
  }, [])

  useEffect(() => {
    if (!checking) return
    const { request } = checking
    return watchDecision(`${request.path}/${request.id}`, result => {
      const current = lastKnownRequest.current
      if (result.status === 'open' && current !== undefined && current !== request.id) return false
      posting.current = null
      setAttempt({ ...checking, ...result })
      if (result.status === 'answered') setDraft(null)
      if (result.status === 'answered' || result.status === 'closed') onChanged()
    })
  }, [checking, onChanged])

  const login = task && signInHref(taskHref(task.id, task.key))
  if (awaiting && session.error?.status === 401) return <p><a href={login}>Sign in to answer</a></p>
  if (awaiting && (session.pending || session.error) && !ownAttempt) {
    return <ResourceStatus resource={session} label="your session" />
  }

  const request = ['saving', 'checking', 'open'].includes(ownAttempt?.status) ? ownAttempt.request
    : currentRequestId != null ? {
      id: currentRequestId,
      path: `/tasks/${encodeURIComponent(task.key || task.id)}/decision`,
      choices: task.context?.choices || [],
    } : null
  const formAttempt = ownAttempt?.request.id === request?.id ? ownAttempt : null
  const showForm = request && !['answered', 'closed', 'unavailable', 'saved'].includes(formAttempt?.status)
  const formId = `decision-form-${request?.id}`
  const canDefer = Boolean(task?.key && task.decision_request_id === request?.id)
  const answer = draft && draft.id === request?.id ? draft : emptyAnswer
  const { choice, other, note, details } = answer
  const pending = formAttempt?.status === 'saving' || Boolean(checking)
  const retry = formAttempt?.status === 'open' && !checking
  const error = formAttempt?.error
  const errorMessage = error?.status === 413
    ? 'Answer and details are too large to send. Shorten them and try again. Your draft is still here.'
    : error?.message
  const incomplete = request && answerIsIncomplete(request.choices, answer)

  function edit(change) {
    setDraft({ ...answer, id: request.id, ...change })
  }

  async function submit(event) {
    event.preventDefault()
    const current = lastKnownRequest.current
    if (posting.current || pending || incomplete || (current !== undefined && current !== request.id)) return
    const active = new AbortController()
    const submission = { request, recipient: viewer }
    let awaitingReceipt = false
    posting.current = active
    setAttempt({ ...submission, status: 'saving' })
    onAnswerStarted?.()
    try {
      const result = await decisionRequest(request.path, active, { body: {
        request_id: request.id, ...decisionAnswerBody(request.choices, answer),
      } })
      if (posting.current !== active) return
      setDraft(null)
      setAttempt({ ...submission, status: 'saved' })
      if (result?.agent_question === true) celebrate()
      onChanged()
    } catch (failure) {
      if (posting.current !== active) return
      awaitingReceipt = isUncertainDecision(failure)
      setAttempt(awaitingReceipt
        ? { ...submission, status: 'checking' }
        : { ...submission, status: 'failed', error: failure })
    } finally {
      if (!awaitingReceipt && posting.current === active) posting.current = null
    }
  }

  return (
    <>
      <DecisionResult attempt={ownAttempt} draft={draft} revision={revision}
        onChanged={onChanged} receiptAction={receiptAction} />
      {showForm && (
        <form className="ownership-form decision-form" id={formId} onSubmit={submit}
          data-reload-blocked={Boolean(pending || choice || other || note || details)}>
          <DecisionAnswerFields id={request.id} choices={request.choices} answer={answer} disabled={pending} onEdit={edit} />
          {checking && <p role="status">Connection interrupted. Checking whether your answer was recorded…</p>}
          {retry && <p role="status">This decision request is still open. Review your draft and retry.</p>}
          {error && <p role="alert">{errorMessage}{error.status === 401 && <> <a href={login}>Sign in</a></>}</p>}
        </form>
      )}
      {showForm && (
        <div className="inbox-item-actions decision-actions" role="group" aria-label="Inbox actions">
          <button className="decision-submit" type="submit" form={formId} disabled={pending || incomplete}>
            <Reply size={16} aria-hidden="true" />
            {formAttempt?.status === 'saving' ? 'Recording…' : retry ? 'Retry recording' : 'Record decision'}
          </button>
          {canDefer && <ReminderDate key={task.remind_on || ''}
            path={`/notifications/decisions/${encodeURIComponent(task.key)}/${request.id}/reminder`}
            saved={task.remind_on} deferAsk onChanged={onChanged} />}
          {showNext && currentRequestId === request.id && <InboxReceiptActions project={project} revision={revision}
            after={{ kind: 'decision', id: request.id }} disabled={pending} />}
        </div>
      )}
    </>
  )
}
