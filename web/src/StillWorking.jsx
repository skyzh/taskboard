import React, { useEffect, useState } from 'react'
import { request } from './data.js'
import { useTimeZone } from './timeZone.js'

export default function StillWorking({ ticket, event, pause, onChanged }) {
  const { formatClock } = useTimeZone()
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [expired, setExpired] = useState(false)
  useEffect(() => {
    if (!pause) return
    const timer = window.setTimeout(() => setExpired(true), Math.max(0, Date.parse(pause.until) - Date.now()))
    return () => window.clearTimeout(timer)
  }, [pause?.until])

  async function change(fields) {
    setSaving(true)
    setError('')
    try {
      await request('/raft/set-cue-pause', {
        body: { id: ticket, kind: 'stalled', event: String(event), ...fields },
      })
      onChanged()
    } catch (failure) {
      setError(failure.message)
    } finally {
      setSaving(false)
    }
  }

  return <div className="still-working">
    {pause && !expired ? <>
      <p>Still working until <time dateTime={pause.until}>{formatClock(pause.until)}</time> · {pause.reason}</p>
      <button type="button" disabled={saving} onClick={() => change({})}>Resume reminders now</button>
    </> : <details>
      <summary>Still working until…</summary>
      <form onSubmit={e => {
        e.preventDefault()
        const values = new FormData(e.currentTarget)
        change({ minutes: values.get('minutes'), reason: values.get('reason').trim() })
      }}>
        <p>Pause stalled reminders for this ticket only. Ready work still arrives. Park the ticket between runs.</p>
        <label>Pause for
          <select name="minutes" defaultValue="5">
            <option value="2">2 minutes</option>
            <option value="5">5 minutes</option>
            <option value="10">10 minutes</option>
          </select>
        </label>
        <label>Reason<input name="reason" required pattern=".*\S.*" /></label>
        <button disabled={saving}>Pause reminders</button>
      </form>
    </details>}
    {error && <p role="alert">{error}</p>}
  </div>
}
