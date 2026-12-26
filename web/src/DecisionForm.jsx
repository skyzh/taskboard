import React, { useEffect, useRef, useState } from 'react'
import { useAnswerCelebrations } from './AnswerCelebrations.jsx'
import { useResource } from './data.js'
import { decisionRequest, isUncertainDecision, watchDecision } from './decisionRecovery.js'
import DecisionAnswerFields, { answerIsIncomplete, decisionAnswerBody, emptyAnswer } from './DecisionAnswerFields.jsx'
import DecisionAnswerReceipt, { decisionReceiptPath } from './DecisionAnswerReceipt.jsx'
import { Markdown } from './Markdown.jsx'
import { TicketAskMetadata } from './RequestMetadata.jsx'
import { ReportTime } from './ReportTime.jsx'
import { EvidenceLinks, Options, profileName, ResourceStatus, signInHref, taskHref, useSignInHref } from './shared.jsx'
import InboxReceiptActions, { InboxReply, useInboxAdvance } from './InboxReceiptActions.jsx'

function recipient(session) {
  const actor = session.data?.actor
  return actor?.kind === 'human' ? actor.id ?? actor.name : null
}

function actionableRequestId(task, viewer) {
  if (!viewer) return null
  if (Object.hasOwn(task, 'decision_request_id')) return task.decision_request_id
  return task.state === 'human_review' && task.waiting_on === viewer ? task.event_id : null
}

function moveReplyFocus(button) {
  if (button && document.activeElement === button) button.closest('#ticket-question')?.focus({ preventScroll: true })
}

export function mayAnswer(task, session) {
  return actionableRequestId(task, recipient(session)) != null
}

export function QuestionPrompt({ task, question, children }) {
  const { review_needed, recommendation, delay_cost } = task.context ?? {}
  return <>
    {question && <p>Waiting on <strong>{profileName(question.recipient, question.recipient_profile)}</strong>
      {task.at && <> · <ReportTime at={task.at} /></>}
      {!question.assigned_to_viewer && '. You can also resolve it.'}</p>}
    {question && <TicketAskMetadata row={question} tags={task.context?.tags} />}
    {question && task.edited && <span className="event-meta">Edited</span>}
    <Markdown text={task.note} />
    {review_needed && <dl className="ticket-properties">
      <div><dt>Why a person needs to decide</dt><dd>{review_needed}</dd></div>
      <div><dt>Recommendation</dt><dd>{recommendation}</dd></div>
      <div><dt>Cost of waiting</dt><dd>{delay_cost}</dd></div>
    </dl>}
    {children}
    <EvidenceLinks links={task.links} />
  </>
}

function RecordedDecision({ attempt, revision, onChanged, receiptAction }) {
  const path = attempt.actorKind !== 'agent' && `${attempt.request.path}/${attempt.request.id}`
  const receipt = useResource(path ? decisionReceiptPath(path) : null, revision)
  return <DecisionAnswerReceipt path={path} requestId={attempt.request.id} receipt={receipt} fallback={attempt.answer}
    resolverProfile={attempt.resolverProfile} revision={revision} onChanged={onChanged}
    receiptAction={attempt.request.ticketQuestion?.assigned_to_viewer === false ? null : receiptAction} />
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
          <textarea aria-label="Draft answer" rows={3} readOnly
            value={[draft.choice || draft.selectedChoices?.join(', '), draft.note, draft.details].filter(Boolean).join('\n\n')} />
        </details>
      )}
    </>
  )
}

export function LinkedDecision({ ticket, requestId, task, session, project, revision, onChanged, receiptAction, ticketQuestion,
  inboxPass }) {
  const viewer = recipient(session)
  const login = useSignInHref(`${taskHref(ticket)}?decision-request=${requestId}`)
  const path = `/tasks/${encodeURIComponent(ticket)}/decision/${requestId}`
  const receipt = useResource(session.pending && !session.data ? null : viewer ? decisionReceiptPath(path) : path, revision)
  if ((session.pending && !session.data) || (session.error && session.error.status !== 401)) {
    return <ResourceStatus resource={session} label="your session" />
  }
  if (receipt.error?.status === 401 || (!session.data?.actor && receipt.error?.status === 403)) {
    return <p><a href={login}>Sign in to open this decision</a></p>
  }
  if (receipt.error?.status === 404 || receipt.error?.status === 403) {
    return <p role="status">This decision request is unavailable.</p>
  }
  if (receipt.data?.status === 'answered') {
    return <DecisionAnswerReceipt path={path} requestId={requestId} receipt={receipt} revision={revision}
      onChanged={onChanged} receiptAction={viewer ? receiptAction : null} />
  }
  if (!receipt.data || receipt.error) return <ResourceStatus resource={receipt} label="this decision request" />
  if (receipt.data.status === 'closed') return <DecisionResult attempt={{ status: 'closed', request: { id: requestId } }} />
  const current = task && String(actionableRequestId(task, viewer)) === requestId
  if (!current && task?.state === 'human_review' && String(task.event_id) === requestId) {
    return <QuestionPrompt task={task}>
      <Options options={task.context?.choices} />
    </QuestionPrompt>
  }
  return <>
    {current ? <QuestionPrompt task={task} question={ticketQuestion} />
      : <ResourceStatus resource={{ pending: true }} label="this decision request" />}
    <DecisionForm task={current ? task : undefined} session={session} project={project} revision={revision}
      onChanged={onChanged} receiptAction={receiptAction} ticketQuestion={ticketQuestion} inboxPass={inboxPass} showNext />
  </>
}

