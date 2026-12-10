import React, { useState } from 'react'
import StableActionStatus from './StableActionStatus.jsx'
import { request } from './data.js'
import { useTimeZone } from './timeZone.js'

export const recommendedTextLength = 4000

export function textLengthWarning(error) {
  if (error.status !== 400 || error.code !== 'TEXT_LENGTH_CONFIRMATION_REQUIRED') return null
  return error.limit
    ? `This draft exceeds the recommended length of ${error.limit.toLocaleString()} characters.`
    : 'This draft exceeds the recommended length.'
}

function askPolicyFeedback(policy) {
  const quota = policy?.recipient
  const remaining = quota?.remaining
  const summary = Number.isSafeInteger(remaining) && `${remaining} of ${quota.limit} recipient Asks remaining.`
  return [policy?.ticket?.warning, summary].filter(Boolean).join(' ')
}

export function useTransitionRequest(onChanged, success, onFailure) {
  const [saving, setSaving] = useState(false)
  const [feedback, setFeedback] = useState(null)
  const [forceReason, setForceReason] = useState('')
  const warning = feedback?.pendingRequest

  async function send(pendingRequest) {
    const { path, body, method } = pendingRequest
    setSaving(true)
    setFeedback(null)
    try {
      const result = await request(path, { method, body })
      if (forceReason) setForceReason('')
      const text = [success, askPolicyFeedback(result?.ask_policy)].filter(Boolean).join(' ')
      if (text) setFeedback({ text })
      onChanged(result)
    } catch (failure) {
      const textWarning = !body.force_text && textLengthWarning(failure)
      const askWarning = failure.status === 409 && failure.code === 'ASK_ALREADY_PENDING'
      const transitionWarning = failure.status === 409 && failure.code === 'TRANSITION_CONFIRMATION_REQUIRED'
      const reasonedOverride = failure.reasonedOverride
      const parkWarning = !body.confirm_long_park && failure.status === 409 && failure.suggestedLatestAt
      const deliveryWarning = !body.force_delivery && failure.status === 409 && failure.code === 'confirm_peer_delivery'
      const deliveryMessage = deliveryWarning && 'Taskboard could not verify the agent’s watcher. Pickup may take longer. You can DM the recipient with the ask link after sending.'
      setFeedback({
        error: true, text: [textWarning || deliveryMessage || failure.message,
          askPolicyFeedback(failure.askPolicy)].filter(Boolean).join(' '),
        ...((reasonedOverride || textWarning || askWarning || transitionWarning || deliveryWarning || parkWarning) && {
          pendingRequest: textWarning ? { ...pendingRequest, confirmedTextLimit: failure.limit } : pendingRequest,
        }),
        ...(reasonedOverride && { reasonedOverride }),
        ...(textWarning && { confirmTextLength: true }),
        ...(askWarning && { confirmAsk: true }),
        ...(deliveryWarning && { confirmDelivery: true }),
        ...(parkWarning && { suggestedLatestAt: failure.suggestedLatestAt }),
        ...(failure.parkLimit && { parkLimit: failure.parkLimit }),
        ...(body.transition === 'wait' && failure.status === 409
          && failure.code === 'WAIT_DEPENDENCY_CYCLE' && { waitCycle: failure.waitCycle }),
      })
      if (forceReason && (reasonedOverride || (!textWarning && !askWarning && !transitionWarning))) setForceReason('')
      onFailure?.(failure)
    } finally {
      setSaving(false)
    }
  }

  return {
    saving, feedback, forceReason, setForceReason,
    blocked: saving || Boolean(warning),
    submit(path, body, method = 'POST') {
      if (!saving && !warning) return send({ path, body, method })
    },
    retry() {
      if (saving || !warning) return
      const override = feedback.reasonedOverride
      if (!override) {
        if (feedback.confirmTextLength) return send({ ...warning, body: { ...warning.body, force_text: true } })
        if (feedback.confirmDelivery) return send({ ...warning, body: { ...warning.body, force_delivery: true } })
        if (feedback.suggestedLatestAt) return send({ ...warning, body: { ...warning.body, confirm_long_park: true } })
      }
      const reason = forceReason.trim()
      if (reason) {
        const { flag = 'force', reason: reasonField = 'force_reason' } = override || {}
        const body = { ...warning.body, [flag]: true, [reasonField]: reason }
        if (flag === 'force' && body.force_text && [...reason].length > (warning.confirmedTextLimit ?? recommendedTextLength)) {
          delete body.force_text
          delete body.force_text_reason
        }
        return send({ ...warning, body })
      }
    },
    clear() {
      setFeedback(null)
      if (forceReason) setForceReason('')
    },
  }
}

function ParkAdvisoryMessage({ at }) {
  const { formatDay, formatClock } = useTimeZone()
  return <>Suggested latest revisit is <time dateTime={at}>{formatDay(at)} at {formatClock(at)}</time>.</>
}

function ParkLimitMessage({ latestAt, hours }) {
  const { formatDay, formatClock } = useTimeZone()
  return <>This project allows parking up to {hours.toLocaleString()} {hours === 1 ? 'hour' : 'hours'}. Choose a revisit
    no later than <time dateTime={latestAt}>{formatDay(latestAt)} at {formatClock(latestAt)}</time>.</>
}

export default function TransitionFeedback({ mutation, stableSuccess = false }) {
  const { feedback, saving, forceReason, setForceReason, retry, clear } = mutation
  const suggested = feedback?.suggestedLatestAt
  const reasoned = feedback?.reasonedOverride
  return (
    <>
      {stableSuccess && <StableActionStatus message={feedback?.error ? null : feedback?.text} receiptKey={feedback} />}
      {feedback && (!stableSuccess || feedback.error) && <p role={feedback.error ? 'alert' : 'status'}>{suggested
        ? <ParkAdvisoryMessage at={suggested} />
        : feedback.parkLimit ? <ParkLimitMessage {...feedback.parkLimit} /> : feedback.text}</p>}
      {feedback?.confirmTextLength && !reasoned ? <>
        <button type="button" disabled={saving} onClick={retry}>Keep full text</button>
        <button type="button" disabled={saving} onClick={clear}>Edit text</button>
      </> : feedback?.confirmDelivery && !reasoned ? <>
        <button type="button" disabled={saving} onClick={retry}>Send anyway</button>
        <button type="button" disabled={saving} onClick={clear}>Back to draft</button>
      </> : suggested && !reasoned ? <>
        <button type="button" disabled={saving} onClick={retry}>Keep later time</button>
        <button type="button" disabled={saving} onClick={clear}>Change time</button>
      </> : feedback?.pendingRequest && <>
        <label>{feedback.confirmAsk ? 'Reason for sending anyway' : 'Reason for overriding the warning'}
          <textarea value={forceReason} onChange={event => setForceReason(event.target.value)}
            rows={2} disabled={saving} />
        </label>
        <button type="button" disabled={saving || !forceReason.trim()} onClick={retry}>
          {feedback.confirmAsk ? 'Send anyway' : 'Apply override'}
        </button>
        <button type="button" disabled={saving} onClick={clear}>
          {feedback.confirmAsk ? 'Back to draft' : 'Cancel override'}
        </button>
      </>}
    </>
  )
}
