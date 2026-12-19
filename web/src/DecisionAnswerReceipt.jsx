import OriginalQuestion from './OriginalQuestion.jsx'
import React, { useEffect, useRef, useState } from 'react'
import { BoardLink } from './BoardNavigation.jsx'
import { queryPath, useLoadedPages, useResource } from './data.js'
import { decisionRequest, isUncertainDecision } from './decisionRecovery.js'
import DecisionAnswerFields, { SelectedChoices, answerIsIncomplete, decisionAnswerBody } from './DecisionAnswerFields.jsx'
import { Markdown, MarkdownInline } from './Markdown.jsx'
import { ReportTime } from './ReportTime.jsx'
import { eventHref, LoadMore, olderVersionCount, profileName } from './shared.jsx'

const historyFilters = { history: 'true' }
const readVersions = receipt => receipt.history.versions

export function decisionReceiptPath(path) {
  return queryPath(path, historyFilters)
}

function AnswerText({ answer }) {
  const selectedText = answer.choice || answer.selected_choices?.join(', ')
  return <>
    {answer.choice && <p>Selected <MarkdownInline text={answer.choice} links={false} /></p>}
    <SelectedChoices choices={answer.selected_choices} />
    {answer.note !== selectedText && <Markdown text={answer.note} />}
    {answer.details && <Markdown text={answer.details} />}
  </>
}

function AnswerHistory({ path, revision, history }) {
  const { versions } = history
  const page = useLoadedPages(path, historyFilters, revision, {
    cursorParam: 'before_generation', readPage: readVersions, firstPage: versions,
  })
  return <details>
    <summary>Answer history</summary>
    <ol className="context-list">
      {page.data.items.map(version => <li key={version.generation}>
        <p><strong>{version.generation === 1 ? 'Original answer' : `Version ${version.generation}`}</strong>
          {' · '}<ReportTime at={version.at} /></p>
        <AnswerText answer={version} />
      </li>)}
    </ol>
    <LoadMore page={page} label="answer versions" exactRemaining={olderVersionCount(page.data.next_cursor)} />
  </details>
}