export default function DecisionForm({ task, session, project, revision, onChanged, onAnswerStarted, receiptAction, showNext,
  ticketQuestion, linkedRequestId, inboxPass }) {
  const { celebrate } = useAnswerCelebrations()
  const [draft, setDraft] = useState(null)
  const [attempt, setAttempt] = useState(null)
  const [savingDefer, setSavingDefer] = useState(false)
  const posting = useRef(null)
  const advanceInbox = useInboxAdvance(project, linkedRequestId ?? task?.key ?? task?.id, inboxPass)
  const actor = session.data?.actor
  const viewer = ticketQuestion || attempt?.request.ticketQuestion ? actor?.id : recipient(session)
  const ownAttempt = viewer && attempt?.recipient === viewer ? attempt : null
  const awaiting = task?.state === 'human_review'
  const activeRequestId = task ? ticketQuestion?.request_id ?? actionableRequestId(task, viewer) : undefined
  const currentRequestId = linkedRequestId && String(activeRequestId) !== linkedRequestId ? null : activeRequestId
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
      if (result.status === 'answered') moveReplyFocus(checking.button)
      setAttempt({ ...checking, ...result })
      if (result.status === 'answered') setDraft(null)
      if (result.status === 'answered' && checking.advance) {
        void advanceInbox({ kind: 'decision', id: request.id }).then(onChanged)
      } else if (result.status === 'answered' || result.status === 'closed'
        || (result.status === 'unavailable' && request.ticketQuestion)) onChanged()
    })
  }, [checking, onChanged, advanceInbox])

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
      multiple: task.context?.selection_mode === 'multiple',
      ticketQuestion,
    } : null
  const formAttempt = ownAttempt?.request.id === request?.id ? ownAttempt : null
  const showForm = request && !['answered', 'closed', 'unavailable', 'saved'].includes(formAttempt?.status)
  const formId = `decision-form-${request?.id}`
  const canDefer = Boolean(task?.key && task.decision_request_id === request?.id)
  const answer = draft && draft.id === request?.id ? draft : emptyAnswer
  const { choice, selectedChoices, other, note, details } = answer
  const pending = formAttempt?.status === 'saving' || Boolean(checking)
  const retry = formAttempt?.status === 'open' && !checking
  const error = formAttempt?.error
  const errorMessage = error?.status === 413
    ? 'Answer and details are too large to send. Shorten them and try again. Your draft is still here.'
    : error?.message
  const incomplete = request && answerIsIncomplete(request.choices, answer, request.multiple)

  function edit(change) {
    setDraft({ ...answer, id: request.id, ...change })
  }

  async function submit(event) {
    event.preventDefault()
    const current = lastKnownRequest.current
    if (posting.current || pending || savingDefer || incomplete || (current !== undefined && current !== request.id)) return
    const active = new AbortController()
    const button = event.nativeEvent?.submitter
    const advance = showNext && button?.dataset.inboxAdvance === 'true'
    const submission = { request, recipient: viewer, actorKind: actor?.kind, advance, button }
    const body = decisionAnswerBody(request.choices, answer, request.multiple)
    let awaitingReceipt = false
    posting.current = active
    setAttempt({ ...submission, status: 'saving' })
    onAnswerStarted?.()
    try {
      const path = request.ticketQuestion ? `${request.path}/resolve` : request.path
      const result = await decisionRequest(path, active, { body: { request_id: request.id, ...body } })
      if (posting.current !== active) return
      if (advance) await advanceInbox({ kind: 'decision', id: request.id })
      if (posting.current !== active) return
      moveReplyFocus(button)
      setDraft(null)
      const recorded = result?.answer_event_id ? {
        ...body, note: body.note || body.choice, event_id: result.answer_event_id, resolved_by: result.resolved_by,
      } : undefined
      setAttempt({ ...submission, status: 'saved', answer: recorded, resolverProfile: actor })
      if (result?.agent_question === true) celebrate()
      onChanged()
    } catch (failure) {
      if (posting.current !== active) return
      const uncertain = isUncertainDecision(failure)
      awaitingReceipt = uncertain && actor?.kind !== 'agent'
      if (awaitingReceipt) {
        setAttempt({ ...submission, status: 'checking' })
      } else if (uncertain) {
        setAttempt({ ...submission, status: 'unavailable' })
        onChanged()
      } else {
        setAttempt({ ...submission, status: 'failed', error: failure })
      }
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
          data-reload-blocked={Boolean(pending || choice || selectedChoices?.length || other || note || details)}>
          <DecisionAnswerFields id={request.id} choices={request.choices} multiple={request.multiple}
            answer={answer} disabled={pending} onEdit={edit} />
          {checking && <p role="status">Connection interrupted. Checking whether your answer was recorded…</p>}
          {retry && <p role="status">This decision request is still open. Review your draft and retry.</p>}
          {error && <p role="alert">{errorMessage}{error.status === 401 && <> <a href={login}>Sign in</a></>}</p>}
        </form>
      )}
      {showForm && (
        <InboxReceiptActions project={project} revision={revision} after={{ kind: 'decision', id: request.id }}
          pass={inboxPass} showReturn={false}
          showNext={showNext && currentRequestId === request.id} disabled={pending || savingDefer}
          actionBar={{
            primary: navigating => (
              <InboxReply form={formId} disabled={pending || savingDefer || navigating || incomplete} busy={pending}>
                {formAttempt?.status === 'saving' ? 'Recording…' : retry ? 'Retry recording' : 'Reply'}
              </InboxReply>
            ),
            advance: { label: 'Reply and next', form: formId, disabled: incomplete },
            defer: canDefer && {
              path: `/notifications/decisions/${encodeURIComponent(task.key)}/${request.id}/reminder`,
              saved: task.remind_on, disabled: pending, onSaving: setSavingDefer, onChanged,
            },
          }} />
      )}
    </>
  )
}
