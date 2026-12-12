import React from 'react'

const counts = new Intl.NumberFormat('en-US')
const durations = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 })
const carriers = { raft_app: 'Raft App', raft_reminder: 'Raft reminder', local_command: 'Local command', external: 'External carrier' }
const cueKinds = { ready: 'Ready', in_progress: 'Stalled work', goal_review: 'Goal review', goal_explore: 'Goal exploration' }
const stages = [
  ['eligible_to_acceptance', 'Eligible to accepted'],
  ['acceptance_to_pickup', 'Accepted to signed pickup'],
  ['acceptance_to_delivery', 'Accepted to observed delivery'],
]

function elapsed(milliseconds) {
  if (milliseconds == null) return '—'
  if (milliseconds < 1000) return counts.format(milliseconds) + ' ms'
  if (milliseconds < 600_000) return durations.format(milliseconds / 1000) + ' s'
  if (milliseconds < 3_600_000) return durations.format(milliseconds / 60_000) + ' min'
  return durations.format(milliseconds / 3_600_000) + ' h'
}

function outcomes(values, labels) {
  return labels.flatMap(([key, label]) => values[key] ? [counts.format(values[key]) + ' ' + label] : [])
}

export default function DeliveryLatency({ groups, shared = false, showScope = false }) {
  const headingId = shared ? 'stats-shared-delivery-latency' : 'stats-delivery-latency'
  const heading = showScope ? 'Delivery and pickup latency for your scope' : 'Delivery and pickup latency'
  return (
    <section className="panel" aria-labelledby={headingId}>
      <h2 id={headingId}>{heading}</h2>
      {groups.length ? (
        <>
          <p className="stats-note">
            Eligibility uses a recorded Ready transition or scheduled due time. Linked pickups have a signed cue reference.
            Manual pickup requires separate evidence.
          </p>
          <table className="stats-table stats-delivery-latency" aria-labelledby={headingId}>
            <thead><tr>
              <th scope="col">Stage</th>
              <th scope="col">Samples</th>
              <th scope="col" aria-label="50th percentile">p50</th>
              <th scope="col" aria-label="95th percentile">p95</th>
            </tr></thead>
            {groups.map(({ carrier, kind, cues, acceptance, suppressed, delivery_observed: observed, pickup, intervals }) => {
              const sendCounts = outcomes(acceptance, [
                ['accepted', 'accepted'], ['rejected', 'rejected'], ['pending', 'pending'], ['unknown', 'unknown acceptance'],
              ])
              if (suppressed) sendCounts.push(counts.format(suppressed) + ' suppressed')
              if (observed) sendCounts.push(counts.format(observed) + ' delivery observed')
              const pickupCounts = outcomes(pickup, [
                ['linked', 'linked'], ['manual', 'manual'], ['fallback', 'fallback'], ['unknown', 'unknown pickup'],
              ])
              return (
                <tbody key={JSON.stringify([carrier, kind])}>
                  <tr className="stats-delivery-latency-group">
                    <th scope="rowgroup" colSpan={4}>
                      <strong>{carriers[carrier] ?? carrier} · {cueKinds[kind] ?? kind.replaceAll('_', ' ')}</strong>
                      <div className="stats-note">
                        {[counts.format(cues) + (cues === 1 ? ' cue' : ' cues'), ...sendCounts].join(' · ')}
                      </div>
                      {pickupCounts.length > 0 && <div className="stats-note">Pickup · {pickupCounts.join(' · ')}</div>}
                    </th>
                  </tr>
                  {stages.map(([key, label]) => {
                    const timing = intervals[key]
                    return (
                      <tr key={key}>
                        <th scope="row">{label}</th>
                        {timing.samples > 0 ? <>
                          <td>{counts.format(timing.samples)}</td>
                          <td>{elapsed(timing.p50_ms)}</td>
                          <td>{elapsed(timing.p95_ms)}</td>
                        </> : <td colSpan={3}>No samples</td>}
                      </tr>
                    )
                  })}
                </tbody>
              )
            })}
          </table>
        </>
      ) : <p className="stats-note">No delivery cues recorded in this period.</p>}
    </section>
  )
}