export default function DecisionAnswerReceipt({ path, requestId, receipt, fallback, originalQuestion, resolverProfile, revision, onChanged, receiptAction }) {
  const [draft, setDraft] = useState(null)
  const [feedback, setFeedback] = useState(null)
  const [saving, setSaving] = useState(false)
  const active = useRef(null)
  const editButton = useRef(null)
  const editor = useRef(null)
  const data = receipt.data
  const answer = data?.status === 'answered' ? data.answer : fallback
  const resolver = answer?.resolved_by
  const knownProfile = resolverProfile?.id === resolver ? resolverProfile : null
  const decisionEvent = useResource(resolver && !knownProfile ? `/activity/${answer.event_id}` : null, revision)
  const resolverName = resolver && profileName(resolver, knownProfile || decisionEvent.data?.actor_profile)
  const history = data?.history
  // Older receipts and viewers other than the responder have no edit history.
  const question = history?.question || originalQuestion
  const request = useResource(!question && answer && requestId ? `/activity/${requestId}` : null, revision)
  const event = request.data?.event || request.data
  const visiblePrompt = event?.id === Number(requestId) && ['assign-human', 'redirect-decision'].includes(event.action)
    ? event : null
  const choices = history?.question.choices || []
  const multiple = history?.question.selection_mode === 'multiple'
  const eligible = data?.answer?.can_edit === true && history?.question.event_id === Number(requestId)
    && Number.isSafeInteger(answer?.event_id) && Number.isSafeInteger(answer.generation)
  const available = eligible && !receipt.pending && !receipt.lastError
  const changed = Boolean(draft && eligible && draft.generation !== answer.generation)

  useEffect(() => () => {
    active.current?.abort()
    active.current = null
  }, [])

  function open() {
    setFeedback(null)
    const selectedText = answer.choice || answer.selected_choices?.join(', ')
    setDraft({
      generation: answer.generation, choice: answer.other ? '' : answer.choice || '', other: Boolean(answer.other),
      selectedChoices: answer.selected_choices || [],
      note: !answer.other && selectedText === answer.note ? '' : answer.note || '', details: answer.details || '',
    })
    // The form mounts after the button click.
    requestAnimationFrame(() => editor.current?.focus())
  }

  function close() {
    setDraft(null)
    setFeedback(null)
    requestAnimationFrame(() => editButton.current?.focus())
  }

  async function save(event) {
    event.preventDefault()
    if (active.current || !available || !draft || changed || answerIsIncomplete(choices, draft, multiple)) return
    const controller = new AbortController()
    active.current = controller
    setSaving(true)
    setFeedback(null)
    try {
      await decisionRequest(path, controller, { method: 'PATCH', body: {
        answer_event_id: answer.event_id, generation: draft.generation, ...decisionAnswerBody(choices, draft, multiple),
      } })
      if (active.current !== controller) return
      receipt.retry()
      setDraft(null)
      setFeedback({ text: 'Answer updated.' })
      onChanged?.()
    } catch (error) {
      if (active.current !== controller) return
      if (isUncertainDecision(error) || [401, 403, 404].includes(error.status)) receipt.retry()
      setFeedback({ error: true, text: error.status === 409
        ? 'The answer could not be saved. Your draft is still here.'
        : error.message || 'Could not save your answer. Your draft is still here.' })
    } finally {
      if (active.current === controller) {
        active.current = null
        setSaving(false)
      }
    }
  }

  return (
    <div className="decision-result">
      <p><span role="status">Decision recorded.{resolverName && <> Resolved by {resolverName}.</>}</span>
        {answer && <> <BoardLink href={eventHref(answer.event_id)}>{resolver ? 'View answer' : 'View your answer'}</BoardLink></>}
        {answer?.at && <> · <ReportTime at={answer.at} /></>}</p>
      {answer && <AnswerText answer={answer} />}
      <OriginalQuestion question={question || visiblePrompt} />
      {history && <AnswerHistory path={path} revision={revision} history={history} />}
      {feedback && <p role={feedback.error ? 'alert' : 'status'}>{feedback.text}</p>}
      {draft && !eligible && !receipt.pending && !receipt.lastError
        && <p role="status">This answer can no longer be edited. Your draft is still here.</p>}
      {receipt.lastError && draft && <p role="alert">Could not refresh the answer. <button type="button"
        disabled={receipt.pending || saving} onClick={receipt.retry}>Retry</button></p>}
      {draft && (
        <form ref={editor} tabIndex={-1} aria-label="Edit answer" className="ownership-form decision-form"
          onSubmit={save} data-reload-blocked="true">
          <DecisionAnswerFields id={`${requestId}-edit`} choices={choices} multiple={multiple} answer={draft}
            disabled={saving || !eligible || Boolean(receipt.lastError)}
            onEdit={change => setDraft(previous => ({ ...previous, ...change }))} />
          {changed && <p role="status">The recorded answer changed. Review it before saving your draft.</p>}
          <div className="inbox-item-actions decision-actions">
            {changed && <button className="decision-return" type="button" disabled={!available || saving} onClick={() => {
              setDraft({ ...draft, generation: answer.generation })
              setFeedback(null)
            }}>Keep editing this draft</button>}
            <button className="decision-submit" type="submit"
              disabled={!available || saving || changed || answerIsIncomplete(choices, draft, multiple)}>
              {saving ? 'Saving…' : 'Save answer'}
            </button>
            <button className="decision-return" type="button" disabled={saving} onClick={close}>Cancel</button>
          </div>
        </form>
      )}
      <div className="inbox-item-actions decision-actions">
        {eligible && !receipt.lastError && !draft && <button className="decision-return" ref={editButton} type="button"
          disabled={!available} onClick={open}>Edit answer</button>}
        {receiptAction}
      </div>
    </div>
  )
}
