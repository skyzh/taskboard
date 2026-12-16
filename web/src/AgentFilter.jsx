import { groupChoices } from './driGroups.js'
import React from 'react'
import Dropdown from './Dropdown.jsx'
import { InlineProfile } from './shared.jsx'

export default function AgentFilter({ agent, options, onChange, lines }) {
  const choices = [['', 'All agents'], ...groupChoices(lines, agent)]
  if (agent && !choices.some(([id]) => id === agent) && !options.some(option => option.id === agent)) choices.push([agent, 'Selected agent'])
  for (const { id, name, kind, avatar_url } of options) {
    choices.push([id, name, <InlineProfile name={name} kind={kind || 'agent'} avatarUrl={avatar_url} />])
  }
  return <div className="agent-filter">
    <span>Agent</span>
    <Dropdown label="Agent" value={agent || ''} options={choices} onChange={onChange} />
  </div>
}
