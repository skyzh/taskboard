import React, { useLayoutEffect, useRef, useState } from 'react'
import { Bell, BellOff, Eye, EyeOff } from 'lucide-react'
import ButtonTooltip from './ButtonTooltip.jsx'
import { request } from './data.js'

const watchModes = {
  off: 'Off',
  summary_only: 'Summary only',
  inbox_only: 'Inbox only',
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

function useWatchSetting({ path, mode, pending, onChanged }) {
  const [saved, setSaved] = useState({ mode, from: mode })
  const [sending, setSending] = useState(false)
  const [failure, setFailure] = useState(null)
  const restoreFocus = useRef(null)
  useLayoutEffect(() => () => restoreFocus.current?.(), [])

  const current = saved.from === mode ? saved.mode : mode
  if (saved.from !== mode) setSaved({ mode, from: mode })
  const busy = sending || pending

  async function change(next, control) {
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

  return { current, busy, failure, change }
}

function watchDeliveryMode(summary, inbox) {
  if (summary) return inbox ? 'summary_and_inbox' : 'summary_only'
  return inbox ? 'inbox_only' : 'off'
}

function WatchSettingError({ error, onRetry, busy }) {
  if (!error) return null
  return <div className="ticket-watch-error">
    <span role="alert">Unable to load watch settings. {error.message}</span>{' '}
    <button type="button" disabled={busy} onClick={onRetry}>Retry watch settings</button>
  </div>
}

export function WatchDeliveryButtons({ path, reference, mode, pending = false, error, onRetry, onChanged }) {
  const { current, busy, failure, change } = useWatchSetting({ path, mode, pending, onChanged })
  const summary = current === 'summary_and_inbox' || current === 'summary_only'
  const inbox = current === 'summary_and_inbox' || current === 'inbox_only'
  const SummaryIcon = summary ? Eye : EyeOff
  const InboxIcon = inbox ? Bell : BellOff
  return <div className="watch-delivery">
    <div className="watch-delivery-buttons" role="group" aria-label={`Watch delivery for ${reference}`}>
      <ButtonTooltip content={summary ? 'Stop watching in Summary' : 'Watch in Summary'}>
        <button className="watch-icon-button" type="button" aria-label={`Summary watch for ${reference}`}
          disabled={current == null} aria-pressed={summary} aria-disabled={busy || undefined}
          onClick={event => change(watchDeliveryMode(!summary, inbox), event.currentTarget)}>
          <SummaryIcon size={16} aria-hidden="true" />
        </button>
      </ButtonTooltip>
      <ButtonTooltip content={inbox ? 'Stop watching in Inbox' : 'Watch in Inbox'}>
        <button className="watch-icon-button" type="button" aria-label={`Inbox delivery for ${reference}`}
          disabled={current == null} aria-pressed={inbox} aria-disabled={busy || undefined}
          onClick={event => change(watchDeliveryMode(summary, !inbox), event.currentTarget)}>
          <InboxIcon size={16} aria-hidden="true" />
        </button>
      </ButtonTooltip>
    </div>
    <WatchSettingError error={error} onRetry={onRetry} busy={pending} />
    {failure && <p className="ticket-watch-error" role="alert">{failure}</p>}
  </div>
}

export default function TicketWatchControl({ path, label, mode, pending = false, error, onRetry, onChanged }) {
  const { current, busy, failure, change } = useWatchSetting({ path, mode, pending, onChanged })
  return <div className="ticket-watch-control">
    <label className="ticket-watch-setting">
      <WatchIcon />
      <select aria-label={label} aria-busy={busy || undefined} aria-disabled={busy || undefined}
        disabled={current == null} value={current ?? ''} onChange={event => change(event.currentTarget.value, event.currentTarget)}>
        {current == null && <option value="">Watch</option>}
        {Object.entries(watchModes).map(([value, title]) => <option key={value} value={value}>{title}</option>)}
      </select>
    </label>
    <WatchSettingError error={error} onRetry={onRetry} busy={pending} />
    {failure && <p className="ticket-watch-error" role="alert">{failure}</p>}
  </div>
}
