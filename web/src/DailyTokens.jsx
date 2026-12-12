import React, { useState } from 'react'
import { useResource } from './data.js'
import { ResourceStatus } from './shared.jsx'

const pacific = 'America/Los_Angeles'
const day = new Intl.DateTimeFormat('en-US', { timeZone: pacific, dateStyle: 'long' })
const counts = new Intl.NumberFormat('en-US')

function measuredCount(value) {
  return Number.isSafeInteger(value) && value >= 0
}

function tokens(value) {
  return measuredCount(value) ? counts.format(value) : 'Unknown'
}

export function TokenSnapshot({ report }) {
  const start = Date.parse(report.window?.start)
  if (report.scope !== 'board' || report.coverage?.tokens !== 'local_codex'
    || report.window?.time_zone !== pacific || !Number.isFinite(start) || !Array.isArray(report.items)) {
    return <p className="stats-note">Unknown · No daily token snapshot available.</p>
  }
  const rows = report.items
  const measured = rows.filter(row => measuredCount(row.tokens?.total_tokens))
  const total = measured.reduce((sum, row) => sum + row.tokens.total_tokens, 0)
  return <>
    <p><strong>{day.format(start)} · Pacific time</strong></p>
    <p className="stats-note">Recorded tokens · {measured.length ? tokens(total) : 'Unknown'}
      {rows.length > 0 && <> · Coverage {measured.length} of {rows.length} listed agents</>}</p>
    {rows.length > 0 && <>
      <table className="stats-table">
        <caption className="visually-hidden">Daily local Codex tokens by agent across the board</caption>
        <thead><tr><th scope="col">Agent</th><th scope="col">Total tokens</th></tr></thead>
        <tbody>{rows.map(row => (
          <tr key={row.owner}>
            <th scope="row">{row.name}
              {row.tokens && <div className="stats-note">
                Input {tokens(row.tokens.input_tokens)} · Output {tokens(row.tokens.output_tokens)}
              </div>}
            </th>
            <td>{tokens(row.tokens?.total_tokens)}</td>
          </tr>
        ))}</tbody>
      </table>
      <p className="stats-note">Input includes cached tokens. Output includes reasoning tokens. Each counts once.</p>
    </>}
  </>
}

function UsageReport() {
  const resource = useResource('/reports/agent-usage', 0, { retryOnRecovery: false })
  const status = resource.error?.status
  if (status === 401 || status === 403) return <p className="stats-note" role="status">Sign in with an eligible board account to view usage.</p>
  return <>
    <ResourceStatus resource={resource} label="daily token usage" />
    {resource.data && <TokenSnapshot report={resource.data} />}
  </>
}

export default function DailyTokens() {
  const [open, setOpen] = useState(false)
  return <details className="panel" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Daily token usage · Board-wide</summary>
    <p className="stats-note">This local Codex snapshot covers the whole board, independent of the selected project and time period.</p>
    {open && <UsageReport />}
  </details>
}
