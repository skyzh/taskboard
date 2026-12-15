import React from 'react'
import Dropdown from './Dropdown.jsx'
import { InlineProfile } from './shared.jsx'

export default function OwnerPicker({ people, owners, select }) {
  return <Dropdown label="People and agents" summary={owners.length || 'All'}>
    <button type="button" aria-pressed={!owners.length} onClick={() => select([])}>All</button>
    {[...people].sort((a, b) => a[1].name.localeCompare(b[1].name)).map(([id, { name, profile }]) =>
      <label key={id}>
        <input type="checkbox" checked={owners.includes(id)}
          onChange={event => select(event.target.checked ? [...owners, id] : owners.filter(value => value !== id))} />
        <InlineProfile name={name} kind={profile?.kind} avatarUrl={profile?.avatar_url} />
      </label>)}
  </Dropdown>
}
