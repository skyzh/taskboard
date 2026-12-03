import React from 'react'
import { Timestamp } from './shared.jsx'

const sources = {
  standalone: 'Standalone reporter',
  shared: 'Shared collector',
}
const freshnessLabels = {
  fresh: 'On schedule',
  late: 'Late',
  no_samples: 'No samples',
}
const stoppedLabels = {
  stopped: 'Stopped',
  disabled: 'Disabled',
}
const failureLabels = {
  presence_lookup: 'Raft presence lookup',
  directory_scan: 'Directory scan',
  submission: 'Sample submission',
}

function duration(seconds) {
  if (!Number.isFinite(seconds) || seconds <= 0) return null
  const value = seconds % 60 === 0 ? seconds / 60 : seconds
  const unit = seconds % 60 === 0 ? 'minute' : 'second'
  return `${value} ${unit}${value === 1 ? '' : 's'}`
}

function ReporterRow({ reporter, showProject }) {
  const cadence = duration(reporter.cadence_seconds)
  const state = Object.hasOwn(stoppedLabels, reporter.state) && reporter.state
  const freshness = Object.hasOwn(freshnessLabels, reporter.freshness) && reporter.freshness
  const status = state || freshness || 'unknown'
  const label = stoppedLabels[status] ?? freshnessLabels[status] ?? 'Unknown'
  const failure = reporter.last_failure
  const { missed_samples: missed, expected_samples: expected } = reporter
  const counts = Number.isInteger(missed) && Number.isInteger(expected)
  return (
    <li className="stats-reporter">
      <div>
        <h3>
          {reporter.name}{showProject && ' '}
          {showProject && <span className="stats-note stats-reporter-project">{reporter.project}</span>}
        </h3>
        <p className="stats-reporter-status" data-status={status}>{label}</p>
      </div>
      <dl>
        <div>
          <dt>Expected source</dt>
          <dd>{sources[reporter.source] ?? 'Unknown'}</dd>
          {reporter.latest_source && reporter.latest_source !== reporter.source && <>
            <dt>Latest sample source</dt><dd>{sources[reporter.latest_source] ?? 'Unknown'}</dd>
          </>}
        </div>
        <div><dt>Cadence</dt><dd>{cadence ? `Every ${cadence}` : 'Unknown'}</dd></div>
        <div><dt>Last accepted sample</dt><dd>
          {reporter.last_accepted_at ? <Timestamp at={reporter.last_accepted_at} /> : 'No sample recorded'}
        </dd></div>
        <div><dt>Recent missed samples</dt><dd>
          {counts && expected > 0 ? `${missed} of ${expected}` : 'Unknown'}
        </dd></div>
        {failure && <div>
          <dt>Last verified failure</dt>
          <dd>
            {failureLabels[failure.stage] ?? 'Stage unknown'}
            {failure.at && <><br /><Timestamp at={failure.at} /></>}
          </dd>
        </div>}
      </dl>
    </li>
  )
}

export default function ReporterHealth({ health, showProject }) {
  const window = duration(health.window_seconds)
  return (
    <section className="panel" aria-labelledby="stats-reporter-health">
      <h2 id="stats-reporter-health">Reporter health</h2>
      {health.reporters.length > 0 ? <>
        {window && <p className="stats-note">Missed samples in the past {window}.</p>}
        <ul className="stats-reporters" role="list">
          {health.reporters.map(reporter => (
            <ReporterRow key={`${reporter.project}:${reporter.id}`} reporter={reporter} showProject={showProject} />
          ))}
        </ul>
      </> : <p className="stats-note">No reporters are enrolled in this scope.</p>}
    </section>
  )
}
