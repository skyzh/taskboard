import { groupAvatars, groupChoices } from './driGroups.js'
import React from 'react'
import Dropdown from './Dropdown.jsx'
import { AssigneeAvatar, InlineProfile, profileName } from './shared.jsx'

export function groupOptions(lines, selected) {
  const avatars = groupAvatars(lines)
  return groupChoices(lines, selected).map(([id, label]) => [id, label, <>
    {avatars.has(id) && <span className="group-avatars" aria-hidden="true">
      {avatars.get(id).map(({ key, profile }) => <AssigneeAvatar key={key} inline={false}
        name={profileName(key, profile)} kind="agent" url={profile?.avatar_url} />)}
    </span>}
    <span>{label}</span>
  </>])
}

export default function AgentFilter({ onOpen, optionStatus, agent, options, onChange, lines }) {
  const choices = [['', 'All agents'], ...groupOptions(lines, agent)]
  if (agent && !choices.some(([id]) => id === agent) && !options.some(option => option.id === agent)) choices.push([agent, 'Selected agent'])
  for (const { id, name, kind, avatar_url } of options) {
    choices.push([id, name, <InlineProfile name={name} kind={kind || 'agent'} avatarUrl={avatar_url} />])
  }
  return <div className="agent-filter">
    <span>Agent</span>
    <Dropdown label="Agent" onOpen={onOpen} optionStatus={optionStatus} value={agent || ''} options={choices} onChange={onChange} />
  </div>
}
