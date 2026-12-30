import React, { useId } from 'react'
import { Timestamp } from './shared.jsx'

const runtimeLabels = {
  running: 'Running',
  stopped: 'Stopped',
  unknown: 'Unknown',
}

const modeLabels = {
  raft_app: 'Raft app',
  full_inbox: 'Full Inbox',
  ready_and_goal: 'Ready and goal cues',
}

const coverageLabels = {
  disabled: 'Disabled',
  enabled: 'Enabled',
  unknown: 'Unknown',
}

const deliveryLabels = {
  enabled: 'Board delivery enabled',
  off: 'Board delivery off',
  stopped: 'Board delivery stopped',
  paused: 'Repeat alerts paused',
  unknown: 'Board delivery status unknown',
}

const cueLabels = {
  ready: 'Ready work',
  review: 'Independent review',
  report: 'Worker report',
  readiness: 'Readiness check',
  request: 'Agent request',
  decision: 'Decision request',
  reminder: 'Scheduled work',
  in_progress: 'Stalled In progress',
  shared_ready: 'Unassigned Ready work',
  worker_checkpoint: 'Worker checkpoint',
  'resolved-wait': 'Blocker resolved',
  'wait-review': 'Waiting review',
  ask_recheck: 'Request follow-up',
  goal_review: 'Goal Review',
  goal_advance: 'Scheduled Advance', goal_explore: 'Goal Explore',
  goal_timed: 'Scheduled goal',
  goal_deadline: 'Goal deadline',
}

export function DeliveryIndicator({ delivery }) {
  const state = Object.hasOwn(deliveryLabels, delivery?.state) ? delivery.state : 'unknown'
  const tone = state === 'enabled' || state === 'unknown' ? state : 'disabled'
  return <span className="delivery-indicator" data-tone={tone}>{deliveryLabels[state]}</span>
}

export default function DeliveryCoverage({ agentName, data }) {
  const runtime = data?.runtime
  const cues = data?.cues || []
  const reasons = [...new Set(cues.map(cue => cue.reason).filter(Boolean))]
  const reasonPrefix = useId()
  return (
    <section className="delivery-coverage" aria-label={`Delivery coverage for ${agentName}`}>
      <dl className="notification-log-times">
        <div>
          <dt>Shared sender status</dt>
          <dd>
            <strong>{runtimeLabels[runtime?.state] ?? runtimeLabels.unknown}</strong>
            {runtime?.mode && <> · {modeLabels[runtime.mode] ?? runtime.mode}</>}
            {runtime?.observed_at && <> · Observed <Timestamp at={runtime.observed_at} /></>}
            {runtime?.revision && <> · <code title={runtime.revision}>{runtime.revision.slice(0, 12)}</code></>}
          </dd>
        </div>
      </dl>
      {(!runtime || runtime.state === 'unknown') && (
        <p className="event-meta">The shared worker hasn’t confirmed this choice. Existing senders may still be active.</p>
      )}
      {cues.length > 0 ? (
        <section aria-label="Events">
          <p><strong>Events</strong></p>
          <ul className="delivery-events" role="list">
            {cues.map(({ kind, state, reason }) => {
              const tone = Object.hasOwn(coverageLabels, state) ? state : 'unknown'
              return <li key={kind} className="delivery-event" data-tone={tone} title={reason}
                aria-describedby={reason ? `${reasonPrefix}-${reasons.indexOf(reason)}` : undefined}>
                {cueLabels[kind] ?? kind} · {coverageLabels[tone]}
              </li>
            })}
          </ul>
          {reasons.map((reason, index) => (
            <p className="event-meta" key={reason} id={`${reasonPrefix}-${index}`}>
              {data.delivery?.state === 'paused' && reason === data.delivery.reason
                ? 'Repeat alerts are paused. New Ready items and reviews remain eligible.' : reason}
            </p>
          ))}
        </section>
      ) : <p className="event-meta">Event coverage unknown</p>}
    </section>
  )
}
