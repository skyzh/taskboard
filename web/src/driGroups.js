// Keep group choices distinct from individual ledger keys in picker state.
export function groupValue(value) {
  return value?.startsWith('group:') ? value.slice(6) : ''
}

export function driFilter(value, field = 'agent') {
  const group = groupValue(value)
  return group ? { dri_group: group } : value ? { [field]: value } : {}
}

export function groupChoices(lines = []) {
  if (!lines.length) return []
  const parents = new Map()
  for (const { kind, key, profile } of lines) {
    if (kind === 'human' || kind === 'team_dri') parents.set(key, profile?.name || key)
  }
  return [['group:team', 'All team DRIs'], ...Array.from(parents, ([key, name]) =>
    ['group:reports:' + key, 'Reports to ' + name])]
}

export function matchesDri(value, lines, key, project) {
  if (!value) return true
  const group = groupValue(value)
  if (!group) return value === key
  return Boolean(lines?.some(line => line.key === key &&
    (Array.isArray(project) ? project.includes(line.project) : line.project === project) &&
    (group === 'team' ? line.kind === 'team_dri' : line.reports_to && group === 'reports:' + line.reports_to)))
}
