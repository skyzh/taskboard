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
