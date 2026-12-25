import React from 'react'
import { formatCalendarDate } from './timeZone.js'
import PriorityCue from './PriorityCue.jsx'
import './askCapacity.css'

const urgencyLabels = { high: 'Urgent', normal: 'Normal', low: 'Low' }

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

export function AskMetadata({ row, capacity }) {
  const priority = row.priority || row.effective_priority || 'normal'
  if (!row.effort) return <PriorityCue priority={row.effective_priority} />
  const label = capacity?.labels?.[priority] || urgencyLabels[priority]
  return <span className="ask-metadata">
    <span className={priority === 'normal' ? undefined : 'priority-cue'} data-priority={priority}>{label}</span>
    <span>Effort {row.effort}{row.points != null && ` · ${row.points} ${row.points === 1 ? 'point' : 'points'}`}</span>
    {row.needed_by && <span data-overdue={row.overdue || undefined}>
      {row.overdue ? 'Overdue' : 'Needed by'} <time dateTime={row.needed_by}>{formatCalendarDate(row.needed_by)}</time> {row.time_zone}
    </span>}
  </span>
}
