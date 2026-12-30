import React, { useState } from 'react'
import { identityOptions, identityPage, pageSize } from './identityOptions.js'

export default function IdentitySelect({
  label, searchLabel = 'Search people and agents', people, describe, value, onChange,
  disabled, searchDisabled = disabled, required, children,
}) {
  const [query, setQuery] = useState('')
  const [offset, setOffset] = useState(0)
  const searchable = people.length > pageSize
  const options = identityOptions(people, describe)
  const { rows, selected, start, total } = identityPage(options, value, searchable ? query : '', offset)
  const end = Math.min(start + pageSize, total)

  const count = total > pageSize ? `${start + 1}–${end} of ${total} matches`
    : total === 1 ? '1 match' : total ? `${total} matches` : 'No matches'

  return <div className="settings-preference identity-select">
    {searchable && <>
      <label>{searchLabel}
        <input type="search" value={query} disabled={searchDisabled} placeholder="Filter by name or ID"
          onKeyDown={event => { if (event.key === 'Enter') event.preventDefault() }}
          onChange={event => { setQuery(event.target.value); setOffset(0) }} />
      </label>
      <small role="status">{count}</small>
    </>}
    <label>{label}
      <select value={value} disabled={disabled} required={required}
        onChange={event => onChange(event.target.value)}>
        {children}
        {rows.map(({ id, text }) => <option key={id} value={id}>{text}</option>)}
      </select>
    </label>
    {searchable && total > pageSize && <div>
      <button type="button" disabled={disabled || !start} onClick={() => setOffset(start - pageSize)}>Previous</button>
      <button type="button" disabled={disabled || end === total} onClick={() => setOffset(end)}>Next</button>
    </div>}
    {selected && <small>Selected · {selected.text}{!selected.text.endsWith(` · ${selected.id}`) && ` · ${selected.id}`}</small>}
  </div>
}
