import React from 'react'

export default function AgentFilter({ agent, options, onChange }) {
  return <select aria-label="Agent" value={agent || ''} onChange={event => onChange(event.target.value)}>
    <option value="">All agents</option>
    {agent && !options.some(option => option.id === agent) && <option value={agent}>Selected agent</option>}
    {options.map(option => <option key={option.id} value={option.id}>{option.name}</option>)}
  </select>
}
