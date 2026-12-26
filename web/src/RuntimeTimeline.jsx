import React, { useState } from 'react'
import { ReadingsStatus, useReadings } from './StatsReadings.jsx'
import { useTimeZone } from './timeZone.js'

const nativeStates = {
  active: 'Active',
  online: 'Online',
  idle: 'Idle',
  offline: 'Offline',
  error: 'Error',
}

const mixedStates = {
  ...nativeStates,
  idle: 'Native Idle',
  busy: 'Directory Busy',
  'directory-idle': 'Directory Idle',
  unknown: 'Directory Unknown',
  inactive: 'Directory Inactive',
}

const activityPresence = {
  thinking: 'active',
  working: 'active',
  error: 'error',
  offline: 'offline',
}
const legacyPresence = { working: 'active', idle: 'idle', unavailable: 'offline' }
const statePriority = { unknown: 1, inactive: 2, offline: 3, error: 4, idle: 5, 'directory-idle': 5, online: 6, busy: 7, active: 8 }

function directoryPresence(interval) {
  if (!(interval.reading_count ?? interval.readings?.length)) return
  const activity = interval.directory_activity
  if (activity === 'idle') return 'directory-idle'
  if (activity === 'busy' || activity === 'unknown' || activity === 'inactive') return activity
}

function presence(interval) {
  const directory = directoryPresence(interval)
  if (directory) return directory
  if (interval.raft_activity === 'online') {
    return interval.raft_status?.endsWith(': Idle') ? 'idle' : 'online'
  }
  return interval.raft_activity ? activityPresence[interval.raft_activity] : legacyPresence[interval.state]
}

function intervalLabel(interval, legend) {
  if (!(interval.reading_count ?? interval.readings?.length)) return 'No reading'
  const state = presence(interval)
  if (state === 'idle' && !interval.raft_activity) return nativeStates.idle
  return legend[state] ?? 'Unknown'
}

function chartBlocks(intervals, start, end, blockMilliseconds) {
  const firstBlock = Math.floor(start / blockMilliseconds) * blockMilliseconds
  const blocks = new Map()
  for (const interval of intervals) {
    const state = presence(interval)
    if (!state || !(interval.reading_count ?? interval.readings?.length)) continue
    const left = Math.max(start, Date.parse(interval.start_at))
    const right = Math.min(end, Date.parse(interval.end_at))
    if (right <= left) continue
    const first = Math.floor((left - firstBlock) / blockMilliseconds)
    const last = Math.ceil((right - firstBlock) / blockMilliseconds)
    for (let index = first; index < last; index += 1) {
      if (statePriority[state] > (statePriority[blocks.get(index)] ?? 0)) blocks.set(index, state)
    }
  }

  const bars = []
  for (const [index, state] of blocks) {
    const block = firstBlock + index * blockMilliseconds
    const left = Math.max(start, block)
    const right = Math.min(end, block + blockMilliseconds)
    const previous = bars.at(-1)
    if (previous?.right === left && previous.state === state) previous.right = right
    else bars.push({ left, right, state })
  }
  return bars
}

function ReadingTimes({ readings }) {
  const [open, setOpen] = useState(false)
  const { formatDay, formatClock } = useTimeZone()
  const time = at => <time dateTime={at}>{formatDay(at)} {formatClock(at)}</time>
  if (!readings.length) return null
  if (readings.length === 1) return <span> · Reading at {time(readings[0])}</span>
  return (
    <details onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>{readings.length} readings</summary>
      {open && <ul>{readings.map(at => <li key={at}>{time(at)}</li>)}</ul>}
    </details>
  )
}

export default function RuntimeTimeline({ timeline, bucketSeconds, stats }) {
  const details = useReadings(stats, 'runtime')
  const rows = new Map(details.data?.agents.map(agent => [agent.id, agent.intervals]))
  const { formatDate, formatDay, formatTimestamp } = useTimeZone()
  const { from, to, agents, scope } = timeline
  const allProjects = scope === 'all'
  const start = Date.parse(from)
  const end = Date.parse(to)
  const duration = end - start
  const blockMilliseconds = bucketSeconds * 1000
  const blockLabel = bucketSeconds < 3600 ? `${bucketSeconds / 60}-minute` : `${bucketSeconds / 3600}-hour`
  const showDate = formatDay(from) !== formatDay(to)
  const label = at => formatTimestamp(at, showDate)
  const empty = allProjects && timeline.projects.length === 0
  const hasDirectoryReadings = agents.some(agent => agent.intervals.some(directoryPresence))
  const legend = hasDirectoryReadings ? mixedStates : nativeStates
  return (
    <section className="panel runtime-timeline" aria-labelledby="runtime-timeline-title">
      <h2 id="runtime-timeline-title">Agent working periods</h2>
      {empty ? (
        <p className="stats-note">No visible projects are enrolled for runtime reporting.</p>
      ) : <>
        <p className="stats-note">
          The chart groups status into {blockLabel} blocks. Expand an agent’s intervals for exact readings.{' '}
          {allProjects ? 'Each agent appears once across the projects you can see.'
            : 'Rows include each agent’s overall runtime, including time spent on other projects.'}
        </p>
        {hasDirectoryReadings && <p className="stats-note">
          Directory Busy combines Working and Thinking. Directory Idle describes the parent turn at scan time and can include Online.
          Neither tells you whether the agent can receive a delivery or whether child agents are active.
        </p>}
        <ul className="runtime-legend" role="list">
          {Object.entries(legend).map(([state, name]) => (
            <li key={state}><span className="runtime-key"><span className={`runtime-state ${state}`} aria-hidden="true" /></span>{name}</li>
          ))}
          <li><span className="runtime-key" aria-hidden="true" />No state evidence</li>
        </ul>
        <div className="runtime-axis">
          {[from, to].map(at => <time key={at} dateTime={at}>
            {showDate && <><span>{formatDate(at)}</span>{' '}</>}
            {formatTimestamp(at, false)}
          </time>)}
        </div>
        {agents.length ? <ul className="runtime-agents" role="list">
          {agents.map(agent => {
            const intervals = stats?.readings_on_demand ? rows.get(agent.id) : agent.intervals
            const show = !stats?.readings_on_demand || details.expanded.includes(agent.id)
            return (
              <li key={agent.id}>
                <h3>{agent.name}</h3>
                <div className="runtime-track" aria-hidden="true">
                  {chartBlocks(agent.intervals, start, end, blockMilliseconds).map(({ left, right, state }) => (
                    <span key={left} className={`runtime-state ${state}`} style={{
                      left: `${(left - start) / duration * 100}%`, width: `${(right - left) / duration * 100}%`,
                    }} />
                  ))}
                </div>
                <details onToggle={event => details.toggle(agent.id, event.currentTarget.open)}>
                  <summary>Intervals for {agent.name}</summary>
                  {show && (intervals ? <ul>
                    {intervals.map(interval => (
                      <li key={interval.start_at}>
                        {intervalLabel(interval, legend)} ·{' '}
                        <time dateTime={interval.start_at}>{label(interval.start_at)}</time> to <time dateTime={interval.end_at}>{label(interval.end_at)}</time>
                        {interval.raft_status && <span> · {interval.raft_status}</span>}
                        <ReadingTimes readings={interval.readings || []} />
                      </li>
                    ))}
                  </ul> : <ReadingsStatus resource={details} />)}
                  {intervals && show && details.error && <ReadingsStatus resource={details} />}
                </details>
              </li>
            )
          })}
        </ul> : <p className="stats-note">{allProjects ? 'No agents in enrolled projects.' : 'No agents in this project.'}</p>}
      </>}
    </section>
  )
}
