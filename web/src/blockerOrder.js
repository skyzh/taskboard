function attention(a, b) {
  return Number(a.planned_hold) - Number(b.planned_hold)
    || b.affected_count - a.affected_count
    || b.overdue_review_count - a.overdue_review_count
    || b.current_wait_seconds - a.current_wait_seconds
}

export function orderedBlockers(groups, sort) {
  const byDuration = (a, b) => b[sort] - a[sort]
  const ordered = groups.map(group => ({
    ...group,
    tickets: sort === 'attention' ? group.tickets : [...group.tickets].sort(byDuration),
  })).sort(attention)
  // One point plus the number of groups strictly below this one.
  for (let i = ordered.length - 1; i >= 0; i--) {
    const next = ordered[i + 1]
    ordered[i].score = next && !attention(ordered[i], next) ? next.score : ordered.length - i
  }
  const lowest = ordered.findLast(group => !group.planned_hold)?.score
  const highest = ordered[0]?.score
  const midpoint = (lowest + highest) / 2
  for (const group of ordered) {
    group.tone = group.planned_hold ? 'planned' : group.score === midpoint ? 'neutral'
      : group.score > midpoint ? 'high' : 'low'
  }
  return sort === 'attention' ? ordered : ordered.sort((a, b) =>
    Number(a.planned_hold) - Number(b.planned_hold) || byDuration(a.tickets[0], b.tickets[0]))
}

export function elapsed(seconds) {
  if (seconds == null) return 'Unknown'
  if (seconds < 60) return seconds + 's'
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return minutes + 'm'
  const hours = Math.floor(minutes / 60)
  const [whole, rest, unit, subunit] = hours < 24
    ? [hours, minutes % 60, 'h', 'm'] : [Math.floor(hours / 24), hours % 24, 'd', 'h']
  return whole + unit + (rest ? ' ' + rest + subunit : '')
}

// Count each ticket once. An affected ticket need not become Ready on completion.
export function blockerImpact(groups) {
  const prerequisites = new Map()
  let range = 0
  for (const group of groups) {
    for (const ticket of group.tickets) {
      if (!prerequisites.has(ticket.id)) prerequisites.set(ticket.id, new Set())
      prerequisites.get(ticket.id).add(group.blocker_id)
      range = Math.max(range, ticket.current_wait_seconds ?? 0, ticket.last_activity_seconds ?? 0)
    }
  }
  return { prerequisites, range }
}

export function movesOnDone(ticket, prerequisites) {
  return ticket.release_on_done === true && prerequisites.get(ticket.id).size === 1
}

// A ten-second offset keeps zero at the origin and gives short waits room
// even alongside months-old holds. Both marks use the same report-wide scale.
export function waitScale(range) {
  const project = seconds => Math.log1p(seconds / 10)
  const extent = project(range)
  const fraction = seconds => extent ? project(seconds) / extent : 0
  const ticks = []
  // Reserve a quarter of the track for the longest label on a narrow screen.
  let previous = 0
  for (const seconds of [1, 5, 10, 30, 60, 300, 600, 3600, 21600, 86400, 604800, 2592000, 31536000]) {
    const at = fraction(seconds)
    if (at > .75) break
    if (at - previous >= .18) {
      ticks.push(seconds)
      previous = at
    }
  }
  return { ticks, position: seconds => fraction(seconds) * 100 + '%' }
}
