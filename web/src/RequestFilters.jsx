import { useReportingLines } from './ReportingLines.jsx'
import { matchesDri } from './driGroups.js'
import React, { useState } from 'react'
import AgentFilter from './AgentFilter.jsx'
import Dropdown from './Dropdown.jsx'
import { addFilterName } from './shared.jsx'
import './requestFilters.css'

const orders = [['', 'Default order'], ['priority', 'Priority'], ['newest', 'Newest asked'], ['oldest', 'Oldest asked']]

export function requestOrder(value) {
  return orders.some(([id]) => id === value) ? value : ''
}

export default function RequestFilters({ lines, sources, agent, sort, onChange, compact = false }) {
  const profiles = new Map(sources.map(({ key, profile }) => [key, profile]))
  const names = new Map()
  for (const [key, profile] of profiles) addFilterName(names, key, profile)
  const options = Array.from(names, ([name, id]) => ({ ...profiles.get(id), id, name }))
    .sort((a, b) => a.name.localeCompare(b.name))
  return <div className="request-filters" data-compact={compact || undefined}>
    <AgentFilter lines={lines} options={options} agent={agent} onChange={value => onChange('agent', value)} />
    <div className="request-order">
      <span>Sort</span>
      <Dropdown label="Sort" value={sort} options={orders} onChange={value => onChange('sort', value)} />
    </div>
  </div>
}

const priority = { high: 2, normal: 1, low: 0 }

export function usePersonalRequests(items = [], project, revision) {
  const lines = useReportingLines(project, revision).data?.items
  const [{ agent, sort, limit }, setFilters] = useState({ agent: '', sort: '', limit: 10 })
  const sources = items.filter(item => item.requester_profile?.kind === 'agent' || item.requester?.startsWith('raft:agent:'))
    .map(item => ({ key: item.requester, profile: item.requester_profile }))
  const rows = items.filter(item => matchesDri(agent, lines, item.requester, item.project || item.ticket?.split('-')[0] || project))
  if (sort) rows.sort((a, b) => {
    const difference = (priority[b.effective_priority] ?? 1) - (priority[a.effective_priority] ?? 1)
    if (sort === 'priority' && difference) return difference
    const newest = Date.parse(b.asked_at) - Date.parse(a.asked_at)
    // Match the Inbox source and numeric ID tie-breaker, reversing both for oldest.
    const tie = b.id.localeCompare(a.id, 'en', { numeric: true })
    return sort === 'oldest' ? -(newest || tie) : newest || tie
  })
  const controls = <RequestFilters lines={lines} compact sources={sources} agent={agent} sort={sort}
    onChange={(key, value) => setFilters({ agent, sort, limit: 10, [key]: value })} />
  return { rows, controls, limit, loadMore: () => setFilters({ agent, sort, limit: limit + 10 }) }
}
