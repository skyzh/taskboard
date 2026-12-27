import React, { useEffect, useState } from 'react'
import DailyTokens from './DailyTokens.jsx'
import { BoardLink, useBoardNavigation } from './BoardNavigation.jsx'
import { isBackendError } from './boardAvailability.js'
import { queryPath, useResource } from './data.js'
import DeliveryLatency from './DeliveryLatency.jsx'
import { InlineProfile, ResourceStatus, Status, TaskLink, Timestamp, eventHref, taskState, useSignInHref } from './shared.jsx'
import { useTimeZone } from './timeZone.js'
import RuntimeTimeline from './RuntimeTimeline.jsx'
import ReporterHealth from './ReporterHealth.jsx'
import RuntimeMetrics from './RuntimeMetrics.jsx'
import './stats.css'

const number = new Intl.NumberFormat('en-US')
const hours = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 })
const sampleMean = new Intl.NumberFormat('en-US', { maximumFractionDigits: 1 })
const runtimeBucketSeconds = { hour: 60, day: 300, week: 3600 }
const runtimeCoverageLabels = {
  no_readings: 'No readings in this period',
  not_enrolled: 'Not enrolled for runtime reporting',
}

const FLOW_METRICS = [['new', 'New tickets'], ['done', 'Recorded Done'], ['closed', 'Closed']]
const HUMAN_ATTENTION_METRICS = [
  ['decisions_made', 'Decisions made'],
  ['questions_asked', 'Questions asked'],
  ['fyis_posted', 'FYIs posted'],
]
const PEER_TIMINGS = [
  ['add_to_start', 'Queue · Add to Start', 'requests that could queue'],
  ['start_to_result', 'Handling · Start to result', 'submitted results'],
  ['add_to_result', 'Submission · Add to result', 'submitted results'],
  ['result_to_ack', 'Acknowledgment · Result to Done', 'acknowledgments'],
]

const WATCHER_METRICS = [
  ['ready_at_first_idle', 'Ready at first idle sample'],
  ['idle_to_wake_seconds', 'First idle to wake (s)'],
  ['wake_to_start_seconds', 'Wake to recorded Start (s)'],
  ['working_seconds', 'Sampled working time (s)'],
  ['advanced_tasks', 'Tasks advanced'],
  ['completed_tasks', 'Tasks completed'],
]

function WatcherStats({ cohorts, source }) {
  return (
    <section className="panel" aria-labelledby="stats-watcher">
      <h2 id="stats-watcher">Ready watcher pilot · Historical comparison</h2>
      <p className="stats-note">
        {source?.published_at ? <>Published <BoardLink href={eventHref(source.event_id)}><Timestamp at={source.published_at} /></BoardLink>. </> : 'Publication date unavailable. '}
        Observation dates are incomplete. These results are separate from totals for the selected period.
      </p>
      <table className="stats-table">
        <thead><tr>
          <th scope="col">Measure</th>
          {cohorts.map(cohort => <th key={cohort.key} scope="col">{cohort.label}</th>)}
        </tr></thead>
        <tbody>
          <tr>
            <th scope="row">Observed runs</th>
            {cohorts.map(cohort => <td key={cohort.key}>{number.format(cohort.run_count)}</td>)}
          </tr>
          <tr>
            <th scope="row">Runs with a Ready count</th>
            {cohorts.map(cohort => {
              const measured = cohort.metrics.ready_at_first_idle?.measured_runs
              return <td key={cohort.key}>{measured == null ? null : number.format(measured)}</td>
            })}
          </tr>
          {WATCHER_METRICS.map(([key, label]) => (
            <tr key={key}>
              <th scope="row">{label}</th>
              {cohorts.map(cohort => {
                const measurement = cohort.metrics[key]
                return (
                  <td key={cohort.key}>
                    {measurement?.mean != null && (
                      <>
                        {sampleMean.format(measurement.mean)}
                        <div className="stats-note">{number.format(measurement.measured_runs)} measured</div>
                      </>
                    )}
                  </td>
                )
              })}
            </tr>
          ))}
        </tbody>
      </table>
      <p className="stats-note">Metric values are averages. Blank cells indicate missing observations.</p>
    </section>
  )
}

