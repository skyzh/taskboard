import React, { createContext, useContext, useEffect, useState } from 'react'
import ButtonTooltip from './ButtonTooltip.jsx'
import { useTimeZone } from './timeZone.js'

const ReportClock = createContext(null)
const relativeTime = new Intl.RelativeTimeFormat('en', { style: 'narrow' })

export function relativeAge(at, now) {
  const minutes = Math.max(0, Math.floor((now - Date.parse(at)) / 60_000))
  if (!Number.isFinite(minutes)) return at
  if (minutes === 0) return 'just now'
  if (minutes < 60) return relativeTime.format(-minutes, 'minute')
  if (minutes < 1440) return relativeTime.format(-Math.floor(minutes / 60), 'hour')
  return relativeTime.format(-Math.floor(minutes / 1440), 'day')
}

export function watchReportTime(onTick) {
  let timer
  function sync() {
    window.clearInterval(timer)
    if (document.visibilityState === 'hidden') return
    onTick(Date.now())
    timer = window.setInterval(() => onTick(Date.now()), 15_000)
  }
  document.addEventListener('visibilitychange', sync)
  sync()
  return () => {
    document.removeEventListener('visibilitychange', sync)
    window.clearInterval(timer)
  }
}

export function ReportTimeProvider({ children, capturedAt }) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => capturedAt ? undefined : watchReportTime(setNow), [capturedAt])
  return <ReportClock.Provider value={capturedAt ? Date.parse(capturedAt) : now}>{children}</ReportClock.Provider>
}

export function useReportNow() {
  return useContext(ReportClock) ?? Date.now()
}

export function useReportDay() {
  const now = useReportNow()
  const { formatDay } = useTimeZone()
  return formatDay(now)
}

export function ReportTime({ at, linked = false, label, showSeconds = false }) {
  const now = useReportNow()
  const { formatDate, formatClock, formatTimestamp } = useTimeZone()
  const age = relativeAge(at, now)
  if (age === at) return <time dateTime={at}>{at}</time>
  const exact = showSeconds ? `${formatDate(at)} at ${formatClock(at)}` : formatTimestamp(at)
  if (linked) {
    return <time dateTime={at} title={exact}>{age}<span className="relative-time-accessible"> ({exact})</span></time>
  }
  return <ButtonTooltip className="relative-time" content={exact}>
    <button type="button" className="relative-time-toggle" aria-label={label ? `${label}, ${age}` : undefined}>
      <time dateTime={at}>{age}</time>
    </button>
  </ButtonTooltip>
}
