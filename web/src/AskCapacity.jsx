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
  const { effort, points, needed_by: date, time_zone: zone, overdue } = row
  const description = `Effort ${effort}` + (points == null ? '' : ` · ${points} ${points === 1 ? 'point' : 'points'}`)
  // Policy weights are unbounded. Keep large custom scales readable on narrow cards.
  const scale = Math.max(capacity?.weights?.L ?? 3, points ?? 0)
  return <span className="ask-metadata" data-priority={priority}>
    <span className="ask-signal" title={`${label} · ${description}`}>
      <span className="ask-size" data-effort={effort} aria-hidden="true">{effort}</span>
      {points != null && <span className="ask-points" aria-hidden="true">
        {scale > 12 ? `${points} pt` : Array.from({ length: scale }, (_, i) =>
          <span key={i} data-filled={i < points || undefined} />)}
      </span>}
      <span className={priority === 'normal' && label === 'Normal' ? 'visually-hidden' : 'ask-urgency'}>{label}</span>
      <span className="visually-hidden"> {description}</span>
    </span>
    {date && <span className="ask-date" data-overdue={overdue || undefined}>
      {overdue ? 'Overdue' : 'Needed by'} <time dateTime={date} title={zone}>{formatCalendarDate(date)}</time>
      {zone && <span className="visually-hidden"> {zone}</span>}
    </span>}
  </span>
}
