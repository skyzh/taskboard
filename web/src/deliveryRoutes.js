import { projectHref } from './projectScope.js'

export function deliveryHistoryHref(scope, recipient) {
  const params = new URLSearchParams({ 'delivery-view': 'history' })
  if (recipient) params.set('recipient', recipient)
  return projectHref(`#notifications?${params}`, scope)
}

export function agentDeliveryHref(project, agent) {
  const params = new URLSearchParams({ view: 'agent-management' })
  if (agent) params.set('agent', agent)
  return projectHref(`#reports?${params}`, project === 'all' ? undefined : project)
}

export function wakeDiagnosticsHref(scope, recipient) {
  const params = new URLSearchParams({ action: 'wake', wake_status: 'all' })
  if (recipient) params.set('actor', recipient)
  return projectHref(`#activity?${params}`, scope)
}
