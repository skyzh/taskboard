import React from 'react'

const count = new Intl.NumberFormat('en-US')
const decimal = new Intl.NumberFormat('en-US', { maximumFractionDigits: 3 })

function value(amount) {
  if (amount == null) return 'Unknown'
  return amount > 0 && amount < 0.001 ? '<0.001' : decimal.format(amount)
}

function hours(seconds) {
  return seconds == null ? 'Unknown' : value(seconds / 3600) + ' h'
}

function RuntimeTable({ agents, subagents, elapsed, label }) {
  return <table className="stats-table">
    <caption className="visually-hidden">{label}</caption>
    <thead><tr><th scope="col">Measure</th><th scope="col">Agents</th><th scope="col">Subagents</th></tr></thead>
    <tbody>
      <tr><th scope="row">Peak concurrent</th><td>{value(agents.peak)}</td><td>{value(subagents.peak)}</td></tr>
      <tr><th scope="row">Average concurrent</th><td>{value(agents.average)}</td><td>{value(subagents.average)}</td></tr>
      <tr><th scope="row">Active time</th><td>{elapsed(agents.active_seconds)}</td><td>{elapsed(subagents.active_seconds)}</td></tr>
      <tr><th scope="row">Agent hours</th><td>{hours(agents.additive_seconds)}</td><td>{hours(subagents.additive_seconds)}</td></tr>
    </tbody>
  </table>
}

export default function RuntimeMetrics({ metrics, elapsed, project }) {
  const { agents, subagents, by_dri: rows, window_seconds: windowSeconds } = metrics
  const gap = agents.possible_seconds - agents.covered_seconds
  return <section className="panel" aria-labelledby="runtime-metrics-heading">
    <h2 id="runtime-metrics-heading">Concurrency and active time</h2>
    <p className="stats-note">{project
      ? `Agents listed for ${project} can also work on other projects. Subagents are scoped to visible ${project} tickets.`
      : 'All visible projects. Each agent counts once per minute across projects.'}</p>
    <RuntimeTable agents={agents} subagents={subagents} elapsed={elapsed} label="Concurrency in the selected period" />
    <p>Longest observed work period <strong>{elapsed(agents.longest_seconds).replace(' ', '\u00a0')}</strong></p>
    <p className="stats-note">
      {agents.possible_seconds
        ? `Across listed agents, ${hours(agents.covered_seconds)} covered · ${count.format(gap)} s missing.`
        : 'No agent timeline for this scope.'}
      {' '}{count.format(subagents.measured)} measured subagent runs · {count.format(subagents.unmeasured)} untimed
    </p>
    <p className="stats-note">Gaps make estimates lower bounds. Active time counts overlap once in each column. Agent hours add each agent or run separately.</p>
    {rows.length > 0 && <details className="stats-bucket-list">
      <summary>Time by DRI</summary>
      <p className="stats-note">Subagent hours follow the agent who launched each run.</p>
      <ul className="stats-reporters">{rows.map(row => (
        <li className="stats-reporter" key={row.id}>
          <div><h3>{row.name}</h3>
            <p className="stats-note">{row.in_timeline ? `${elapsed(row.covered_seconds)} covered` : 'No timeline'}</p>
          </div>
          <dl>
            <div><dt>Active time</dt><dd>{elapsed(row.active_seconds)}</dd></div>
            <div><dt>Longest activity</dt><dd>{elapsed(row.longest_seconds)}</dd></div>
            <div><dt>Agent hours</dt><dd>{hours(row.active_seconds)}</dd></div>
            <div><dt>Subagent hours</dt><dd>{hours(row.subagents.additive_seconds)}</dd></div>
            <div><dt>Subagent time</dt><dd>{elapsed(row.subagents.active_seconds)}</dd></div>
            <div><dt>Subagent peak</dt><dd>{value(row.subagents.peak)}</dd></div>
            <div><dt>Subagent average</dt><dd>{value(row.subagents.average)}</dd></div>
            <div><dt>Untimed runs</dt><dd>{count.format(row.subagents.unmeasured)}</dd></div>
          </dl>
        </li>
      ))}</ul>
    </details>}
    <details className="stats-bucket-list">
      <summary>How time is measured</summary>
      <p className="stats-note">Average concurrency divides summed active seconds by the full {elapsed(windowSeconds)} window. Peak counts simultaneous agents or runs. The two columns use different evidence and can overlap.</p>
      <p className="stats-note">Working and Thinking minutes count as active. Explicit Idle and Offline count as inactive. Plain Online, directory-only readings and missing or conflicting samples are gaps. Gaps break continuous activity. These samples do not count sessions.</p>
      <p className="stats-note">Subagents use signed, marked Start to Report or Stop intervals clipped to the period. Open or invalid runs are untimed. The launcher keeps the hours after a ticket transfer.</p>
    </details>
  </section>
}
