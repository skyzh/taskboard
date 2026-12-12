import React, { useId, useRef, useState } from 'react'
import { AskReplyForm, AttentionAnswer } from './AttentionRequests.jsx'
import { Markdown } from './Markdown.jsx'
import { ReportTime } from './ReportTime.jsx'
import { RequestParticipant } from './RequestMetadata.jsx'
import TransitionFeedback, { useTransitionRequest } from './TransitionFeedback.jsx'

export default function RecordFeedback({ recordKey, feedback, signedIn, onChanged }) {
  const id = useId()
  const attempt = useRef(null)
  const [resetKey, setResetKey] = useState(0)
  const [saved, setSaved] = useState([])
  const recorded = feedback?.responses || []
  const recordedIds = new Set(recorded.map(response => response.id))
  const responses = [...saved.filter(response => !recordedIds.has(response.id)), ...recorded]
  const canSubmit = Boolean(recordKey && signedIn && feedback?.enabled && feedback.can_submit === true)
  const mutation = useTransitionRequest(({ feedback: response }) => {
    attempt.current = null
    setResetKey(key => key + 1)
    setSaved(previous => [response, ...previous.filter(item => item.id !== response.id)])
    onChanged()
  }, 'Feedback recorded.')

  if (!feedback?.enabled && !responses.length) return null

  function submit({ answer, ...selection }) {
    if (!canSubmit || mutation.blocked) return
    const body = { ...selection, ...(answer?.trim() && { answer: answer.trim() }) }
    const response = JSON.stringify(body)
    if (attempt.current?.response !== response) {
      attempt.current = { response, key: crypto.randomUUID() }
    }
    return mutation.submit(`/tasks/${encodeURIComponent(recordKey)}/feedback`, {
      ...body, request_key: attempt.current.key,
    })
  }

  return (
    <section className="ticket-focus ticket-attention" aria-labelledby={id}>
      <h2 id={id}>Feedback</h2>
      {feedback?.enabled && feedback.question && <Markdown text={feedback.question} />}
      {canSubmit && <>
        <p>Feedback is saved on this record for its owner.</p>
        <AskReplyForm inline id={id} choices={feedback.options || []} resetKey={resetKey} pending={mutation.saving} disabled={mutation.blocked}
          onEdit={mutation.clear} onAnswer={submit} />
        <TransitionFeedback mutation={mutation} stableSuccess />
      </>}
      {responses.length > 0 && <ol className="event-list" aria-label="Recorded feedback">
        {responses.map(response => <li className="event-row attention-row" key={response.id}>
          <div>
            <p className="event-meta">
              <RequestParticipant identity={response.author} profile={response.author_profile} />
              {response.at && <ReportTime at={response.at} />}
            </p>
            {response.question && <Markdown text={response.question} />}
            <AttentionAnswer item={response} />
          </div>
        </li>)}
      </ol>}
    </section>
  )
}
