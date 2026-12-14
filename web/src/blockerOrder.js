function attention(a, b) {
  return b.affected_count - a.affected_count
    || b.overdue_review_count - a.overdue_review_count
    || b.current_wait_seconds - a.current_wait_seconds
}

export function orderedBlockers(groups, sort) {
  const byDuration = (a, b) => b[sort] - a[sort]
  return groups.map(group => ({
    ...group,
    tickets: sort === 'attention' ? group.tickets : [...group.tickets].sort(byDuration),
  })).sort((a, b) => Number(a.planned_hold) - Number(b.planned_hold)
    || (sort === 'attention' ? 0 : byDuration(a.tickets[0], b.tickets[0]))
    || attention(a, b))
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
