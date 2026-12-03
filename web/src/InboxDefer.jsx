import React, { useRef, useState } from 'react'
import { CalendarClock, Clock } from 'lucide-react'
import { request } from './data.js'
import DeferCalendar from './DeferCalendar.jsx'
import { deferralPreset, previewCustomDeferral } from './inboxDeferrals.js'
import { createTimeZoneFormatters, useTimeZone } from './timeZone.js'

const pacific = createTimeZoneFormatters('America/Los_Angeles')

const choices = [
  ['1', '1 hour'], ['3', '3 hours'], ['6', '6 hours'],
  ['tomorrow', 'Tomorrow'], ['next-week', 'Next week'],
]

export default function InboxDefer({ path, saved, disabled, acknowledgment, onSaving, onChanged }) {
  const { timeZone, formatLocalInput, formatTimestamp } = useTimeZone()
  const [open, setOpen] = useState(false)
  const [timed, setTimed] = useState(false)
  const [pendingShortcut, setPendingShortcut] = useState(null)
  const [date, setDate] = useState(saved?.length === 10 ? saved : '')
  const [time, setTime] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const disclosure = useRef(null)
  const trigger = useRef(null)
  const local = timed && date && time ? `${date}T${time}` : ''
  const instant = local ? previewCustomDeferral(local, formatLocalInput) : null
  const body = instant !== null && { at: local, time_zone: timeZone }

  function close(restoreFocus = true) {
    if (disclosure.current) disclosure.current.open = false
    if (restoreFocus) trigger.current?.focus()
  }

  async function save(value) {
    if (pending || disabled) return
    const wasFocused = disclosure.current?.contains(document.activeElement)
    setPending(true)
    onSaving?.(true)
    setError('')
    try {
      const receipt = await request(path, { method: 'PUT', body: value })
      setTimed(false)
      setPendingShortcut(null)
      setDate(receipt.remind_on?.length === 10 ? receipt.remind_on : '')
      setTime('')
      const restoreFocus = wasFocused && (document.activeElement === document.body
        || disclosure.current?.contains(document.activeElement))
      close(restoreFocus)
      onChanged(receipt, { restoreFocus })
    } catch (failure) {
      setError(failure.message)
    } finally {
      setPending(false)
      onSaving?.(false)
    }
  }

  return (
    <details ref={disclosure} onToggle={event => setOpen(event.currentTarget.open)} className={acknowledgment ? 'acknowledgment-defer' : undefined}
      onKeyDown={event => {
        if (event.key === 'Escape' && disclosure.current.open) {
          event.preventDefault()
          close()
        }
      }}>
      <summary ref={trigger} className={acknowledgment ? 'acknowledgment-action' : undefined}
        aria-label={saved ? 'Change deferral' : 'Defer'} aria-disabled={disabled || undefined} onClick={event => { if (disabled) event.preventDefault() }}>
        {acknowledgment && <CalendarClock size={19} aria-hidden="true" />}
        <span>{saved ? 'Change deferral' : 'Defer'}</span>
      </summary>
      <form className="defer-picker" onSubmit={event => { event.preventDefault(); if (body) save(body) }}
        data-reload-blocked={pending || open}>
        <div className="defer-shortcuts" role="group" aria-label="Deferral shortcuts">
          {choices.map(([value, label]) => <button key={value} type="button" disabled={pending || disabled}
            onClick={() => {
              const next = pendingShortcut?.value === value
                ? pendingShortcut : { value, body: deferralPreset(value) }
              setPendingShortcut(next)
              save(next.body)
            }}>{label}</button>)}
        </div>
        <DeferCalendar selected={date} today={pacific.formatDay(Date.now())} disabled={pending || disabled}
          onSelect={value => {
            setPendingShortcut(null)
            setDate(value)
            setError('')
            if (!timed) save({ date: value })
          }} />
        <div className="defer-picker-actions">
          <button type="button" aria-expanded={timed} disabled={pending || disabled}
            onClick={() => {
              setTimed(!timed)
              setError('')
            }}>
            <Clock size={16} aria-hidden="true" /> Time
          </button>
          {saved && <button type="button" disabled={pending || disabled}
            onClick={() => save({ date: null })}>Bring back now</button>}
        </div>
        {timed && <>
          <label>Time ({timeZone})<input type="time" value={time} disabled={pending || disabled}
            onChange={event => setTime(event.target.value)} /></label>
          {body && <p aria-live="polite">Returns {formatTimestamp(instant)}</p>}
          {local && instant === null && <p role="status">Choose a time that occurs once in {timeZone}.</p>}
          <div><button type="submit" disabled={pending || disabled || !body}>Save deferral</button></div>
        </>}
        {error && <p role="alert">{error}</p>}
      </form>
    </details>
  )
}
