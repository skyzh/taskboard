const projectPrefix = /^[A-Z][A-Z0-9]{0,7}$/

export function projectFilters(project) {
  return project ? { project } : { scope: 'all' }
}

export function projectTitle(projects, prefix) {
  return projects?.find(project => project.prefix === prefix)?.title || (prefix === 'T' ? 'Taskboard' : prefix)
}

export function goalsHref(project, id, { agent, from, watchingOnly, legacy, status, sort, query, health } = {}) {
  const params = new URLSearchParams({ view: 'goals', ...projectFilters(project) })
  if (agent) params.set('agent', agent)
  if (id) params.set('goal', id)
  if (legacy) params.set('legacy', legacy)
  if (from) params.set('from', from)
  if (query) params.set('goal_q', query)
  if (health) params.set('health', health)
  if (from === 'watching' && watchingOnly === false) params.set('watching', 'false')
  if (status) params.set('status', status)
  if (sort) params.set('sort', sort)
  return '#reports?' + params
}

export function goalTicketHref(ticket, project, { agent, from, watchingOnly, status, sort, query, health } = {}) {
  const params = new URLSearchParams({
    view: 'goal', ...projectFilters(project), ...(agent && { agent }), ...(from && { from }), ...(status && { status }), ...(sort && { sort }),
  })
  if (query) params.set('goal_q', query)
  if (health) params.set('health', health)
  if (from === 'watching' && watchingOnly === false) params.set('watching', 'false')
  return `#task-${ticket}?${params}`
}

export function validProject(value) {
  return projectPrefix.test(value || '')
}

// The application uses both named fragments and older query-only links.
export function projectHref(href, scope, { replace = false } = {}) {
  if (!scope) return href
  const [path, query] = href.slice(1).split('?', 2)
  const named = !path.includes('=') && !path.includes('&')
  const params = new URLSearchParams(named ? query : path)
  if (!replace && (params.has('project') || params.get('scope') === 'all' || path === 'reports-all')) return href

  params.delete('project')
  if (params.get('scope') === 'all') params.delete('scope')
  let target = path
  if (path === 'reports' || path === 'reports-all') {
    target = scope === 'all' ? 'reports-all' : 'reports'
    if (['goal-activity', 'goals'].includes(params.get('view'))) {
      target = 'reports'
      if (scope === 'all') params.set('scope', 'all')
    }
  } else if (scope === 'all' && !params.has('scope')) params.set('scope', 'all')
  if (scope !== 'all') params.set('project', scope)
  return named ? '#' + target + (params.size ? '?' + params : '') : '#' + params
}