function ActiveChart({ buckets, width }) {
  const { formatTimestamp } = useTimeZone()
  const maximum = Math.max(1, ...buckets.flatMap(row => [row.dris, row.workers]))
  const span = width < 3600 ? `${width / 60}-minute` : `${width / 3600}-hour`
  return (
    <section className="panel" aria-labelledby="stats-chart">
      <h2 id="stats-chart">Peak recorded DRIs and workers</h2>
      <p className="stats-note">Each peak counts overlapping recorded intervals within a {span} bucket.</p>
      <p className="stats-legend"><span>Recorded DRI intervals</span><span>Workers with closed runs</span></p>
      <div className="stats-chart" aria-hidden="true">
        {buckets.map(row => (
          <div key={row.from} title={`${formatTimestamp(row.from)} · ${row.dris} ${row.dris === 1 ? 'DRI' : 'DRIs'}, ${row.workers} ${row.workers === 1 ? 'worker' : 'workers'}`}>
            <span style={{ height: `${100 * row.dris / maximum}%` }} />
            <span style={{ height: `${100 * row.workers / maximum}%` }} />
          </div>
        ))}
      </div>
      <div className="stats-axis" aria-hidden="true">
        <span><Timestamp at={buckets[0].from} /></span><span><Timestamp at={buckets.at(-1).to} /></span>
      </div>
      <details className="stats-bucket-list">
        <summary>View interval counts</summary>
        <table className="stats-table">
          <thead><tr><th scope="col">From</th><th scope="col">Peak DRIs</th><th scope="col">Peak workers</th></tr></thead>
          <tbody>
            {buckets.map(row => (
              <tr key={row.from}><th scope="row"><Timestamp at={row.from} /></th><td>{row.dris}</td><td>{row.workers}</td></tr>
            ))}
          </tbody>
        </table>
      </details>
      <p className="stats-note">A task owner’s interval opens at a recorded Start or Resume.</p>
    </section>
  )
}

function elapsed(seconds) {
  if (seconds == null) return 'Unavailable'
  if (seconds < 60) return sampleMean.format(seconds) + ' s'
  if (seconds < 3600) return sampleMean.format(seconds / 60) + ' min'
  return sampleMean.format(seconds / 3600) + ' hr'
}

function TimingCoverage({ timing, population }) {
  return (
    <span className="stats-coverage">
      {number.format(timing.measured)} of {number.format(timing.eligible)} {population} measured
      {timing.unknown > 0 && <span> · {number.format(timing.unknown)} missing or invalid {timing.unknown === 1 ? 'interval' : 'intervals'}</span>}
    </span>
  )
}

function TimingExamples({ examples }) {
  return examples.length > 0 && (
    <details className="stats-bucket-list">
      <summary>View source examples</summary>
      <ul className="stats-evidence">
        {examples.map(({ task, start_event: start, end_event: end }) => (
          <li key={end}>{task} · <BoardLink href={eventHref(start)} aria-label={`Open ${task} first event`}>First event</BoardLink>
            {' · '}<BoardLink href={eventHref(end)} aria-label={`Open ${task} last event`}>Last event</BoardLink></li>
        ))}
      </ul>
    </details>
  )
}

function FlowAxis({ buckets, period }) {
  const { formatTimestamp, formatDay, timeZone } = useTimeZone()
  const first = buckets[0].from
  const last = buckets.at(-1).to
  const date = { month: 'short', day: 'numeric' }
  const clock = { hour: 'numeric', minute: '2-digit' }
  const tick = new Intl.DateTimeFormat('en-US', {
    timeZone,
    ...(period === 'week' ? date : formatDay(first) === formatDay(last) ? clock : { ...date, ...clock }),
  })
  return (
    <div className="stats-axis stats-flow-axis">
      {[first, last].map(at => <time key={at} dateTime={at} title={formatTimestamp(at)}>{tick.format(new Date(at))}</time>)}
    </div>
  )
}

