import { urgencyRank } from './askUrgency.js'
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

export function RequestTags({ tags }) {
  return tags?.map(tag => <span className="request-tag" key={tag}>{tag}</span>)
}

export default function RequestFilters({ lines, sources, tags = [], tag = '', agent, sort = '', onChange, compact = false }) {
  const tagOptions = [...new Set(tags)].sort((a, b) => a.localeCompare(b)).map(value => [value, value])
  if (tag && !tags.includes(tag)) tagOptions.unshift([tag, 'Selected tag'])
  const profiles = new Map(sources.map(({ key, profile }) => [key, profile]))
  const names = new Map()
  for (const [key, profile] of profiles) addFilterName(names, key, profile)
  const options = Array.from(names, ([name, id]) => ({ ...profiles.get(id), id, name }))
    .sort((a, b) => a.name.localeCompare(b.name))
  return <div className="request-filters" data-compact={compact || undefined}>
    <AgentFilter lines={lines} options={options} agent={agent} onChange={value => onChange('agent', value)} />
    {tagOptions.length > 0 && <div className="request-order">
      <span>Tag</span>
      <Dropdown label="Tag" value={tag} options={[['', 'All tags'], ...tagOptions]} onChange={value => onChange('tag', value)} />
    </div>}
    <div className="request-order">
      <span>Sort</span>
      <Dropdown label="Sort" value={sort} options={orders} onChange={value => onChange('sort', value)} />
    </div>
  </div>
}

export function usePersonalRequests(items = [], project, lines) {
  const [{ agent, sort, tag, limit }, setFilters] = useState({ agent: '', sort: '', tag: '', limit: 10 })
  const selection = { agent, sort, tag }
  const sources = items.filter(item => item.requester_profile?.kind === 'agent' || item.requester?.startsWith('raft:agent:'))
    .map(item => ({ key: item.requester, profile: item.requester_profile }))
  const rows = items.filter(item => (!tag || item.tags?.includes(tag))
    && matchesDri(agent, lines, item.requester, item.project || item.ticket?.split('-')[0] || project))
  if (sort) rows.sort((a, b) => {
    const difference = urgencyRank(b.effective_priority) - urgencyRank(a.effective_priority)
    if (sort === 'priority' && difference) return difference
    const newest = Date.parse(b.asked_at) - Date.parse(a.asked_at)
    // Dated Asks precede undated ones. Earlier deadlines and then older Asks come first.
    if (sort === 'priority' && (a.needed_by || b.needed_by)) {
      if (!a.needed_by) return 1
      if (!b.needed_by) return -1
      const date = a.needed_by.localeCompare(b.needed_by)
      if (date || newest) return date || -newest
    }
    // Match the Inbox source and numeric ID tie-breaker, reversing both for oldest.
    const tie = b.id.localeCompare(a.id, 'en', { numeric: true })
    return sort === 'oldest' ? -(newest || tie) : newest || tie
  })
  const controls = <RequestFilters lines={lines} compact sources={sources} tags={items.flatMap(item => item.tags || [])} {...selection}
    onChange={(key, value) => setFilters({ ...selection, limit: 10, [key]: value })} />
  return { rows, controls, selection, limit, loadMore: () => setFilters({ ...selection, limit: limit + 10 }) }
}
