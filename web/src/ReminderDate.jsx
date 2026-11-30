import React, { useEffect, useRef, useState } from 'react'
import { CalendarClock } from 'lucide-react'
import { request } from './data.js'
import { useTimeZone } from './timeZone.js'

export function ReminderValue({ timed, value, onChange, timeZone, disabled }) {
  return timed ? (
    <label>Defer until ({timeZone})<input type="datetime-local" value={value} step="1" required
      disabled={disabled} onChange={event => onChange(event.target.value)} /></label>
  ) : (
    <label>Date (Pacific time)<input type="date" value={value} required
      disabled={disabled} onChange={event => onChange(event.target.value)} /></label>
  )
}

export default function ReminderDate({ path, saved, savedUntil, exactTime = false, recurring = false, deferAsk = false,
  onChanged, acknowledgment = false, disabled = false, onSaving }) {
  const { timeZone, formatLocalInput } = useTimeZone()
  const savedMode = savedUntil || recurring ? 'time' : 'date'
  const savedTime = savedUntil ? formatLocalInput(savedUntil) : ''
  const [draftMode, setDraftMode] = useState(null)
  const [date, setDate] = useState(saved || '')
  const [time, setTime] = useState(savedTime)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const disclosure = useRef(null)
  const trigger = useRef(null)
  useEffect(() => {
    if (acknowledgment) setDate(saved || '')
  }, [acknowledgment, saved])
  const mode = recurring ? 'time' : draftMode ?? savedMode
  const timed = mode === 'time'
  const changed = mode !== savedMode || (timed ? time !== savedTime : date !== (saved || ''))
  async function save(body) {
    if (disabled) return
    setPending(true)
    onSaving?.(true)
    setError('')
    try {
      const receipt = await request(path, { method: 'PUT', body })
      if (body.date === null) {
        setDate('')
        setTime('')
        setDraftMode(null)
      }
      if (acknowledgment) closeDate()
      onChanged(receipt)
    } catch (failure) {
      setError(failure.message)
    } finally {
      setPending(false)
      onSaving?.(false)
    }
  }
  function closeDate() {
    if (disclosure.current) disclosure.current.open = false
    trigger.current?.focus()
  }
  const label = deferAsk ? (saved ? 'Change date' : 'Defer') : (saved || savedUntil ? 'Edit reminder' : 'Set a reminder')
  return (
    <details ref={disclosure} className={acknowledgment ? 'acknowledgment-defer' : undefined}
      onKeyDown={acknowledgment ? event => {
        if (event.key === 'Escape' && disclosure.current.open) {
          event.preventDefault()
          closeDate()
        }
      } : undefined}>
      {acknowledgment
        ? <summary ref={trigger} className="acknowledgment-icon" aria-label={saved ? 'Change defer date' : 'Defer'}
          aria-disabled={disabled || undefined} data-tooltip={saved ? 'Change defer date' : 'Defer'}
          onClick={event => { if (disabled) event.preventDefault() }}>
          <CalendarClock size={19} aria-hidden="true" />
        </summary>
        : <summary>{label}</summary>}
      <form onSubmit={event => { event.preventDefault(); save(timed ? { at: time, time_zone: timeZone } : { date }) }}
        data-reload-blocked={pending || changed}>
        {recurring && <p>Use an exact time for a one-off review alongside the recurring schedule.</p>}
        {exactTime && !recurring && <label>Reminder type<select value={mode} onChange={event => setDraftMode(event.target.value)}>
          <option value="date">Date only</option>
          <option value="time">Exact time</option>
        </select></label>}
        <ReminderValue timed={timed} value={timed ? time : date}
          onChange={timed ? setTime : setDate} timeZone={timeZone} disabled={pending || disabled} />
        <button type="submit" disabled={pending || disabled || !(timed ? time : date) || !changed}>{deferAsk ? 'Save date' : 'Save reminder'}</button>
        {(saved || savedUntil) && <button type="button" disabled={pending || disabled}
          onClick={() => save({ date: null })}>{deferAsk ? 'Bring back now' : 'Clear reminder'}</button>}
        {error && <p role="alert">{error}</p>}
      </form>
    </details>
  )
}
