import React from 'react'
import Dropdown from './Dropdown.jsx'
import { InlineProfile } from './shared.jsx'

export default function OwnerPicker({ people, owners, select, groups = [], onOpen }) {
  const options = [...people].sort((a, b) => a[1].name.localeCompare(b[1].name))
  return <Dropdown onOpen={onOpen} label="People and agents" summary={owners.length || 'All'}>
    <button type="button" aria-pressed={!owners.length} onClick={() => select([])}>All</button>
    {[...groups.map(([id, name, content]) => [id, { name, group: content || name }]), ...options].map(([id, { name, profile, group }]) =>
      <label key={id}>
        <input type="checkbox" checked={owners.includes(id)}
          onChange={event => select(event.target.checked ? [...owners, id] : owners.filter(value => value !== id))} />
        {group || <InlineProfile name={name} kind={profile?.kind} avatarUrl={profile?.avatar_url} />}
      </label>)}
  </Dropdown>
}
