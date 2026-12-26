import React, { useState } from 'react'
import { queryPath, useResource } from './data.js'

// Share a single read across expanded rows. A new window or project changes
// the resource path, so an old response cannot populate the new chart.
export function useReadings(stats, series) {
  const [expanded, setExpanded] = useState([])
  const [lastPath, setLastPath] = useState(null)
  const [scope, setScope] = useState(series)
  if (scope !== series) {
    setScope(series)
    setExpanded([])
  }
  const path = stats?.readings_on_demand
    ? queryPath('/stats/readings', { series, period: stats.period, project: stats.project, from: stats.from, to: stats.to })
    : null
  const resource = useResource(expanded.length || lastPath === path ? path : null)
  function toggle(key, open) {
    if (open) setLastPath(path)
    setExpanded(previous => open ? [...previous, key] : previous.filter(item => item !== key))
  }
  return { ...resource, expanded, toggle }
}

export function ReadingsStatus({ resource }) {
  if (resource.error) return <button type="button" onClick={resource.retry}>Retry readings</button>
  return <span role="status">{resource.pending ? 'Loading readings…' : 'No readings available.'}</span>
}
