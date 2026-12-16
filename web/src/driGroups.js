// Keep group choices distinct from individual ledger keys in picker state.
export function groupValue(value) {
  return value?.startsWith('group:') ? value.slice(6) : ''
}

export function driFilter(value, field = 'agent') {
  const group = groupValue(value)
  return group ? { dri_group: group } : value ? { [field]: value } : {}
}

export function groupChoices(lines = [], selected) {
  const managers = new Map()
  for (const { project, kind, reports_to: parent } of lines) {
    if (!parent || (kind !== 'team_dri' && kind !== 'local_dri')) continue
    if (!managers.has(project)) managers.set(project, new Set())
    managers.get(project).add(parent)
  }
  const parents = new Map()
  for (const { project, kind, key, profile } of lines) {
    if (kind === 'human' && managers.get(project)?.has(key)) parents.set(key, profile?.name || key)
  }
  const choices = lines.length ? [['group:team', 'All team DRIs']] : []
  for (const [key, name] of parents) choices.push(['group:reports:' + key, 'Reports to ' + name])
  // A saved filter must remain clearable without appearing to select everyone.
  for (const value of Array.isArray(selected) ? selected : [selected]) {
    if (groupValue(value) && !choices.some(([id]) => id === value)) choices.push([value, 'Selected group unavailable'])
  }
  return choices
}

export function matchesDri(value, lines, key, project) {
  if (!value) return true
  const group = groupValue(value)
  if (!group) return value === key
  return Boolean(lines?.some(line => line.key === key &&
    (Array.isArray(project) ? project.includes(line.project) : line.project === project) &&
    (group === 'team' ? line.kind === 'team_dri' : line.reports_to && group === 'reports:' + line.reports_to)))
}
