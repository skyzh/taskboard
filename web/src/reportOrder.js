const compare = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' }).compare

export function orderReports(entries, order, lines, displayName) {
  if (!order) return entries
  const owners = new Map(entries.map(entry => [entry.owner, entry.profile]))
  const parents = new Map()
  for (const line of lines) {
    if (!owners.get(line.key)) owners.set(line.key, line.profile)
    if (!line.reports_to) continue
    if (!parents.has(line.key)) parents.set(line.key, [])
    parents.get(line.key).push(line)
  }
  function byName(a, b) {
    return compare(displayName(a, owners.get(a)), displayName(b, owners.get(b))) || a.localeCompare(b)
  }
  function group(entry) {
    const choices = parents.get(entry.owner)?.filter(line => !entry.projects || entry.projects.includes(line.project))
      .map(line => line.reports_to).sort(byName)
    return choices?.[0] || entry.owner
  }
  return [...entries].sort((a, b) => {
    if (!a.owner || !b.owner) return Number(!a.owner) - Number(!b.owner)
    if (order === 'latest') {
      const time = (b.last_activity?.at || '').localeCompare(a.last_activity?.at || '')
      if (time) return time
    }
    if (order === 'human') {
      const left = group(a)
      const right = group(b)
      const parent = byName(left, right) || Number(a.owner !== left) - Number(b.owner !== right)
      if (parent) return parent
    }
    return byName(a.owner, b.owner)
  })
}