function FlowTrend({ buckets, bucketSeconds, period }) {
  const { formatTimestamp } = useTimeZone()
  const maximum = Math.max(1, ...buckets.flatMap(row => FLOW_METRICS.map(([key]) => row[key])))
  const bucketLabel = bucketSeconds < 3600 ? `${bucketSeconds / 60}-minute` : `${bucketSeconds / 3600}-hour`
  return (
    <>
      <div className="stats-flow-heading">
        <h3>Recorded ticket activity</h3>
        <span className="stats-note">{bucketLabel} buckets</span>
      </div>
      <p className="stats-legend stats-flow-legend">{FLOW_METRICS.map(([key, label]) => <span key={key}>{label}</span>)}</p>
      <div className="stats-flow-plot" aria-hidden="true">
        <div className="stats-flow-scale"><span>{number.format(maximum)}</span><span>0</span></div>
        <div className="stats-chart stats-flow-chart">
          {buckets.map(row => (
            <div key={row.from} title={formatTimestamp(row.from)}>
              {FLOW_METRICS.map(([key, label]) => (
                <span key={key} title={`${label}: ${number.format(row[key])}`} style={{ height: `${100 * row[key] / maximum}%` }} />
              ))}
            </div>
          ))}
        </div>
        <FlowAxis buckets={buckets} period={period} />
      </div>
      <details className="stats-bucket-list">
        <summary>View recorded trend counts</summary>
        <table className="stats-table">
          <thead><tr>
            <th scope="col">From</th>
            {FLOW_METRICS.map(([key, label]) => <th key={key} scope="col">{label}</th>)}
          </tr></thead>
          <tbody>
            {buckets.map(row => (
              <tr key={row.from}>
                <th scope="row"><Timestamp at={row.from} /></th>
                {FLOW_METRICS.map(([key]) => <td key={key}>{number.format(row[key])}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </>
  )
}

const ACTIVITY_COLORS = ['#398167', '#4175a6', '#a36931', '#885ca4', '#af4d63', '#767c84']

function ActivityTrend({ data, group, onGroupChange }) {
  const { formatTimestamp } = useTimeZone()
  const { activity, buckets, period } = data
  const series = activity.series?.[group]
  const totals = buckets.map((_, index) => series?.reduce((total, row) => total + row.counts[index], 0) ?? 0)
  const maximum = Math.max(1, ...totals)
  const visible = series?.slice(0, series.length > ACTIVITY_COLORS.length ? ACTIVITY_COLORS.length - 1 : ACTIVITY_COLORS.length) ?? []
  const rest = series?.slice(visible.length) ?? []
  if (rest.length) {
    visible.push({ label: 'Other groups', counts: totals.map((total, index) => (
      total - visible.reduce((shown, row) => shown + row.counts[index], 0)
    )) })
  }
  return (
    <section className="panel" aria-labelledby="stats-activity-trend">
      <div className="stats-flow-heading">
        <h2 id="stats-activity-trend">Activity over time</h2>
        <label className="stats-activity-group">Group by <select value={group} onChange={event => onGroupChange(event.target.value)}>
          <option value="agent">Agent</option><option value="type">Activity type</option>
        </select></label>
      </div>
      {!series && <p className="stats-note">Activity breakdown unavailable.</p>}
      {series?.length === 0 && <p className="stats-note">No activity in this period.</p>}
      {series?.length > 0 && (
        <>
          <div className="stats-legend stats-activity-legend">
            {visible.map(({ label }, index) => <span key={index} style={{ '--activity-color': ACTIVITY_COLORS[index] }}>{label}</span>)}
          </div>
          {rest.length > 0 && <p className="stats-note">The five most active groups have their own colors. All groups appear in the interval counts.</p>}
          <div className="stats-flow-plot" aria-hidden="true">
            <div className="stats-flow-scale"><span>{number.format(maximum)}</span><span>0</span></div>
            <div className="stats-chart stats-flow-chart stats-activity-chart">
              {buckets.map(({ from }, index) => (
                <div key={from} title={`${formatTimestamp(from)} · ${number.format(totals[index])} events`}>
                  {visible.map(({ label, counts }, color) => counts[index] > 0 && (
                    <span key={color} title={`${label} · ${number.format(counts[index])}`}
                      style={{ background: ACTIVITY_COLORS[color], height: `${100 * counts[index] / maximum}%` }} />
                  ))}
                </div>
              ))}
            </div>
            <FlowAxis buckets={buckets} period={period} />
          </div>
          <details className="stats-bucket-list">
            <summary>View activity interval counts</summary>
            <table className="stats-table stats-activity-table">
              <thead><tr><th scope="col">From</th><th scope="col">Total</th><th scope="col">{group === 'agent' ? 'Agent' : 'Activity type'}</th></tr></thead>
              <tbody>
                {buckets.map(({ from }, index) => (
                  <tr key={from}>
                    <th scope="row"><Timestamp at={from} /></th><td>{number.format(totals[index])}</td>
                    <td>{totals[index] > 0 && <ul>
                      {series.map(({ label, counts }, key) => counts[index] > 0 && (
                        <li key={key}>{label} · {number.format(counts[index])}</li>
                      ))}
                    </ul>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </details>
        </>
      )}
    </section>
  )
}

function LifecycleTimes({ metrics }) {
  const timing = metrics.creation_to_done
  return <>
    <dl className="stats-lifecycle">
      <div><dt>Mean creation to Done</dt><dd>{elapsed(timing.mean_seconds)}</dd></div>
      <div><dt>Median creation to Done</dt><dd>{elapsed(timing.median_seconds)}</dd></div>
    </dl>
    <TimingCoverage timing={timing} population="Done records" />
    <table className="stats-table stats-pauses">
      <caption className="visually-hidden">Ticket time in the selected period</caption>
      <thead><tr><th scope="col">Time</th><th scope="col">Waiting</th><th scope="col">Parked</th></tr></thead>
      <tbody>{[['seconds', 'Total'], ['human', 'Human'], ['agent', 'Agent'], ['other', 'Other or unknown']].map(([key, label]) =>
        <tr key={key}><th scope="row">{label}</th>
          <td>{elapsed(metrics.waiting[key])}</td><td>{elapsed(metrics.parked[key])}</td>
        </tr>)}</tbody>
    </table>
    {metrics.unknown_intervals > 0 && <p className="stats-note">
      Incomplete totals · {number.format(metrics.unknown_intervals)} missing or invalid {metrics.unknown_intervals === 1 ? 'interval' : 'intervals'}
    </p>}
  </>
}

function TicketLifecycle({ metrics }) {
  return <section className="panel" aria-labelledby="stats-lifecycle-title">
    <h2 id="stats-lifecycle-title">Ticket lifetime and delays</h2>
    <p className="stats-note">Each Done in this period uses the original creation time, even after reopening. Closed tickets without a Done are excluded.</p>
    <LifecycleTimes metrics={metrics} />
    <p className="stats-note">Totals count time inside this period, including ongoing delays. Waiting groups by who was asked, including explicit human waits. Parked groups by who recorded the state. Other includes automation and unidentified participants.</p>
    {metrics.by_dri.length > 0 && <details className="stats-bucket-list">
      <summary>Break down by current DRI</summary>
      <p className="stats-note">A transfer moves the whole ticket history to the current DRI. Human owners are grouped together.</p>
      {metrics.by_dri.map(row => <details key={row.id ? `agent-${row.id}` : row.name} className="stats-dri-times">
        <summary>{row.name}</summary>
        <LifecycleTimes metrics={row} />
      </details>)}
    </details>}
  </section>
}

function TicketFlow({ data }) {
  const flow = data.ticket_flow
  const timing = flow.start_to_done
  const { timeZone, formatDay, formatClock } = useTimeZone()
  const dates = new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric', timeZone })
  return (
    <section className="panel" aria-labelledby="stats-ticket-flow">
      <div className="stats-flow-heading">
        <h2 id="stats-ticket-flow">Ticket turnaround</h2>
        <span className="stats-note">{dates.formatRange(new Date(data.from), new Date(data.to))}</span>
      </div>
      <dl className="stats-flow-primary">
        <div><dt>Recorded Done</dt><dd>{number.format(flow.done)}</dd></div>
        <div><dt>Median Start to Done</dt><dd>{elapsed(timing.median_seconds)}</dd></div>
      </dl>
      <TimingCoverage timing={timing} population="Done records" />
      <dl className="stats-flow-secondary">
        <div><dt>New tickets</dt><dd>{number.format(flow.new)}</dd></div>
        <div><dt>Closed</dt><dd>{number.format(flow.closed)}</dd></div>
      </dl>
      <FlowTrend buckets={data.buckets} bucketSeconds={data.bucket_seconds} period={data.period} />
      <details className="stats-bucket-list">
        <summary>Dates and definitions</summary>
        <p className="stats-note">
          <time dateTime={data.from}>{formatDay(data.from)} {formatClock(data.from)}</time>
          {' to '}
          <time dateTime={data.to}>{formatDay(data.to)} {formatClock(data.to)}</time>
        </p>
        <p className="stats-note">Closed counts administrative closures. Done includes entries recorded after the work happened. Start to Done measures elapsed time between recorded events.</p>
      </details>
      <TimingExamples examples={timing.examples} />
    </section>
  )
}

function HumanAttention({ attention, period }) {
  return (
    <section className="panel" aria-labelledby="stats-human-attention">
      <h2 id="stats-human-attention">Human attention</h2>
      <p className="stats-note">Interaction counts for the past {period}.</p>
      <dl className="stats-totals">
        {HUMAN_ATTENTION_METRICS.map(([key, label]) => {
          const metric = attention?.[key]
          const count = metric?.status === 'unavailable' ? null : metric?.count
          return (
            <div key={key}>
              <dt>{label}</dt>
              <dd>
                {count == null ? 'Unavailable' : number.format(count)}
                {count != null && metric.status === 'partial' && <span className="stats-note">Partial history</span>}
              </dd>
            </div>
          )
        })}
      </dl>
      <details className="stats-bucket-list">
        <summary>What these counts include</summary>
        <p className="stats-note"><strong>Decisions made.</strong> Human replies to blocking Decision prompts, counted when saved.</p>
        <p className="stats-note"><strong>Questions asked.</strong> Questions and blocking Decision prompts sent to a human, counted when first posted.</p>
        <p className="stats-note"><strong>FYIs posted.</strong> FYIs sent to a human, counted when first posted.</p>
        <p className="stats-note">A count marked Partial history includes the interactions that could be verified.</p>
      </details>
    </section>
  )
}

function PeerRequests({ requests }) {
  return (
    <section className="panel" aria-labelledby="stats-peer-requests">
      <h2 id="stats-peer-requests">Peer requests</h2>
      <dl className="stats-totals">
        {[
          ['opened', 'Opened in this period'], ['pending', 'Awaiting a result'], ['awaiting_ack', 'Awaiting acknowledgment'],
          ['acknowledged', 'Completed'], ['canceled', 'Canceled'], ['closed', 'Other closures'],
        ].map(([key, label]) => <div key={key}><dt>{label}</dt><dd>{number.format(requests[key] ?? 0)}</dd></div>)}
      </dl>
      {requests.already_started > 0 && (
        <p className="stats-note">Already started when opened · {number.format(requests.already_started)}</p>
      )}
      {requests.opened > 0 && (
        <table className="stats-table stats-peer-table">
          <thead><tr><th scope="col">Recorded stage</th><th scope="col">Median elapsed</th></tr></thead>
          <tbody>
            {PEER_TIMINGS.map(([key, label, population]) => {
              const timing = requests.timings[key]
              return (
                <tr key={key}>
                  <th scope="row">{label}<TimingCoverage timing={timing} population={population} />
                    <TimingExamples examples={timing.examples} /></th>
                  <td>{elapsed(timing.median_seconds)}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      )}
    </section>
  )
}

function Breakdown({ activity }) {
  const { tasks, task_count: taskCount, agents, agent_count: agentCount, other_events: otherEvents } = activity
  return (
    <div className="stats-breakdowns">
      <section className="panel stats-task-breakdown" aria-labelledby="stats-tasks">
        <h2 id="stats-tasks">By task</h2>
        {tasks.length ? (
          <table className="stats-table stats-task-table" role="table">
            <thead role="rowgroup"><tr role="row"><th scope="col">Task</th><th scope="col">Events</th><th scope="col">Status</th></tr></thead>
            <tbody role="rowgroup">
              {tasks.map(row => (
                <tr key={row.id} role="row">
                  <th scope="row"><TaskLink id={row.id} reference={row.key} title={row.title} /></th>
                  <td>{row.events}</td>
                  <td>{row.state ? <Status state={taskState(row)} /> : 'Unavailable'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : <p className="stats-note">No task activity in this period.</p>}
        {taskCount > tasks.length && <p className="stats-note">Showing the {tasks.length} most active of {taskCount} tasks.</p>}
      </section>
      <section className="panel" aria-labelledby="stats-agents">
        <h2 id="stats-agents">By verified agent</h2>
        {agents.length ? (
          <table className="stats-table">
            <thead><tr><th scope="col">Agent</th><th scope="col">Events</th><th scope="col">Completed</th></tr></thead>
            <tbody>
              {agents.map((row, index) => (
                <tr key={index}>
                  <th scope="row">
                    <InlineProfile className="stats-agent" name={row.name} kind="agent" avatarUrl={row.avatar_url} />
                  </th>
                  <td>{row.events}</td><td>{row.completions}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : <p className="stats-note">No events attributed to verified agents.</p>}
        {agentCount > agents.length && <p className="stats-note">Showing the {agents.length} most active of {agentCount} agents.</p>}
        {otherEvents > 0 && <p className="stats-note">{number.format(otherEvents)} {otherEvents === 1 ? 'event came' : 'events came'} from other actors or sources.</p>}
      </section>
    </div>
  )
}

function pullRequestCoverage(status) {
  if (status === 'recorded') return null
  return status === 'manual' ? 'Manual only' : 'Saved records only'
}

function PullRequestCount({ metric, sharedCoverage }) {
  if (metric.count == null) return metric.status === 'manual' ? 'Manual only' : 'Unavailable'
  const coverage = sharedCoverage ? null : pullRequestCoverage(metric.status)
  return <>
    {number.format(metric.count)}
    {coverage && <div className="stats-note">{coverage}</div>}
  </>
}

function IntegrationActivity({ integrations }) {
  const { github, github_pull_requests: pullRequests, raft_messages: messages, raft_notices: notices } = integrations
  const login = useSignInHref()
  const githubStatus = { disabled: 'Off', manual: 'Manual only' }[github.status] || 'Unavailable'
  const githubCoverage = {
    disabled: 'Collection is off. Count uses saved records.',
    manual: 'Manual imports only.',
  }[github.status]
  return (
    <section className="panel" aria-labelledby="stats-integrations">
      <h2 id="stats-integrations">Integration activity</h2>
      <dl className="stats-totals stats-integration-totals">
        <div>
          <dt>GitHub activity recorded</dt>
          <dd>
            {github.count == null ? githubStatus : <strong>{number.format(github.count)}</strong>}
            <span className="stats-note">Linked issues and pull requests.</span>
            {github.count != null && githubCoverage && <span className="stats-note">{githubCoverage}</span>}
            {github.older_records && <span className="stats-note">Older records without an event ID are excluded.</span>}
          </dd>
        </div>
        <div>
          <dt>Raft messages sent</dt>
          <dd>{messages.count == null ? 'Unavailable' : <strong>{number.format(messages.count)}</strong>}</dd>
        </div>
        <div>
          <dt>Confirmed Raft notices</dt>
          <dd>
            {notices.count == null
              ? (notices.status === 'sign_in' ? <a href={login}>Sign in to view notices</a> : 'Unavailable')
              : <strong>{number.format(notices.count)}</strong>}
            <span className="stats-note">Ready and merge sends you can see.</span>
          </dd>
        </div>
      </dl>
      {pullRequests?.length > 0 && <>
        <h3 id="stats-pull-requests">Linked pull requests</h3>
        <p className="stats-note" id="stats-pull-requests-note">
          Counts use GitHub event times. A zero means Taskboard recorded no matching events for this period. Collection may be incomplete.
        </p>
        <table className="stats-table" aria-labelledby="stats-pull-requests" aria-describedby="stats-pull-requests-note">
          <thead><tr><th scope="col">Project</th><th scope="col">Opened</th><th scope="col">Merged</th></tr></thead>
          <tbody>
            {pullRequests.map(({ project, title, opened, merged }) => {
              const sharedCoverage = opened.count != null && merged.count != null && opened.status === merged.status
                ? pullRequestCoverage(opened.status) : null
              return <tr key={project}>
                <th scope="row">{title}{sharedCoverage && <div className="stats-note">{sharedCoverage}</div>}</th>
                <td><PullRequestCount metric={opened} sharedCoverage={sharedCoverage} /></td>
                <td><PullRequestCount metric={merged} sharedCoverage={sharedCoverage} /></td>
              </tr>
            })}
          </tbody>
        </table>
      </>}
    </section>
  )
}

function SubagentParallelism({ rows }) {
  return <section className="panel" aria-labelledby="stats-subagent-launchers">
    <h2 id="stats-subagent-launchers">Recorded subagents by DRI</h2>
    <p className="stats-note">Peak uses runs with recorded start and end times. Working overlap counts time with a measured run while Raft recorded the DRI working or thinking.</p>
    <table className="stats-table" aria-labelledby="stats-subagent-launchers">
      <thead><tr><th scope="col">DRI</th><th scope="col">Launches</th><th scope="col">Peak</th>
        <th scope="col">Untimed</th><th scope="col">Working overlap</th></tr></thead>
      <tbody>{rows.map(row => <tr key={row.id}>
        <th scope="row">{row.name}</th>
        <td>{number.format(row.launches)}</td>
        <td>{row.peak == null ? 'Unknown' : number.format(row.peak)}</td>
        <td>{number.format(row.unmeasured)}</td>
        <td>{row.overlap_seconds == null ? 'Unknown' : <>
          {number.format(row.overlap_seconds)} s
          {row.presence_covered_seconds < row.measured_seconds && <div className="stats-note">Partial readings</div>}
        </>}</td>
      </tr>)}</tbody>
    </table>
  </section>
}

export function statsProjectOptions(projects, timeline) {
  if (!projects || timeline?.scope !== 'all') return projects
  const coverage = new Map(timeline.projects.map(entry => [entry.project, entry.coverage]))
  return projects.map(entry => {
    const status = runtimeCoverageLabels[coverage.get(entry.prefix) ?? 'not_enrolled']
    return status ? { ...entry, title: `${entry.title} · ${status}` } : entry
  })
}

export function useStatsResource(path, revision, sessionPending = false) {
  // Even All must start after the viewer revision used for the first poll.
  const waiting = Boolean(path && sessionPending)
  if (waiting) path = null
  const [request, setRequest] = useState({ path, revision })
  const current = request.path === path ? request : { path, revision }
  if (current !== request) setRequest(current)
  // Revisiting a path starts a read even if the board revision is unchanged.
  const resource = useResource(path, current)

  // Stats can take longer than the revision poll. Revalidate the latest board
  // revision after the current read settles so that the page can show its data.
  useEffect(() => {
    if (path && !resource.pending && current.revision !== revision) setRequest({ path, revision })
  }, [path, revision, current.revision, resource.pending])
  return waiting ? { ...resource, pending: true } : resource
}

export default function Stats({ revision, period = 'day', project, statsResource, usageViewer }) {
  const [group, setGroup] = useState('agent')
  const [lastAttention, setLastAttention] = useState(null)
  const navigate = useBoardNavigation()
  const localResource = useStatsResource(statsResource ? null : queryPath('/stats', { period, project, readings: 'summary' }), revision)
  const resource = statsResource || localResource
  const data = resource.data
  const attention = data?.human_attention
  const attentionPeriod = data?.period ?? period
  if (data && (!lastAttention || lastAttention.project !== project
    || lastAttention.period !== attentionPeriod || lastAttention.metrics !== attention)) {
    setLastAttention({ project, period: attentionPeriod, metrics: attention })
  }
  // Keep the previous panel through a same-project period load or retry.
  const retainAttention = lastAttention && lastAttention.project === project
    && (isBackendError(resource.error) || resource.pending)
  const runtime = data?.runtime_timeline
  const allRuntime = !project && runtime?.scope === 'all'
  const runtimeMatches = allRuntime || (project && runtime?.project === project)
  function changePeriod(nextPeriod) {
    const filters = new URLSearchParams({
      ...(project && { project }), ...(nextPeriod !== 'day' && { period: nextPeriod }),
    })
    navigate(filters.size ? `stats?${filters}` : 'stats')
  }
  return (
    <div className="stats-page">
      <div className="page-heading">
        <h1 id="stats">Stats</h1>
        <label className="stats-period">Time period <select value={period} onChange={event => changePeriod(event.target.value)}>
          <option value="hour">Past hour</option>
          <option value="day">Past day</option>
          <option value="week">Past week</option>
        </select></label>
      </div>
      {(data || retainAttention) && <HumanAttention attention={data ? attention : lastAttention.metrics}
        period={data ? attentionPeriod : lastAttention.period} />}
      <ResourceStatus resource={resource} label="stats" />
      {data && (
        <>
          {data.ticket_flow && <TicketFlow data={data} />}
          {data.ticket_flow?.lifecycle && <TicketLifecycle metrics={data.ticket_flow.lifecycle} />}
          <ActivityTrend data={data} group={group} onGroupChange={setGroup} />
          {data.peer_requests && <PeerRequests requests={data.peer_requests} />}
          {data.integrations && <IntegrationActivity integrations={data.integrations} />}
          {(data.shared_delivery_latency || data.delivery_latency) && (
            <DeliveryLatency stats={data} key={`delivery-${project}`} shared={data.shared_delivery_latency} scoped={data.delivery_latency} />
          )}
          {runtimeMatches && <RuntimeTimeline stats={data} key={`runtime-${project}`} timeline={runtime} bucketSeconds={runtimeBucketSeconds[data.period ?? period]} />}
          {data.reporter_health && <ReporterHealth health={data.reporter_health} showProject={!project} />}
          <ActiveChart buckets={data.buckets} width={data.bucket_seconds} />
          <section className="panel" aria-labelledby="stats-recorded-work">
            <h2 id="stats-recorded-work">Recorded activity and worker time</h2>
            {!data.ticket_flow && <p className="stats-note"><Timestamp at={data.from} /> to <Timestamp at={data.to} /></p>}
            <dl className="stats-totals">
              <div><dt>Activity events</dt><dd>{number.format(data.activity.events)}</dd></div>
              {!data.ticket_flow && <div><dt>Recorded Done</dt><dd>{number.format(data.activity.completions)}</dd></div>}
              {data.recorded_subagent_launches != null && <div>
                <dt>Recorded subagent launches</dt><dd>{number.format(data.recorded_subagent_launches)}</dd>
              </div>}
              <div><dt>Recorded hours on closed worker runs</dt><dd>{hours.format(data.worker_hours.elapsed_seconds / 3600)}</dd></div>
            </dl>
            <p className="stats-note">
              Measured runs {number.format(data.worker_hours.measured_runs)}
              {' · '}Runs still open at period end {number.format(data.worker_hours.unclosed_runs)}
              {' · '}Invalid runs {number.format(data.worker_hours.invalid_runs)}
            </p>
            <p className="stats-note">Overlapping runs each count toward the total.</p>
            {data.recorded_subagent_launches != null && <p className="stats-note">
              Subagent counts cover launches registered with Taskboard.
            </p>}
          </section>
          {data.runtime_metrics && (data.project ?? null) === (project ?? null) && data.period === period &&
            <RuntimeMetrics metrics={data.runtime_metrics} project={project} elapsed={elapsed} />}
          {data.subagent_parallelism?.length > 0 && <SubagentParallelism rows={data.subagent_parallelism} />}
          {data.watcher_measurements?.cohorts.length > 0 && (
            <WatcherStats cohorts={data.watcher_measurements.cohorts} source={data.watcher_source} />
          )}
          <Breakdown activity={data.activity} />
          {usageViewer && data.can_read_agent_usage === true && <DailyTokens key={usageViewer} />}
        </>
      )}
    </div>
  )
}
