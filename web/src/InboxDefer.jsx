import React, { useRef, useState } from 'react'
import { CalendarClock } from 'lucide-react'
import { request } from './data.js'
import { deferralLabel, deferralPreset, previewCustomDeferral } from './inboxDeferrals.js'
import { useTimeZone } from './timeZone.js'

const choices = [
  ['1', '1 hour'], ['3', '3 hours'], ['6', '6 hours'],
  ['tomorrow', 'Tomorrow'], ['next-week', 'Next week'], ['custom', 'Custom'],
]

export default function InboxDefer({ path, saved, disabled, acknowledgment, onSaving, onChanged }) {
  const { timeZone, formatLocalInput, formatTimestamp } = useTimeZone()
  const [open, setOpen] = useState(false)
  const [choice, setChoice] = useState('')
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
      setChoice('')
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
      <form onSubmit={event => { event.preventDefault(); if (body) save(body) }} data-reload-blocked={pending || (open && Boolean(choice))}>
        <label>Defer for
          <select value={choice} disabled={pending || disabled} onChange={event => {
            const selected = event.target.value
            setChoice(selected)
            setPreset(selected && selected !== 'custom' ? deferralPreset(selected) : null)
            setError('')
          }}>
            <option value="" disabled>Choose a deferral</option>
            {choices.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        {custom && <>
          <label>Date<input type="date" required value={date} disabled={pending || disabled}
            onChange={event => setDate(event.target.value)} /></label>
          <label>Time (optional, {timeZone})<input type="time" value={time} disabled={pending || disabled}
            onChange={event => setTime(event.target.value)} /></label>
        </>}
        {preview && <p aria-live="polite">Returns {preview}</p>}
        {custom && local && instant === null && <p role="status">Choose a time that occurs once in {timeZone}.</p>}
        <button type="submit" disabled={pending || disabled || !body}>Save deferral</button>
        {saved && <button type="button" disabled={pending || disabled}
          onClick={() => save({ date: null })}>Bring back now</button>}
        {error && <p role="alert">{error}</p>}
      </form>
    </details>
  )
}
