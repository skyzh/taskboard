import { createTimeZoneFormatters } from './timeZone.js'

const pacific = createTimeZoneFormatters('America/Los_Angeles')
const dayMs = 86_400_000
const hourMs = 3_600_000

export function deferralPreset(choice, now = Date.now()) {
  if (['1', '3', '6'].includes(choice)) {
    return { at: new Date(Math.floor(now / 1000) * 1000 + Number(choice) * hourMs).toISOString().replace('.000Z', 'Z') }
  }
  const day = Date.parse(`${pacific.formatDay(now)}T00:00:00Z`)
  const days = choice === 'tomorrow' ? 1 : (8 - new Date(day).getUTCDay()) % 7 || 7
  return { date: new Date(day + days * dayMs).toISOString().slice(0, 10) }
}

export function deferralLabel(value, formatTimestamp) {
  return value.length === 10 ? `${value} (Pacific time)` : formatTimestamp(value)
}

export function deferralDeadline(value) {
  return value.length === 10 ? previewCustomDeferral(`${value}T00:00`, pacific.formatLocalInput) : Date.parse(value)
}

function wallSeconds(value) {
  return value.length === 16 ? `${value}:00` : value
}

export function previewCustomDeferral(localValue, formatLocalInput) {
  const wall = wallSeconds(localValue)
  const naive = Date.parse(`${wall}Z`)
  if (!Number.isFinite(naive)) return null

  // Test the offsets on either side of a transition, then round-trip through the selected zone.
  const candidates = new Set([-dayMs, dayMs].map(delta => {
    const probe = naive + delta
    const offset = Date.parse(`${wallSeconds(formatLocalInput(probe))}Z`) - probe
    return naive - offset
  }).filter(candidate => wallSeconds(formatLocalInput(candidate)) === wall))
  return candidates.size === 1 ? candidates.values().next().value : null
}
