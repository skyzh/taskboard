import React, { useRef, useState } from 'react'
import { CalendarClock } from 'lucide-react'
import { request } from './data.js'
import DeferCalendar from './DeferCalendar.jsx'
import { deferralLabel, deferralPreset, previewCustomDeferral } from './inboxDeferrals.js'
import { createTimeZoneFormatters, useTimeZone } from './timeZone.js'

const pacific = createTimeZoneFormatters('America/Los_Angeles')

const choices = [
  ['1', '1 hour'], ['3', '3 hours'], ['6', '6 hours'],
  ['tomorrow', 'Tomorrow'], ['next-week', 'Next week'],
]

export default function InboxDefer({ path, saved, disabled, acknowledgment, onSaving, onChanged }) {
  const { timeZone, formatLocalInput, formatTimestamp } = useTimeZone()
  const [open, setOpen] = useState(false)
  const [choice, setChoice] = useState(saved?.length === 10 ? 'custom' : '')
  const [preset, setPreset] = useState(null)
  const [date, setDate] = useState(saved?.length === 10 ? saved : '')
  const [time, setTime] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const disclosure = useRef(null)
  const trigger = useRef(null)
  const custom = choice === 'custom'
  const local = date && time ? `${date}T${time}` : ''
  const instant = custom && local ? previewCustomDeferral(local, formatLocalInput) : null
  const body = custom ? (date && (time ? instant !== null && { at: local, time_zone: timeZone } : { date })) : preset
  const preview = body && (custom && time ? formatTimestamp(instant) : deferralLabel(body.date || body.at, formatTimestamp))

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
      setChoice(receipt.remind_on?.length === 10 ? 'custom' : '')
      setPreset(null)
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
          {choices.map(([value, label]) => <button key={value} type="button" aria-pressed={choice === value}
            disabled={pending || disabled} onClick={() => {
              setChoice(value)
              setPreset(deferralPreset(value))
              setError('')
            }}>{label}</button>)}
        </div>
        <DeferCalendar selected={custom ? date : ''} today={pacific.formatDay(Date.now())} disabled={pending || disabled}
          onSelect={value => {
            setChoice('custom')
            setDate(value)
            setError('')
          }} />
        <label>Time (optional, {timeZone})<input type="time" value={time} disabled={pending || disabled || !custom}
          onChange={event => setTime(event.target.value)} /></label>
        {preview && <p aria-live="polite">Returns {preview}</p>}
        {custom && local && instant === null && <p role="status">Choose a time that occurs once in {timeZone}.</p>}
        <div className="defer-picker-actions">
          <button type="submit" disabled={pending || disabled || !body}>Save deferral</button>
          {saved && <button type="button" disabled={pending || disabled}
            onClick={() => save({ date: null })}>Bring back now</button>}
        </div>
        {error && <p role="alert">{error}</p>}
      </form>
    </details>
  )
}
