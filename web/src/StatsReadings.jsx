import React, { useState } from 'react'
import { isBackendError } from './boardAvailability.js'
import { queryPath, useResource } from './data.js'

// Share one read across expanded rows. Retain a rolling window together with
// its bucket labels only while refreshing the same series, project and period.
export function useReadings(stats, series) {
  const [expanded, setExpanded] = useState([])
  const [lastPath, setLastPath] = useState(null)
  const key = JSON.stringify([series, stats?.project, stats?.period])
  const [previous, setPrevious] = useState(null)
  const [scope, setScope] = useState(key)
  if (scope !== key) {
    setScope(key)
    setPrevious(null)
    setExpanded([])
  }
  const path = stats?.readings_on_demand
    ? queryPath('/stats/readings', { series, period: stats.period, project: stats.project, from: stats.from, to: stats.to })
    : null
  const resource = useResource(expanded.length || lastPath === path ? path : null)
  if (resource.data && resource.data !== previous?.data) {
    setPrevious({ data: resource.data, buckets: stats.buckets })
  } else if (previous && resource.error && !isBackendError(resource.error)) {
    setPrevious(null)
  }
  const retain = !resource.data && previous && scope === key
    && (resource.pending || isBackendError(resource.error))

  function toggle(key, open) {
    if (open) setLastPath(path)
    setExpanded(previous => open ? [...previous, key] : previous.filter(item => item !== key))
  }
  return {
    ...resource, expanded, toggle,
    data: retain ? previous.data : resource.data,
    buckets: retain ? previous.buckets : stats?.buckets,
  }
}

export function ReadingsStatus({ resource }) {
  function retry(event) {
    const button = event.currentTarget
    const trigger = button.closest('details')?.querySelector('summary')
      ?? button.closest('tr')?.previousElementSibling?.querySelector('button')
    trigger?.focus({ preventScroll: true })
    resource.retry()
  }
  if (resource.error) return <button type="button" onClick={retry}>Retry readings</button>
  return <span role="status">{resource.pending ? 'Loading readings…' : 'No readings available.'}</span>
}
