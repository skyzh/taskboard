// Keep the order stable even when a project disables a level used by older requests.
export const defaultUrgencyLabels = {
  low: 'Low', modest: 'Modest', normal: 'Normal', elevated: 'Elevated', high: 'Urgent', critical: 'Critical',
}
export const askPriorities = Object.keys(defaultUrgencyLabels)

export function urgencyRank(priority) {
  const index = askPriorities.indexOf(priority)
  return index < 0 ? askPriorities.indexOf('normal') : index
}
