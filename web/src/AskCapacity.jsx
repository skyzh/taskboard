import React from 'react'
import { askPriorities, defaultUrgencyLabels, urgencyRank } from './askUrgency.js'
import { formatCalendarDate } from './timeZone.js'
import PriorityCue from './PriorityCue.jsx'
import './askCapacity.css'

const shortDate = new Intl.DateTimeFormat('en-US', { timeZone: 'UTC', month: 'short', day: 'numeric' })

function capacityText({ used, limit }) {
  const free = limit - used
  const balance = free > 0 ? `${free} free` : free === 0 ? 'Full' : `${-free} over`
  return `${used} of ${limit} points used · ${balance}`
}

export function AskCapacity({ capacity, sender = false }) {
  if (!Number.isInteger(capacity?.used) || !Number.isInteger(capacity.limit)) return null
  return <p className="ask-capacity" data-over={capacity.used > capacity.limit || undefined}>
    <strong>{sender ? 'Recipient capacity' : 'Ask capacity'}</strong> {capacityText(capacity)}
    {sender && capacity.used >= capacity.limit && <>
      {' '}You can still send. Change urgency to reorder work, or narrow or withdraw one of your Asks to free points.
    </>}
  </p>
}

// The server ranks the full recipient queue. Count only matches after loading and filtering.
export function splitCapacity(rows) {
  return [rows.filter(row => !row.over_capacity), rows.filter(row => row.over_capacity)]
}

export function AskOverflow({ count, children }) {
  if (!count) return null
  return <details className="ask-overflow">
    <summary>{count} {count === 1 ? 'Ask' : 'Asks'} over capacity</summary>
    {children}
  </details>
}

export function AskMetadata({ row, capacity }) {
  const priority = row.priority || row.effective_priority || 'normal'
  const { effort, points, needed_by: date, time_zone: zone, overdue } = row
  if (!effort && !row.urgency_level) return <PriorityCue priority={row.effective_priority} />

  const label = row.urgency_label || capacity?.labels?.[priority] || defaultUrgencyLabels[priority]
  const scale = row.urgency_scale ?? askPriorities.length
  const level = row.urgency_level ?? urgencyRank(priority) + 1
  const description = effort && `Effort ${effort}` + (points == null ? '' : ` · ${points} ${points === 1 ? 'point' : 'points'}`)
  const urgency = `${label} · urgency ${level} of ${scale}`
  const visibleLabel = label !== defaultUrgencyLabels[priority] || priority === 'high' || priority === 'critical'
  return <span className="ask-metadata" data-priority={priority}>
    <span className="ask-signal" title={[urgency, description].filter(Boolean).join(' · ')}>
      {effort && <span className="ask-size" data-effort={effort} aria-hidden="true">{effort}</span>}
      <span className="ask-bars" aria-hidden="true">
        {Array.from({ length: scale }, (_, i) => <span key={i} data-filled={i < level || undefined} />)}
      </span>
      {visibleLabel && <span className="ask-urgency" aria-hidden="true">{label}</span>}
      <span className="visually-hidden">{urgency} {description}</span>
    </span>
    {date && <span className="ask-date" data-overdue={overdue || undefined}>
      {overdue ? 'Overdue ' : <span className="visually-hidden">Needed by </span>}
      <time dateTime={date} title={zone}>
        <span aria-hidden="true">{shortDate.format(new Date(date))}</span>
        <span className="visually-hidden">{formatCalendarDate(date)} {zone}</span>
      </time>
    </span>}
  </span>
}
