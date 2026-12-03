import React, { useEffect, useState } from 'react'
import { useResource } from './data.js'
import { ResourceStatus } from './shared.jsx'
import { useTimeZone } from './timeZone.js'

function windowTitle(kind, minutes) {
  if (minutes == null) return kind
  if (minutes % 1440 === 0) return `${minutes / 1440}-day window`
  if (minutes % 60 === 0) return `${minutes / 60}-hour window`
  return `${minutes}-minute window`
}

export function CodexUsageDetails({ usage }) {
  const { formatTimestamp } = useTimeZone()
  return (
    <>
      {usage.sample && <p>Sample data</p>}
      <p>Last read <time dateTime={usage.captured_at}>{formatTimestamp(usage.captured_at)}</time></p>
      <dl className="codex-usage">
        {usage.buckets.map(({ label, primary, secondary }) => (
          <React.Fragment key={label}>
            <dt>{label}</dt>
            <dd>
              {[['Primary window', primary], ['Secondary window', secondary]].map(([kind, window]) => window && (
                <div key={kind}>
                  <strong>{windowTitle(kind, window.duration_minutes)}</strong>
                  <span>{window.remaining_percent == null ? 'Remaining quota unavailable'
                    : `${window.remaining_percent.toLocaleString(undefined, { maximumFractionDigits: 2 })}% remaining`}</span>
                  <span>{window.resets_at == null ? 'Reset time unavailable'
                    : `Resets ${formatTimestamp(window.resets_at * 1000)}`}</span>
                </div>
              ))}
              {!primary && !secondary && 'Quota unavailable'}
            </dd>
          </React.Fragment>
        ))}
        <dt>Paid credits</dt>
        <dd>{usage.paid_unlimited ? 'Unlimited' : usage.paid_balance ?? 'Unavailable'}</dd>
        <dt>Rate-limit reset credits</dt>
        <dd>{usage.reset_credits ?? 'Unavailable'}</dd>
      </dl>
    </>
  )
}

export function CodexUsageSources({ data }) {
  const sources = data.sources ?? [{ label: null, usage: data.usage }]
  return sources.map(({ label, usage }) => (
    <React.Fragment key={label ?? 'Codex'}>
      {label && <h3>{label}</h3>}
      {usage ? <CodexUsageDetails usage={usage} /> : <p>Codex usage is unavailable.</p>}
    </React.Fragment>
  ))
}

export function useCodexUsage(enabled, trackRefresh) {
  const { data, error, retryError, retry, pending } = useResource(enabled ? '/account/codex-usage' : null, 0, { trackRefresh })
  const [lastUsage, setLastUsage] = useState(null)
  const failure = error ?? retryError
  const transientFailure = Boolean(failure && (failure.status == null || (failure.status >= 500 && failure.status !== 501)))
  useEffect(() => {
    if (error && !transientFailure) setLastUsage(null)
    else if (data && !error) setLastUsage(data)
  }, [data, error, transientFailure])

  if (!enabled || (failure && !transientFailure)) return null
  const usage = data ?? lastUsage
  const initialPending = trackRefresh && pending && !usage && !failure
  return usage || initialPending || (trackRefresh && transientFailure)
    ? { data: usage, retry, pending, transientFailure, initialPending } : null
}

export default function CodexUsage({ usage }) {
  const { data, retry, pending, transientFailure, initialPending } = usage
  const failureMessage = data ? 'Couldn’t refresh Codex usage. Try again.' : 'Couldn’t load Codex usage. Try again.'
  return (
    <section className="panel settings-panel" aria-labelledby="codex-usage-heading">
      <h2 id="codex-usage-heading">Codex quota and credits</h2>
      {initialPending ? <ResourceStatus resource={{ pending: true }} label="Codex usage" /> : <>
        {data && <CodexUsageSources data={data} />}
        <button type="button" className="codex-usage-action" aria-disabled={pending || undefined}
          onClick={pending ? undefined : retry}>
          <span aria-hidden={transientFailure || undefined}>Refresh usage</span>
          <span aria-hidden={!transientFailure || undefined}>Retry</span>
        </button>
        <p className="codex-usage-feedback" role="status" data-feedback={failureMessage}>
          {transientFailure && <span>{failureMessage}</span>}
        </p>
      </>}
    </section>
  )
}
