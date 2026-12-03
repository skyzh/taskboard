import React from 'react'

const fullDate = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeZone: 'UTC' })
const shortDate = new Intl.DateTimeFormat('en-US', { month: 'numeric', day: 'numeric', timeZone: 'UTC' })
const weekday = new Intl.DateTimeFormat(undefined, { weekday: 'short', timeZone: 'UTC' })

export default function DateCountStrip({ days, label, countName, onSelect }) {
  const list = (
    <ol className={`date-count-strip ${onSelect ? 'outcome-week' : 'goal-advance-week'}`} role="list" aria-label={label}>
      {days.map(({ day, count }) => {
        const date = new Date(day)
        const cell = {
          className: 'date-count-cell',
          'aria-label': `${fullDate.format(date)}, ${count} ${countName}${count === 1 ? '' : 's'}`,
          'data-level': Math.min(count, 3),
        }
        const content = <>
          <span>{weekday.format(date)}</span>
          <time dateTime={day}>{shortDate.format(date)}</time>
          <strong>{!onSelect && count === 0 ? '–' : count}</strong>
        </>
        if (!onSelect) return <li key={day} {...cell}>{content}</li>
        return <li key={day}>
          <button type="button" {...cell} onClick={() => onSelect(day)}>{content}</button>
        </li>
      })}
    </ol>
  )
  return onSelect ? <div className="outcome-day-scroll">{list}</div> : list
}
