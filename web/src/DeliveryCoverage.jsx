import React from 'react'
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
  goal_explore: 'Goal Explore',
  goal_timed: 'Scheduled goal',
  goal_deadline: 'Goal deadline',
}

function cuesByReason(cues) {
  const groups = new Map()
  for (const { kind, reason } of cues) {
    const detail = reason || ''
    if (!groups.has(detail)) groups.set(detail, [])
    groups.get(detail).push(cueLabels[kind] ?? kind)
  }
  return groups
}

export default function DeliveryCoverage({ agentName, data }) {
  const runtime = data?.runtime
  const cues = data?.cues || []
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
        <dl className="notification-log-times" aria-label="Cue coverage">
          {Object.entries(coverageLabels).map(([state, label]) => {
            const matches = cues.filter(cue => (Object.hasOwn(coverageLabels, cue.state) ? cue.state : 'unknown') === state)
            return matches.length > 0 && (
              <div key={state}>
                <dt><strong>{label}</strong></dt>
                {[...cuesByReason(matches)].map(([reason, labels]) => (
                  <dd key={reason}>{labels.join(', ')}{reason && <span className="delivery-coverage-reason">{reason}</span>}</dd>
                ))}
              </div>
            )
          })}
        </dl>
      ) : <p className="event-meta">Cue coverage unknown</p>}
    </section>
  )
}
