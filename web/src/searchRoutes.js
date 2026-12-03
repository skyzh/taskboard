import { validProject } from './projectScope.js'

export const searchTypes = { ticket: 'Ticket', activity: 'Activity', knowledge: 'Knowledge' }

export function searchType(value) {
  return Object.hasOwn(searchTypes, value) ? value : ''
}

export function rankSearchHits(hits) {
  return [...hits].sort((a, b) => {
    const left = a.order ?? ''
    const right = b.order ?? ''
    // Ledger event IDs are decimal strings so they sort exactly above Number.MAX_SAFE_INTEGER.
    return (b.score ?? 0) - (a.score ?? 0) || right.length - left.length ||
      right.localeCompare(left) || b.type.localeCompare(a.type)
  })
}

export function searchHref({ query, type, project, ticket, activityType }) {
  return '#' + new URLSearchParams({
    search: query, ...(searchType(type) && { type }),
    ...(project === 'all' ? { scope: 'all' } : validProject(project) && { project }),
    ...(type === 'activity' && ticket && { ticket }),
    ...(type === 'activity' && activityType && { activity_type: activityType }),
  })
}

export function ticketSearchOrigin(params) {
  const query = params.get('from-search')?.trim()
  if (!query) return null
  const project = params.get('search-project')
  return {
    query, type: searchType(params.get('search-type')),
    project: project === 'all' || validProject(project) ? project : undefined,
  }
}

export function ticketSearchParams({ query, type, project }) {
  return new URLSearchParams({
    'from-search': query, ...(type && { 'search-type': type }), ...(project && { 'search-project': project }),
  })
}
