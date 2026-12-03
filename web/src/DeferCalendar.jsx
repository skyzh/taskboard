import React, { useLayoutEffect, useRef, useState } from 'react'
import { ChevronLeft, ChevronRight } from 'lucide-react'

const weekdays = [
  ['Mon', 'Monday'], ['Tue', 'Tuesday'], ['Wed', 'Wednesday'], ['Thu', 'Thursday'],
  ['Fri', 'Friday'], ['Sat', 'Saturday'], ['Sun', 'Sunday'],
]
const monthFormat = new Intl.DateTimeFormat(undefined, { month: 'long', year: 'numeric', timeZone: 'UTC' })
const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: 'full', timeZone: 'UTC' })
const arrowDays = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }

function dateKey(day) {
  return day.toISOString().slice(0, 10)
}

export default function DeferCalendar({ selected, today, disabled, onSelect }) {
  const [cursor, setCursor] = useState(selected || today)
  const focusDay = useRef(null)
  const moveFocus = useRef(false)
  const first = new Date(`${cursor.slice(0, 7)}-01T00:00:00Z`)
  const offset = (first.getUTCDay() + 6) % 7
  const end = new Date(first)
  end.setUTCMonth(end.getUTCMonth() + 1, 0)

  useLayoutEffect(() => {
    if (moveFocus.current) {
      moveFocus.current = false
      focusDay.current?.focus()
    }
  }, [cursor])

  function changeMonth(amount) {
    const next = new Date(first)
    next.setUTCMonth(next.getUTCMonth() + amount)
    setCursor(dateKey(next))
  }

  function moveDay(event) {
    const amount = arrowDays[event.key]
    if (amount === undefined) return
    event.preventDefault()
    const day = new Date(`${cursor}T00:00:00Z`)
    day.setUTCDate(day.getUTCDate() + amount)
    moveFocus.current = true
    setCursor(dateKey(day))
  }

  return <div className="defer-calendar" role="group" aria-label="Choose a date">
    <div className="defer-calendar-header">
      <strong aria-live="polite">{monthFormat.format(first)}</strong>
      <button type="button" aria-label="Previous month" disabled={disabled} onClick={() => changeMonth(-1)}>
        <ChevronLeft size={17} aria-hidden="true" />
      </button>
      <button type="button" aria-label="Next month" disabled={disabled} onClick={() => changeMonth(1)}>
        <ChevronRight size={17} aria-hidden="true" />
      </button>
    </div>
    <div className="defer-calendar-days">
      {weekdays.map(([short, full]) => <abbr key={short} title={full}>{short}</abbr>)}
      {Array.from({ length: end.getUTCDate() }, (_, index) => {
        const day = new Date(first)
        day.setUTCDate(index + 1)
        const key = dateKey(day)
        return <button key={key} type="button" disabled={disabled}
          style={index === 0 ? { gridColumnStart: offset + 1 } : undefined}
          aria-label={dateFormat.format(day)} aria-current={key === today ? 'date' : undefined}
          aria-pressed={key === selected} tabIndex={key === cursor ? 0 : -1}
          ref={key === cursor ? focusDay : null} onKeyDown={moveDay}
          onFocus={() => setCursor(key)} onClick={() => onSelect(key)}>
          {index + 1}
        </button>
      })}
    </div>
  </div>
}
