import React from 'react'
import { ChevronRight } from 'lucide-react'
import { usePersonalOption } from './usePersonalOption.js'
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
  const { used, limit } = capacity
  const label = sender ? 'Recipient capacity' : 'Ask capacity'
  const percent = limit ? Math.min(100, used * 100 / limit) : used ? 100 : 0
  return <p className="ask-capacity" data-over={used > limit || undefined}>
    <span className="capacity-line">
      <strong>{label}</strong>
      <span className="capacity-track" role="meter" aria-label={label}
        aria-valuenow={percent} aria-valuetext={capacityText(capacity)}>
        <span style={{ width: percent + '%' }} />
      </span>
      <span aria-hidden="true">{used}/{limit}{used > limit ? ` · ${used - limit} over` : used === limit ? ' · Full' : ''}</span>
    </span>
    {sender && capacity.used >= capacity.limit && <>
      {' '}You can still send. Change urgency to reorder work, or narrow or withdraw one of your Asks to free points.
    </>}
  </p>
}

// The server ranks the full recipient queue. Count only matches after loading and filtering.
export function splitCapacity(rows) {
  return [rows.filter(row => !row.over_capacity), rows.filter(row => row.over_capacity)]
}

export function useAskOverflow(viewer, project, view) {
  return usePersonalOption('ask-overflow.' + JSON.stringify([project || 'all', view]), viewer)
}

export function OverflowToggle({ count, option }) {
  return <button type="button" aria-expanded={option.enabled} onClick={() => option.choose(!option.enabled)}>
    <ChevronRight aria-hidden="true" size={16} />
    {option.enabled ? 'Show less' : 'Show more'} · {count} {count === 1 ? 'Ask' : 'Asks'} over capacity
  </button>
}

export function AskOverflow({ count, children, viewer, project, view }) {
  const option = useAskOverflow(viewer, project, view)
  if (!count) return null
  return <div className="ask-overflow">
    <OverflowToggle count={count} option={option} />
    <div hidden={!option.enabled}>{children}</div>
  </div>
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
