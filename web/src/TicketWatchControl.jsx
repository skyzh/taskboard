import React, { useLayoutEffect, useRef, useState } from 'react'
import { Eye, EyeOff } from 'lucide-react'
import { request } from './data.js'

const watchModes = {
  off: 'Off',
  summary_only: 'Summary only',
  summary_and_inbox: 'Summary and Inbox',
}

export function ticketWatchMode(data) {
  if (data == null) return undefined
  if (Object.hasOwn(watchModes, data.watch_mode)) return data.watch_mode
  if (data.watching === true) return 'summary_and_inbox'
  if (data.watching === false) return 'off'
  return undefined
}

function WatchIcon({ watching = false }) {
  const Icon = watching ? EyeOff : Eye
  return <Icon size={16} aria-hidden="true" />
}

export function WatchIconButton({ name, watching, busy, onClick }) {
  const label = `${watching ? 'Unwatch' : 'Watch'} ${name}`
  return <button type="button" className="watch-icon-button" aria-label={label} title={label}
    aria-disabled={busy || undefined} aria-busy={busy || undefined} onClick={onClick}>
    <WatchIcon watching={watching} />
  </button>
}

export default function TicketWatchControl({ path, label, mode, pending = false, error, onRetry, onChanged }) {
  const [saved, setSaved] = useState({ mode, from: mode })
  const [sending, setSending] = useState(false)
  const [failure, setFailure] = useState(null)
  const restoreFocus = useRef(null)
  useLayoutEffect(() => () => restoreFocus.current?.(), [])

  const current = saved.from === mode ? saved.mode : mode
  if (saved.from !== mode) setSaved({ mode, from: mode })
  const busy = sending || pending

  async function change(event) {
    const control = event.currentTarget
    const next = control.value
    if (busy || current == null || next === current) return
    setSending(true)
    setFailure(null)
    try {
      const data = await request(path, { body: { watch_mode: next } })
      const accepted = ticketWatchMode(data)
      setSaved({ mode: accepted, from: mode })
      restoreFocus.current = onChanged(accepted, control)
    } catch (error) {
      setFailure(error.message)
    } finally {
      setSending(false)
    }
  }

  return <div className="ticket-watch-control">
    <label className="ticket-watch-setting">
      <WatchIcon />
      <select aria-label={label} aria-busy={busy || undefined} aria-disabled={busy || undefined}
        disabled={current == null} value={current ?? ''} onChange={change}>
        {current == null && <option value="">Watch</option>}
        {Object.entries(watchModes).map(([value, title]) => <option key={value} value={value}>{title}</option>)}
      </select>
    </label>
    {error && <div className="ticket-watch-error">
      <span role="alert">Unable to load watch settings. {error.message}</span>{' '}
      <button type="button" disabled={pending} onClick={onRetry}>Retry watch settings</button>
    </div>}
    {failure && <p className="ticket-watch-error" role="alert">{failure}</p>}
  </div>
}
